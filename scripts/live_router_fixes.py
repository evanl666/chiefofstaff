"""Live: the Router's launch fixes (0.1.65 bug bash D1, D4, D6, WK14) on real Copilot (the Router
and Copilot's workers); Codex is the stand-in CLI (tests/fake_codex.py) on a PATH this run
controls, with a HOME, COPILOT_HOME and CODEX_HOME of its own: no real Codex runs, nothing of the
owner's home is read or written.

R1  @codex on one message, then another with no pick sent a moment later, while the Router is
    still on the first (D1): the first's work runs on Codex, the second's does not
R2  The other way round: a message with no pick, then @codex on one sent a moment later: the
    second's work runs on Codex (its pick is not lost)
R3  Stop on the Router's own long answer, then Focus wakes it (D4): what was stopped is not
    answered on that turn, nor on the next
R4  Right after a restart, two messages a second apart, twice (D6): the Router's conversation has
    each once, and its replies name no ref of the owner's messages
R5  "Have a worker check back tomorrow at 9:15" (WK14): not refused; a worker sets a check-back
    for then
R6  @codex on a request the Router asks about first ("which test?"): the work for the owner's
    answer runs on Codex (the pick is the conversation's, not only its first message's)

Signs in to Copilot with COPILOT_GITHUB_TOKEN, else the gh CLI's token. Uses about 18 premium
requests (the Router: LIVE_ROUTER_MODEL, else LIVE_COPILOT_MODEL, else claude-sonnet-5.5) and
takes about 15 minutes. Ports: Chief of Staff on LIVE_ROUTER_PORT (21430), its stand-in Slack on
the next one. Its folders are made by `tempfile` (LIVE_ROUTER_ROOT to keep them elsewhere); kept
for a look when a scenario fails.

    uv run python scripts/live_router_fixes.py [R1 R2 …]
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(1, str(ROOT / "tests"))
import live_e2e  # noqa: E402

live_e2e.PORT = int(os.environ.get("LIVE_ROUTER_PORT", "21430"))
live_e2e.SLACK_PORT = live_e2e.PORT + 1
live_e2e.BASE = f"http://127.0.0.1:{live_e2e.PORT}"
from agent_paths import without_agents  # noqa: E402
from fake_slack_mcp import Workspace, serve_in_thread  # noqa: E402
from live_e2e import SLACK_TOKEN, App, cleanup, git, log, transcript, wait_for  # noqa: E402

from chiefofstaff.backend import FALLBACK_CLI  # noqa: E402

MODEL = os.environ.get(
    "LIVE_ROUTER_MODEL", os.environ.get("LIVE_COPILOT_MODEL", "claude-sonnet-5.5")
)
SDK_CACHE = Path.home() / "Library" / "Caches" / "github-copilot-sdk" / "cli"
# An owner's message ref, as the Router could write it for them.
REF = re.compile(r"\bo[0-9a-f]{6}\b")


def write(path: Path, text: str, mode: int = 0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def repo(path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        write(path / name, text)
    git(path, "init", "-q", "-b", "main")
    git(path, "add", ".")
    git(path, "-c", "user.email=p@test", "-c", "user.name=p", "commit", "-qm", "init")
    return path


def environment(root: Path) -> dict[str, str]:
    """This run's own: the stand-in `codex` on the PATH (the owner's agents off it), signed in; a
    home, Copilot home and Codex homes of its own."""
    folder = root / "stand-ins"
    script = ROOT / "tests" / "fake_codex.py"
    write(folder / "codex", f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', 0o755)
    for name in ("home", "copilot-home", "codex-home", "fake-codex-home", "tmp"):
        (root / name).mkdir(parents=True)
    path = f"{folder}{os.pathsep}{without_agents(os.environ.get('PATH', ''), root / 'path')}"
    env = {
        "PATH": path,
        "HOME": str(root / "home"),
        "TMPDIR": str(root / "tmp"),
        "COPILOT_HOME": str(root / "copilot-home"),
        "CODEX_HOME": str(root / "codex-home"),
        "FAKE_CODEX_HOME": str(root / "fake-codex-home"),
        "CHIEFOFSTAFF_MIN_FREE_MEMORY": "0",
    }
    if (runtime := SDK_CACHE / FALLBACK_CLI).is_dir():
        env["COPILOT_CLI_EXTRACT_DIR"] = str(runtime)
    return env


async def stopped(app: App):
    """Chief of Staff stopped; on a loaded machine its stop can outlast App.stop's wait: then its
    process is ended, so the port is free for the next start."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        await app.stop()
    if app.process and app.process.poll() is None:
        app.process.kill()
        await asyncio.to_thread(app.process.wait, 30)


