import ipaddress
import json
import os
import re
import socket
import unicodedata
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar, cast, get_args, get_origin
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)

from .envelope import visible
from .limits import MAX_OWNER_TEXT, ROUTER_WHOLE

# owner/repo, also from its github.com address (https://github.com/acme/app, git@github.com:…).
GITHUB_URL = re.compile(
    r"(?:(?:https?://)?(?:www\.)?github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?/?"
    r"(?:[/#?].*)?",
    re.IGNORECASE,
)


def github_repository(value: object) -> object:
    if not isinstance(value, str):
        return value
    value = value.strip()
    if found := GITHUB_URL.fullmatch(value):
        value = f"{found[1]}/{found[2]}"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise ValueError(f"GitHub repository {value}: write it as owner/name, like acme/app.")
    return value


Repository = Annotated[str, BeforeValidator(github_repository)]
# What an earlier version saved for reviews of others' PRs (before 0.1.75): Connections → GitHub
# reviews (review requests, through the Router) and Also review others' PRs in (every new PR).
REVIEW_KEYS = frozenset({"github_enabled", "github_repos", "pr_review_repos"})


def repository_names(value: object) -> list[str]:
    """Repositories as written (owner/name or its link), each as owner/name in lowercase, once;
    one that is no repository kept as written, for its field to say what is wrong with it."""
    names: list[Any] = []
    for item in value if isinstance(value, list) else []:
        try:
            name = github_repository(item)
        except ValueError:
            name = item
        names.append(name.lower() if isinstance(name, str) else name)
    return list(dict.fromkeys(names))


def carried_reviews(values: dict) -> dict:
    """An earlier version's two lists as one (0.1.75), never reviewing more than before nor posting
    more by itself: Every new PR where only Also review others' PRs in watched (or where all of
    GitHub reviews' repositories were in it too); When your review is requested where GitHub
    reviews watched one it didn't, each review waiting for the owner's OK (those always did).
    GitHub reviews' list with its watch off is not carried (nothing was reviewed there)."""
    every = repository_names(values.get("pr_review_repos"))
    watched = repository_names(values.get("github_repos")) if values.get("github_enabled") else []
    if not watched or set(watched) <= set(every):
        return {"pr_review_repos": every, "pr_review_scope": "every" if every else "requested"}
    merged = every + [repo for repo in watched if repo not in every]
    return {"pr_review_repos": merged, "pr_review_scope": "requested", "pr_reviews": "confirm"}


Role = Literal["router", "worker", "slack", "watchdog"]
Effort = Literal["none", "low", "medium", "high", "xhigh", "max"]


def inline_refs(schema: dict) -> dict:
    """A JSON schema with its $defs written in place of each $ref."""
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                extra = {key: value for key, value in node.items() if key != "$ref"}
                return resolve({**defs[node["$ref"].rsplit("/", 1)[-1]], **extra})
            return {key: resolve(value) for key, value in node.items()}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


class NestedArguments(BaseModel):
    """Tool arguments with nested objects: the schema models see has no $ref to follow."""

    @classmethod
    def model_json_schema(cls, *args, **kwargs) -> dict:  # pyright: ignore[reportIncompatibleMethodOverride]
        return inline_refs(super().model_json_schema(*args, **kwargs))


ModelT = TypeVar("ModelT", bound=BaseModel)
# A model's tool call that leaked its own markup into a value: `"done</parameter>\n<parameter
# name="summary">Ran …"` (the other parameters inside the first one's string). The spaces before
# the markup go with it, taken off the value before it apart: matched with it, from each space
# of a long run, the run was read again (0.1.72 RC2 QA, R2-3).
LEAKED = re.compile(r'</parameter>\s*<parameter name="(\w+)">\s*')
# The end of the call leaked into the last value: `…</parameter>`, `…</parameter>\n</invoke>`.
LEAK_END = re.compile(r"</parameter>(?:\s*</invoke>)?(?:\s*</function_calls>)?\s*$")


def leak_cut(text: str) -> str:
    """A value without the end of the call that leaked into it, nor the spaces before it."""
    found = LEAK_END.search(text)
    return text[: found.start()].rstrip() if found else text


def repair_leaked(
    data: object, fields: set[str], structured: frozenset[str] = frozenset()
) -> object:
    """Tool arguments with leaked parameter markup, split back into their parameters; a list or
    object parameter (`structured`) that came as its JSON text is parsed."""
    if not isinstance(data, dict):
        return data
    fixed = dict(data)
    for key, value in data.items():
        if not isinstance(value, str):
            continue
        if LEAKED.search(value):
            parts = LEAKED.split(value)
            for index in range(0, len(parts) - 1, 2):
                parts[index] = parts[index].rstrip()  # (The spaces before the markup.)
            fixed[key] = leak_cut(parts[0])
            for name, part in zip(parts[1::2], parts[2::2], strict=True):
                if name in fields and name not in data:
                    fixed[name] = leak_cut(part)
        elif LEAK_END.search(value):
            fixed[key] = leak_cut(value)
    for name in structured & fixed.keys():
        value = fixed[name]
        if isinstance(value, str) and value.strip()[:1] in {"[", "{"}:
            with suppress(ValueError):
                fixed[name] = json.loads(value)
    return fixed


def structured_fields(model: type[BaseModel]) -> frozenset[str]:
    """Its parameters that are lists or objects."""
    found = set()
    for name, field in model.model_fields.items():
        kind = get_origin(field.annotation) or field.annotation
        if kind in (list, dict, set, tuple) or (
            isinstance(kind, type) and issubclass(kind, BaseModel)
        ):
            found.add(name)
    return frozenset(found)


def leak_proof(model: type[ModelT]) -> type[ModelT]:
    """The tool's arguments model, repairing leaked parameter markup before it validates."""
    fields = set(model.model_fields)
    structured = structured_fields(model)

    class Repaired(model):  # pyright: ignore[reportGeneralTypeIssues]
        @model_validator(mode="before")
        @classmethod
        def repair(cls, data: Any) -> Any:
            return repair_leaked(data, fields, structured)

    Repaired.__name__ = Repaired.__qualname__ = model.__name__
    Repaired.__doc__ = model.__doc__
    return cast("type[ModelT]", Repaired)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def copilot_folders(home: Path) -> list[Path]:
    """Copilot's own folder: ~/.copilot, and the one COPILOT_HOME names when it is set (where the
    CLI then keeps everything)."""
    folders = [home / ".copilot"]
    if configured := os.environ.get("COPILOT_HOME"):
        folders.append(Path(configured).expanduser().resolve())
    return list(dict.fromkeys(folders))


