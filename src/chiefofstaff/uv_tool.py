"""Update a uv tool to the advertised release without discarding its install recipe."""

import re
import tomllib
from pathlib import Path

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
