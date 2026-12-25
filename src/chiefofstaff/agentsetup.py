"""Signing in to a coding agent, installing and updating one, from the page (agent-smooth.md).

The owner clicks Sign in (or Install) where an agent says "Sign-in needed" (or "Not installed"),
Copilot included:
Chief of Staff runs that agent's own unmodified CLI for them, as workers run it (the owner's
environment: their CODEX_HOME, CLAUDE_CONFIG_DIR), and shows what it says: the page to open (Open
sign-in page, Copy link), a one-time code, a field for a code it asks to be pasted (sent to its
stdin), its output. The owner signs in on the agent's own page; Chief of Staff never signs in for
them and never reads an agent's credentials (Claude's tokens or keychain above all: Anthropic's
terms), only runs its binary and its status command. An API key goes to `codex login
--with-api-key` on its stdin: never on a command line, in the output kept, a log or the store.

While a sign-in runs, the agent's status is looked at every POLL_SECONDS (its glance: `codex
login status`, `claude auth status`); once it is signed in, its row turns Ready by itself and
the work it held goes on (Runtime.agent_back). Install runs the official installer the row
shows, word for word, then looks for the agent where installers put it and goes on to Sign in.
One run per agent at a time; Cancel ends its process group.

The same runs do what the page used to tell the owner to run in a terminal, each asked first
where it changes more than Chief of Staff (the command shown, word for word): Update, where an
agent is older than the versions tested (its own updater: `copilot update`, `codex update`,
`claude update`); Trust the sandbox's certificate (`copilot sandbox ca create`, then `trust`:
macOS asks for the owner's password itself), so that gh works inside Copilot's sandbox; and
Sign in on a card for an MCP server a Codex or Claude worker needs signed in (`codex mcp login
<server>`, `claude mcp login <server>`: the agent keeps the sign-in), its card then answered.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import shutil
import signal
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import agents
from .backend import OLDEST_CLI, cli_version, older
from .machine import kill_process_tree
from .models import DraftDecision

if TYPE_CHECKING:
    from collections.abc import Callable

    from .runtime import Runtime

# The agents set up from here: Copilot, and the others Chief of Staff runs.
SET_UP = (agents.COPILOT, *agents.NAMES)
COMMANDS = {agents.COPILOT: "copilot", **agents.COMMANDS}
# Each agent's ways to sign in: the CLI's arguments, and the words of each. The first is Sign in's
# (Copilot's: its one-time code, which says what to open and enter whatever runs it).
SIGN_IN = {
    "copilot": {
        "device": ("login", "--device-code"),
        "browser": ("login",),
    },
    "codex": {
        "browser": ("login",),
        "device": ("login", "--device-auth"),
        "key": ("login", "--with-api-key"),
    },
    "claude": {
        "browser": ("auth", "login", "--claudeai"),
        "console": ("auth", "login", "--console"),
    },
}
METHOD_WORDS = {
    "browser": "Sign in",
    "device": "Use a code instead (another device)",
    "key": "Use an API key",
    "console": "Use an Anthropic Console account",
}
WAY_WORDS = {
    "copilot": {"device": "Sign in with a code", "browser": "Sign in in the browser instead"},
}
# The official installers, as each agent's own page gives them: the first runs on Install (the
# exact command its row shows, as the owner's consent), the others under Other ways where their
# tool is here (`needs`). On Windows they are shown, not run.
INSTALLERS = {
    "copilot": (
        ("script", "curl -fsSL https://gh.io/copilot-install | bash", ""),
        ("npm", "npm install -g @github/copilot", "npm"),
        ("brew", "brew install --cask copilot-cli", "brew"),
    ),
    "codex": (
        ("script", "curl -fsSL https://chatgpt.com/codex/install.sh | sh", ""),
        ("npm", "npm install -g @openai/codex", "npm"),
        ("brew", "brew install --cask codex", "brew"),
    ),
    "claude": (
        ("script", "curl -fsSL https://claude.ai/install.sh | bash", ""),
        ("brew", "brew install --cask claude-code", "brew"),
    ),
}
WINDOWS_INSTALL = {
    "copilot": "winget install GitHub.Copilot",
    "codex": (
        'powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"'
    ),
    "claude": "irm https://claude.ai/install.ps1 | iex",
}
# What an agent's installer or updater writes is the owner's install, made as in a terminal
# (umask 022: 755 folders, 644 files), not private as Chief of Staff's own files are (__main__'s
# umask 077): a global npm or Homebrew folder left owner-only is not what npm, brew or the
# computer's other accounts expect. A sign-in's run keeps 077: what it writes is a secret.
INSTALL_UMASK = 0o022
INSTALLING = frozenset({"install", "update"})
# How often a sign-in's agent is looked at while it runs, and how long one may take at most.
POLL_SECONDS = 1.5
RUN_SECONDS = 15 * 60
INSTALL_SECONDS = 10 * 60
# How long its process may take to end once it is signed in (or Cancel asked it to).
END_SECONDS = 10.0
# Lines of its output kept (shown under Show output), and of each line.
TAIL_LINES = 200
LINE_CHARS = 500
# How often what a run shows is sent to the page while it runs, at most.
SEND_SECONDS = 0.25
# How long an ended run stays in the page (its last words, done or failed).
KEPT_SECONDS = 10 * 60
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
URL = re.compile(r"https://[^\s<>\"'`]+")
# A one-time code as `codex login --device-auth` prints it (ABCD-12345).
DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4,5}-[A-Z0-9]{4,6}\b")
PASTE = re.compile(r"paste (?:the |your )?code", re.IGNORECASE)
# How long Chief of Staff may take to start once an agent is signed in, installed or updated
# from here while it waited for one (recover), waited for at most.
START_SECONDS = 90.0
# An MCP server's name, as Codex and Claude Code name them (never an option's dash first).
SERVER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}")
# The run that trusts Copilot's sandbox certificate (its key: one at a time).
SANDBOX = "sandbox"
TRUST_COMMAND = "copilot sandbox ca create && copilot sandbox ca trust"
# What `copilot sandbox ca status` exits with: trusted; no OS trust store here; rotate first.
TRUSTED, NO_TRUST_STORE, ROTATE_FIRST = 0, 4, 5


class SignInAgainError(ValueError):
    """Signed in already: Sign in again is the owner's to confirm (`anyway`, its words)."""

    anyway = "Sign in again"


def stand_in_only(program: str):
    """While Chief of Staff's own tests run, only stand-ins (in their temporary folders) and
    their installers' shell: never the owner's own agent CLI, which a run could change."""
    if "pytest" not in sys.modules and "PYTEST_CURRENT_TEST" not in os.environ:
        return
    if program == "/bin/sh" or Path(program).resolve().is_relative_to(
        Path(tempfile.gettempdir()).resolve()
    ):
        return
    raise RuntimeError(f"not while Chief of Staff's own tests run: {program} is no stand-in")