def private_folders(home: Path) -> list[Path]:
    """Never writable by workers: SSH keys, and Copilot's settings, sign-ins, session logs and
    plugin code (hooks run from there outside the sandbox). A plugin's own data folder, such as
    a journal in ~/.copilot/<name>, may be opened."""
    names = (
        "session-state",
        "mcp-oauth-config",
        "installed-plugins",
        "servers",
        "ide",
        "logs",
        "pkg",
        "marketplaces",
    )
    return [
        home / ".ssh",
        home / "Library" / "Caches" / "copilot",
        *(
            found
            for copilot in copilot_folders(home)
            for found in (
                *(copilot / name for name in names),
                *copilot.glob("*.json"),
                *copilot.glob("*.db*"),
                *copilot.glob("*.lock"),
            )
        ),
    ]


def owner_folder(raw: str, what: str, example: str = "~/code/app") -> Path:
    """A folder the owner wrote, ~ expanded: a relative one is refused, not taken as inside the
    folder Chief of Staff was started in."""
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise ValueError(
            f"{what}: give the folder as an absolute path, e.g. {example} (not {raw.strip()})."
        )
    return path


def repository_around(path: Path) -> Path | None:
    """The git repository a folder is (or is in), up to the home folder (which some keep their
    dotfiles in as a repository)."""
    home = Path.home().resolve()
    for folder in (path, *path.parents):
        if home.is_relative_to(folder):
            return None
        if (folder / ".git").exists():
            return folder
    return None


# Copilot refuses to start a session with a lower credit limit.
MIN_CREDIT_LIMIT = 30

# A Copilot plugin to install: owner/repo, owner/repo:path, name@marketplace or a git URL.
PLUGIN_SOURCE = re.compile(
    r"[\w.-]+/[\w.-]+(:[\w./-]+)?|[\w.-]+@[\w.-]+|https://[\w.-]+/[\w./~%-]+"
)


def plugin_source(value: str) -> str:
    if PLUGIN_SOURCE.fullmatch(value):
        return value
    # Copilot reads x@y as plugin@marketplace: a git URL must be https.
    if ssh := re.fullmatch(r"(?:ssh://)?git@([\w.-]+)[:/]([\w./~%-]+)", value):
        raise ValueError(
            f"Plugin {value}: use its https URL, https://{ssh[1]}/{ssh[2]} (Copilot installs "
            "git URLs over https)."
        )
    raise ValueError(
        f"Plugin {value}: write owner/repo, owner/repo:path, name@marketplace or an https:// "
        "git URL."
    )


def mcp_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", value):
        raise ValueError(
            f"MCP server name {value or '(empty)'}: use letters, digits, - and _ (at most 40)."
        )
    return value


PluginSource = Annotated[str, Field(max_length=300), AfterValidator(plugin_source)]
McpName = Annotated[str, AfterValidator(mcp_name)]
HourRange = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")]
# The ready-made watches (watchtemplates.py), and the words a repository's place holds in one
# until the owner names it.
WatchTemplate = Literal["replies", "unreviewed", "release", "standup", "issues", "requests"]
REPO_PLACEHOLDER = "owner/name"
# Requests from me (selfdm.py): the owner's self-DM, by its Slack id (a DM's starts with D); their
# own Slack user id (U…, or W… on Enterprise Grid); a prefix's word, the prefix as they write it.
DM_CHANNEL = re.compile(r"D[A-Z0-9]{8,14}")
SLACK_USER = re.compile(r"[UW][A-Z0-9]{8,14}")
PREFIX_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,38}")
DEFAULT_PREFIX = "chiefofstaff:"


def prefix_word(prefix: str) -> str:
    """A request prefix's word ("chiefofstaff" of "chiefofstaff:" or "@chiefofstaff")."""
    return prefix.strip().removeprefix("@").rstrip(":\uff1a").strip()


# Validating settings as they were saved (by this version or an earlier one): see mcp_off,
# copilot_minimum and validate_paths.
AS_SAVED = {"mcp_saved": True, "saved": True}


def mcp_problem(config: object) -> str:
    """What in an MCP server's configuration Copilot would refuse ("" when nothing): it takes
    the session, then gives up on every message to it, with no error the session sees."""
    if not isinstance(config, dict):
        return 'write an object such as {"command": "…"} or {"url": "…"}.'

    def filled(key: str) -> bool:
        return isinstance(config.get(key), str) and bool(config[key].strip())

    def lacking(key: str) -> str:
        return "empty" if key in config else "missing"

    kinds = ("local", "stdio", "http", "sse")
    kind = config.get("type")
    if "type" in config and kind not in kinds:
        return "type must be local, stdio, http or sse."
    # A local server runs a command; a remote one (http when no type is given) has a url.
    if kind is None and not filled("command") and not filled("url"):
        return "give a command (local) or a url (remote)."
    if kind in ("http", "sse") or (kind is None and not filled("command")):
        if not filled("url"):
            return f'url is {lacking("url")}: type "{kind}" needs one (https://…).'
        if not re.fullmatch(r"https?://[^\s/?#]+\S*", config["url"].strip(), re.IGNORECASE):
            return "url must be an http:// or https:// address."
    elif not filled("command"):
        return f'command is {lacking("command")}: type "{kind}" needs the program to run.'

    def texts(value: object) -> bool:
        return isinstance(value, list) and all(isinstance(item, str) for item in value)

    def table(value: object) -> bool:
        return isinstance(value, dict) and all(isinstance(item, str) for item in value.values())

    checks = {
        "tools": (texts, 'a list of tool names in quotes (["*"] for all)'),
        "args": (texts, "a list of strings"),
        "env": (table, "an object of strings"),
        "headers": (table, "an object of strings"),
        "cwd": (lambda value: isinstance(value, str), "a string"),
        "working_directory": (lambda value: isinstance(value, str), "a string"),
        "timeout": (
            lambda value: isinstance(value, int) and not isinstance(value, bool) and value > 0,
            "a whole number of milliseconds",
        ),
    }
    for key, (fits, what) in checks.items():
        if key in config and not fits(config[key]):
            return f"{key} must be {what}."
    return ""