class Run:
    def __init__(self, app: App, root: Path, projects: dict[str, Path]):
        self.app = app
        self.root = root
        self.projects = projects

    async def state(self) -> dict:
        return await self.app.get("/api/state")

    async def router(self) -> str:
        return (await self.state())["router_id"]

    async def messages(self, session_id: str, after: int = 0) -> list[dict]:
        return await self.app.get(f"/api/sessions/{session_id}/messages?after={after}")

    async def mark(self) -> int:
        return max((m["id"] for m in await self.messages(await self.router())), default=0)

    async def say(self, text: str, agent: str = "") -> dict:
        body = {"text": text, **({"agent": agent} if agent else {})}
        return await self.app.post(f"/api/sessions/{await self.router()}/messages", body)

    async def idle(self, what: str, timeout: float = 300):
        """The Router's turn over, and a few seconds more of it (a queued message goes on)."""
        router = await self.router()

        async def resting():
            row = await self.app.get(f"/api/sessions/{router}")
            return row["status"] != "working"

        for _ in range(2):
            await asyncio.sleep(5)
            await wait_for(what, resting, timeout, self.app)

    async def workers_given(self, words: str) -> list[dict]:
        """The workers whose messages hold these words (the Router passed them on)."""
        found = []
        for row in (await self.state())["sessions"]:
            if row["role"] != "worker":
                continue
            given = await self.messages(row["id"])
            if any(words in m["text"] for m in given):
                found.append(await self.app.get(f"/api/sessions/{row['id']}"))
        return found

    def conversation(self) -> list[dict]:
        """Every user message the run's Copilot sessions received, from their logs."""
        found = []
        for log_file in (self.root / "copilot-home" / "session-state").glob("*/events.jsonl"):
            for line in log_file.read_text(errors="replace").splitlines():
                with contextlib.suppress(ValueError):
                    event = json.loads(line)
                    if event.get("type") == "user.message":
                        found.append(event)
        return found


async def given_to(run: Run, words: str, timeout: float = 600) -> dict:
    async def given():
        found = await run.workers_given(words)
        return found[0] if found else None

    return await wait_for(f"a worker given {words!r}", given, timeout, run.app)


async def r1_pick_is_its_own(run: Run):
    await run.say(
        "In notes-site, pass this to the worker word for word: Report done: R1 notes-site has 2 "
        "markdown files.",
        agent="codex",
    )
    await asyncio.sleep(1.5)
    await run.say(
        "Separately, in acme-api, list the files under app/ and tell me how many there are. "
        "Have the worker say the count as: R1 app files: <count>."
    )
    first = await given_to(run, "R1 notes-site has 2 markdown files")
    second = await given_to(run, "app/")
    assert first.get("agent") == "codex", f"the @codex message's work on {first.get('agent')!r}"
    assert (second.get("agent") or "copilot") != "codex", "the next message's work not on Codex"
    log(f"R1: @codex's on Codex, the next one's on {second.get('agent') or 'copilot'}")
    await run.idle("the Router done with R1")


async def r2_pick_mid_turn_kept(run: Run):
    await run.say("How many workers are open right now? Answer yourself, in one line.")
    await asyncio.sleep(1.5)
    await run.say(
        "In notes-site, pass this to the worker word for word: Report done: R2 picked Codex.",
        agent="codex",
    )
    worker = await given_to(run, "R2 picked Codex")
    assert worker.get("agent") == "codex", f"the @codex message's work on {worker.get('agent')!r}"
    log("R2: @codex on a message sent mid-turn: its work on Codex")
    await run.idle("the Router done with R2")