def keychain() -> bool:
    """Whether Copilot's sandbox certificate is trusted here from the page: macOS (its login
    keychain; elsewhere gh inside the sandbox is not looked at: backend.gh_trusts_sandbox)."""
    return sys.platform == "darwin"


def install_methods(name: str) -> list[dict[str, str]]:
    """The installers of an agent the owner can run from here, Install's first: each one's
    method and its command, word for word; on Windows, the PowerShell command only, to copy."""
    if sys.platform == "win32":
        return [{"method": "windows", "command": WINDOWS_INSTALL[name], "shown": "1"}]
    return [
        {"method": method, "command": command}
        for method, command, needs in INSTALLERS.get(name, ())
        if not needs or shutil.which(needs)
    ]


def sign_in_methods(name: str) -> list[dict[str, str]]:
    words = METHOD_WORDS | WAY_WORDS.get(name, {})
    return [{"method": method, "label": words[method]} for method in SIGN_IN[name]]


def known_dirs() -> list[Path]:
    """Where installers and Node's version managers put an agent's CLI, beside the PATH Chief of
    Staff started with: a launchd job, a desktop shortcut or `uv tool` started without a login
    shell has the system's PATH only (/usr/bin:/bin:/usr/sbin:/sbin). The official installers'
    ~/.local/bin, npm's global bin (its prefix from the environment or ~/.npmrc), nvm's, fnm's,
    Volta's, asdf's, mise's, bun's and pnpm's, Homebrew's, MacPorts', snap's. Where
    CHIEFOFSTAFF_AGENT_DIRS is set, its folders instead (none when empty: the PATH alone), as a
    script's computer of its own has them: never this computer's own agents."""
    if (named := os.environ.get("CHIEFOFSTAFF_AGENT_DIRS")) is not None:
        return [Path(folder) for folder in named.split(os.pathsep) if folder]
    home = Path.home()
    found = [home / ".local" / "bin", home / ".npm-global" / "bin"]
    for prefix in (os.environ.get("NPM_CONFIG_PREFIX"), npmrc_prefix(home / ".npmrc")):
        if prefix:
            found.append(Path(prefix).expanduser() / "bin")
    found += manager_dirs(home)
    found += [Path(folder) for folder in SYSTEM_DIRS]
    return list(dict.fromkeys(found))


# Package managers' own folders for programs, the system's (after a user's own, which come first).
SYSTEM_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/home/linuxbrew/.linuxbrew/bin",
    "/opt/local/bin",
    "/snap/bin",
)


def npmrc_prefix(npmrc: Path) -> str:
    """The global prefix ~/.npmrc names (`prefix=~/.npm-global`), "" when none."""
    try:
        lines = npmrc.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "prefix" and (value := value.strip().strip("\"'")):
            return value.replace("${HOME}", str(Path.home())).replace("$HOME", str(Path.home()))
    return ""


def manager_dirs(home: Path) -> list[Path]:
    """The folders of Node's version managers where `npm install -g` (or the manager) puts a
    CLI: each Node version's under nvm and fnm (the newest first), Volta's, asdf's and mise's
    shims, bun's and pnpm's global folders."""
    env = os.environ.get
    data = Path(env("XDG_DATA_HOME") or home / ".local" / "share")
    found = newest_first(Path(env("NVM_DIR") or home / ".nvm") / "versions" / "node", "bin")
    fnm = [Path(env("FNM_DIR") or "")] if env("FNM_DIR") else [
        data / "fnm", home / "Library" / "Application Support" / "fnm"
    ]  # fmt: skip
    for root in fnm:
        found += [root / "aliases" / "default" / "bin"]
        found += newest_first(root / "node-versions", "installation/bin")
    found += [
        Path(env("VOLTA_HOME") or home / ".volta") / "bin",
        Path(env("ASDF_DATA_DIR") or home / ".asdf") / "shims",
        Path(env("MISE_DATA_DIR") or data / "mise") / "shims",
        Path(env("BUN_INSTALL") or home / ".bun") / "bin",
    ]
    found += [Path(pnpm)] if (pnpm := env("PNPM_HOME")) else [home / "Library" / "pnpm",
                                                                data / "pnpm"]  # fmt: skip
    return found


def newest_first(versions: Path, inner: str) -> list[Path]:
    """Each version's folder under `versions` (v22.22.0, v20.19.1…), the newest first, each with
    `inner` joined."""
    try:
        names = [entry.name for entry in versions.iterdir() if entry.is_dir()]
    except OSError:
        return []

    def order(name: str) -> tuple[int, ...]:
        return tuple(int(part) for part in re.findall(r"\d+", name)[:3])

    return [versions / name / inner for name in sorted(names, key=order, reverse=True)]


def executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def find_agents(commands: list[str]) -> list[str]:
    """Each agent's CLI that is not on Chief of Staff's PATH but where installers and version
    managers put it (known_dirs): its folder put on the PATH (after the owner's own, as an
    install from here does: locate), and Node's folder too where an npm-installed CLI needs it
    and none is on the PATH. The folders put there."""
    put: list[str] = []
    for command in commands:
        if shutil.which(command):
            continue
        for folder in known_dirs():
            if executable(folder / command):
                on_path(folder)
                put.append(str(folder))
                if (node := with_node(folder / command)) is not None:
                    put.append(str(node))
                break
    return put


def with_node(cli: Path) -> Path | None:
    """For a CLI that is a Node script (`#!/usr/bin/env node`: an npm install's) where no `node`
    is on the PATH, the first known folder with one, put on the PATH; None otherwise."""
    try:
        with cli.open("rb") as file:
            first = file.readline(200)
    except OSError:
        return None
    if not first.startswith(b"#!") or b"node" not in first or shutil.which("node"):
        return None
    for folder in [cli.parent, *known_dirs()]:
        if executable(folder / "node"):
            on_path(folder)
            return folder
    return None


# A version as an agent's `--version` says it ("codex-cli 0.173.0", "2.1.335 (Claude Code)",
# "GitHub Copilot CLI 1.0.119."), on its last line that has one (Codex may warn first).
SAID_VERSION = re.compile(r"\b(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)")
# How long an install's `--version` may take, choosing among an agent's installs (a start waits).
VERSION_SECONDS = 20


