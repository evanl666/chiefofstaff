"""The PATH without the owner's own coding agents (`claude`, `codex`), for tests and the UI and
live scripts: nothing there finds (or runs) them unless a stand-in is put on the PATH for it; and
Chief of Staff's own search beside the PATH (where installers put agents) kept off for scripts
that run it against stand-ins in their process (found_only_on_the_path)."""

import os
from pathlib import Path

HIDDEN = {"claude", "codex"}


def without_agents(path: str, scratch: Path, hidden: frozenset[str] = frozenset(HIDDEN)) -> str:
    """`path` with each of its folders that has a `claude` or a `codex` (or any of `hidden`:
    `copilot` too, for a computer without Copilot) mirrored without them, in folders made in
    `scratch`."""
    folders = []
    tag = "" if set(hidden) == HIDDEN else "-" + "-".join(sorted(hidden))
    for index, folder in enumerate(path.split(os.pathsep)):
        if folder and any((Path(folder) / name).exists() for name in hidden):
            mirror = scratch / f"path-without-agents{tag}-{index}"
            mirror.mkdir(parents=True, exist_ok=True)
            for entry in Path(folder).iterdir():
                if entry.name not in hidden and not (mirror / entry.name).exists():
                    (mirror / entry.name).symlink_to(entry)
            folder = str(mirror)
        folders.append(folder)
    return os.pathsep.join(folders)


def found_only_on_the_path():
    """Chief of Staff, run in this process against stand-ins (the UI scripts, scenes, benchmarks,
    the differential and downgrade sides), finds agents on the PATH only, as conftest keeps it
    for every test (agents_found_only_on_the_path): where installers put them (Homebrew's
    /opt/homebrew/bin, ~/.local/bin, nvm's…) is where this computer's own CLIs are, never looked
    in, and choosing among an agent's installs, which runs each one's --version, never runs. A
    round about that search puts its own folders in agentsetup.known_dirs, and these back after
    it. An earlier release (a side of the differential or the downgrade) without them is left
    as it is."""
    try:
        from chiefofstaff import agentsetup
    except ImportError:
        return

    async def chooses_nothing(*_args) -> dict:
        return {}

    if hasattr(agentsetup, "known_dirs"):
        agentsetup.known_dirs = list
    if hasattr(agentsetup, "choose_installs"):
        agentsetup.choose_installs = chooses_nothing