class Watch(StrictModel):
    """Something to look out for on the owner's behalf, with whatever tools work on this
    machine (Slack, Glean, a company search, mail, docs…)."""

    what: str = Field(min_length=3, max_length=500)
    # Which tool or source to use, when the owner knows ("Glean search", "the Slack MCP").
    how: str = Field(default="", max_length=300)
    enabled: bool = True
    # A ready-made watch (watchtemplates.py) runs as its template says; "" for one the owner wrote.
    template: WatchTemplate | Literal[""] = ""
    # How many hours something waits before it counts (Replies you owe, Unreviewed agent work).
    waited: int = Field(default=0, ge=0, le=720)
    # When a report runs on weekdays (Standup, Release readiness); "": only on Run now.
    at: str = Field(default="", pattern=r"^(|([01]\d|2[0-3]):[0-5]\d)$")
    # Requests from me only: the owner's self-DM (its channel id), their Slack user id (optional)
    # and the prefix their requests start with.
    channel: str = Field(default="", max_length=40)
    user: str = Field(default="", max_length=40)
    prefix: str = Field(default="", max_length=60)
    # What a newer version saved of its kind that this one doesn't know (a field, or the whole
    # kind of a template it lacks: the watch then waits for an update, see with_kind), kept as
    # it was so that saving keeps it.
    kept: dict[str, Any] = Field(default_factory=dict, max_length=50)

    @model_validator(mode="after")
    def placeholder(self) -> "Watch":
        if self.template and REPO_PLACEHOLDER in self.what:
            raise ValueError(
                f"Watches: write the repository (like acme/api) in place of {REPO_PLACEHOLDER} "
                f"in “{self.what}”."
            )
        if not self.template:
            self.waited, self.at = 0, ""
        if self.template != "requests":
            self.channel = self.user = self.prefix = ""
            return self
        name = "Requests from me"
        self.channel, self.user = self.channel.strip().upper(), self.user.strip().upper()
        self.prefix = " ".join(self.prefix.split()) or DEFAULT_PREFIX
        # Blank: learned from the first request whose record names the owner (Connector.adopt).
        if self.channel and not DM_CHANNEL.fullmatch(self.channel):
            raise ValueError(
                f"{name}: {self.channel} is not a DM's channel id. Your self-DM's starts with D, "
                "like D0123ABCDEF."
            )
        if self.user and not SLACK_USER.fullmatch(self.user):
            raise ValueError(
                f"{name}: {self.user} is not a Slack user id. Yours starts with U (or W), like "
                "U0123ABCDEF, or leave it empty."
            )
        if not PREFIX_WORD.fullmatch(prefix_word(self.prefix)):
            raise ValueError(
                f"{name}: the prefix is one word, like chiefofstaff: (letters, digits, ., - and "
                "_; an @ before it or a colon after it is fine)."
            )
        return self

    @model_serializer(mode="wrap")
    def plain(self, handler: SerializerFunctionWrapHandler) -> dict:
        """One the owner wrote, as before templates: what, how and enabled only."""
        data = handler(self)
        if not self.template:
            for key in TEMPLATE_FIELDS:
                data.pop(key, None)
        elif self.template != "requests":
            for key in REQUEST_FIELDS:
                data.pop(key, None)
        if not self.kept:
            data.pop("kept", None)
        return data


# A ready-made watch's own fields (Watch): kept beside the watches when saved (Settings.stored).
# Requests from me's own are kept there too: an earlier version keeps that kind whole, unrun.
REQUEST_FIELDS = ("channel", "user", "prefix")
TEMPLATE_FIELDS = ("template", "waited", "at", *REQUEST_FIELDS)


def with_kind(watch: Any, own: Any) -> Any:
    """A watch with its kind as saved beside it (Settings.stored), each read on its own: what
    this version knows of it on the watch, the rest kept as it was (Watch.kept). A kind it
    can't run (a template a newer version added, a value outside this version's range) is kept
    whole: its watch waits for an update (watchtemplates.kind "newer"), never scanned for its
    words."""
    if not isinstance(watch, dict) or not isinstance(own, dict) or not own:
        return watch
    known = {key: own[key] for key in TEMPLATE_FIELDS if key in own}
    extra = {key: value for key, value in own.items() if key not in TEMPLATE_FIELDS}
    try:
        Watch.model_validate({"what": "its kind", **known})
        runs = known.get("template") in get_args(WatchTemplate)
    except ValidationError:
        runs = False
    if not runs:
        return {**watch, "kept": own}
    return {**watch, **known, **({"kept": extra} if extra else {})}


ShepherdKind = Literal["fix-ci", "address-review"]
# Settings → Pull requests: what is published on a PR waits for the owner's OK, or goes by itself.
PrMode = Literal["confirm", "automatic"]
Level = Literal["off", "suggest", "prepare"]
# Hosts GitHub serves from: never reachable from a shepherd step (it has no GitHub write path).
GITHUB_DOMAINS = ("github.com", "githubusercontent.com", "github.io", "githubassets.com")
GITHUB_EXACT = frozenset({"ghcr.io"})
HOST = re.compile(r"(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")


def github_host(host: str) -> bool:
    """Whether a host (or a `*.` pattern) is one of GitHub's, or covers one."""
    name = host.lower().strip().rstrip(".").removeprefix("*.")
    return name in GITHUB_EXACT or any(
        name == domain or name.endswith("." + domain) or domain.endswith("." + name)
        for domain in GITHUB_DOMAINS
    )


def step_host(value: object) -> object:
    if not isinstance(value, str):
        return value
    host = value.strip().lower().rstrip(".")
    if "://" in host:
        host = urlsplit(host).hostname or ""
    if not host or not HOST.fullmatch(host) or len(host) > 253:
        raise ValueError(
            f"Other hosts fixes may download from: {value} is not a host name (like "
            "registry.npmjs.org)."
        )
    if github_host(host):
        raise ValueError(
            f"Other hosts fixes may download from: {host} is GitHub's. Fixes are prepared "
            "without GitHub; Chief of Staff publishes what you approve."
        )
    return host


StepHost = Annotated[str, BeforeValidator(step_host)]


def slack_channel(value: object) -> object:
    """A Slack conversation by its id ("C0123ABC"), its link (…/archives/C0123ABC…) or its
    mention ("<#C0123ABC|cos-test>")."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    found = re.search(r"/archives/([CDG][A-Z0-9]{2,})", text) or re.fullmatch(
        r"<?#?([CDG][A-Z0-9]{2,})(?:\|[^>]*)?>?", text
    )
    if not found:
        raise ValueError(
            f"Watch only these channels: {value} is not a Slack channel id (like C0123ABCD): "
            "copy it from the channel's details, or paste a link to the channel."
        )
    return found.group(1)


SlackChannel = Annotated[str, BeforeValidator(slack_channel)]


class RepositoryChoices(StrictModel):
    """What the owner chose for one repository's shepherd steps."""

    # A line saying replies are drafted with an AI assistant: "yes", "no", or "" (ask before
    # the first reply there).
    disclosure: Literal["", "yes", "no"] = ""
    # Steps may reach this computer's own servers (tests that start one).
    localhost: bool = False