def installs(command: str) -> list[Path]:
    """Every program named `command` Chief of Staff can run: those on its PATH in their order,
    then those where installers put one (known_dirs); one path for each real file."""
    found: list[Path] = []
    seen: set[str] = set()
    folders = [Path(part) for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    for folder in [*folders, *known_dirs()]:
        if not executable(candidate := folder / command):
            continue
        real = os.path.realpath(candidate)
        if real not in seen:
            seen.add(real)
            found.append(candidate)
    return found


async def said_version(path: Path) -> str:
    """The version a CLI says it is (`--version`, its process group ended if it does not answer
    in VERSION_SECONDS); "" when it does not say."""
    try:
        stand_in_only(str(path))
        process = await asyncio.create_subprocess_exec(
            str(path), "--version", stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip
    except (OSError, RuntimeError):
        return ""
    try:
        output, _ = await asyncio.wait_for(process.communicate(), VERSION_SECONDS)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
        return ""
    if process.returncode != 0:
        return ""
    for line in reversed(output.decode(errors="replace").splitlines()):
        if found := SAID_VERSION.search(line):
            return found.group(1)
    return ""


def version_key(version: str) -> tuple[int, ...]:
    """A version, comparable: a pre-release before its release; () when there is none."""
    found = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.]+)?", version or "")
    if not found:
        return ()
    return (*map(int, found.group(1, 2, 3)), 0 if found.group(4) else 1)


async def choose_installs(
    shims: Path, commands: list[str], oldest: Callable[[str], str]
) -> dict[str, str]:
    """Where an agent is installed more than once (an old npm install first on the PATH, a new
    one of its own installer after it), the one Chief of Staff uses, for everything (its looks,
    checks, workers, Update): the first in PATH order of a version tested (`oldest`: a
    command's oldest tested version, asked only then), else the newest; reached through a link
    of that name in `shims`, first on the PATH (only agents' names are there: the owner's git or
    Python stay theirs). Where the first on the PATH is that one, or there is one alone, no
    link. Each command linked: the path it stands for."""
    linked: dict[str, str] = {}
    for command in commands:
        link = shims / command
        found = [path for path in installs(command) if path.parent != shims]
        chosen = found[0] if found else None
        if len(found) > 1:
            versions = await asyncio.gather(*(said_version(path) for path in found))
            said = [(path, version_key(v)) for path, v in zip(found, versions, strict=True) if v]
            tested = [path for path, key in said if key >= version_key(oldest(command))]
            if tested:
                chosen = tested[0]
            elif said:
                chosen = max(said, key=lambda each: each[1])[0]
        if chosen is None or chosen == found[0]:
            with contextlib.suppress(FileNotFoundError):
                link.unlink()
            continue
        linked[command] = str(chosen)
        if not (link.is_symlink() and link.readlink() == chosen):
            await asyncio.to_thread(shims.mkdir, mode=0o700, parents=True, exist_ok=True)
            fresh = shims / f".{command}.{os.getpid()}"
            with contextlib.suppress(FileNotFoundError):
                fresh.unlink()
            fresh.symlink_to(chosen)
            fresh.replace(link)  # (At once: never a moment without one.)
        with_node(chosen)
    if linked:
        parts = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
        if str(shims) not in parts:
            os.environ["PATH"] = os.pathsep.join([str(shims), *parts])
    return linked


async def npm_bin() -> Path | None:
    """npm's global bin, where `npm install -g` put it (`npm prefix -g`)."""
    npm = shutil.which("npm")
    if not npm:
        return None
    if prefix := await npm_prefix(npm):
        return Path(prefix) / "bin"
    return None