async def r3_stop_sticks(run: Run):
    router = await run.router()
    mark = await run.mark()
    await run.say(
        "Explain in about 600 words how git worktrees work. Answer it yourself, no worker."
    )

    async def thinking():
        return (await run.app.get(f"/api/sessions/{router}"))["status"] == "working"

    await wait_for("the Router at work on it", thinking, 60, run.app)
    await asyncio.sleep(4)
    await run.app.post(f"/api/sessions/{router}/stop")
    stopped = [m for m in await run.messages(router, mark) if m["text"] == "Stopped by you."]
    assert stopped, transcript(await run.messages(router, mark))
    await run.idle("the Router stopped")
    after = stopped[-1]["id"]
    await run.app.post("/api/focus", {"minutes": 30})
    await run.idle("the Router's turn on Focus")
    await run.app.post("/api/focus", {"minutes": 0})
    await run.idle("the Router's turn on Focus ending")
    said = [m for m in await run.messages(router, after) if m["kind"] in {"assistant", "update"}]
    words = sum(len(m["text"].split()) for m in said)
    assert words < 120 and not any("git worktree add" in m["text"] for m in said), (
        f"answered after Stop ({words} words):\n{transcript(said)}"
    )
    log(f"R3: after Stop, two turns said {words} words, not the answer")


async def r4_once_after_restart(run: Run):
    router = await run.router()
    for round_ in (1, 2):
        await stopped(run.app)
        await run.app.start()
        mark = await run.mark()
        await run.say(f"R4.{round_}: reply with just the word ALPHA.")
        await asyncio.sleep(1)
        await run.say(f"R4.{round_}: and now reply with just the word BETA.")
        await run.idle(f"the Router done with R4.{round_}", 420)
        await asyncio.sleep(30)  # Longer than a resend would take (ECHO_CHECK and its look).
        mine = [m for m in await run.messages(router, mark) if m["kind"] == "owner"]
        refs = [m["meta"]["ref"] for m in mine if m["meta"].get("ref")]
        assert len(refs) == 2, transcript(mine)
        received = run.conversation()
        for ref in refs:
            count = sum(
                f'ref="{ref}"' in (e.get("data") or {}).get("content", "") for e in received
            )
            assert count == 1, f"{ref} reached the Router {count} times"
        said = [m for m in await run.messages(router, mark) if m["kind"] in {"assistant", "update"}]
        assert not any(REF.search(m["text"]) and any(r in m["text"] for r in refs) for m in said), (
            transcript(said)
        )
        log(f"R4.{round_}: after a restart, each message reached the Router once")


async def r5_check_back(run: Run):
    router = await run.router()
    mark = await run.mark()
    before = {task["id"] for task in (await run.state())["tasks"]}
    await run.say(
        "Our nightly import job for the shop repo runs tonight and may drop the ORDERS list from "
        "api/orders.py. Have a worker check back tomorrow at 9:15 AM (set a check-back for then) "
        "to see whether shop's api/orders.py still has the ORDERS list."
    )

    async def set_up():
        for task in (await run.state())["tasks"]:
            if task["id"] not in before and (task.get("check_back") or {}).get("at"):
                return task
        return None

    task = await wait_for("a worker's check-back for tomorrow", set_up, 600, run.app)
    at = datetime.fromisoformat(task["check_back"]["at"]).astimezone()
    tomorrow = (datetime.now().astimezone() + timedelta(days=1)).date()
    assert at.date() == tomorrow and (9, 0) <= (at.hour, at.minute) <= (9, 30), at
    said = " ".join(
        m["text"] for m in await run.messages(router, mark) if m["kind"] in {"assistant", "update"}
    ).lower()
    assert "can't schedule" not in said and "don't wake" not in said, said
    log(f"R5: not refused; its worker checks back {at:%a %H:%M}")