class Settings(StrictModel):
    copilot_command: str = "copilot"
    model: str = Field(default="", max_length=100)
    role_models: dict[Role, Annotated[str, Field(max_length=100)]] = Field(default_factory=dict)
    # Applied when the session's model supports that effort; otherwise the model's default.
    role_efforts: dict[Role, Effort] = Field(default_factory=dict)
    worker_credit_limit: float = Field(default=0, ge=0, le=100000)
    # Learn how the owner writes and works from their Slack messages, PR reviews, commits and
    # Copilot sessions (see habits.py), and turn workers' fixed mistakes into checks (checks.py).
    learn_from_work: bool = True
    learn_checks: bool = True
    worker_idle_hours: int = Field(default=24, ge=1, le=720)
    # A running task with no activity, nothing it waits on and no check-back for this long is
    # stalled: its worker is asked once where it stands, and the owner sees it under Stalled.
    stall_hours: int = Field(default=4, ge=1, le=168)
    # Workers act without permission checks, as the owner's own Copilot sessions do; they still
    # follow their instructions. Workers that read Slack keep the checks unless set per worker.
    worker_yolo: bool = True
    # Workers' shell commands run in Chief of Staff's OS sandbox: they write only to their own
    # folders. Off: workers run like the owner's own Copilot sessions (with the owner's own
    # Copilot sandbox settings, if any). Workers that read Slack are always sandboxed.
    worker_sandbox: bool = False
    # Folders sandboxed workers may also write to (a Copilot plugin's own folder, say).
    sandbox_writable: list[str] = Field(default_factory=list, max_length=10)
    # Sandboxed workers' caches (their own, see caches.py) start from the owner's: read through
    # where a tool can, copied in otherwise, instead of downloading everything again.
    shared_caches: bool = True
    # Copied task reports end with a short "Orchestrated with Chief of Staff" line.
    report_footer: bool = True
    digest_time: str = Field(default="09:00", pattern=r"^(|([01]\d|2[0-3]):[0-5]\d)$")
    # Where the owner's repositories live (e.g. ~/workspace). Each git repository in it is a
    # project; one a task needs that is not on this machine is cloned into it; each worker works
    # in its own folder in .chief/ inside it.
    code_folder: str = Field(default="", max_length=500)
    # Folders outside the code folder that workers may also work in.
    projects: list[str] = Field(default_factory=list, max_length=30)
    # Tasks without a project get a folder here; empty means inside the data directory.
    scratch_directory: str = Field(default="", max_length=500)
    max_workers: int = Field(default=4, ge=1, le=1000)
    paused: bool = False
    mac_notifications: bool = True
    watchdog_enabled: bool = True
    slack_enabled: bool = False
    slack_poll_seconds: int = Field(default=60, ge=20, le=900)
    # Reacting with this emoji to any Slack message hands it to Chief of Staff; empty turns it off.
    slack_delegate_emoji: str = Field(default="robot_face", max_length=60)
    # A reply in the thread of a message the owner reacted to with it goes out at once (their
    # own reaction only; any other send still waits for their OK).
    slack_delegate_reply: bool = True
    # With it, that thread is the owner's conversation with Chief of Staff (conversations.py):
    # acknowledged, asked in (or in their own DM when others are there), answered; their later
    # replies there need no emoji.
    slack_threads: bool = True
    # Chief of Staff's messages in Slack start with "🤖 Chief of Staff: ": "auto" on messages
    # to the owner themself (their own DM, a thread only they wrote in), never on replies to
    # others; "always"; "never".
    slack_header: Literal["auto", "always", "never"] = "auto"
    # Watch only these Slack conversations (ids: C…, G…, D…); empty: all of Slack. Nothing is
    # read, handed over or posted anywhere else (but the owner's own DM).
    slack_channels: list[SlackChannel] = Field(default_factory=list, max_length=20)
    # Connections → GitHub reviews, before 0.1.75 (review requests in these repositories went to
    # the Router): kept for an earlier version, which reads them (its settings model forbids
    # unknown keys). Always as the review list says now (reviews_mirrored): never read here but
    # to carry an earlier version's settings over (carried_reviews).
    github_enabled: bool = False
    github_repos: list[Repository] = Field(default_factory=list, max_length=10)
    # More for workers than Copilot finds by itself (the owner's plugins, skills and MCP
    # servers are loaded anyway): folders of skills (each skill a folder with a SKILL.md),
    # Copilot plugins to install, and MCP servers as in Copilot's mcp-config.json.
    skill_folders: list[str] = Field(default_factory=list, max_length=20)
    plugins: list[PluginSource] = Field(default_factory=list, max_length=20)
    mcp_servers: dict[McpName, dict[str, Any]] = Field(default_factory=dict, max_length=10)
    # Saved MCP servers Copilot would refuse (an earlier version's looser checks took them): kept
    # as written, for the owner to fix in Settings; workers do not get them (see mcp_off).
    mcp_servers_off: dict[McpName, dict[str, Any]] = Field(default_factory=dict, max_length=10)
    # Watches run in work hours every watch_minutes, otherwise every watch_after_hours_minutes
    # (0: not after hours), in the machine's time zone.
    watches: list[Watch] = Field(default_factory=list, max_length=10)
    watch_hours: HourRange = "09:00-18:00"
    watch_minutes: int = Field(default=5, ge=1, le=240)
    watch_after_hours_minutes: int = Field(default=30, ge=0, le=1440)
    # Away from this computer (no keyboard or mouse for away_minutes): what needs the owner
    # also reaches them as away_how says (a Slack DM from a bot, say).
    away_notify: bool = False
    away_minutes: int = Field(default=10, ge=1, le=240)
    away_how: str = Field(default="", max_length=500)
    # Disk space (see storage.py): the owner hears when free space on Chief of Staff's disk is
    # below the warning level (in GB, or in percent of the disk: whichever is more), and new
    # worker turns wait below the critical one.
    disk_warning_gb: float = Field(default=30, ge=1, le=100_000)
    disk_warning_percent: float = Field(default=5, ge=0, le=50)
    disk_critical_gb: float = Field(default=10, ge=0.5, le=100_000)
    disk_critical_percent: float = Field(default=2, ge=0, le=50)
    # What builds and installs leave in workers' worktrees (build output, dependencies, caches;
    # only what git ignores) is deleted once a worker has been idle this many days (0: never),
    # and from a closed worker's worktree that stays.
    auto_cleanup: bool = True
    cleanup_idle_days: int = Field(default=3, ge=0, le=30)
    # More names or globs of ignored folders and files a build makes again ("generated", "*.o"),
    # and of ones never deleted ("models", "data/*"), matched against each part of a path and
    # against the whole path in its worktree.
    regenerable_patterns: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=50
    )
    never_clean_patterns: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=50
    )
    # The sidebar's Other Copilot sessions say where each of the owner's own stands (asks them,
    # their turn, working…), read from the logs Copilot keeps (see others.py): local files, no
    # model call, nothing stored.
    other_sessions: bool = True
    # A quiet line when a newer Chief of Staff is out (updates.py: PyPI read once a day at most,
    # nothing sent about this machine).
    update_notice: bool = True
    # Send to Chief: `chiefofstaff send` hands the Router a note, a link or text through a socket
    # in the data directory only the owner's user can use (see sendsocket.py); none while off.
    send_to_chief: bool = False
    # A new task the Router gives a busy worker goes to a second worker that starts at once with
    # that worker's conversation so far (see forks.py): always, since 0.1.65. Kept for an earlier
    # version (its settings model forbids unknown keys), always true (always_fork), as it reads it.
    fork_busy: bool = True
    # Pull requests (shepherd.py; Settings → General): Chief of Staff keeps the owner's PRs and
    # their workers' moving: it fixes failing CI and review comments, and publishes each fix with
    # its replies as pr_changes says (never to a default branch, never merging). On by default.
    # Off: nothing of it runs or shows.
    proactive: bool = True
    # Kept as an earlier version saved them (it reads them still): this one looks at both kinds
    # of PRs, always prepares, spends within one cap of its own (shepherd.DAY_CREDITS), never
    # adds a line saying a reply was drafted with AI, and lets fixes' tests reach this
    # computer's own servers (as a sandboxed worker's do).
    proactive_worker_prs: bool = True
    proactive_my_prs: bool = True
    proactive_levels: dict[ShepherdKind, Level] = Field(default_factory=dict)
    proactive_budget: float = Field(default=0, ge=0, le=10000)
    # Package registries and the like that fixes may reach besides the built-in ones (never
    # GitHub's hosts). No field in Settings: as saved (an earlier version's Settings set it).
    step_hosts: list[StepHost] = Field(default_factory=list, max_length=30)
    proactive_repos: dict[Repository, RepositoryChoices] = Field(
        default_factory=dict, max_length=200
    )
    # Changes and replies on the owner's PRs (a fix, an edit of the PR, a reply to a comment),
    # one decision for each PR's batch (prwork.pr_mode): they wait together on one card for the
    # owner's OK ("confirm"), or Chief of Staff publishes them itself, as the owner ("automatic";
    # a fix only once its runs show it works, its reply only after it went out).
    pr_changes: PrMode = "confirm"
    # Review others' PRs in these repositories (prwork.py): those where the owner's review is
    # requested ("requested"), or every new PR and those with new commits since their review, and
    # any where their review is requested ("every"); one worker for each PR. The reviews (and a
    # follow-up of the owner's own review) wait for their OK ("confirm"), or Chief of Staff posts
    # them ("automatic"). An approval always waits for the owner; nothing is ever merged. One list
    # since 0.1.75: 40 holds what both of 0.1.74's lists did (10 and 30).
    pr_review_repos: list[Repository] = Field(default_factory=list, max_length=40)
    pr_reviews: PrMode = "confirm"
    pr_review_scope: Literal["requested", "every"] = "requested"
    # Autopilot (autopilot/): while the owner turns it on (Home's button, or a command to the
    # Router), Chief of Staff answers its workers from what the owner said in the page, accepts
    # results it verified itself and starts what waited on them, writing every action down.
    # Off: nothing of it runs, reads or changes what any session gets; this ticks its line.
    autopilot: bool = False
    # Credits a day it may spend (its judge, the turns it starts).
    autopilot_credits: float = Field(default=100, ge=0, le=10000)
    # Where it acts: all the owner's projects (empty), or only these repositories.
    autopilot_repos: list[Repository] = Field(default_factory=list, max_length=200)
    # Before 0.1.65, turns it continued ran with the Ask-first checks, whatever worker_yolo says.
    # Now they run as the owner's workers do (worker_yolo, or a worker's own choice): kept, as
    # saved and unread, for an earlier version (its settings model forbids unknown keys).
    autopilot_ask_first: bool = True

    @field_validator("fork_busy")
    @classmethod
    def always_fork(cls, value: bool) -> bool:
        """Second workers are always on: a false an earlier version saved is read, and saved
        again, as true."""
        return True

    @field_validator("step_hosts", "slack_channels")
    @classmethod
    def unique_hosts(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @field_validator("proactive_repos", mode="before")
    @classmethod
    def lower_repositories(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key).lower(): choice for key, choice in value.items()}
        return value

    @field_validator("regenerable_patterns", "never_clean_patterns")
    @classmethod
    def clean_patterns(cls, value: list[str], info: ValidationInfo) -> list[str]:
        patterns = list(dict.fromkeys(item.strip() for item in value if item.strip()))
        if info.field_name == "regenerable_patterns":
            for pattern in patterns:
                # "*" would take every ignored file for build output: an .env, logs, data.
                if not re.sub(r"[*?/.\[\]!]", "", pattern):
                    raise ValueError(
                        f"Build output patterns: {pattern} matches everything. Name the "
                        "folders or files, like generated or *.o."
                    )
        return patterns

    @model_validator(mode="before")
    @classmethod
    def watch_kinds(cls, data: Any) -> Any:
        """Settings as saved keep a ready-made watch's own fields beside the watches
        (`watch_kinds`, by its place in them; see stored): back on each watch."""
        if not isinstance(data, dict) or "watch_kinds" not in data:
            return data
        data = dict(data)
        kinds, watches = data.pop("watch_kinds"), data.get("watches")
        if isinstance(kinds, dict) and isinstance(watches, list):
            data["watches"] = [
                with_kind(watch, kinds.get(str(place))) for place, watch in enumerate(watches)
            ]
        return data

    @model_validator(mode="before")
    @classmethod
    def reviews_as_saved(cls, data: Any) -> Any:
        """The review list as saved (`pr_review_list`, beside what an earlier version reads; see
        stored), back as the list. Without `pr_review_scope`, settings an earlier version made
        (or an older client's): GitHub reviews and Also review others' PRs in, as one list
        (carried_reviews)."""
        if not isinstance(data, dict):
            return data
        if "pr_review_list" in data:
            data = dict(data)
            data["pr_review_repos"] = data.pop("pr_review_list")
        elif "pr_review_scope" not in data and REVIEW_KEYS & data.keys():
            data = {**data, **carried_reviews(data)}
        return data

    @model_serializer(mode="wrap")
    def stored(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo) -> dict:
        """As saved (context `stored`): each watch as an earlier version reads it (what, how,
        enabled), a ready-made one's own fields beside them in `watch_kinds`, which such a
        version leaves out alone (Store.read_settings keeps what is valid): a downgrade keeps
        every watch, the ready-made ones as words to look out for. The review list likewise:
        whole in `pr_review_list`, and as 0.1.74 reads it beside (When your review is
        requested as its GitHub reviews, Every new PR as its own list; never both, so a
        downgrade never reviews a PR twice), within its limits."""
        data = handler(self)
        if not (info.context or {}).get("stored"):
            return data
        kinds = {}
        for place, watch in enumerate(data.get("watches") or []):
            own = {key: watch.pop(key) for key in TEMPLATE_FIELDS if key in watch}
            if own := {**watch.pop("kept", {}), **own}:
                kinds[str(place)] = own
        if kinds:
            data["watch_kinds"] = kinds
        if "pr_review_repos" in data:
            repos = list(data["pr_review_repos"])
            every = data.get("pr_review_scope") == "every"
            data["pr_review_list"] = repos
            data["pr_review_repos"] = repos[:30] if every else []
            data["github_enabled"] = not every and bool(repos)
            data["github_repos"] = repos[:10]
        return data

    @model_validator(mode="before")
    @classmethod
    def mcp_off(cls, data: Any, info: ValidationInfo) -> Any:
        """Settings as saved (context `mcp_saved`: True, or the servers saved now by name): a
        saved MCP server Copilot would refuse is kept off, not refused, so loading or saving
        another setting never loses it (nor the others); one the owner adds or changes is
        checked (mcp_config). A server in mcp_servers replaces its copy that was off."""
        saved = (info.context or {}).get("mcp_saved")
        if saved is None or not isinstance(data, dict):
            return data
        servers, off = data.get("mcp_servers") or {}, data.get("mcp_servers_off") or {}
        if not isinstance(servers, dict) or not isinstance(off, dict):
            return data
        servers, off = dict(servers), dict(off)
        for name, config in list(servers.items()):
            if mcp_problem(config) and (saved is True or saved.get(name) == config):
                off[name] = servers.pop(name)
        for name, config in list(off.items()):
            if name in servers:
                del off[name]
            elif not mcp_problem(config):
                servers[name] = off.pop(name)
        return {**data, "mcp_servers": servers, "mcp_servers_off": off}

    @field_validator("mcp_servers")
    @classmethod
    def mcp_config(cls, value: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        for name, config in value.items():
            if problem := mcp_problem(config):
                raise ValueError(f"MCP server {name}: {problem}")
            config.setdefault("tools", ["*"])
        return value

    @field_validator("skill_folders")
    @classmethod
    def skill_paths(cls, value: list[str]) -> list[str]:
        folders = []
        for raw in value:
            path = owner_folder(raw, "Skill folders", "~/skills")
            if not path.is_dir():
                raise ValueError(f"Not an existing folder: {raw}")
            folders.append(str(path.resolve()))
        return list(dict.fromkeys(folders))

    @field_validator("worker_credit_limit")
    @classmethod
    def copilot_minimum(cls, value: float, info: ValidationInfo) -> float:
        if 0 < value < MIN_CREDIT_LIMIT:
            if (info.context or {}).get("saved"):
                return MIN_CREDIT_LIMIT  # Saved before this was checked: Copilot's minimum.
            raise ValueError(
                f"Credit limit per worker: at least {MIN_CREDIT_LIMIT} (Copilot starts no "
                "session with less), or 0 for no limit."
            )
        return value

    @field_validator("slack_delegate_emoji")
    @classmethod
    def emoji_code(cls, value: str) -> str:
        value = value.strip(":").strip().lower()
        if not re.fullmatch(r"[a-z0-9_+'-]*", value):
            raise ValueError(
                "Delegate emoji: the emoji's name as Slack writes it, like eyes or "
                "white_check_mark."
            )
        return value

    @field_validator("model", "role_models")
    @classmethod
    def auto_model(cls, value: str | dict[Role, str]) -> str | dict[Role, str]:
        """Auto, AUTO…: Copilot's choice, which it knows only as `auto`."""
        if isinstance(value, dict):
            return {
                role: "auto" if model.lower() == "auto" else model for role, model in value.items()
            }
        return "auto" if value.lower() == "auto" else value

    @field_validator("plugins")
    @classmethod
    def unique_plugins(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_paths(self, info: ValidationInfo):
        # A saved project whose folder is gone (moved, deleted, a drive not mounted) stays, shown
        # as not found, until the owner removes it; a new one must exist.
        context = info.context or {}
        saved = set(context.get("projects_saved") or ())
        projects = []
        for raw in self.projects:
            path = owner_folder(raw, "Other project folders").resolve()
            if not path.is_dir() and not (context.get("saved") or {raw, str(path)} & saved):
                raise ValueError(f"Project is not an existing directory: {raw}")
            if path == Path.home() or path == Path(path.anchor):
                raise ValueError("Choose project directories, not your home or filesystem root.")
            if str(path) not in projects:
                projects.append(str(path))
        self.projects = projects
        writable = []
        writable_saved = set(context.get("writable_saved") or ())
        for raw in self.sandbox_writable:
            if not raw.strip():
                continue
            path = owner_folder(raw, "Also writable in the sandbox", "~/.copilot/journal")
            path = path.resolve()
            home = Path.home().resolve()
            if path == Path(path.anchor) or home.is_relative_to(path):
                raise ValueError("The sandbox cannot open your whole home or a folder above it.")
            if path in copilot_folders(home) or any(
                private.is_relative_to(path) or path.is_relative_to(private)
                for private in private_folders(home)
            ):
                raise ValueError(f"The sandbox cannot open {path}: it holds keys or settings.")
            # Saved from Settings (writable_saved: what was saved before), as with projects: a
            # saved one whose folder is gone stays; a new one must exist.
            if (
                "writable_saved" in context
                and not path.is_dir()
                and not {raw.strip(), str(path)} & writable_saved
            ):
                raise ValueError(f"Folder not found: {raw.strip()}")
            if str(path) not in writable:
                writable.append(str(path))
        self.sandbox_writable = writable
        if self.code_folder:
            path = owner_folder(self.code_folder, "Code folder", "~/workspace").resolve()
            if not path.is_dir():
                raise ValueError(f"The code folder does not exist: {self.code_folder}")
            if path == Path.home() or path == Path(path.anchor):
                raise ValueError("Choose the folder your repositories are in, like ~/workspace.")
            if (path / ".git").exists():
                # Its task folders would land inside the repository as untracked files.
                raise ValueError(
                    f"{path} is a repository. The code folder is the folder your repositories "
                    "are in, like its parent; add a single repository under Other project folders."
                )
            self.code_folder = str(path)
        if self.scratch_directory:
            scratch = owner_folder(self.scratch_directory, "Task folders", "~/ChiefOfStaff")
            scratch = scratch.resolve()
            if scratch == Path.home() or scratch == Path(scratch.anchor):
                raise ValueError("Task folders: choose a folder, not your home or filesystem root.")
            # Checked when chosen, as for the code folder: a worker's folder would land in the
            # repository as untracked files, and git there would work on that repository.
            if (
                not context.get("saved")
                and str(scratch) != context.get("scratch_saved")
                and (repository := repository_around(scratch))
            ):
                raise ValueError(
                    f"Task folders: {scratch} is in the repository {repository}. Choose a folder "
                    "outside your repositories, like ~/ChiefOfStaff."
                )
            self.scratch_directory = str(scratch)
        self.autopilot_repos = list(dict.fromkeys(repo.lower() for repo in self.autopilot_repos))
        self.pr_review_repos = list(dict.fromkeys(repo.lower() for repo in self.pr_review_repos))
        self.reviews_mirrored()
        return self

    def reviews_mirrored(self):
        """GitHub reviews as an earlier version reads them, from the review list (see
        stored): its review-request watch on When your review is requested."""
        self.github_enabled = self.pr_review_scope == "requested" and bool(self.pr_review_repos)
        self.github_repos = self.pr_review_repos[:10]


class SkillUpload(StrictModel):
    content: str = Field(min_length=10, max_length=100_000)


class Attachment(StrictModel):
    """An image the owner attached to a message (pasted or dropped into the composer)."""

    name: str = Field(default="image", max_length=200)
    type: Literal["image/png", "image/jpeg", "image/gif", "image/webp"]
    # Base64, without a data: prefix; at most 5 MB decoded.
    data: str = Field(min_length=4, max_length=7_000_000)


class AgentOffer(StrictModel):
    allow: bool


class ContinueOn(StrictModel):
    agent: Literal["copilot", "codex", "claude"]


class RestartOn(StrictModel):
    agent: Literal["copilot", "codex", "claude"]
    model: str = Field(default="", max_length=200)
    effort: Literal["", "none", "low", "medium", "high", "xhigh", "max"] = ""


class RefusalAnswer(StrictModel):
    # Run it on the agent offered instead, drop it, start it on its own agent now, or keep it
    # (not going on by itself: Cancel while it was resuming).
    action: Literal["copilot", "wait", "now", "keep"]


class AgentSignIn(StrictModel):
    # "": the agent's own first way (Copilot's: its one-time code; the others': the browser).
    method: Literal["", "browser", "device", "key", "console"] = ""
    # Signed in already: the owner confirmed signing in again (`codex login` signs out first).
    confirm: bool = False
    # An API key for `codex login --with-api-key`: sent to its stdin, kept nowhere.
    key: str = Field(default="", max_length=1000)


class AgentInstall(StrictModel):
    method: Literal["script", "npm", "brew"] = "script"


class AgentSetupInput(StrictModel):
    # A code the agent's sign-in page showed, which its CLI asked to be pasted.
    text: str = Field(min_length=1, max_length=4000)


class OwnerMessage(StrictModel):
    text: str = Field(default="", max_length=MAX_OWNER_TEXT)
    # From the Router chat, addressed to one worker: it goes to that worker directly.
    to: str = Field(default="", max_length=64)
    # The coding agent the owner chose in the composer (@codex) for what this asks.
    agent: Literal["", "copilot", "codex", "claude"] = ""
    # With it, the model and effort chosen in its chip's popover.
    agent_model: str = Field(default="", max_length=200)
    agent_effort: Literal["", "none", "low", "medium", "high", "xhigh", "max"] = ""
    # Several agents chosen (@codex @claude): the task runs on each, side by side (Compare).
    agents: list[Literal["copilot", "codex", "claude"]] = Field(default_factory=list, max_length=3)
    attachments: list[Attachment] = Field(default_factory=list, max_length=5)
    # In a worker's chat: the task of its the owner looks at there (Runtime.chat_task).
    task_id: str = Field(default="", max_length=64)
    # In a worker's chat: the line on its folder's settings it showed (Runtime.settings_typed).
    settings_digest: str = Field(default="", max_length=64)
    # On Home: a card someone shared that the owner opened here goes with it, quoted as
    # untrusted data (Start a task from this).
    shared_card: str = Field(default="", max_length=32)
    # The page's own id for this send, made once: sent again with it, it is not sent twice
    # (Runtime.owner_send_once); the chat knows its message by it before the answer comes.
    client_id: str = Field(default="", pattern=r"^([0-9a-f]{32})?$")

    @model_validator(mode="after")
    def something(self) -> "OwnerMessage":
        if not self.text.strip() and not self.attachments:
            raise ValueError("Write a message or attach an image.")
        return self


def sent_link(value: str) -> str:
    """A link sent with Send to Chief: http or https, to a host. One to this computer loses its
    query and fragment, where a key of Chief of Staff's could be."""
    if not value:
        return ""
    if any(c.isspace() or unicodedata.category(c)[0] == "C" for c in value):
        raise ValueError("a web address, without spaces")
    parts = urlsplit(value)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("an http or https address")
    if this_computer(parts.hostname):
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return value


def this_computer(host: str) -> bool:
    """Whether a link's host is this computer: localhost, a loopback or unspecified address,
    however it is written (127.1 and 2130706433 are 127.0.0.1 to a browser)."""
    host = host.rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


class SentItem(StrictModel):
    """What `chiefofstaff send` sends (send.py): the client makes its id, once, and keeps it when
    it tries again. A note is the owner's words; a link, its title and text are what they pass
    along (capture). A note or a capture is required."""

    item: str = Field(pattern=r"^[0-9a-f]{32}$")
    # The Router reads an item whole (no ref to pass it on by): what it reads whole, at most.
    note: str = Field(default="", max_length=ROUTER_WHOLE)
    url: Annotated[str, AfterValidator(sent_link)] = Field(default="", max_length=2048)
    title: Annotated[str, AfterValidator(lambda title: visible(" ".join(title.split())))] = Field(
        default="", max_length=300
    )
    text: str = Field(default="", max_length=ROUTER_WHOLE)

    @model_validator(mode="after")
    def something(self) -> "SentItem":
        if not (self.note or self.url or self.title or self.text):
            raise ValueError("Send a note, a link or text.")
        return self


class NewLesson(StrictModel):
    text: str = Field(min_length=1, max_length=600)
    # "", "slack", or a project folder.
    scope: str = Field(default="", max_length=500)


class FocusRequest(StrictModel):
    # 0 ends focus now.
    minutes: int = Field(ge=0, le=600)


class AutopilotRequest(StrictModel):
    """Home's Autopilot menu: on for 2 hours, until the morning time, or until turned off."""

    duration: Literal["2h", "morning", "off"]


class ProjectPath(StrictModel):
    path: str = Field(min_length=1, max_length=1000)


class TaskNote(StrictModel):
    text: str = Field(default="", max_length=MAX_OWNER_TEXT)


class TasksViewing(StrictModel):
    """The results a page has open in front of the owner now (TaskActions.viewing)."""

    ids: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=200)


class TeamNudge(StrictModel):
    question_id: str = Field(max_length=40)


class TeamSeen(StrictModel):
    """The page's key for a done team as the owner saw it (static/team.js)."""

    key: str = Field(max_length=32)


class TeamTell(StrictModel):
    """The owner's word to parts of a team from its page (static/teampage.js): the parts by
    their ids, and the page's key for this send (a second click is the same send)."""

    text: str = Field(max_length=MAX_OWNER_TEXT)
    to: list[str] = Field(max_length=40)
    key: str = Field(max_length=32)


class Unfollow(StrictModel):
    text: str = Field(max_length=500)  # The thread: slack:… or github:owner/repo#n.
    task_id: str = Field(default="", max_length=20)  # For this task only (else for all).


class FollowRetry(StrictModel):
    key: str = Field(min_length=1, max_length=500)  # The PR it follows: github:owner/repo#n.


class CheckBackAction(StrictModel):
    """The owner's word on a check-back that could not wake its worker."""

    how: Literal["retry", "stop"]


class RunsEnded(StrictModel):
    """The owner's word on runs of a task its worker said go on (see TaskActions.end_runs)."""

    how: Literal["ended", "untracked"]
    urls: list[Annotated[str, Field(max_length=2000)]] = Field(min_length=1, max_length=20)


class HiddenArtifact(StrictModel):
    key: str = Field(max_length=2100)
    tone: str = Field(default="", max_length=20)


class ArtifactHide(StrictModel):
    key: str = Field(max_length=2100)
    hidden: bool = True
    tone: str = Field(default="", max_length=20)
    # The same one under the key an earlier version gave it (its address): replaced.
    also: list[Annotated[str, Field(max_length=2100)]] = Field(default_factory=list, max_length=20)
    # Taken off (or back) with it: a task's runs, from their line's ✕ (a task lists at most 20
    # it declared and 60 its reports link).
    together: list[HiddenArtifact] = Field(default_factory=list, max_length=100)


# Under GitHub's 65536 characters for a review and Slack's 40000 for a message.
MAX_DRAFT = 39000


class DraftDecision(StrictModel):
    # mark_sent: a draft whose sending was interrupted turned out to be delivered.
    # revise: the drafting session drafts it again, as `reason` asks.
    # allow_task: a worker's command card, allowed for the rest of its task (approvals.py).
    action: Literal["send", "reject", "choose", "answer", "mark_sent", "revise", "allow_task"]
    # For a form a session showed the owner: field name -> value.
    content: dict[str, str | int | float | bool | list[str]] = Field(default_factory=dict)
    # Markdown in a PR plan is literal; unlike form answers, its indentation and endings count.
    pr_text: dict[
        Literal["title", "body", "reply"],
        Annotated[str, StringConstraints(strip_whitespace=False, max_length=65536)],
    ] = Field(default_factory=dict)
    # For a workspace question: the chosen folder, or "" for no project.
    choice: str = Field(default="", max_length=1000)
    text: str = Field(default="", max_length=MAX_DRAFT)
    reason: str = Field(default="", max_length=2000)
    # Sent from a card that held its task's result (to accept, or news on it): that task, settled
    # with it (accepted, its news seen), one decision for both.
    accept: str = Field(default="", max_length=64)


class OkItem(StrictModel):
    """A row of Your OK the owner saw marked safe: a card, and on a lessons card one lesson."""

    draft: str = Field(max_length=64)
    lesson: str = Field(default="", max_length=64)


class ApproveSafe(StrictModel):
    """Your OK's Approve all safe: the rows the owner saw, each checked again as it is now."""

    items: list[OkItem] = Field(max_length=100)


class WithdrawDraft(BaseModel):
    draft_id: str = Field(description="Your draft that waits for the owner (d…)")
    reason: str = Field(
        description="Why, in one line addressed to the owner (you), in their language, e.g. "
        "'Alice no longer needs your approval'"
    )


class SlackToken(StrictModel):
    token: str = Field(max_length=500)

    @field_validator("token")
    @classmethod
    def user_token(cls, value: str) -> str:
        if re.search(r"\s", value):
            raise ValueError("A Slack token has no spaces: paste it again.")
        if not re.fullmatch(r"xoxp-[A-Za-z0-9-]+", value):
            raise ValueError(
                "That is not a Slack user token (xoxp-…). Bot tokens (xoxb-) do not work "
                "with Slack's MCP server."
            )
        return value


class SessionModel(StrictModel):
    model: str = Field(default="", max_length=100)
    effort: Literal["", "none", "low", "medium", "high", "xhigh", "max"] = ""
    context: Literal["", "long_context"] = ""


class LeaveOut(StrictModel):
    # The blocked reply's line it was asked on: asked again, it says what became of it.
    line: int = Field(default=0, ge=0)


class SetupNotes(StrictModel):
    text: str = Field(default="", max_length=30000)
    # What the owner saw when they started editing; their changes apply against it.
    initial: str = Field(default="", max_length=30000)


class SessionYolo(StrictModel):
    mode: Literal["", "on", "off"] = ""  # "" follows Settings.


class AgentSettings(StrictModel):
    """The owner's "Use these settings" on a worker's line about its folder's agent settings:
    those it was shown (their digest)."""

    digest: str = Field(min_length=1, max_length=64)


class GitIdentity(StrictModel):
    """The owner's word on a .git (or a folder of one) a worker's folder had replaced: what
    they were shown (its digest)."""

    digest: str = Field(min_length=1, max_length=64)


class UpdateRequest(StrictModel):
    """The owner's Update and restart (or, `cancel`, not after all)."""

    cancel: bool = False


class GitQuarantine(StrictModel):
    """The owner's word on a git file that appeared in a .git a worker can write: use it, or
    (in Chief of Staff's own worktree folders) keep it removed."""

    use: bool


class OpenFolder(StrictModel):
    app: Literal["finder", "vscode"]


class MergeSubjects(StrictModel):
    # The subject (sub…) the owner says this one is the same choice as.
    into: str = Field(min_length=1, max_length=64)


class OpenPr(StrictModel):
    # The owner's word that it opens though a submodule's files couldn't be read (MayHoldWorkError).
    anyway: bool = False


class ProfileText(StrictModel):
    text: str = Field(default="", max_length=20000)


class WatchRun(StrictModel):
    """Run now on a ready-made watch that reports or reminds: the saved watch, by its words."""

    what: str = Field(min_length=3, max_length=500)


class ShareFile(StrictModel):
    """What Share…'s preview showed (its digest) and the owner's word on each thing that looked
    private (its hit id: remove or keep); from a report in a chat, that report (`message`)."""

    decisions: dict[Annotated[str, Field(max_length=16)], Literal["remove", "keep"]] = Field(
        default_factory=dict, max_length=500
    )
    digest: str = Field(default="", max_length=64)
    message: int | None = Field(default=None, ge=1)


class SharedLink(StrictModel):
    """A share link pasted alone into Home's message box, to open here."""

    link: str = Field(max_length=30_000)