async def npm_prefix(npm: str) -> str:
    """The global prefix of this npm (`npm prefix -g`): where its `npm install -g` installs;
    "" when it does not say."""
    with contextlib.suppress(Exception):
        process = await asyncio.create_subprocess_exec(
            npm,
            "prefix",
            "-g",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(process.communicate(), 20)
        if process.returncode == 0:
            return out.decode().strip()
    return ""


def general_update(name: str, said: str) -> str:
    """How an agent's own words say to update it whatever its install, where `said` says it
    ("" otherwise, and for Copilot, whose say none): its module imported only then (nothing of
    an agent not in use is)."""
    command = agents.COMMANDS.get(name)
    if not command or f"`{command} update`" not in said:
        return ""
    if name == "codex":
        from .backend_codex import UPDATE_CODEX

        return UPDATE_CODEX if UPDATE_CODEX in said else ""
    from .backend_claude import UPDATE_CLAUDE

    return UPDATE_CLAUDE if UPDATE_CLAUDE in said else ""


# Each agent's npm package, where npm installed it (`<prefix>/lib/node_modules/<package>`).
PACKAGES = {
    "codex": "@openai/codex",
    "claude": "@anthropic-ai/claude-code",
    agents.COPILOT: "@github/copilot",
}


async def update_recipe(name: str, command: str) -> tuple[str, list[str]]:
    """How the install of an agent that `command` runs updates: the command shown, word for
    word, and what runs. Its own updater (`codex update`), but where that would not update this
    very install: Homebrew's cask (Claude Code's updater only says to run brew; Codex's needs
    brew on the PATH), `brew upgrade --cask <cask>`, by that Homebrew's own brew; an npm install
    in another prefix than the npm on the PATH installs to (a second Node, a one-off
    `--prefix`), `npm install -g --prefix <its prefix> <package>@latest`. Copilot updates itself
    (`copilot update`), but an npm install it can write is updated by npm (an old one's own
    updater only downloads the new version beside it: 0.0.400)."""
    path = shutil.which(command) or ""
    own = (f"{command} update", [path or command, "update"])
    if name not in PACKAGES or not path:
        return own
    real = await asyncio.to_thread(os.path.realpath, path)
    if name != agents.COPILOT and (cask := re.match(r"(.+)/Caskroom/([^/]+)/", real)):
        brew = Path(cask.group(1)) / "bin" / "brew"
        found = str(brew) if executable(brew) else shutil.which("brew")
        what = cask.group(2)
        return (f"brew upgrade --cask {what}", [found, "upgrade", "--cask", what]) if found else own
    marker = f"/lib/node_modules/{PACKAGES[name]}/"
    if marker not in real or "/.volta/" in real:
        return own  # (Volta's `npm install -g` is Volta's own: its updater's reaches it.)
    prefix = real.split(marker)[0]
    writable = os.access(f"{prefix}{marker}", os.W_OK)
    if name == agents.COPILOT and not writable:
        return own  # (Not npm's to update without root: Copilot's updater keeps it its own.)
    if not writable:
        # Installed with root's npm (`sudo npm install -g`): neither npm nor its own updater can
        # change it without root. Its official installer puts a copy for the owner alone
        # (~/.local/bin), which Chief of Staff then runs (choose_installs: the tested one).
        script = INSTALLERS[name][0][1]
        return script, ["/bin/sh", "-c", script]
    npm = shutil.which("npm") or str(Path(prefix) / "bin" / "npm")
    if not executable(Path(npm)):
        return own
    try:
        stand_in_only(npm)
    except RuntimeError:
        return own
    theirs = await npm_prefix(npm)
    package = f"{PACKAGES[name]}@latest"
    if theirs and await asyncio.to_thread(os.path.realpath, theirs) == prefix:
        if name == agents.COPILOT:
            return f"npm install -g {package}", [npm, "install", "-g", package]
        return own  # (Its own updater's `npm install -g` reaches it.)
    shown = f"npm install -g --prefix {shlex.quote(prefix)} {package}"
    return shown, [npm, "install", "-g", "--prefix", prefix, package]


def on_path(folder: Path):
    """A folder an agent's CLI was found in, put on Chief of Staff's PATH (last: what the owner's
    PATH found first stays first, Homebrew's or npm's Python or git never in their place): its
    workers and its looks run that CLI from now on, as a new terminal would."""
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if str(folder) not in parts:
        os.environ["PATH"] = os.pathsep.join([*filter(None, parts), str(folder)])


async def locate(name: str) -> str:
    """An agent's CLI after an install: on the PATH, else where installers put it (put on the
    PATH then); "" when it is nowhere. Its `--version` must answer."""
    command = COMMANDS[name]
    path = shutil.which(command)
    if not path:
        places = known_dirs()
        if (npm := await npm_bin()) and npm not in places:
            places.append(npm)
        for folder in places:
            if executable(candidate := folder / command):
                path = str(candidate)
                break
    if not path:
        return ""
    with_node(Path(path))  # (An npm install's script runs on Node: found too.)
    try:
        stand_in_only(path)
        process = await asyncio.create_subprocess_exec(
            path,
            "--version",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        await asyncio.wait_for(process.wait(), 30)
    except (OSError, TimeoutError, RuntimeError):
        return ""
    if process.returncode != 0:
        return ""
    on_path(Path(path).parent)
    return path


def kept_paths(store) -> None:
    """Where an install from here put an agent's CLI (agentpath:<name>), on the PATH again as
    Chief of Staff starts: found as before, without a new terminal."""
    for name in SET_UP:
        folder = store.get(f"agentpath:{name}")
        if folder and (Path(folder) / COMMANDS[name]).is_file():
            on_path(Path(folder))


def environment(name: str) -> dict[str, str]:
    """A run's environment: the owner's, as each agent's workers get it (their CODEX_HOME or
    CLAUDE_CONFIG_DIR), without Chief of Staff's own variables; Claude prints its whole sign-in
    link (2.1.330 and later: one a script can read)."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("CHIEFOFSTAFF_")}
    if name == "claude":
        env["CLAUDE_CODE_FULL_SIGN_IN_LINK"] = "1"
    return env


class SetupRun:
    """One sign-in or install, as the page shows it: what the CLI said (its page's link, a
    one-time code, whether it asks for a pasted code), how it ended."""

    def __init__(self, agent: str, kind: str, method: str, command: str, key: str = ""):
        self.agent, self.kind, self.method, self.command = agent, kind, method, command
        self.key = key or agent  # Its runs' (one at a time): the agent's, the sandbox's, a card's.
        self.server = ""  # An MCP server's sign-in: its name.
        self.started = time.time()
        self.ended = 0.0
        self.state = "running"
        self.url = ""
        self.code = ""
        self.asks_code = False
        self.error = ""
        self.tail: deque[str] = deque(maxlen=TAIL_LINES)
        self.partial = {"stdout": "", "stderr": ""}
        self.process: asyncio.subprocess.Process | None = None
        self.readers: list[asyncio.Task] = []
        self.secret = ""
        self.follows = False  # An install whose Sign in follows (it is signed out).
        # A sign-in begun while its agent was signed in already (Setups.signs_in_again): done
        # only as its own login ends well (Setups.signed_in), never by a look meanwhile.
        self.again = False
        self.starting = False  # Its agent ready: Chief of Staff starts on it (Setups.ready_here).
        self.seq = 0  # Each change counted: the page keeps the newest it heard.
        self.changed: Callable[[], None] | None = None  # Called as what it shows changes.

    def view(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "key": self.key,
            "kind": self.kind,
            "method": self.method,
            **({"command": self.command} if self.kind != "signin" else {}),
            **({"server": self.server} if self.server else {}),
            "state": self.state,
            "started": self.started,
            "seq": self.seq,
            **({"ended": self.ended} if self.ended else {}),
            **({"url": self.url} if self.url else {}),
            **({"code": self.code} if self.code else {}),
            **({"asks_code": True} if self.asks_code else {}),
            **({"error": self.error} if self.error else {}),
            **({"follows": "signin"} if self.follows else {}),
            **({"starting": True} if self.starting else {}),
            "tail": list(self.tail)[-40:],
        }

    def hidden(self, text: str) -> str:
        return text.replace(self.secret, "•••") if self.secret else text

    def heard(self, stream: str, chunk: str):
        """What it printed, read as it comes: its lines kept (without colours), its link, code
        and paste prompt found (on a line not ended too: a prompt waits on its own line)."""
        text = self.partial[stream] + ANSI.sub("", chunk).replace("\r\n", "\n").replace("\r", "\n")
        *lines, self.partial[stream] = text.split("\n")
        if PASTE.search(self.partial[stream]):
            # A prompt waiting on its own line: a line of its own (what follows is not of it).
            lines.append(self.partial[stream])
            self.partial[stream] = ""
        for line in lines:
            if line.strip():
                self.tail.append(self.hidden(line.rstrip())[:LINE_CHARS])
            self.read(line)
        self.seq += 1
        if self.changed:
            self.changed()

    def read(self, line: str):
        if PASTE.search(line) and self.state == "running":
            self.asks_code = True
        if not self.url:
            for found in URL.findall(line):
                link = found.rstrip(".,;:)]}")
                if len(link) <= 4000 and "://localhost" not in link:
                    self.url = link
                    break
        if self.method == "device" and not self.code and (code := DEVICE_CODE.search(line)):
            self.code = code.group(0)

    async def start(self, arguments: list[str], cwd: Path, env: dict[str, str], secret: str = ""):
        stand_in_only(arguments[0])
        spawn: dict[str, Any] = {}
        if self.kind in INSTALLING and sys.platform != "win32":
            spawn["umask"] = INSTALL_UMASK
        self.process = await asyncio.create_subprocess_exec(
            *arguments,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            start_new_session=True,
            **spawn,
        )
        for stream in ("stdout", "stderr"):
            self.readers.append(asyncio.ensure_future(self.reading(stream)))
        if secret:
            self.secret = secret
            await self.send(secret, close=True)

    async def reading(self, stream: str):
        source = getattr(self.process, stream)
        while chunk := await source.read(4096):
            self.heard(stream, chunk.decode(errors="replace"))
        if rest := self.partial[stream].strip():
            self.tail.append(self.hidden(rest)[:LINE_CHARS])
            self.partial[stream] = ""

    async def send(self, text: str, close: bool = False):
        """A line to its stdin (a code it asked for; an API key, its stdin closed after it)."""
        if not self.process or not self.process.stdin or self.state != "running":
            raise ValueError("That sign-in is over: start it again.")
        self.process.stdin.write(text.strip().encode() + b"\n")
        with contextlib.suppress(ConnectionError):
            await self.process.stdin.drain()
        if close:
            self.process.stdin.close()
        self.asks_code = False
        self.seq += 1

    def going(self) -> bool:
        """Whether its process runs still (its end not seen yet): over or not."""
        return self.process is not None and self.process.returncode is None

    def terminate(self):
        """Its process group asked to end (Windows: its process)."""
        if not self.process or self.process.returncode is not None:
            return
        if sys.platform == "win32":
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGTERM)

    async def end(self):
        """Its process group ended: asked first, then killed, as it leaves nothing running."""
        if not self.process:
            return
        self.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), END_SECONDS / 2)
        except TimeoutError:
            kill_process_tree(self.process.pid)
            await self.process.wait()
        if sys.platform != "win32":
            # A child its shell forked as it ended (an installer's): the group again.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)

    def kill(self):
        """Its process group killed now, if it runs still (its end cut short by the stop's
        deadline: Setups.stop)."""
        if self.process is not None and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                kill_process_tree(self.process.pid)

    async def wait(self) -> int:
        if not self.process:
            return -1
        code = await self.process.wait()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.gather(*self.readers), 5)
        return code

    def finish(self, state: str, error: str = ""):
        if self.state != "running":
            return
        self.state, self.error, self.ended = state, error, time.time()
        self.asks_code = False
        self.seq += 1
        if self.changed:
            self.changed()

    def last_words(self) -> str:
        """Why it failed, as it said it: its last line (the rest under Show output)."""
        lines = [line.strip() for line in self.tail if line.strip()]
        return lines[-1][:300] if lines else ""


class Setups:
    """The sign-ins, installs and updates the owner started from the page, one per agent at a
    time (and one trust of the sandbox's certificate, one sign-in per MCP card)."""

    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.runs: dict[str, SetupRun] = {}
        # Runs another took the place of while their process still ran (a sign-in done by a
        # look, its login given END_SECONDS to end by itself: watch): ended with Chief of Staff
        # too (stop), as the runs it shows are.
        self.replaced: list[SetupRun] = []
        self.sent_at: dict[str, float] = {}
        self.later: set[str] = set()
        # How each agent's install updates (update_recipe), by the path it was worked out for.
        self.recipes: dict[str, tuple[str, str, list[str]]] = {}

    def view(self) -> dict[str, dict]:
        """Each agent's run, while it runs and a little after (its last words)."""
        now = time.time()
        return {
            name: run.view()
            for name, run in self.runs.items()
            if run.state == "running" or now - run.ended < KEPT_SECONDS
        }

    def running(self, name: str) -> SetupRun | None:
        run = self.runs.get(name)
        return run if run and run.state == "running" else None

    def changed(self, run: SetupRun):
        """What a run shows, sent to the page: at most every SEND_SECONDS while it runs (what
        came meanwhile, sent then), at once as it ends; never one another run replaced."""
        if self.runs.get(run.key) not in (run, None):
            return
        wait = SEND_SECONDS - (time.monotonic() - self.sent_at.get(run.key, 0.0))
        if run.state == "running" and wait > 0:
            if run.key not in self.later:
                self.later.add(run.key)
                asyncio.get_running_loop().call_later(wait, self.send_later, run)
            return
        self.sent_at[run.key] = time.monotonic()
        self.runtime.bus.publish("agent_setup", run.view())

    def send_later(self, run: SetupRun):
        self.later.discard(run.key)
        self.changed(run)

    def check(self, name: str):
        if name not in SET_UP:
            raise LookupError(f"Chief of Staff does not run {name!r}.")
        if getattr(self.runtime, "demo", False):
            raise ValueError("Not in the demo: it has no coding agents of its own.")

    def command(self, name: str) -> str:
        """An agent's command: Copilot's as Settings names it."""
        if name == agents.COPILOT:
            return self.runtime.store.settings().copilot_command or COMMANDS[name]
        return COMMANDS[name]

    async def begin(
        self,
        run: SetupRun,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        key: str = "",
        failed: str = "",
    ) -> dict:
        """A run started, as the page shows it, and watched to its end (watch)."""
        run.changed = lambda: self.changed(run)
        before = self.runs.get(run.key)
        self.replaced = [kept for kept in (*self.replaced, before) if kept and kept.going()]
        self.runs[run.key] = run
        try:
            await run.start(argv, cwd, env, secret=key)
        except OSError as exc:
            self.runs.pop(run.key, None)
            raise ValueError(f"{failed or 'It'} could not start: {exc.strerror}") from None
        self.runtime.background(self.watch(run))
        self.runtime.publish_state()
        return run.view()

    async def sign_in(
        self, name: str, method: str = "", confirm: bool = False, key: str = ""
    ) -> dict:
        """Sign in to an agent with its own CLI (SIGN_IN), as its workers run it: the run as the
        page shows it. One running already is that one. Signed in already, it asks first (`codex
        login` signs you out first). An API key goes to its stdin, kept nowhere."""
        self.check(name)
        if sys.platform == "win32":
            raise ValueError(f"Sign in to {agents.display(name)} in a terminal on Windows.")
        method = method or next(iter(SIGN_IN[name]))
        if method not in SIGN_IN[name]:
            raise ValueError(f"{agents.display(name)} has no sign-in like {method!r}.")
        if method == "key" and not key.strip():
            raise ValueError("Paste your API key first.")
        if run := self.running(name):
            if run.kind == "signin" and run.method == method:
                return run.view()
            await self.cancel(name)
        path = shutil.which(self.command(name))
        if not path:
            raise ValueError(f"{agents.display(name)} is not installed: install it first.")
        # Only a sign-in its status says it needs runs at once: ready, or still being checked,
        # or unable to run for another reason (too old), it may be signed in, and `codex login`
        # signs you out first (bug bash SET-03): asked first.
        status = self.runtime.agent_status(name)
        if status.get("status") != agents.SIGN_IN and not confirm:
            surely = "You're" if status.get("status") == agents.READY else "You may be"
            first = {
                "codex": "This signs you out of Codex first: its workers stop until you're "
                "signed in again.",
                "claude": f"{surely} signed in to Claude already.",
            }.get(name, f"{surely} signed in to Copilot already.")
            raise SignInAgainError(first)
        argv = [path, *SIGN_IN[name][method]]
        run = SetupRun(name, "signin", method, " ".join([self.command(name), *argv[1:]]))
        run.again = self.signs_in_again(name)
        if name == agents.COPILOT:
            folder = Path.home()  # (Copilot keeps its sign-in for the owner's account.)
        else:
            folder = self.runtime.agent_folder(name)
            await asyncio.to_thread(folder.mkdir, mode=0o700, parents=True, exist_ok=True)
        return await self.begin(
            run, argv, folder, environment(name), key=key.strip(), failed=agents.display(name)
        )

    async def install(self, name: str, method: str = "script") -> dict:
        """Install an agent with the official installer its row shows (install_methods), word
        for word: the run as the page shows it. Then it is looked for where installers put it,
        and Sign in follows."""
        self.check(name)
        if sys.platform == "win32":
            raise ValueError("On Windows, copy the command and run it in PowerShell.")
        offered = {found["method"]: found["command"] for found in install_methods(name)}
        if method not in offered:
            raise ValueError(f"{method!r} is not a way to install {agents.display(name)} here.")
        if run := self.running(name):
            if run.kind == "install":
                return run.view()
            await self.cancel(name)
        run = SetupRun(name, "install", method, offered[method])
        argv = ["/bin/sh", "-c", offered[method]]
        return await self.begin(run, argv, Path.home(), environment(name), failed="The installer")

    async def update(self, name: str) -> dict:
        """Update an agent older than the versions tested, or whose build's check on this
        computer kept Chief of Staff off it, with the updater that reaches the very install Chief
        of Staff runs (update_recipe: its own, `copilot update`, `codex update`, `claude update`,
        unless that would update another one), which the page showed, word for word, and the
        owner said yes to: it changes that agent for every use of it here. Then it is looked at
        again (a new build is checked before its workers run): its row says Ready, or why not."""
        self.check(name)
        command = self.command(name)
        if sys.platform == "win32":
            raise ValueError(f"On Windows, run {command} update in a terminal.")
        if run := self.running(name):
            if run.kind == "update":
                return run.view()
            raise ValueError(f"{agents.display(name)} is being set up: let that finish first.")
        if not shutil.which(command):
            raise ValueError(f"{agents.display(name)} is not installed: install it first.")
        shown, argv = await self.update_recipe(name)
        run = SetupRun(name, "update", "update", shown)
        return await self.begin(
            run, argv, Path.home(), environment(name), failed=agents.display(name)
        )

    async def update_recipe(self, name: str) -> tuple[str, list[str]]:
        """How the install of an agent Chief of Staff runs updates (update_recipe), kept for that
        install: what Update shows is what it runs."""
        path = shutil.which(self.command(name)) or ""
        if (kept := self.recipes.get(name)) and kept[0] == path:
            return kept[1], kept[2]
        shown, argv = await update_recipe(name, self.command(name))
        self.recipes[name] = (path, shown, argv)
        return shown, argv

    def update_fix(self, name: str) -> dict[str, str]:
        """Update's command as the page shows it, for the install found now (update_recipe, as
        last worked out for it), else the agent's own updater."""
        path = shutil.which(self.command(name)) or ""
        if (kept := self.recipes.get(name)) and kept[0] == path:
            return {"command": kept[1], "then": ""}
        return agents.UPDATE_FIX[name]

    def update_said(self, name: str, said: str) -> str:
        """An agent's own words on why it can't run, naming the command Update runs for the
        install found now (update_recipe, once worked out for it) where they give the agent's
        general advice (`codex update` (or `npm install -g …`), `claude update`), which may
        update another install or none: its row says what its Update does."""
        if not (general := general_update(name, said)):
            return said
        path = shutil.which(self.command(name)) or ""
        if not (kept := self.recipes.get(name)) or kept[0] != path:
            return said
        return said.replace(general, f"`{kept[1]}`")

    async def trust_sandbox(self) -> dict:
        """Trust Copilot's sandbox certificate (`copilot sandbox ca create`, then `trust`; one
        whose key must change first, `rotate`), as the owner said yes to: it goes into their
        login keychain (macOS asks for their password itself), and gh works inside the sandbox
        from then on. Claude Code's and Codex's sandboxes need none (gh_works_in_sandbox)."""
        if getattr(self.runtime, "demo", False):
            raise ValueError("Not in the demo: it has no coding agents of its own.")
        if not keychain():
            raise ValueError(f"Run {TRUST_COMMAND} in a terminal on this system.")
        if run := self.running(SANDBOX):
            return run.view()
        command = self.command(agents.COPILOT)
        path = shutil.which(command)
        if not path:
            raise ValueError("Copilot is not installed: install it first.")
        run = SetupRun(agents.COPILOT, "trust", "trust", TRUST_COMMAND, key=SANDBOX)
        run.changed = lambda: self.changed(run)
        self.runs[SANDBOX] = run
        self.runtime.background(self.trusting(run, path))
        self.runtime.publish_state()
        return run.view()

    async def step(self, run: SetupRun, argv: list[str], deadline: float) -> int:
        """One command of a run of several, to its end (said in its output first); -1 when
        the run ended meanwhile (Cancel) or it took too long."""
        if run.state != "running":
            return -1
        run.tail.append(f"$ {shlex.join([Path(argv[0]).name, *argv[1:]])}")
        await run.start(argv, Path.home(), environment(run.agent))
        try:
            return await asyncio.wait_for(run.wait(), max(1.0, deadline - time.monotonic()))
        except TimeoutError:
            run.finish("failed", "It took too long: try again.")
            await run.end()
            return -1

    async def trusting(self, run: SetupRun, path: str):
        """Its steps, one after another (its status first: trusted already, nothing more), then
        its status again: gh works inside the sandbox from now on (Settings says so)."""
        deadline = time.monotonic() + INSTALL_SECONDS
        try:
            found = await self.step(run, [path, "sandbox", "ca", "status"], deadline)
            if found == NO_TRUST_STORE:
                run.finish("failed", "This Mac has no trust store Copilot can add it to.")
            elif found not in (TRUSTED, -1):
                steps = ("rotate", "trust") if found == ROTATE_FIRST else ("create", "trust")
                for name in steps:
                    code = await self.step(run, [path, "sandbox", "ca", name], deadline)
                    if code != 0 and run.state == "running":
                        said = run.last_words()
                        run.finish("failed", said if not said.startswith("$ ") else (
                            f"copilot sandbox ca {name} did not finish."))  # fmt: skip
                    if run.state != "running":
                        break
                if run.state == "running":
                    found = await self.step(run, [path, "sandbox", "ca", "status"], deadline)
            if run.state == "running":
                self.runtime.sandbox_gh = found == TRUSTED
                if found == TRUSTED:
                    run.finish("done")
                else:
                    run.finish("failed", "Copilot still says its certificate is not trusted.")
        except Exception as exc:
            run.finish("failed", str(exc) or "It did not finish: try again.")
            await run.end()
        self.changed(run)
        self.runtime.publish_state()

    async def mcp_sign_in(self, draft_id: str) -> dict:
        """Sign in to an MCP server a Codex or Claude worker needs, from its card: that agent's
        own command (`codex mcp login <server>`, `claude mcp login <server>`), which keeps the
        sign-in, run in the worker's folder (where its project's servers are named); the card is
        answered once it is done, as I signed in did."""
        if getattr(self.runtime, "demo", False):
            raise ValueError("Not in the demo: it has no coding agents of its own.")
        draft = self.runtime.store.draft(draft_id)
        target = draft["target"]
        agent, server = str(target.get("agent") or ""), str(target.get("server") or "")
        if draft["kind"] != "signin" or agent not in agents.NAMES or not target.get("command"):
            raise ValueError("That sign-in is not one Chief of Staff can run.")
        if draft["status"] != "pending":
            raise ValueError("That sign-in is over.")
        if not SERVER_NAME.fullmatch(server):
            raise ValueError(f"Run {target['command']} in a terminal to sign in to it.")
        if sys.platform == "win32":
            raise ValueError(f"Run {target['command']} in a terminal on Windows.")
        key = f"mcp:{draft_id}"
        if run := self.running(key):
            return run.view()
        path = shutil.which(agents.command(agent))
        if not path:
            raise ValueError(f"{agents.display(agent)} is not installed here any more.")
        row = self.runtime.store.find_session(draft["session_id"]) or {}
        folder = Path(row.get("cwd") or Path.home())
        if not await asyncio.to_thread(folder.is_dir):
            folder = Path.home()
        command = f"{agents.command(agent)} mcp login {shlex.quote(server)}"
        run = SetupRun(agent, "mcp", "browser", command, key=key)
        run.server = server
        argv = [path, "mcp", "login", server]
        return await self.begin(run, argv, folder, environment(agent), failed=agents.display(agent))

    async def send(self, name: str, text: str) -> dict:
        """A code the agent's sign-in asked to be pasted, to its stdin."""
        self.check(name)
        run = self.running(name)
        if not run or run.kind != "signin":
            raise ValueError("That sign-in is over: start it again.")
        if not text.strip():
            raise ValueError("Paste the code the sign-in page showed.")
        await run.send(text)
        run.tail.append("(code sent)")
        run.seq += 1
        self.changed(run)
        return run.view()

    async def cancel(self, name: str) -> dict:
        """Cancel: its process group ends. (`codex login` signed you out as it began.)"""
        if name not in self.runs:
            self.check(name)
        run = self.runs.get(name)
        if not run:
            raise LookupError("Nothing is being set up for it.")
        if run.state == "running":
            run.finish("cancelled")
            await run.end()
            self.runtime.publish_state()
        return run.view()

    async def stop(self):
        """Chief of Staff stops: each run still going ends with it (its process group), as
        Cancel does, and so does the process of one over but not ended yet (a sign-in done by a
        look, its login given END_SECONDS to end by itself: watch, whose wait stops with Chief
        of Staff), another run in its place or not (QA's SI1-2). None is left waiting (a sign-in
        on its local port, say): all are asked at once, and any still running when the stop's
        few seconds are over (Runtime.stop cuts it short) is killed then."""
        ending: list[SetupRun] = []
        for run in [*self.runs.values(), *self.replaced]:
            running = run.state == "running"
            if running:
                run.finish("cancelled")
            if running or run.going():
                ending.append(run)
        try:
            await asyncio.gather(*(run.end() for run in ending), return_exceptions=True)
        finally:
            for run in ending:
                run.kill()

    def signs_in_again(self, name: str) -> bool:
        """Whether a sign-in to Claude begins while it is signed in already: its last look found
        it so, its backend runs (started signed in) with no look since, or a turn of it was
        refused for its sign-in or billing. Claude Code keeps its old sign-in while `claude
        auth login` waits, so a look finds it signed in at once (QA's 0.1.71 RC1-2): such a run
        ends as its login does: a real Claude Code's, with expired credentials on disk, waited
        for the owner's approval and ended by itself after it (the owner's check, 2026-12-12).
        (Codex's login signs it out first: looked at as before.)"""
        if name != "claude":
            return False
        seen = self.runtime.glanced.get(name, (0.0, None))[1]
        backend, _ = self.runtime.connection(name)
        troubled = bool(getattr(backend, "trouble", "")) or name in self.runtime.lost_sign_in
        alive = bool(backend and backend.alive())
        return isinstance(seen, dict) or (seen is None and alive) or troubled

    async def ready_now(self, name: str) -> bool:
        if name == agents.COPILOT:
            return await self.copilot_up()
        try:
            await self.runtime.glance_agent(name)
        except Exception:
            return False
        return True

    async def start_now(self):
        """recover's step now, not at its next one (minutes later, maybe): Chief of Staff
        started on what is ready now; waited for START_SECONDS at most (it goes on after)."""
        started = self.runtime.background(self.runtime.recover_now())
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(started), START_SECONDS)

    async def ready_here(self, run: SetupRun):
        """Codex or Claude Code made ready from here (signed in, installed, updated) while
        Chief of Staff waits for an agent (Home's first-run card): it starts now, the run saying
        so meanwhile, and is done once it runs; never "ready" while the card still says none
        is. Running already, nothing more (the work it held goes on: Runtime.agent_up)."""
        if self.runtime.ready() or getattr(self.runtime, "stopping", False):
            return
        run.starting = True
        run.seq += 1
        self.changed(run)
        await self.start_now()
        run.starting = False
        run.seq += 1

    async def copilot_again(self):
        """Copilot updated from here after its last start failed (too old to start): the new
        one started now, as Home's Retry starts it, waited for START_SECONDS at most (it goes on
        after). Recovery would not start it: the backend whose start failed counts as running,
        so it waits for a sign-in it never sees. Once: a new one that won't start either says
        its own error, and is not started again by itself."""
        runtime = self.runtime
        async with runtime.connect_lock:
            pass  # (A start under way ends first: it may have run the one before.)
        if not (runtime.copilot_starting and runtime.copilot_problem):
            return  # (It started meanwhile.)
        started = runtime.background(runtime.reconnect())
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(started), START_SECONDS)

    async def copilot_up(self) -> bool:
        """Copilot signed in or installed from here: started now (start_now), as Chief of
        Staff would by itself later; whether it is ready (or, off, found)."""
        await self.start_now()
        return self.runtime.agent_status(agents.COPILOT).get("status") == agents.READY

    async def watch(self, run: SetupRun):
        """A run to its end: a sign-in is done once its agent says it is signed in (looked at
        every POLL_SECONDS, and as it ends); an install, once its CLI answers where installers
        put it, then Sign in follows if it is not signed in."""
        limit = RUN_SECONDS if run.kind in {"signin", "mcp"} else INSTALL_SECONDS
        ending = asyncio.ensure_future(run.wait())
        deadline = time.monotonic() + limit
        try:
            while not ending.done():
                await asyncio.wait({ending}, timeout=POLL_SECONDS)
                if ending.done() or run.state != "running":
                    break
                if time.monotonic() > deadline:
                    run.finish("failed", "It took too long: try again.")
                    break
                # (Copilot's sign-in, and an MCP server's, end by themselves once it is done; so
                # does one begun while signed in already: its old sign-in says nothing.)
                polled = run.kind == "signin" and run.agent != agents.COPILOT and not run.again
                if polled and await self.ready_now(run.agent):
                    await self.ready_here(run)
                    run.finish("done")  # Its own process ends by itself now.
                    break
            if not ending.done():
                try:
                    await asyncio.wait_for(asyncio.shield(ending), END_SECONDS)
                except TimeoutError:
                    await run.end()
            code = await ending
        except Exception as exc:
            run.finish("failed", str(exc))
            await run.end()
            code = -1
        if run.state == "cancelled":
            self.changed(run)
            self.runtime.publish_state()
            return
        follow = False
        if run.kind == "signin":
            await self.signed_in(run, code)
        elif run.kind == "update":
            await self.updated(run, code)
        elif run.kind == "mcp":
            await self.mcp_signed_in(run, code)
        else:
            follow = run.follows = await self.installed(run, code)
        self.changed(run)
        self.runtime.publish_state()
        if follow:
            # Installed and signed out: straight on to Sign in.
            with contextlib.suppress(Exception):
                await self.sign_in(run.agent)

    async def signed_in(self, run: SetupRun, code: int):
        """A sign-in's end: done once its agent says it is signed in (its row turns Ready and
        what it held goes on: Runtime.agent_up, from that look), else why not. One begun while
        it was signed in already (run.again) is done only once its own login ended well and it
        says so, a turn's trouble of its sign-in past then (Runtime.signed_in_again); one that
        failed changes nothing, not looked at (QA's 0.1.71 RC1-3: its old sign-in said Ready)."""
        if run.state != "running":
            return
        ended = time.time()  # (Its login's end, just seen.)
        if run.agent == agents.COPILOT and code == 0:
            # Signed in (its CLI says so as it ends): Copilot starts now.
            await self.copilot_up()
            run.finish("done")
        elif run.again and code != 0:
            run.finish("failed", run.last_words() or "Sign-in did not finish: try again.")
        elif run.agent != agents.COPILOT and await self.ready_now(run.agent):
            if run.again:
                self.runtime.signed_in_again(run.agent, ended)
            await self.ready_here(run)
            run.finish("done")
        elif code == 0:
            run.finish("failed", f"{agents.display(run.agent)} still says it is signed out.")
        else:
            run.finish("failed", run.last_words() or "Sign-in did not finish: try again.")

    async def installed(self, run: SetupRun, code: int) -> bool:
        """An install's end: its CLI found and answering (where installers put it, kept for
        next time), its status looked at; whether Sign in follows (it is signed out)."""
        name = run.agent
        if run.state != "running":
            return False
        if code != 0:
            run.finish("failed", run.last_words() or "The installer failed: try again.")
            return False
        path = await locate(name)
        if not path:
            run.finish(
                "failed",
                f"Installed, but {agents.command(name)} was not found where installers put it: "
                "open a new terminal and run it once.",
            )
            return False
        self.runtime.store.set(f"agentpath:{name}", str(Path(path).parent))
        self.runtime.found_cache = (0.0, [])
        run.tail.append(f"Found {path}")
        if name == agents.COPILOT:
            run.finish("done")
            self.runtime.copilot_installed()
            await self.copilot_up()
            return self.runtime.agent_status(name).get("status") == agents.SIGN_IN
        ready = await self.ready_now(name)
        if ready:
            await self.ready_here(run)  # (Signed in already: it starts on it now.)
        run.finish("done")
        return not ready

    async def updated(self, run: SetupRun, code: int):
        """An update's end: done once the agent is no longer older than the versions tested
        (Codex and Claude Code looked at again, their rows saying so; Copilot's version asked:
        Chief of Staff runs the new one from Copilot's next start, at once where it could not
        run), else why not. Copilot's updater may fail to replace a binary it can't write yet
        leave the new version where `copilot` (and Chief of Staff, as a terminal: backend's
        as_a_terminal_runs) runs it: done then too."""
        name = run.agent
        if run.state != "running":
            return
        if name == agents.COPILOT:
            version = await cli_version(shutil.which(self.command(name)) or self.command(name))
            fresh = bool(version) and not older(version, OLDEST_CLI)
            if code != 0 and not fresh:
                run.finish("failed", run.last_words() or "The update did not finish: try again.")
                return
            if version and not fresh:
                run.finish("failed", f"Copilot CLI is still {version} after its update.")
                return
            self.runtime.copilot_updated(version)
            if self.runtime.copilot_problem and self.runtime.copilot_starting:
                await self.copilot_again()  # (Its last start failed: the new one starts now.)
            elif self.runtime.copilot_problem:
                await self.copilot_up()  # (It could not run before: it starts now.)
            run.finish("done")
            return
        if code != 0:
            run.finish("failed", run.last_words() or "The update did not finish: try again.")
            return
        # A copy its installer put elsewhere (~/.local/bin, for one npm installed as root):
        # found, and run where it is the tested one (Runtime.choose_agents).
        self.runtime.find_agents()
        await self.runtime.choose_agents()
        self.runtime.found_cache = (0.0, [])
        ready = await self.ready_now(name)
        status = self.runtime.agent_status(name)
        if fix := status.get("update"):
            words = "Still can't run" if fix.get("check") else "Still not a version tested"
            run.finish("failed", f"{words}: {status.get('said', '')}".strip())
            return
        if ready:
            await self.ready_here(run)
        run.finish("done")

    async def mcp_signed_in(self, run: SetupRun, code: int):
        """An MCP server's sign-in's end: its card answered (the worker told, its session
        refreshed: Asks.on_mcp_auth), else why not."""
        if run.state != "running":
            return
        if code != 0:
            run.finish("failed", run.last_words() or "Sign-in did not finish: try again.")
            return
        run.finish("done")
        draft_id = run.key.removeprefix("mcp:")
        with contextlib.suppress(LookupError, ValueError):
            if self.runtime.store.draft(draft_id)["status"] == "pending":
                await self.runtime.drafts.resolve(draft_id, DraftDecision(action="answer"))
