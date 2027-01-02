"""What a worker's commands see of the environment Chief of Staff runs in.

Each agent's own process keeps the owner's environment, without Chief of Staff's own variables:
Copilot, Codex and Claude sign in with what is there, and so do the MCP servers they start. A
worker's commands (its shell, and every script it runs) don't get the owner's GitHub and Slack
credentials in their environment: with one, a script acts on GitHub or Slack as the owner, past
Chief of Staff's checks of its commands. (A command can still read its agent's own process
environment, `ps eww`, where no OS sandbox stops it.) Its gh and git sign in without them (gh's
own login, git's credential helper; a sandboxed Copilot worker's through Copilot's proxy). Each
agent leaves them out its own way: Codex by the thread's shell_environment_policy
(CodexBackend.thread_config), Copilot and Claude by the init script sourced before each command
(Runtime.shell_script).
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path

# gh's names for a GitHub token.
GITHUB_NAMES = frozenset(
    {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
)
# The Copilot CLI's (which keeps it out of its own commands: 1.0.126 and 1.0.112, checked).
COPILOT_NAME = "COPILOT_GITHUB_TOKEN"
# What a sandboxed Copilot command has for gh when its sandbox signs gh in (backend.sandbox:
# auth): never the owner's token, a stand-in its proxy swaps for it ("the child receives a fake
# GH_TOKEN"), so it is left as it is (1.0.126 and 1.0.112, checked: the owner's is not there).
SANDBOX_STAND_IN = "GH_TOKEN"
# GitHub's and Slack's variables named as the floor reads a secret's name (policy.SECRET_NAME):
# SLACK_BOT_TOKEN, SLACK_SIGNING_SECRET, GITHUB_PERSONAL_ACCESS_TOKEN.
SECRET_NAMED = re.compile(
    r"(?:GH|GITHUB|SLACK)_\w*?(?:TOKEN|SECRET|PASSW|KEY\b|CREDENTIAL|AUTH)", re.IGNORECASE
)
# A GitHub or Slack token (or a Slack webhook) by its form, under any name: Homebrew's
# HOMEBREW_GITHUB_API_TOKEN, a URL with one in it.
TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])(?:gh[opsur]_[A-Za-z0-9]{20,}|github_pat_\w{20,}"
    r"|xox[a-z]-[A-Za-z0-9-]{8,}|xapp-[A-Za-z0-9-]{8,})|hooks\.slack\.com/"
)
# The init script's line above the names it unsets.
SAID = "# Chief of Staff: your GitHub and Slack credentials, which no command of a worker's sees."
# Git reads its settings from numbered variables in pairs: one gone fails every git command.
GIT_PAIRS = "GIT_CONFIG_"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
OWN = "CHIEFOFSTAFF_"


def hidden(environ: Mapping[str, str]) -> list[str]:
    """The names of the owner's GitHub and Slack credentials in this environment (not Chief of
    Staff's own, CHIEFOFSTAFF_*: no agent has them)."""
    return sorted(
        name
        for name, value in environ.items()
        if not name.startswith(OWN)
        and (
            name in GITHUB_NAMES
            or name == COPILOT_NAME
            or SECRET_NAMED.match(name)
            or (TOKEN.search(value) and not name.startswith(GIT_PAIRS))
        )
    )


def unset(names: Iterable[str]) -> str:
    """The init script's line that unsets them ("" for none). A name that is no shell identifier
    can't be unset there, and stays (none of gh's or Slack's)."""
    kept = [name for name in names if NAME.fullmatch(name)]
    return "unset " + " ".join(shlex.quote(name) for name in kept) if kept else ""


# The functions Copilot gives its own commands (bash's exported ones), of several lines: no secret.
COPILOTS = re.compile(r"BASH_FUNC_(?:kill|killall|pkill)%%")
# A line of zsh's start file that gives no variable a value of several lines: a plain one, in
# quotes that end on it or none, with no substitution; rustup's own, and the test in Debian's.
ZSH_PLAIN = re.compile(
    r"""(?:(?:export\s+)?[A-Za-z_]\w*=(?:"(?:[^"`$\\]|\$\{?\w+\}?)*"|'[^']*'|[^\s"'`$\\()]*)"""
    r"""|\.\s+"\$HOME/\.cargo/env"|then|fi|if\s\[\[[^`(){]*\]\](?:;\s*then)?)?\s*(?:\#.*)?"""
)
MOST_SETTINGS = 1_000_000


def one_line(environ: Mapping[str, str]) -> bool:
    """Whether no value a worker's commands have in their environment has a second line (`env | cut
    -d= -f1` would print it whole). Each agent gives its commands this process's environment,
    `environ`, less `hidden`'s; zsh adds what its start file exports (Codex's commands, and
    Claude's where it is the owner's shell), and Claude and Codex what the owner's settings of
    theirs say. What can't be read here may have one."""
    for name, value in environ.items():
        if name.startswith(OWN) or COPILOTS.fullmatch(name):
            continue
        # (Nor a byte that is no text: GNU sed's `.` stops there, and leaves what follows.)
        if "\n" in value or any("\ud800" <= char <= "\udfff" for char in value):
            return False
    home = Path.home()
    zsh = Path(environ.get("ZDOTDIR") or home)
    claude = Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    codex = Path(environ.get("CODEX_HOME") or home / ".codex")
    for path, sets in ((Path("/etc/zshenv"), ""), (Path("/etc/zsh/zshenv"), ""),
                       (zsh / ".zshenv", ""),
                       (claude / "settings.json", '"env"'),
                       (codex / "config.toml", "shell_environment_policy")):  # fmt: skip
        try:
            text = path.read_text() if path.stat().st_size < MOST_SETTINGS else None
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError):
            return False
        if text is None:
            return False
        if sets and sets in text and re.search(r"\\[nu]|\"{3}|'{3}", text):
            return False
        if not sets and not all(ZSH_PLAIN.fullmatch(line.strip()) for line in text.splitlines()):
            return False
    return True
