"""Live: new work moves to the next agent before a plan's limit, on Chief of Staff run as the
owner runs it, with stand-ins (tests/fake_codex.py, tests/fake_claude.py): no account, no model
call, no Copilot. Codex (the Router's agent and new workers') says its 5-hour limit is 92% used,
resetting in an hour; Claude Code says nothing of its plan.

  U1  past the point (90%): a new worker starts on Claude Code, saying why; Home says it once
      ("Codex is at 92% of its 5-hour limit until …; new work goes to Claude"); the Router stays
      on Codex (running work is not moved); Usage's plans say Codex is past it, new work going to
      Claude, and that Claude gives no figures (it moves on only at its limit)
  U2  the next new worker: on Claude Code again, nothing said again on Home
  U3  work named for Codex: started there, however much of it is used
  U4  Only at the limit (Settings → Agents & models): new work starts on Codex again

Each scenario passes or fails on its own; the exit code says whether all passed. The owner's
files are recorded before and checked after (scripts/owner_files.py). Ports: LIVE_USAGE_PORT
(23720) and the one after it. Its folders are made by `tempfile` (TMPDIR, or LIVE_USAGE_ROOT).

    nice -n 15 uv run --extra dev --extra claude python scripts/live_usage.py [U1 U3 …]
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(1, str(Path(__file__).parent.parent / "tests"))
import live_agents as la
import live_e2e
from agent_paths import without_agents
from live_e2e import App, log

from chiefofstaff import agents
from chiefofstaff.store import Store

PORT = int(os.environ.get("LIVE_USAGE_PORT", "23720"))
OWNER_FILES = Path(__file__).parent / "owner_files.py"
STANDINS = Path(__file__).parent.parent / "tests"
RESETS = int(time.time()) + 3600
NEAR = f"Codex is at 92% of its 5-hour limit until {agents.reset_words(RESETS)}"


def stand_ins(root: Path) -> dict:
    """Codex and Claude Code as the tests' stand-ins on a PATH with no agent of the owner's (no
    Copilot), each with a home of its own, and the environment they read."""
    bin_dir = root / "agents"
    (bin_dir / "stand-in").mkdir(parents=True)
    codex = bin_dir / "codex"
    codex.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STANDINS / "fake_codex.py"}" "$@"\n')
    script = bin_dir / "stand-in" / "claude"  # (Named claude: its command line reads as Claude's.)
    script.symlink_to(STANDINS / "fake_claude.py")
    claude = bin_dir / "claude"
    claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    for command in (codex, claude):
        command.chmod(0o755)
    home = root / "home"
    (home / ".codex").mkdir(parents=True)
    config = root / "claude-config"
    config.mkdir()
    (config / ".claude.json").write_text("{}\n")
    hidden = frozenset({"copilot", "claude", "codex"})
    path = without_agents(os.environ.get("PATH", ""), root / "path", hidden)
    return {
        "PATH": f"{bin_dir}{os.pathsep}{path}",
        "HOME": str(home),
        "FAKE_CODEX_HOME": str(root / "codex-home"),
        "FAKE_CODEX_LIMITS": json.dumps({"used": 92, "resets_at": RESETS}),
        "FAKE_CLAUDE_HOME": str(root / "claude-home"),
        "CLAUDE_CONFIG_DIR": str(config),
        "CHIEFOFSTAFF_MIN_FREE_MEMORY": "0",
        "CHIEFOFSTAFF_UPDATE_CHECK": "0",
    }


def agents_chosen(data: Path):
    """Codex and Claude Code on, Copilot off (not installed here): a start that is not a first
    one, everything on Codex."""
    data.mkdir(parents=True, exist_ok=True)
    store = Store(data)
    for name in ("codex", "claude"):
        agents.configure(store, name, enabled=True)
    config = agents.stored(store) | {"copilot": {"enabled": False}}
    store.set(agents.CONFIG, json.dumps(config, sort_keys=True))
    store.close()


def spawn(title: str, agent: str = "") -> str:
    """What the Router on the stand-in Codex is told: start a worker (on `agent` when named)."""
    arguments = {"title": title, "instructions": "Reply with just: done", "why_new": "live"}
    if agent:
        arguments["agent"] = agent
    return f"Call the spawn_worker tool with arguments {json.dumps(arguments)}"


async def started(ctx, title: str, agent: str = "") -> tuple[str, dict]:
    worker = await la.delegate(ctx, spawn(title, agent), new=True)
    await la.until(f"{title} ends", lambda: la.idle(ctx, worker), 120)
    return worker, await la.session(ctx, worker)


async def home_said(ctx, router: str) -> list[str]:
    return [line for line in await la.notices(ctx, router) if line.startswith(NEAR)]


async def plans(ctx) -> dict:
    return {row["name"]: row for row in (await ctx.app.get("/api/usage/plans"))["agents"]}


async def u1_past_the_point(ctx):
    router = (await la.state(ctx))["router_id"]
    assert (await la.session(ctx, router))["agent"] == "codex", "the Router on Codex"
    worker, view = await started(ctx, "Count the rows")
    assert view["agent"] == "claude", view["agent"]
    said = await la.notices(ctx, worker)
    assert said and said[0] == f"Started on Claude: {NEAR}", said
    assert await home_said(ctx, router) == [f"{NEAR}; new work goes to Claude."]
    assert (await la.session(ctx, router))["agent"] == "codex", "running work is not moved"
    found = await plans(ctx)
    codex, claude = found["codex"], found["claude"]
    assert codex["near"] and codex["moves_to"] == "Claude", codex
    assert {"label": "5-hour limit", "used": 92, "resets_at": RESETS} in codex["usage"], codex
    assert claude["usage"] is None and not claude["near"], claude
    log("U1: past 90%: new work on Claude, said once on Home, the Router stays on Codex")


async def u2_said_once(ctx):
    router = (await la.state(ctx))["router_id"]
    _, view = await started(ctx, "Sum the totals")
    assert view["agent"] == "claude", view["agent"]
    assert len(await home_said(ctx, router)) == 1, "said once"
    log("U2: the next new worker on Claude too; Home says nothing again")


async def u3_named_stays(ctx):
    worker, view = await started(ctx, "Check the header", agent="codex")
    assert view["agent"] == "codex", view["agent"]
    assert not [line for line in await la.notices(ctx, worker) if NEAR in line]
    log("U3: work named for Codex starts there, however much is used")


async def u4_only_at_the_limit(ctx):
    current = (await la.state(ctx))["work"]
    assert current["failover_at"] == 90, current
    await la.settings(ctx, agents={agents.FAILOVER_AT: 0})
    assert (await la.state(ctx))["work"]["failover_at"] == 0
    _, view = await started(ctx, "List the files")
    assert view["agent"] == "codex", view["agent"]
    assert not (await plans(ctx))["codex"]["near"]
    log("U4: Only at the limit: new work on Codex again")


SCENARIOS = [u1_past_the_point, u2_said_once, u3_named_stays, u4_only_at_the_limit]


def owner_files(action: str, record: Path) -> str:
    done = subprocess.run(
        [sys.executable, str(OWNER_FILES), action, str(record)], capture_output=True, text=True
    )
    if done.returncode:
        raise AssertionError(f"the owner's files: {done.stdout.strip()} {done.stderr.strip()}")
    return done.stdout.strip()


async def main() -> int:
    wanted = {arg.upper() for arg in sys.argv[1:]}
    live_e2e.PORT, live_e2e.SLACK_PORT = PORT, PORT + 1
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    parent = os.environ.get("LIVE_USAGE_ROOT") or None
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="cos-usage-", dir=parent)).resolve()
    record = root / "owner-files.json"
    owner_files("record", record)
    data = live_e2e.data_dir(root)
    agents_chosen(data)
    app = App(data, root / "log", stand_ins(root), agents=True)
    await app.start()
    ctx = la.Ctx("U", app, root, root / "home", root, {})
    results = []
    try:
        await la.settings(ctx, mac_notifications=False, digest_time="", worker_yolo=True)
        await la.until("Chief of Staff ready", lambda: _ready(ctx), 120)
        for scenario in SCENARIOS:
            name = re.match(r"u\d+", scenario.__name__).group().upper()  # type: ignore[union-attr]
            if wanted and name not in wanted:
                continue
            log(f"=== {name} {scenario.__name__}")
            began = time.monotonic()
            try:
                await scenario(ctx)
                results.append((name, True, time.monotonic() - began, ""))
            except Exception as exc:
                log(f"{name} FAILED: {exc!r}")
                await la.dump(ctx)
                results.append((name, False, time.monotonic() - began, repr(exc)[:300]))
    finally:
        await app.stop()
    owner_files("check", record)
    log(f"the owner's files: unchanged ({root})")
    print("\nSummary")
    for name, passed, took, why in results:
        print(f"  {name:4} {'PASS' if passed else 'FAIL'} {took:6.0f}s {why}")
    return 0 if results and all(passed for _, passed, _, _ in results) else 1


async def _ready(ctx) -> bool:
    found = await la.state(ctx)
    return found["runtime"]["state"] == "ready" and bool(found.get("router_id"))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