async def r6_answer_keeps_pick(run: Run):
    router = await run.router()
    mark = await run.mark()
    await run.say(
        "In billing, fix the flaky test. Before you start anything, ask me which one, test_a or "
        "test_b, and wait for my answer.",
        agent="codex",
    )

    async def asked():
        said = await run.messages(router, mark)
        return [m for m in said if m["kind"] in {"assistant", "update"} and "?" in m["text"]]

    await wait_for("the Router asks which test", asked, 180, run.app)
    await run.idle("the Router's question asked")
    await run.say("test_b. Pass this to the worker word for word: Report done: R6 fixed test_b.")
    worker = await given_to(run, "R6 fixed test_b")
    assert worker.get("agent") == "codex", f"the answer's work on {worker.get('agent')!r}"
    log("R6: the answer to the Router's question: its work on Codex, as picked")
    await run.idle("the Router done with R6")


SCENARIOS = [
    r1_pick_is_its_own,
    r2_pick_mid_turn_kept,
    r3_stop_sticks,
    r4_once_after_restart,
    r5_check_back,
    r6_answer_keeps_pick,
]


def label(scenario) -> str:
    return scenario.__name__.split("_", 1)[0].upper()


async def main() -> int:
    wanted = {name.upper() for name in sys.argv[1:]}
    token = (
        os.environ.get("COPILOT_GITHUB_TOKEN")
        or subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    parent = os.environ.get("LIVE_ROUTER_ROOT") or None
    root = Path(tempfile.mkdtemp(prefix="cos-router-", dir=parent)).resolve()
    env = environment(root) | {"COPILOT_GITHUB_TOKEN": token}
    work = root / "home" / "workspace"
    projects = {
        "notes-site": repo(work / "notes-site", {"README.md": "Notes.\n", "guide.md": "Guide.\n"}),
        "acme-api": repo(
            work / "acme-api",
            {f"app/{name}.py": f"# {name}\n" for name in ("main", "routes", "models")}
            | {"README.md": "API.\n"},
        ),
        "shop": repo(work / "shop", {"api/orders.py": 'ORDERS = ["a", "b"]\n'}),
        "billing": repo(
            work / "billing",
            {f"tests/test_{name}.py": f"def test_{name}():\n    assert True\n" for name in "ab"},
        ),
    }
    os.environ["COPILOT_HOME"] = env["COPILOT_HOME"]  # (cleanup's, as Chief of Staff's.)
    os.environ["COPILOT_GITHUB_TOKEN"] = token
    serve_in_thread(Workspace(), SLACK_TOKEN, live_e2e.SLACK_PORT)
    app = App(live_e2e.data_dir(root), root / "log", env, agents=True)
    await app.start()
    run = Run(app, root, projects)
    results: list[tuple[str, bool, float, str]] = []
    try:
        await app.post("/api/settings", {
            **(await run.state())["settings"],
            "agents": {"codex": {"enabled": True}},
            "projects": [str(path) for path in projects.values()], "model": MODEL,
            "max_workers": 4, "worker_yolo": True, "mac_notifications": False,
            "digest_time": "",
        })  # fmt: skip
        for scenario in SCENARIOS:
            name = label(scenario)
            if wanted and name not in wanted:
                continue
            log(f"=== {name} {scenario.__name__}")
            began = time.monotonic()
            try:
                await scenario(run)
                results.append((name, True, time.monotonic() - began, ""))
            except Exception as exc:
                log(f"{name} FAILED: {exc!r}")
                with contextlib.suppress(Exception):
                    router = await run.router()
                    print(transcript(await run.messages(router))[-4000:])
                results.append((name, False, time.monotonic() - began, repr(exc)[:300]))
                if not (app.process and app.process.poll() is None):
                    await app.start()
    finally:
        await stopped(app)
        with contextlib.suppress(Exception):
            await cleanup(live_e2e.data_dir(root))
        if results and all(ok for _, ok, _, _ in results):
            shutil.rmtree(root, ignore_errors=True)
        else:
            log(f"kept for a look: {root}")
    print("\n================ LIVE ROUTER FIXES ================")
    for name, ok, seconds, error in results:
        print(f"{name:3} {'pass' if ok else 'FAIL'} {seconds:5.0f}s {error}")
    passed = sum(ok for _, ok, _, _ in results)
    print(f"{passed}/{len(results)} scenarios passed")
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
