"""Update a uv tool to the advertised release without discarding its install recipe."""

import os
import re
import shlex
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from .updates import Install, newer, release

NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]*")
TERM = r"(?:===|==|~=|!=|<=|>=|<|>)[A-Za-z0-9][A-Za-z0-9.*!+_-]*"
SPEC = re.compile(rf"(?:{TERM}(?:,{TERM})*)?")


def requirement(row: dict, spec: str) -> str:
    """Only plain registry requirements. Don't reinterpret direct URLs, markers or unknown keys."""
    name = row["name"]
    extras = row.get("extras", [])
    if (
        set(row) - {"name", "extras", "specifier"}
        or not NAME.fullmatch(name)
        or not isinstance(extras, list)
        or not all(NAME.fullmatch(e) for e in extras)
        or not SPEC.fullmatch(spec)
    ):
        raise ValueError
    return name + (f"[{','.join(extras)}]" if extras else "") + spec


def upgrade(uv: str, prefix: Path, current: str, target: str) -> Install:
    if not release(target):
        raise ValueError("Invalid Chief of Staff release; nothing was installed.")
    if not newer(target, current):
        raise ValueError("The requested release is no longer newer; nothing was installed.")
    if prefix.name != "chiefofstaff":
        raise ValueError("Update Chief of Staff using the uv tool that owns this environment.")
    native = Install([uv, "tool", "upgrade", f"chiefofstaff=={target}"])
    try:
        with (prefix / "uv-receipt.toml").open("rb") as f:
            tool = tomllib.load(f)["tool"]
        rows = tool["requirements"]
        (primary,) = [r for r in rows if r["name"] == "chiefofstaff"]
    except (OSError, ValueError, KeyError, TypeError):
        return native  # Let uv handle its own receipt. Never guess a replacement recipe.
    if primary.get("specifier") != f"=={current}":
        return native  # uv keeps extras, ranges, constraints and resolver settings.

    # `tool upgrade pkg==new` intersects with, not replaces, the recorded `pkg==old`.
    # `tool install` replaces the recipe wholesale: replay only settings we can preserve.
    try:
        if set(tool) - {"requirements", "constraints", "entrypoints", "python", "options"}:
            raise ValueError
        (entry,) = tool["entrypoints"]
        binary = Path(entry["install-path"])
        if (
            set(entry) - {"name", "from", "install-path"}
            or entry["name"] != "chiefofstaff"
            or entry.get("from", "chiefofstaff") != "chiefofstaff"
            or not binary.is_absolute()
            or binary.name != "chiefofstaff"
        ):
            raise ValueError
        args = [uv, "tool", "install", requirement(primary, f"=={target}")]
        for row in rows:
            if row is not primary:
                args.append("--with=" + requirement(row, row.get("specifier", "")))
        saved = tool.get("constraints", [])
        if not isinstance(saved, list):
            raise ValueError
        constraints = [requirement(r, r.get("specifier", "")) for r in saved]
        if constraints:
            args += ["--constraints", "-"]
        if "python" in tool:
            args.append("--python=" + tool["python"])
        options = tool.get("options", {})
        links = options.get("find-links", [])
        if set(options) - {"find-links"} or not isinstance(links, list):
            raise ValueError
        for link in links:
            if not isinstance(link, str) or not link.startswith("file:///"):
                raise ValueError  # Never copy private registry credentials into command arguments.
            args.append("--find-links=" + link)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError(
            "Your custom uv tool settings were left unchanged. Stop Chief of Staff and re-run "
            f"your original uv tool install command, changing only its version to {target}."
        ) from None
    return Install(args, "\n".join(constraints), str(binary.parent))


LINK_MODES = {"clone", "copy", "hardlink", "symlink"}


def plain_url(url: object) -> bool:
    """A URL said as it is: an index's or a folder's, with no credentials in it."""
    if not isinstance(url, str) or any(c.isspace() for c in url):
        return False
    parts = urlsplit(url)
    return parts.scheme in {"https", "http", "file"} and not (parts.username or parts.password)


def uv_folders() -> tuple[Path, Path]:
    """uv's own folders for tools and for their commands, where no variable names others."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return data / "uv" / "tools", Path(os.environ.get("XDG_BIN_HOME") or home / ".local" / "bin")


def manual(prefix: Path, target: str) -> str:
    """The owner's `uv tool install` of Chief of Staff again, with only its version changed to
    `target`, for them to run where Update can't replay it (upgrade refuses its recipe): its
    requirements and Python, the index, link mode and find-links uv recorded as arguments, and
    the folders it lives in as uv's variables where they are not uv's own. "" where its receipt
    holds what can't be said that way (an index's credentials, an explicit index, a constraints
    file, a setting unknown here): the owner's own command, which only they know."""
    try:
        if prefix.name != "chiefofstaff" or not release(target):
            raise ValueError
        with (prefix / "uv-receipt.toml").open("rb") as f:
            tool = tomllib.load(f)["tool"]
        if set(tool) - {"requirements", "constraints", "entrypoints", "python", "options"}:
            raise ValueError
        if tool.get("constraints"):
            raise ValueError  # (A file of the owner's: not said in one command.)
        rows = tool["requirements"]
        (primary,) = [r for r in rows if r["name"] == "chiefofstaff"]
        (entry,) = tool["entrypoints"]
        binary = Path(entry["install-path"])
        if (
            set(entry) - {"name", "from", "install-path"}
            or entry["name"] != "chiefofstaff"
            or entry.get("from", "chiefofstaff") != "chiefofstaff"
            or not binary.is_absolute()
        ):
            raise ValueError
        words = ["uv", "tool", "install", requirement(primary, f"=={target}")]
        words += [
            "--with=" + requirement(r, r.get("specifier", "")) for r in rows if r is not primary
        ]
        if "python" in tool:
            if not isinstance(tool["python"], str):
                raise ValueError
            words += ["--python", tool["python"]]
        options = tool.get("options", {})
        if set(options) - {"index", "link-mode", "find-links"}:
            raise ValueError
        for index in options.get("index", []):
            if (
                set(index) - {"url", "explicit", "default", "format", "authenticate"}
                or index.get("explicit")
                or index.get("format", "simple") != "simple"
                or index.get("authenticate", "auto") != "auto"
                or not plain_url(index["url"])
            ):
                raise ValueError
            words += ["--default-index" if index.get("default") else "--index", index["url"]]
        if "link-mode" in options:
            if options["link-mode"] not in LINK_MODES:
                raise ValueError
            words += ["--link-mode", options["link-mode"]]
        for link in options.get("find-links", []):
            if not plain_url(link):
                raise ValueError
            words += ["--find-links", link]
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        return ""
    tools, bins = uv_folders()
    named = [
        f"{name}={shlex.quote(str(folder))}"
        for name, folder, own in (
            ("UV_TOOL_DIR", prefix.parent, tools),
            ("UV_TOOL_BIN_DIR", binary.parent, bins),
        )
        if folder.resolve() != own.resolve()
    ]
    return " ".join([*named, shlex.join(words)])
