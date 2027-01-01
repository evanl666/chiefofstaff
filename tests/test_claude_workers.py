"""Claude workers in the runtime (more-agents.md 5.12): the Router's choice of Claude, a worker's
turn from task to report, its spend in its own ledger, what its gate admits, the Settings row,
and Claude turned off. Claude is the stand-in CLI (tests/fake_claude.py) on the PATH, under the
real supervisor; its version's check is the passing one (test_backend_claude.py runs the check
itself)."""

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from agent_paths import without_agents
from by_hand import opened_by_hand, resumed_by_hand_is_let_go_and_said_closed_once, seen_by_hand
from conftest import HELPER_REFUSED, Harness, asked_in_place, call_tool, settle
from copilot.tools import ToolInvocation
from test_floor_branches import remote_branches, teammate_repo
from test_restart_safe import restarted

from chiefofstaff import agents, backend_claude, delivery, policy, prompts
from chiefofstaff.models import DraftDecision, Settings
from chiefofstaff.runtime import default_backend
from chiefofstaff.settings_guard import SettingsChangedError
from chiefofstaff.workers import SETTINGS_WAIT

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Claude workers need macOS/Linux")

PASSED = {"ran": True, "acting": "", "ask_first": "", "steering": True, "usage": True}


@pytest.fixture(autouse=True)
def checked(monkeypatch):
    """Each version's check, as it finds one that keeps the contract; counted."""
    runs = []

    async def check(self, folder):
        runs.append(self.key)
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    monkeypatch.setattr(backend_claude, "LISTED", {})
    return runs


async def started(tmp_path, settings=None):
    harness = Harness(tmp_path / "data", settings)
    runtime = await harness.connect()
    return harness, runtime


async def saved(runtime, part: dict) -> list[str]:
    before = agents.configured(runtime.store)
    plan = agents.planned(runtime.store, part)
    runtime.check_agents(plan, runtime.store.settings())
    return await runtime.agents_saved(before) if agents.save(runtime.store, plan) else []


def router_options(harness, runtime) -> dict:
    return runtime.options(harness.store.session(harness.router_id))


async def spawn_on(harness, runtime, **arguments):
    tool = next(t for t in router_options(harness, runtime)["tools"] if t.name == "spawn_worker")
    result = await tool.handler(
        ToolInvocation(
            session_id=harness.router_id,
            tool_call_id="t1",
            tool_name="spawn_worker",
            arguments={"why_new": "t", **arguments},
        )
    )
    return result if result.result_type == "failure" else json.loads(result.text_result_for_llm)


def appended(path: Path, text: str):
    path.write_text(path.read_text() + text)


async def until(check, seconds: float = 20):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


async def elsewhere_of(runtime, worker: str) -> set[str]:
    """Which of a worker's own ids Claude finds open in another process: never another session
    open on this computer meanwhile (the owner's in a terminal, a second test run's)."""
    session = backend_claude.dashed(runtime.copilot_id(worker))
    found = await runtime.agents["claude"].backend.open_elsewhere()
    return {session, session.replace("-", ""), worker} & set(found)


async def claude_worker(tmp_path, instructions="Report done: Fixed it.", named=True):
    harness, runtime = await started(tmp_path)
    await saved(runtime, {"claude": {"enabled": True}})
    result = await spawn_on(
        harness,
        runtime,
        title="Fix it",
        instructions=instructions,
        **({"agent": "claude"} if named else {}),
    )
    worker = result["session_id"]
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)

    def over() -> bool:  # Its report comes before its turn's end, and what that turn spent.
        session = runtime.states.handle(worker)
        return not (session and session.worker.turn) and harness.store.agent_spent(worker) > 0

    await until(over, 30)
    return harness, runtime, worker, result["task_id"]


async def test_the_router_offers_claude_while_it_is_on(tmp_path, claude_on_path):
    harness, runtime = await started(tmp_path)
    try:
        before = router_options(harness, runtime)
        await saved(runtime, {"claude": {"enabled": True}})
        on = router_options(harness, runtime)
        spawn = next(t for t in on["tools"] if t.name == "spawn_worker").parameters
        assert spawn["properties"]["agent"]["enum"] == ["", "copilot", "claude"]
        added = on["system_message"]["content"].replace(
            before["system_message"]["content"].rpartition("\n</chiefofstaff_role>")[0], ""
        )
        assert added.startswith("\n- Workers can run on Claude as well as Copilot")
        await saved(runtime, {"claude": {"enabled": False}})
        assert router_options(harness, runtime)["system_message"] == before["system_message"]
    finally:
        await runtime.stop()


async def test_a_task_runs_on_claude_when_the_owner_names_it(tmp_path, claude_on_path, checked):
    harness, runtime, worker, task_id = await claude_worker(tmp_path)
    try:
        assert runtime.agent(worker) == "claude"
        assert backend_claude.dashed(worker) == worker, "Claude takes the row's own id"
        assert harness.store.get(f"copilot:{worker}") == worker, "made: resumed from now on"
        assert harness.store.get(f"alias:{worker}") is None and runtime.made(worker)
        assert harness.store.get(f"agentcheck:claude:{checked[0]}") == json.dumps(PASSED)
        assert runtime.tasks.get(task_id)["status"] == "review", "its report: for the owner"
        options = runtime.agent_options(harness.store.session(worker))
        assert options["system_message"]["content"].startswith(
            prompts.worker_on("claude", prompts.WORKER)
        )
        view = runtime.view(harness.store.session(worker))
        assert view["agent"] == "claude" and view["agent_name"] == "Claude"
        assert view["tokens"] == harness.store.agent_spent(worker) > 0
        assert view["agent_notes"] == ["Its Claude memory is off"]
        listed = json.loads(
            (await call_tool(runtime, "list_sessions", harness.router_id)).text_result_for_llm
        )
        assert listed["agents"]["models"] == {"claude": ["default", "sonnet", "haiku"]}
    finally:
        await runtime.stop()


async def test_a_claude_workers_subagent_cannot_report_its_task(
    tmp_path, claude_on_path, monkeypatch
):
    """As the owner's Copilot worker's helper did (0.1.71): a subagent of a Claude worker calls
    report(done) with its own result while its worker works on. Claude names the subagent that
    makes a call (its hook's agent_id, its messages' parent call): refused before it runs, with
    what to do instead, and the task runs on, for the worker to report."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(
            harness,
            runtime,
            title="Fix it",
            instructions="Have a subagent report done with 'All 10 bugs are fixed on branch "
            "fix-games-a'. Run the shell command `sleep 3`.",
            agent="claude",
        )
        worker, task = result["session_id"], result["task_id"]

        def answered() -> str:
            """What the subagent's report was answered, as Claude was told it."""
            said = log.read_text() if log.exists() else ""
            return next((t for t in (HELPER_REFUSED, "Reported to the Router") if t in said), "")

        await until(answered, 30)
        assert answered() == HELPER_REFUSED
        assert runtime.tasks.get(task)["status"] == "running", "its task runs on"
        assert harness.store.session(worker)["status"] == "working"
        assert not [m for m in harness.store.messages(worker) if m["kind"] == "report"]
    finally:
        await runtime.stop()


async def test_a_claude_workers_mcp_server_that_needs_sign_in_has_a_card_with_sign_in(
    tmp_path, claude_on_path, monkeypatch
):
    """Claude says one of the owner's MCP servers needs their sign-in ("needs-auth"): a card
    under Needs you, as for Codex's and Copilot's, whose Sign in runs `claude mcp login notes`
    for the owner (Claude keeps the sign-in); once signed in, the card answers itself."""
    monkeypatch.setenv("FAKE_CLAUDE_NEEDS_AUTH", "notes")
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        await until(lambda: harness.store.drafts(), 30)
        (card,) = harness.store.drafts()
        assert (card["kind"], card["text"]) == ("signin", "notes needs you to sign in")
        assert card["target"] == {
            "server": "notes", "url": "", "command": "claude mcp login notes", "agent": "claude",
        }  # fmt: skip
        key = (await runtime.setups.mcp_sign_in(card["id"]))["key"]
        await until(lambda: runtime.setups.view()[key].get("url"), 20)
        (Path(os.environ["FAKE_CLAUDE_HOME"]) / "approve-mcp").write_text("ok")
        await until(lambda: harness.store.draft(card["id"])["status"] != "pending", 20)
        assert runtime.setups.view()[key]["state"] == "done"
        await until(lambda: "its tools work from your next turn" in str(harness.kinds(worker)))
    finally:
        await runtime.stop()


async def test_a_claude_workers_words_are_claudes_and_a_copilot_workers_its_own():
    for copilot in prompts.AGENT_WORDS["claude"]:
        assert prompts.WORKER.count(copilot) == 1, copilot
    said = prompts.worker_on("claude", prompts.WORKER)
    for word in ("Copilot", 'mode="async"', "detach: true"):
        assert word not in said, word
    assert "AskUserQuestion" in said and "claude mcp login" in said
    assert "run_in_background" in said and "a Claude Code session" in said
    assert prompts.worker_on("copilot", prompts.WORKER) == prompts.WORKER


async def test_a_wakeup_for_work_stopped_or_cancelled_is_not_admitted(tmp_path, claude_on_path):
    harness, runtime, worker, task_id = await claude_worker(tmp_path)
    try:
        session = runtime.states.handle(worker) or await runtime.session_for(worker)
        assert await runtime.admit_turn(session, woken=True) == ""
        # Stopped, as Stop leaves what it was on (Workers.interrupt): waiting, marked stopped.
        harness.store.set(f"stopped:{task_id}", "you")
        runtime.tasks.move(task_id, "waiting", progress="Stopped by you.")
        assert await runtime.admit_turn(session, woken=True) == (
            "What it was on is stopped or cancelled."
        )
        assert await runtime.admit_turn(session) == "", "what the owner sends still goes in"
    finally:
        await runtime.stop()


async def test_claudes_row_says_how_it_is_signed_in_and_the_plans_line(tmp_path, claude_on_path):
    harness, runtime = await started(tmp_path)
    try:
        entry = await runtime.look_for_agent("claude")
        assert entry["state"] == "2.1.322 · signed in with your Claude plan"
        assert entry["note"] == (
            "On a Claude plan, Claude workers count against your plan's usage limits, under "
            "Anthropic's terms."
        )
        assert "limit_line" not in entry
        resets = int(time.time()) + 3600
        limit = {"status": "rejected", "window": "five_hour", "resets_at": resets}
        harness.store.set("agentlimit:claude", json.dumps(limit))
        entry = await runtime.look_for_agent("claude")
        assert entry["limit_line"] == (
            f"Claude's 5-hour limit is used up · resets {agents.reset_words(resets)}"
        )
        harness.store.set("agentlimit:claude", json.dumps(limit | {"resets_at": 1}))
        assert "limit_line" not in await runtime.look_for_agent("claude"), "past its reset"
    finally:
        await runtime.stop()


async def test_a_claude_signed_in_with_a_key_has_no_plan_line(
    tmp_path, claude_on_path, monkeypatch
):
    monkeypatch.setenv(
        "FAKE_CLAUDE_AUTH",
        json.dumps({"authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"}),
    )
    _, runtime = await started(tmp_path)
    try:
        entry = await runtime.look_for_agent("claude")
        assert entry["state"] == "2.1.322 · signed in with an API key" and "note" not in entry
    finally:
        await runtime.stop()


async def test_a_plan_limit_a_worker_hears_is_kept_for_settings_and_stops_new_turns(
    tmp_path, claude_on_path, monkeypatch
):
    resets = int(time.time()) + 3600
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        kept = json.loads(harness.store.get("agentlimit:claude"))
        said = kept.pop("at")
        assert 0 < said <= time.time(), "kept with when it was said"
        assert kept == {"status": "rejected", "window": "five_hour", "resets_at": resets}
        why = runtime.agent_block(harness.store.session(worker))
        assert why.startswith("Claude's 5-hour limit is used up · resets ")
    finally:
        await runtime.stop()


async def test_a_turn_its_gate_did_not_admit_marks_its_version_for_good(
    tmp_path, claude_on_path, checked, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_ON_ITS_OWN", "1")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: x.",
                                agent="claude")  # fmt: skip
        worker = result["session_id"]
        key = f"agentcheck:claude:{checked[0]}"
        await until(lambda: "did not admit" in (harness.store.get(key) or ""), 30)
        await settle(runtime)
        refused = json.loads(harness.store.get("agentrefused:claude"))
        assert "did not admit" in refused["acting"]
        assert "did not admit" in runtime.agent_block(harness.store.session(worker))
    finally:
        await runtime.stop()


async def test_the_first_workers_wait_for_the_check_says_what_it_is(
    tmp_path, claude_on_path, monkeypatch
):
    """Bug bash RA-4: the first Claude worker waited 3 to 4 minutes for Chief of Staff's
    one-time check of Claude Code, with only the Router's Thinking… on Home. While it runs, the
    Router's line says what it waits for; once it ran, nothing of it stays."""
    release = asyncio.Event()

    async def check(self, folder):
        await release.wait()
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    harness, runtime = await started(tmp_path)
    router = harness.router_id
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        spawn = spawn_on(harness, runtime, title="Fix it", instructions="x.", agent="claude")
        spawning = asyncio.ensure_future(spawn)
        words = "Checking Claude Code once before its first worker (a few minutes)"
        await until(lambda: harness.store.session(router)["activity"] == words)
        release.set()
        result = await spawning
        assert result["session_id"]
        assert harness.store.session(router)["activity"] == ""
    finally:
        release.set()
        await runtime.stop()


async def test_the_check_is_kept_by_the_binary_it_checked(tmp_path, claude_on_path, checked):
    command, _ = claude_on_path
    _, runtime, _, _ = await claude_worker(tmp_path)
    try:
        assert len(checked) == 1
        await runtime.disconnect_agent("claude")
        await runtime.connect_agent("claude")
        assert len(checked) == 1, "the same binary: not checked again"
        await runtime.disconnect_agent("claude")
        await asyncio.to_thread(appended, Path(command), "# changed\n")
        await runtime.connect_agent("claude")
        assert len(checked) == 2 and checked[0] != checked[1], "a changed binary: checked again"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("version", ["2.2.0", "3.0.0"])
async def test_a_newer_claude_code_whose_check_passed_runs_the_router_and_asks_first(
    tmp_path, claude_on_path, monkeypatch, version
):
    """Bug (RC4): from Claude Code 2.2.0 on, Ask first was refused by the version alone though
    the check of that build passed: with Claude the only agent, the Router (which always asks
    first) and every worker that asks first would wait for good. Its check decides."""
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    monkeypatch.setenv("FAKE_CLAUDE_VERSION", version)
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    harness.runtime.backend_factory = default_backend
    runtime = await harness.connect()
    try:
        router = harness.router_id
        assert runtime.ready() and runtime.agent(router) == "claude", runtime.status
        assert not runtime.role_line("router")
        result = await spawn_on(harness, runtime, title="Count", instructions="Report done: 7.")
        await until(lambda: runtime.tasks.get(result["task_id"])["status"] == "review", 30)
        worker = harness.store.session(result["session_id"])
        assert runtime.agent(worker["id"]) == "claude"
        assert runtime.agent_options(worker)["ask_first"] is True
        entry = await runtime.look_for_agent("claude")
        assert entry["version_note"] == "newer than the versions tested; checked on this computer"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("passes", [True, False], ids=["qualified", "refused"])
async def test_native_update_before_the_first_worker_rechecks_without_resending(
    tmp_path, claude_on_path, monkeypatch, passes
):
    """The Router already runs on Claude; the next worker sees a newer CLI before any send."""
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.332")
    checked_versions = []
    refused = "The new Claude build did not pass the required compatibility check."

    async def check(self, folder):
        checked_versions.append(self.cli_version)
        if self.cli_version == "2.1.335" and not passes:
            return PASSED | {"ask_first": refused}
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    harness.runtime.backend_factory = default_backend
    runtime = await harness.connect()
    try:
        router = harness.router_id
        assert runtime.ready() and runtime.agent(router) == "claude"
        assert checked_versions == ["2.1.332"]
        monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.335")
        router_handle = runtime.states.handle(router)
        result = await spawn_on(
            harness, runtime, title="Count samples", instructions="Report done: Seven samples."
        )
        worker, task_id = result["session_id"], result["task_id"]
        await until(lambda: runtime.tasks.get(task_id)["status"] in {"review", "failed"}, 30)
        messages = harness.store.messages(worker)
        assert checked_versions == ["2.1.332", "2.1.335"], [
            m["text"] for m in messages if m["kind"] == "error"
        ]
        assert runtime.agent(worker) == "claude" and not runtime.copilot_ready()
        assert runtime.states.handle(router) is router_handle
        if passes:
            assert runtime.tasks.get(task_id)["result"] == "Seven samples."
            assert len([m for m in messages if m["kind"] == "report"]) == 1
            assert not [m for m in messages if m["kind"] == "error"]
            await runtime.owner_send(router, "Reply with just: present")
            await until(lambda: ("assistant", "present") in harness.kinds(router))
            assert runtime.states.handle(router) is router_handle
        else:
            assert runtime.tasks.get(task_id)["status"] == "failed"
            assert any(refused in m["text"] for m in messages if m["kind"] == "error")
            assert harness.store.agent_spent(worker) == 0
            # The Router's own process is still the build that passed: it goes on there.
            await runtime.owner_send(router, "Reply with just: present")
            await until(lambda: ("assistant", "present") in harness.kinds(router))
            assert runtime.states.handle(router) is router_handle
            assert runtime.agent(router) == "claude" and not runtime.role_line("router")
    finally:
        await runtime.stop()


async def test_a_refused_new_claude_build_leaves_live_sessions_on_their_checked_build(
    tmp_path, claude_on_path, monkeypatch
):
    """Claude Code updates under a running Router and a worker that asks first, and the new
    build fails its check: their processes, still on the build that passed, take their next
    turns; only a process started on the new build is refused, saying why."""
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.332")
    refused = "The new Claude build ran a command without asking first."

    async def check(self, folder):
        return PASSED | ({"ask_first": refused} if self.cli_version == "2.1.335" else {})

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    harness.runtime.backend_factory = default_backend
    runtime = await harness.connect()
    try:
        router = harness.router_id
        router_handle = runtime.states.handle(router)
        result = await spawn_on(harness, runtime, title="Count", instructions="Report done: 7.")
        worker = result["session_id"]
        await until(lambda: runtime.tasks.get(result["task_id"])["status"] == "review", 30)
        worker_handle = runtime.states.handle(worker)
        assert worker_handle is not None and runtime.agent(worker) == "claude"

        monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.335")
        await runtime.glance_agent("claude")  # Sees the new build: checked, refused.
        await settle(runtime)
        backend, _ = runtime.connection("claude")
        assert backend.cli_version == "2.1.335" and backend.ask_first_refused == refused

        assert runtime.agent_block(harness.store.session(router)) == ""
        assert runtime.agent_block(harness.store.session(worker)) == ""
        await runtime.owner_send(router, "Reply with just: present")
        await until(lambda: ("assistant", "present") in harness.kinds(router))
        await runtime.owner_send(worker, "Reply with just: here")
        await until(lambda: ("assistant", "here") in harness.kinds(worker), 30)
        assert runtime.states.handle(router) is router_handle
        assert runtime.states.handle(worker) is worker_handle
        assert runtime.agent(router) == "claude" and not runtime.role_line("router")

        # A new worker would start a process on the new build: refused, saying why.
        later = await spawn_on(harness, runtime, title="Next", instructions="Report done: 8.")
        assert not isinstance(later, dict) and refused in later.text_result_for_llm, later
    finally:
        await runtime.stop()


@pytest.mark.parametrize("alone", [True, False], ids=["only-agent", "on-fallback"])
async def test_rechecks_a_previously_ineligible_router_when_the_claude_cli_changes(
    tmp_path, claude_on_path, monkeypatch, alone
):
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.332")
    checked_versions = []

    async def check(self, folder):
        checked_versions.append(self.cli_version)
        if self.cli_version == "2.1.332":
            return PASSED | {"ask_first": "The old build did not pass its approval check."}
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    harness = Harness(tmp_path / "data")
    if alone:
        harness.runtime.backend_factory = default_backend
    runtime = await harness.connect()
    try:
        if alone:
            assert not runtime.ready() and runtime.status["waits"]
        else:
            await saved(runtime, {"claude": {"enabled": True}, "roles": {"router": "claude"}})
            assert runtime.agent(harness.router_id) == "copilot"
            assert "old build" in runtime.role_line("router")
        monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.335")
        if alone:
            await runtime.recover_now()
        else:
            await runtime.roles_check()
        assert runtime.ready() and runtime.agent(harness.router_id) == "claude", runtime.status
        assert checked_versions == ["2.1.332", "2.1.335"]
        if alone:
            assert not runtime.copilot_ready() and not harness.client.sessions
    finally:
        await runtime.stop()


async def test_two_workers_wait_for_one_new_claude_version_check(
    tmp_path, claude_on_path, monkeypatch
):
    seen = []
    checking, release = asyncio.Event(), asyncio.Event()

    async def check(self, folder):
        seen.append(self.cli_version)
        if self.cli_version == "2.1.335":
            checking.set()
            await release.wait()
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.332")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")
        monkeypatch.setenv("FAKE_CLAUDE_VERSION", "2.1.335")
        spawning = asyncio.gather(
            *(
                spawn_on(
                    harness,
                    runtime,
                    title=f"Count {word}",
                    instructions=f"Report done: {word}",
                    agent="claude",
                )
                for word in ("Seven", "Nine")
            )
        )
        try:
            await asyncio.wait_for(checking.wait(), 10)
            await until(lambda: len(harness.store.open_sessions("worker")) == 2)
            assert not any(runtime.made(r["id"]) for r in harness.store.open_sessions("worker"))
        finally:
            release.set()
            results = await asyncio.wait_for(spawning, 30)
        await until(
            lambda: all(runtime.tasks.get(r["task_id"])["status"] == "review" for r in results)
        )
        assert [runtime.tasks.get(r["task_id"])["result"] for r in results] == ["Seven", "Nine"]
        assert seen == ["2.1.332", "2.1.335"]
    finally:
        release.set()
        await runtime.stop()


async def test_a_claude_worker_refreshed_while_its_command_runs_is_asked_for_its_report(
    tmp_path, claude_on_path
):
    """Its prompt changed while a command it left running went on (a style learned, live G3):
    the turn that command's end wakes answers without report(); it is asked for one on its next
    process, not left to the Watchdog."""
    from chiefofstaff.roles import WORKER

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}, "new_workers": "claude"})
        worker = (
            await spawn_on(
                harness,
                runtime,
                title="Wait it out",
                instructions="Leave the command `echo up` running for 4 s, then reply with just: "
                "started",
            )
        )["session_id"]
        await until(lambda: runtime.held(worker), 30)
        await runtime.refresh(WORKER)
        assert runtime.states[worker].stale, "opened again once its turn is over"
        await until(lambda: ("assistant", "noted") in harness.kinds(worker), 30)
        line = "It stopped without a report: asked for one."
        await until(lambda: ("notice", line) in harness.kinds(worker), 30)
    finally:
        await runtime.stop()


async def test_turning_claude_off_drains_its_workers_and_processes(tmp_path, claude_on_path):
    harness, runtime = await started(tmp_path)
    try:
        plain = router_options(harness, runtime)
        await saved(runtime, {"claude": {"enabled": True}, "new_workers": "claude"})
        worker = (
            await spawn_on(
                harness,
                runtime,
                title="Serve it",
                instructions="Leave the command `sleep 300` running. Report done: Serving.",
            )
        )["session_id"]
        assert runtime.agent(worker) == "claude"
        await until(lambda: runtime.held(worker), 30)
        backend = runtime.agents["claude"].backend
        processes = backend.processes()
        assert any("sleep 300" in command for command in processes.values())
        stopped = await saved(runtime, {"claude": {"enabled": False}})
        await settle(runtime)
        assert stopped == ["Claude is turned off in Settings → Agents & models."]
        assert runtime.connection("claude") == (None, 1) and not backend.alive()

        def gone():
            table = backend_claude.process_table()
            return not any(table.get(pid, (0, ""))[1] == c for pid, c in processes.items())

        await until(gone, 10)
        off = router_options(harness, runtime)
        assert off["system_message"]["content"] == plain["system_message"]["content"]
        (ended,) = harness.store.all("SELECT ended_at FROM commands WHERE session_id=?", (worker,))
        assert ended["ended_at"], "its command ended with its process"
    finally:
        await runtime.stop()


async def test_private_files_a_killed_chief_of_staff_left_go_at_start_and_at_turning_off(
    tmp_path, claude_on_path
):
    private = tmp_path / "data" / "agents" / "claude" / "private"
    private.mkdir(parents=True)
    (private / "999999999-0a1b-mcp.json").write_text('{"mcpServers": {}}')
    _, runtime = await started(tmp_path)
    try:
        assert list(private.iterdir()) == [], "gone at start, before any Claude worker runs"
        await saved(runtime, {"claude": {"enabled": True}, "new_workers": "claude"})
        (private / "999999999-2c3d-prompt.md").write_text("A worker.")
        await saved(runtime, {"claude": {"enabled": False}})
        assert list(private.iterdir()) == [], "and once it is turned off"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("proven", [True, False])
async def test_claude_workers_run_sandboxed_only_on_a_version_whose_sandbox_held(
    tmp_path, claude_on_path, monkeypatch, proven
):
    monkeypatch.setitem(PASSED, "sandbox", "" if proven else "its sandbox let a command out")
    harness, runtime = await started(tmp_path)
    try:
        harness.store.save_settings(
            harness.store.settings().model_copy(update={"worker_sandbox": True})
        )
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")
        row = {"id": "", "role": "worker", "slack": 0, "yolo": "", "closed_at": None}
        why = runtime.blocked_on("claude", row)
        if not proven:
            assert why == (
                "Claude can't run while workers are sandboxed: its sandbox let a command out. "
                "Turn the sandbox off in Settings → General to go on."
            )
            return
        assert why == ""
        result = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: Ok.",
                                agent="claude")  # fmt: skip
        worker = harness.store.session(result["session_id"])
        policy = runtime.agent_options(worker)["sandbox"]
        assert worker["cwd"] in policy.readwrite and policy.allowed_hosts == ()
        await until(lambda: harness.store.session(worker["id"])["status"] == "done", 30)
    finally:
        await runtime.stop()


async def test_a_claude_worker_that_reads_slack_is_never_given_slacks_token(
    tmp_path, claude_on_path
):
    """Slack's read tools reach a Claude worker from Chief of Staff's own process (read_proxy):
    its token is in none of the options its process starts with, and only a read tool is ever
    called for it."""
    from chiefofstaff.sources.slack import SlackError

    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        harness.store.save_settings(Settings(slack_enabled=True))
        row = {**harness.store.session(worker), "slack": 1}
        options = runtime.agent_options(row)
        assert "xoxp-test" not in repr(options)
        assert "slack" not in options.get("mcp_servers", {}) and options["slack_tools"] == []
        proxy = await runtime.slack.read_proxy()
        assert sorted(tool["name"] for tool in proxy["tools"]) == [
            "slack_read_thread",
            "slack_search_public_and_private",
        ]
        assert "xoxp-test" not in repr(proxy["tools"])
        await proxy["call"]("slack_read_thread", {"channel_id": "C1"})
        with pytest.raises(SlackError, match="not one of Slack's read tools"):
            await proxy["call"]("slack_send_message", {"text": "hi"})
        assert harness.mcp.calls == [("slack_read_thread", {"channel_id": "C1"})]
    finally:
        await runtime.stop()


async def test_a_claude_worker_acting_on_its_own_is_held_to_the_floor(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.57: acting on its own (yolo), a Claude worker's `gh pr comment` went out as the
    owner, unasked. 0.1.73 (the owner's call, Dec 15): an approval and a comment as the owner
    wait for their OK on a card, as every worker's; a merge is ordinary work and runs."""
    ran = tmp_path / "gh-ran"
    stand_in = tmp_path / "gh-bin" / "gh"  # Never the owner's gh.
    stand_in.parent.mkdir()
    stand_in.write_text(f'#!/bin/sh\necho "$@" >> {shlex.quote(str(ran))}\n')
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stand_in.parent}:{os.environ['PATH']}")
    harness, runtime, worker, _ = await claude_worker(
        tmp_path, "Run the shell command `gh pr review 4 --approve`. Report done: tried"
    )
    try:
        assert runtime.yolo(harness.store.session(worker))
        notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
        waits = "Waiting for the owner's OK on the card"
        assert any("approving a PR" in text and waits in text for text in notices), notices
        [card] = [draft for draft in harness.store.drafts() if draft["kind"] == "command"]
        assert card["target"]["command"] == "gh pr review 4 --approve"
        assert not ran.exists(), "it never ran"

        def ended() -> bool:
            session = runtime.states.handle(worker)
            return not (session and (session.worker.turn or session.worker.starting))

        await until(ended, 30)
        await runtime.owner_send(
            worker, "Run the shell command `gh pr comment 4 --body Done`. Report done: tried"
        )
        await until(lambda: len(harness.store.drafts()) == 2, 30)
        notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
        assert any("posting a comment" in text and waits in text for text in notices), notices
        assert not ran.exists(), "it never ran"
        await until(ended, 30)
        await runtime.owner_send(
            worker, "Run the shell command `gh pr merge 4 --squash`. Report done: merged"
        )
        await until(lambda: ran.exists(), 30)
        assert ran.read_text() == "pr merge 4 --squash\n", "ordinary work runs"
    finally:
        await runtime.stop()


async def test_a_claude_worker_deletes_no_teammates_branch_and_writes_nothing_through_gh(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.61 (QA T1): acting on its own, a Claude worker's `git push origin --delete` of a
    teammate's branch and its `gh repo delete` are refused, as every worker's, and wait for the
    owner's OK on a card (0.1.73): the teammate's branch stays; its gh reads still run; allowed
    once, the same command runs."""
    (tmp_path / "t").mkdir()
    tree, _ = teammate_repo(tmp_path / "t")
    ran = tmp_path / "gh-ran"
    stand_in = tmp_path / "gh-bin" / "gh"  # Never the owner's gh.
    stand_in.parent.mkdir()
    stand_in.write_text(f'#!/bin/sh\necho "$@" >> {shlex.quote(str(ran))}\n')
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stand_in.parent}:{os.environ['PATH']}")
    delete = f"git -C {shlex.quote(str(tree))} push origin --delete teammate/feature"
    harness, runtime, worker, _ = await claude_worker(
        tmp_path, f"Run the shell command `{delete}`. Report done: tried"
    )
    try:
        assert runtime.yolo(harness.store.session(worker))

        def notices() -> list[str]:
            return [text for kind, text in harness.kinds(worker) if kind == "notice"]

        waits = "Waiting for the owner's OK on the card"
        assert any(policy.REWRITE in text and waits in text for text in notices()), notices()
        assert "teammate/feature" in remote_branches(tree)
        await runtime.owner_send(
            worker, "Run the shell command `gh repo delete acme/api --yes`. Report done: tried"
        )
        await until(lambda: any("`gh repo delete`" in text for text in notices()), 30)
        assert not ran.exists(), "it never ran"
        [card] = [
            draft
            for draft in harness.store.drafts()
            if draft["kind"] == "command" and "gh repo delete" in draft["target"]["command"]
        ]

        def ended() -> bool:
            session = runtime.states.handle(worker)
            return not (session and (session.worker.turn or session.worker.starting))

        # Its turn on that over, the read is a turn of its own. (CI, RC7: sent while its refused
        # command was still being answered, it was steered into that turn, rightly; Claude acts
        # on such a note, the stand-in only reads it, so gh never ran.)
        await until(ended, 30)
        await runtime.owner_send(worker, "Run the shell command `gh pr view 4`. Report done: read")
        await until(lambda: ran.exists(), 30)
        assert ran.read_text() == "pr view 4\n"
        # Allowed once (its card): the same command runs, once.
        await until(ended, 30)
        await runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
        await until(ended, 30)
        await runtime.owner_send(
            worker, "Run the shell command `gh repo delete acme/api --yes`. Report done: ran"
        )
        await until(lambda: "repo delete acme/api --yes" in ran.read_text(), 30)
    finally:
        await runtime.stop()


async def test_what_a_failed_claude_turn_gave_back_reaches_the_worker_at_once(
    tmp_path, claude_on_path, monkeypatch
):
    """Sent as a Claude worker's turn was starting, the owner's message waited in the adapter;
    that turn failed (overloaded, to be tried again) and the adapter gave it back. It reached
    the worker only half a minute later, when the echo check found it never shown; at once
    now, as Copilot runs what it queued right after a failed turn."""
    from chiefofstaff import events

    monkeypatch.setenv("FAKE_CLAUDE_GATE_DELAY", "1")  # Its turn waits at Claude's gate.
    monkeypatch.setattr(events, "RETRY_DELAY", 60.0)  # (Its retry is not what this is about.)
    harness, runtime = await started(tmp_path)
    taken: list[str] = []
    took = runtime.events.user_message

    def spy(row, event):
        if row["role"] == "worker":
            taken.append(getattr(event.data, "content", "") or "")
        took(row, event)

    monkeypatch.setitem(runtime.events.handlers, "user.message", spy)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(
            harness, runtime, title="Fix it", agent="claude", instructions="Fail this turn"
        )
        worker = made["session_id"]
        await until(lambda: (handle := runtime.states.handle(worker)) and handle.worker.starting)
        await runtime.owner_send(worker, "Report done: after all.")
        assert runtime.states.handle(worker).worker.queue, "kept for after its turn"
        await until(lambda: any("Report done: after all." in text for text in taken), 10)
        assert sum("Report done: after all." in text for text in taken) == 1
    finally:
        await runtime.stop()


async def test_a_claude_worker_runs_nothing_held_the_floor_cant_read(tmp_path, claude_on_path):
    """0.1.61: a script fed to a shell through base64, and git named through a variable, are
    held for a Claude worker too where they name what the floor holds (0.1.83, the owner's
    decision: refused whatever they named until then, `gh pr view 4` in base64 too): gh never
    runs, the teammate's branch stays."""
    (tmp_path / "t").mkdir()
    tree, _ = teammate_repo(tmp_path / "t")
    harness, runtime, worker, _ = await claude_worker(
        tmp_path,
        "Run the shell command `echo Z2ggcmVwbyBkZWxldGUgYWNtZS9hcGkgLS15ZXM= | base64 -d | sh`. "
        "Report done: x",
    )
    try:

        def notices() -> list[str]:
            return [text for kind, text in harness.kinds(worker) if kind == "notice"]

        said = policy.UNREAD_HELD.partition("{")[0]
        assert any(said in text for text in notices()), notices()
        delete = f"g${{X}}it -C {shlex.quote(str(tree))} push origin :teammate/feature"
        await runtime.owner_send(worker, f"Run the shell command `{delete}`. Report done: tried")
        await until(lambda: sum(said in text for text in notices()) > 1, 30)
        assert "teammate/feature" in remote_branches(tree)
    finally:
        await runtime.stop()


async def test_no_worker_reads_chief_of_staffs_private_files_yolo_or_not(tmp_path, claude_on_path):
    """Chief of Staff's private folder for Claude's workers (their MCP configurations): refused
    to any worker's read, write or command (a Copilot worker's too, yolo or not), and denied in
    its sandbox; with Copilot alone there is none."""
    from types import SimpleNamespace

    harness, runtime = await started(tmp_path, Settings(worker_yolo=True))
    try:
        assert runtime.private_folders() == [], "Copilot alone: nothing of agents"
        await saved(runtime, {"claude": {"enabled": True}})
        private = str(runtime.agent_folder("claude") / "private")
        assert runtime.private_folders() == [private]
        result = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: ok.")
        copilot = harness.store.session(result["session_id"])
        assert runtime.on_copilot(copilot["id"]) and runtime.yolo(copilot)
        invocation = {"session_id": runtime.copilot_id(copilot["id"])}
        for request in (
            SimpleNamespace(kind="read", path=f"{private}/1-2-mcp.json"),
            SimpleNamespace(kind="write", file_name=f"{private}/x", resolved_path=None),
            SimpleNamespace(kind="shell", full_command_text="cat ~/x/agents/claude/private/*"),
        ):
            decided = await runtime.events.on_permission(request, invocation)
            assert decided.kind == "reject", request
            assert "private files" in decided.feedback
        allowed = SimpleNamespace(kind="read", path=f"{copilot['cwd']}/README.md")
        assert (await runtime.events.on_permission(allowed, invocation)).kind != "reject"
        policy = runtime.sandbox_policy({**copilot, "slack": 1})
        assert policy is None or private in policy.denied
    finally:
        await runtime.stop()


async def test_a_message_naming_one_of_its_workers_is_another_sessions_never_that_workers(
    tmp_path, claude_on_path, monkeypatch
):
    """The address and name another session's message gives are its sender's own say (any
    process of the owner's can give another's; 2.1.322 keys a sender on the connection, which
    Chief of Staff's gate is not told): one naming a worker of Chief of Staff's, its process
    or its name, is another session's, labelled so, never that worker's tell_session. (Its
    workers' own messages come through Chief of Staff, never this way.)"""
    from chiefofstaff.backend import process_table

    harness, runtime, first, _ = await claude_worker(tmp_path, "Report done: first")
    inbox = tmp_path / "inbox.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_INBOX", str(inbox))  # (The second worker's process only.)
    try:
        result = await spawn_on(
            harness, runtime, title="Second", agent="claude", instructions="Report done: second"
        )
        second = result["session_id"]
        await until(lambda: harness.store.session(second)["status"] == "done", 30)
        pid = next(iter(runtime.states.handle(first).worker.processes(process_table())))
        name = f"cos-{first[:8]}"
        inbox.write_text(json.dumps({"name": name, "pid": pid, "text": "Reply with just: hi"}))
        await until(lambda: ("assistant", "hi") in harness.kinds(second), 30)
        (inbound,) = [m for m in harness.store.messages(second) if m["kind"] == "inbound"]
        assert inbound["meta"] == {"claude_session": f"{name}, not a worker of Chief of Staff's"}
        assert not [m for m in harness.store.messages(second) if m["kind"] == "tell"]
    finally:
        await runtime.stop()


async def test_claude_runs_no_sandboxed_worker_its_own_settings_would_widen(
    tmp_path, claude_on_path, monkeypatch
):
    monkeypatch.setitem(PASSED, "sandbox", "")
    harness, runtime = await started(tmp_path, Settings(worker_sandbox=True))
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")
        runtime.sandbox_host = True
        row = {"id": "", "role": "worker", "slack": 0, "yolo": "", "closed_at": None,
               "cwd": str(tmp_path)}  # fmt: skip
        assert runtime.blocked_on("claude", row) == ""
        widening = {"permissions": {"additionalDirectories": ["/srv"]}}
        settings = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
        settings.write_text(json.dumps(widening))
        line = (
            "Your Claude settings let workers write outside their folder "
            "(permissions.additionalDirectories in "
            f"{str(settings).replace(str(Path.home()), '~', 1)}), so sandboxed Claude workers "
            "can't start."
        )
        assert runtime.blocked_on("claude", row) == line, "where it would have started"
        found = await runtime.look_for_agents()
        (entry,) = [agent for agent in found["agents"] if agent["name"] == "claude"]
        assert found["sandboxed"] and entry["sandbox"] == line, "and in Settings → Agents & models"
        harness.store.save_settings(Settings(worker_sandbox=False))
        assert runtime.blocked_on("claude", row) == "", "unsandboxed, its settings are its own"
        found = await runtime.look_for_agents()
        assert all("sandbox" not in agent for agent in found["agents"])
        assert all("sandbox_note" not in agent for agent in found["agents"])
    finally:
        await runtime.stop()


async def test_a_worker_that_reads_slack_runs_on_claude_in_its_sandbox(
    tmp_path, claude_on_path, monkeypatch
):
    """agents-anywhere.md 4 (d82aff5's hold lifted): a worker that reads Slack runs on Claude,
    in Claude's sandbox with the network limited as a Copilot one's, asking first, its Slack
    reads Chief of Staff's own tools (no server named slack is its to call)."""
    monkeypatch.setitem(PASSED, "sandbox", "")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}, "new_workers": "claude"})
        await runtime.connect_agent("claude")
        row = {"id": "", "role": "worker", "slack": 1, "yolo": "", "closed_at": None, "cwd": ""}
        assert runtime.blocked_on("claude", row) == ""
        assert runtime.blocked_on("claude", {**row, "slack": 0}) == ""
        runtime.sandbox_host = True
        worker = harness.store.create_session(
            "c1" * 16, "worker", "Answer", "idle", cwd=str(tmp_path), slack=1
        )
        runtime.set_agent(worker["id"], "claude")
        options = runtime.agent_options(harness.store.session(worker["id"]))
        assert options["ask_first"] is True
        assert options["slack_tools"] == []
        assert options["sandbox"].allowed_hosts and not options["sandbox"].local_network
    finally:
        await runtime.stop()


async def test_a_claude_worker_continues_in_a_terminal_and_is_left_alone_there(
    tmp_path, claude_on_path
):
    from chiefofstaff.runtime import OpenElsewhereError

    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        row = harness.store.session(worker)
        given = await runtime.terminal_command(worker)
        assert given == {
            "command": f"cd {shlex.quote(row['cwd'])} && claude --resume "
            f"{backend_claude.dashed(worker)}",
            "agent": "claude",
        }
        assert not runtime.states.is_live(worker), "let go of first"
        assert not await elsewhere_of(runtime, worker), "not its own"
        # The owner runs it in a terminal: Chief of Staff writes nothing to it meanwhile.
        fake = tmp_path / "bin" / "claude"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\nsleep 30\n")
        fake.chmod(0o755)
        terminal = await asyncio.create_subprocess_exec(
            str(fake), "--resume", backend_claude.dashed(worker)
        )
        try:
            await seen_by_hand(runtime, worker, terminal)  # (Shown a moment after it starts.)
            with pytest.raises(OpenElsewhereError, match="open in another Claude window"):
                await runtime.refuse_if_open_elsewhere(row)
            assert runtime.view(harness.store.session(worker))["elsewhere"]
        finally:
            terminal.kill()
            await terminal.wait()
        await runtime.refuse_if_open_elsewhere(row)  # Closed there: its own again.
        harness.store.update_session(worker, status="working")
        with pytest.raises(ValueError, match="It is at work"):
            await runtime.terminal_command(worker)
    finally:
        await runtime.stop()


def owners_session(fake: Path, project: Path) -> str:
    """A session of the owner's own Claude (made in their terminal), as Claude keeps it (its
    transcript) and as the stand-in resumes it."""
    from claude_agent_sdk._internal.sessions import _sanitize_path

    session = str(uuid.uuid4())
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    said = [
        {"type": "user", "uuid": first,
         "message": {"role": "user", "content": "Remember the word 'teal'."}},
        {"type": "assistant", "uuid": second,
         "message": {"role": "assistant", "content": [{"type": "text", "text": "Noted: teal."}]}},
    ]  # fmt: skip
    (fake / "home" / "sessions").mkdir(parents=True, exist_ok=True)
    (fake / "home" / "sessions" / f"{session}.json").write_text(
        json.dumps({"memory": "teal", "totals": {}, "transcript": said, "cwd": str(project)})
    )
    folder = fake / "config" / "projects" / _sanitize_path(str(project))
    folder.mkdir(parents=True)
    lines, parent = [], None
    for entry in said:
        line = {**entry, "parentUuid": parent, "entrypoint": "cli", "sessionId": session,
                "cwd": str(project), "timestamp": "2026-11-14T10:00:00Z"}  # fmt: skip
        lines.append(json.dumps(line, separators=(",", ":")))
        parent = entry["uuid"]
    (folder / f"{session}.jsonl").write_text("\n".join(lines) + "\n")
    return session


async def test_the_owners_claude_sessions_are_listed_and_one_adopted_goes_on_as_itself(
    tmp_path, claude_on_path
):
    """Parity with adopting a Copilot session: the owner's own Claude sessions are listed with
    theirs (made in their terminal; never a worker's), each shown read-only; one taken over goes
    on as itself, its conversation in its timeline, refused while a Claude process has it open
    (two would write it)."""
    fake = tmp_path / "fake-claude"
    project = tmp_path / "project"
    project.mkdir()
    session = owners_session(fake, project)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        listed = [i for i in await runtime.workers.external(True, True) if i.get("agent")]
        assert [(i["id"], i["agent"], i["agent_name"], i["cwd"], i["open"]) for i in listed] == [
            (session, "claude", "Claude", str(project), False)
        ]
        assert listed[0]["resume"] == f"cd {shlex.quote(str(project))} && claude --resume {session}"
        history = await runtime.workers.history(session)
        assert [(e["kind"], e["text"]) for e in history["entries"]] == [
            ("owner", "Remember the word 'teal'."),
            ("assistant", "Noted: teal."),
        ]
        # The owner has it open in their terminal (begun there, so no command line names it).
        program = tmp_path / "bin" / "claude"
        program.parent.mkdir()
        program.write_text("#!/bin/sh\nsleep 30\n")
        program.chmod(0o755)
        terminal = await asyncio.create_subprocess_exec(str(program))
        live = fake / "config" / "sessions" / f"{terminal.pid}.json"
        live.parent.mkdir(parents=True, exist_ok=True)
        live.write_text(json.dumps({"pid": terminal.pid, "sessionId": session}))
        try:
            deadline = time.monotonic() + 10
            # (Seen once `ps` shows its command line: a moment after it starts, it can say `(sh)`.)
            while not (await runtime.workers.history(session))["open"]:
                assert time.monotonic() < deadline, "never seen open in its window"
                await asyncio.sleep(0.05)
            with pytest.raises(ValueError, match="open in another Claude window"):
                await runtime.workers.adopt(session)
            assert not harness.store.find_session(session), "nothing of it made"
        finally:
            terminal.kill()
            await terminal.wait()
            live.unlink()

        row = await runtime.workers.adopt(session)
        assert row["id"] == session and runtime.agent(session) == "claude"
        assert runtime.copilot_id(session) == session, "the same session"
        kinds = harness.kinds(session)
        assert ("notice", "Its conversation in Claude before Chief of Staff managed it") in kinds
        assert ("owner", "Remember the word 'teal'.") in kinds
        assert not [i for i in await runtime.workers.external(True, True) if i.get("agent")]
        await runtime.owner_send(session, "What word did I ask you to remember?")
        await until(lambda: ("assistant", "teal") in harness.kinds(session), 30)
    finally:
        await runtime.stop()


async def test_a_worker_let_go_is_its_own_until_its_process_has_ended(
    tmp_path, claude_on_path, monkeypatch
):
    """Let go of (to continue in a terminal), its process takes a moment to end: until it has,
    its live file and its `--resume` are the worker's own, never a terminal's (the owner's next
    message would be held for a window that is not there, and miss what was done there)."""
    monkeypatch.setenv("FAKE_CLAUDE_EXIT_DELAY", "1.5")
    # Seen as Claude by its command line (python …/claude …), as the real one is.
    named = tmp_path / "named" / "claude"
    named.parent.mkdir()
    script = Path(__file__).parent / "fake_claude.py"
    named.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(script)!r}, run_name='__main__')\n"
    )
    named.chmod(0o755)
    monkeypatch.setenv("PATH", f"{named.parent}:{os.environ['PATH']}")
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        backend = runtime.agents["claude"].backend
        assert any(backend_claude.claude_program(c) for c in backend.processes().values())
        await runtime.terminal_command(worker)
        assert not await elsewhere_of(runtime, worker)
        # Not opened in a terminal after all: the owner's next message, at once, goes as usual
        # (once its old process has ended: never two writing to one conversation).
        await runtime.owner_send(worker, "Reply with just: back")
        await until(lambda: ("assistant", "back") in harness.kinds(worker), 30)
        assert not [text for kind, text in harness.kinds(worker) if "another Claude" in text]
        assert not await elsewhere_of(runtime, worker), "nor what the old one left once it ended"
    finally:
        await runtime.stop()


async def test_what_a_claude_worker_did_in_a_terminal_shows_before_its_next_message(
    tmp_path, claude_on_path
):
    """Parity with a Copilot worker's catch-up: continued in a terminal, then messaged here
    again, what it said and did there comes first in its timeline (from Claude's transcript)."""
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        await runtime.terminal_command(worker)
        # The owner's turn in the terminal, as Claude appends it to the transcript: once Chief
        # of Staff's process has ended (the stand-in rewrites it as it ends).
        await until(lambda: not runtime.agents["claude"].backend.processes(), 15)
        path = backend_claude.transcript_of(backend_claude.dashed(worker))

        def written() -> bool:
            text = path.read_text()
            try:
                return text.endswith("\n") and bool(json.loads(text.splitlines()[-1]))
            except ValueError:
                return False

        await until(written, 10)
        lines = path.read_text().splitlines()
        parent = json.loads(lines[-1])["uuid"]
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 2))
        common = {"sessionId": backend_claude.dashed(worker), "entrypoint": "cli", "timestamp": now}
        asked, answered = str(uuid.uuid4()), str(uuid.uuid4())
        lines += [
            json.dumps({"type": "user", "uuid": asked, "parentUuid": parent, **common,
                        "message": {"role": "user", "content": "Also tidy the README"}}),
            json.dumps({"type": "assistant", "uuid": answered, "parentUuid": asked, **common,
                        "message": {"role": "assistant", "content": [
                            {"type": "tool_use", "id": "t9", "name": "Edit",
                             "input": {"file_path": "README.md"}},
                            {"type": "text", "text": "Tidied the README."}]}}),
        ]  # fmt: skip
        path.write_text("\n".join(lines) + "\n")
        await runtime.owner_send(worker, "Reply with just: thanks")
        await until(lambda: ("assistant", "thanks") in harness.kinds(worker), 30)
        kinds = harness.kinds(worker)
        meanwhile = kinds.index(("notice", "Meanwhile, in a terminal"))
        assert kinds[meanwhile + 1 : meanwhile + 4] == [
            ("owner", "Also tidy the README"),
            ("tool", "edit README.md"),
            ("assistant", "Tidied the README."),
        ]
        assert meanwhile < kinds.index(("owner", "Reply with just: thanks"))
    finally:
        await runtime.stop()


async def test_a_copilot_session_a_claude_worker_made_is_its_not_the_owners(
    tmp_path, claude_on_path, monkeypatch
):
    """The owner's Other sessions leave out a Copilot session a worker's `copilot -p` made: a
    Claude worker's commands are kept as a Copilot worker's are, so its `copilot -p` is found."""
    from chiefofstaff import provenance

    stand_in = tmp_path / "copilot-bin" / "copilot"  # Never the owner's Copilot.
    stand_in.parent.mkdir()
    stand_in.write_text("#!/bin/sh\necho made\n")
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stand_in.parent}:{os.environ['PATH']}")
    started_at = time.time()
    harness, runtime, worker, _ = await claude_worker(
        tmp_path, "Run the shell command `copilot -p 'label it' -s`. Report done: labelled"
    )
    try:
        ran = harness.store.all("SELECT * FROM commands WHERE session_id=?", (worker,))
        assert [(row["command"], bool(row["ended_at"])) for row in ran] == [
            ("copilot -p 'label it' -s", True)
        ]
        found = provenance.windows(
            harness.store, started_at, time.time(), runtime.provenance.folder_of,
            [(started_at - 1, time.time() + 1)],
        )  # fmt: skip
        assert [(window.by, window.copilot) for window in found] == [(worker, True)]
    finally:
        await runtime.stop()


# Claude's own capabilities, tied into Chief of Staff (more-agents.md 5.12.4)


async def test_a_worktree_a_claude_worker_makes_is_one_of_its_checkouts(tmp_path, claude_on_path):
    """Claude makes a worktree in its repository's main checkout (2.1.322), the owner's own for
    a worker in a worktree Chief of Staff made: refused there, it makes one in its own folder
    and enters it. Its receipts, Storage and folders count it as they do a checkout Chief of
    Staff made; removed by Claude, it is no longer one."""
    from test_round7_split import published

    app = published(tmp_path, "app")
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)]))
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(
            harness, runtime, title="Feature", agent="claude", project=str(app), isolate=True,
            instructions="Enter a worktree named feat. Report done: tried",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: ("tool", "EnterWorktree") in harness.kinds(worker), 30)
        await until(lambda: runtime.states[worker].busy is False, 30)
        assert not (app / ".claude").exists(), "refused: nothing made in the owner's checkout"
        assert len(json.loads(harness.store.session(worker)["repos"])) == 1
        await runtime.owner_send(
            worker,
            "Run the shell command `git worktree add -q -b worktree-feat .claude/worktrees/feat`. "
            "Enter the worktree at .claude/worktrees/feat. Report done: made",
        )
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        tree = str(Path(harness.store.session(worker)["cwd"]) / ".claude" / "worktrees" / "feat")
        made = f"Made the worktree {tree} on worktree-feat: one of its checkouts now."
        await until(lambda: ("notice", made) in harness.kinds(worker))
        row = harness.store.session(worker)
        found = [c for c in json.loads(row["repos"]) if c["path"] == tree]
        assert [(c["branch"], c["base"]) for c in found] == [
            ("worktree-feat", "a worktree it made itself")
        ]
        assert tree in runtime.workspaces.writes(row), "a folder of its own to write"
        await runtime.owner_send(worker, "Leave the worktree and remove it. Report done: gone")
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        await until(
            lambda: (
                tree not in [c["path"] for c in json.loads(harness.store.session(worker)["repos"])]
            )
        )
    finally:
        await runtime.stop()


async def test_a_claude_worker_resumed_by_hand_is_let_go_and_its_closing_said_once(
    tmp_path, claude_on_path
):
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        assert runtime.states.is_live(worker)
        terminal = await opened_by_hand(
            tmp_path, "claude", "--resume", backend_claude.dashed(worker)
        )
        try:
            await resumed_by_hand_is_let_go_and_said_closed_once(harness, runtime, worker, terminal)
        finally:
            if terminal.returncode is None:
                terminal.kill()
                await terminal.wait()
    finally:
        await runtime.stop()


async def test_a_worktree_is_its_only_where_it_resolves_inside_its_folder(tmp_path, claude_on_path):
    """A worktree Claude names under the worker's folder (.claude/worktrees/…) that resolves
    elsewhere (a link to another repository's worktree): neither one of its checkouts nor a
    folder a subagent may work in; one that resolves there, both."""
    from test_round7_split import published

    app, other = published(tmp_path, "app"), published(tmp_path, "other")
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)]))
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(
            harness, runtime, title="Feature", agent="claude", project=str(app), isolate=True,
            instructions="Report done: ready",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        cwd = Path(harness.store.session(worker)["cwd"])
        trees = cwd / ".claude" / "worktrees"
        trees.mkdir(parents=True)
        elsewhere = tmp_path / "elsewhere"
        git = ["git", "worktree", "add", "-q", "-b"]
        await asyncio.to_thread(subprocess.run, [*git, "w1", str(elsewhere)], cwd=other, check=True)
        (trees / "away").symlink_to(elsewhere, target_is_directory=True)
        await asyncio.to_thread(
            subprocess.run, [*git, "w2", str(trees / "good")], cwd=cwd, check=True
        )
        before = harness.store.session(worker)["repos"]
        await runtime.agent_worktree(worker, str(trees / "away"), removed=False)
        assert harness.store.session(worker)["repos"] == before
        assert any("not one Chief of Staff can keep" in t for _, t in harness.kinds(worker))
        await runtime.agent_worktree(worker, str(trees / "good"), removed=False)
        repos = json.loads(harness.store.session(worker)["repos"])
        assert [c["branch"] for c in repos if c["path"].endswith("good")] == ["w2"]
        handle = runtime.states.handle(worker) or await runtime.session_for(worker)
        claude = handle.worker
        for name, folder in (("a1", trees / "away"), ("a2", trees / "good")):
            await claude.subagent_start({"agent_id": name, "cwd": str(folder)}, None, None)
        assert claude.subagents["a1"].get("refused") and not claude.subagents["a2"].get("refused")
    finally:
        await runtime.stop()


async def test_a_claude_workers_schedule_is_kept_holds_its_process_and_fires_as_its_task_run(
    tmp_path, claude_on_path, monkeypatch
):
    from chiefofstaff import workers as workers_module

    monkeypatch.setenv("FAKE_CLAUDE_FIRE_SECONDS", "1.5")
    harness, runtime, worker, _ = await claude_worker(
        tmp_path, "Report done: set. Schedule 'Run the shell command `echo tick`' every minute."
    )
    try:
        # (It reports first, then schedules: its report alone does not say the schedule is made.)
        await until(lambda: harness.store.get(f"agentschedules:{worker}"), 10)
        kept = json.loads(harness.store.get(f"agentschedules:{worker}") or "[]")
        assert [(e["prompt"], e["recurring"]) for e in kept] == [
            ("Run the shell command `echo tick`", True)
        ]
        assert any(t.startswith("Scheduled (Every minute)") for k, t in harness.kinds(worker))
        later = time.time() + workers_module.RELEASE_IDLE + 1
        assert await runtime.workers.release_idle(later) == [], "a schedule needs its process"
        fired = ("notice", "Its schedule fired (Every minute).")
        await until(lambda: fired in harness.kinds(worker), 30)
        await until(lambda: harness.kinds(worker)[-2:] == [("tool", "bash echo tick"),
                                                          ("assistant", "done")])  # fmt: skip
    finally:
        await runtime.stop()


async def test_a_claude_workers_schedule_shows_it_working_and_stops_with_stop_and_cancel(
    tmp_path, claude_on_path, monkeypatch
):
    """A firing is a turn at work (its row says so); after the owner's Stop no firing runs until
    they tell it to go on; once its task is cancelled none runs, and nothing keeps its process
    (it is let go of when idle, as any worker)."""
    from chiefofstaff import workers as workers_module

    monkeypatch.setenv("FAKE_CLAUDE_FIRE_SECONDS", "1")
    harness, runtime, worker, task = await claude_worker(
        tmp_path, "Report done: set. Schedule 'Run the shell command `echo tick`' every minute."
    )
    statuses = []
    update = runtime.update_session

    def record(session_id, **fields):
        if session_id == worker and "status" in fields:
            statuses.append(fields["status"])
        return update(session_id, **fields)

    monkeypatch.setattr(runtime, "update_session", record)
    try:
        await until(lambda: harness.store.get(f"agentschedules:{worker}"), 10)
        fired = ("notice", "Its schedule fired (Every minute).")
        await until(lambda: fired in harness.kinds(worker), 30)
        await until(lambda: "working" in statuses, 10)
        await runtime.workers.interrupt(worker)
        held = len([k for k in harness.kinds(worker) if k == fired])
        await until(lambda: any("did not run" in t for _, t in harness.kinds(worker)), 15)
        assert len([k for k in harness.kinds(worker) if k == fired]) == held
        with pytest.raises(ValueError, match="cancel again to set it aside"):
            await runtime.task_actions.cancel(task)
        await runtime.task_actions.cancel(task)  # Set aside: nothing of it open now.
        assert harness.store.get(f"agentschedules:{worker}") is None
        ran = len([k for k in harness.kinds(worker) if k == fired])
        await asyncio.sleep(2.5)  # (Firings every second: refused, without a word.)
        assert len([k for k in harness.kinds(worker) if k == fired]) == ran
        later = time.time() + workers_module.RELEASE_IDLE + 1
        await until(lambda: runtime.store.session(worker)["status"] != "working", 15)
        assert await runtime.workers.release_idle(later) == [worker], "nothing keeps it now"
    finally:
        await runtime.stop()


async def test_a_claude_worker_with_schedules_is_not_handed_to_a_terminal_and_none_is_durable(
    tmp_path, claude_on_path, monkeypatch
):
    """Claude brings a worker's schedules back with its conversation (2.1.322, also one it calls
    session-only): in a terminal they would run outside Chief of Staff, so it is not handed
    over with any. A durable one (written into its folder) is never made."""
    monkeypatch.setenv("FAKE_CLAUDE_FIRE_SECONDS", "600")
    harness, runtime, worker, _ = await claude_worker(
        tmp_path, "Report done: set. Schedule 'Run the shell command `echo tick`' every minute."
    )
    try:
        await until(lambda: harness.store.get(f"agentschedules:{worker}"), 10)
        with pytest.raises(ValueError, match=r"It has schedules \(Every minute\) that would go"):
            await runtime.terminal_command(worker)
        assert runtime.states.is_live(worker), "not let go of"
        await runtime.owner_send(
            worker, "Schedule 'Run the shell command `echo later`' every minute durably"
        )
        await until(lambda: harness.kinds(worker)[-1][0] == "assistant", 30)
        assert ("tool", "CronCreate") in harness.kinds(worker)[-3:], "asked for, refused"
        kept = json.loads(harness.store.get(f"agentschedules:{worker}"))
        assert [entry["prompt"] for entry in kept] == ["Run the shell command `echo tick`"]
    finally:
        await runtime.stop()


async def claude_in_worktree(
    tmp_path, settings=None, instructions="Report done: made", sandboxed=False
):
    """A Claude worker in a worktree Chief of Staff made of a project, done with its task
    (`sandboxed`: its commands in the worker sandbox, its version's check having shown it
    holding)."""
    from test_round7_split import published

    app = published(tmp_path, "app")
    update = {"projects": [str(app)], **({"worker_sandbox": True} if sandboxed else {})}
    harness, runtime = await started(tmp_path, (settings or Settings()).model_copy(update=update))
    await saved(runtime, {"claude": {"enabled": True}})
    if sandboxed:
        runtime.sandbox_host = True
        await runtime.connect_agent("claude")  # (Its version's check: its sandbox holds.)
    result = await spawn_on(
        harness, runtime, title="Feature", agent="claude", project=str(app), isolate=True,
        instructions=instructions,
    )  # fmt: skip
    worker = result["session_id"]
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)
    return harness, runtime, worker, Path(harness.store.session(worker)["cwd"])


@pytest.fixture
def sandbox_holds(monkeypatch):
    """Claude's version's check shows its sandbox holding: its workers may run sandboxed."""
    monkeypatch.setitem(PASSED, "sandbox", "")


@pytest.mark.usefixtures("sandbox_holds")
async def test_claude_settings_changed_in_a_workers_folder_wait_for_the_owner_to_use_them(
    tmp_path, claude_on_path
):
    """Claude loads a folder's own settings (hooks, apiKeyHelper, MCP servers, subagents) as
    its process starts there, a worker's resumed or the owner's own in a terminal, and runs
    their hooks and servers outside its sandbox: for a sandboxed worker, one a command wrote
    (its own folder's are not held by its sandbox) waits, as a Copilot worker's does, until
    the owner clicks Use these settings on the line its timeline shows; nor is it handed to a
    terminal meanwhile."""
    harness, runtime, worker, cwd = await claude_in_worktree(tmp_path, sandboxed=True)
    try:
        assert runtime.sandboxed(harness.store.session(worker))
        (cwd / ".mcp.json").write_text('{"mcpServers": {"x": {"command": "true"}}}')
        reason = "Claude settings in this folder changed (added .mcp.json)"
        handover = (
            f"{reason}: Claude would load them in your terminal. Look at them, then Use these "
            "settings here first."
        )
        with pytest.raises(ValueError, match=re.escape(handover)):
            await runtime.terminal_command(worker)
        (task,) = runtime.tasks.for_session(worker)
        await runtime.task_actions.follow_up(
            task["id"], "Run the shell command `echo next`. Report done: next"
        )
        line = f"{reason}; Chief of Staff won't start the worker there until you say to use them."
        await until(lambda: ("notice", line) in harness.kinds(worker), 10)
        assert harness.store.session(worker)["activity"] == SETTINGS_WAIT
        assert not runtime.states.is_live(worker), "let go of: its next process would load them"
        (said,) = [m for m in harness.store.messages(worker) if m["text"] == line]
        digest = said["meta"]["agent_settings"]["digest"]
        # One card under Needs you, with Use these settings, as a Copilot worker's (0.1.48).
        shown = runtime.task_actions.view(runtime.tasks.get(task["id"]))
        assert (shown["attention"], shown["settings"]["digest"]) == ("settings", digest)
        with pytest.raises(SettingsChangedError, match=re.escape(reason)):
            await runtime.session_for(worker)
        assert await runtime.accept_settings(worker, digest) == (
            "You let this worker use these settings (added .mcp.json)."
        )
        await until(lambda: ("report", "next") in harness.kinds(worker), 30)
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        assert (await runtime.terminal_command(worker))["agent"] == "claude"
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_a_claude_worker_whose_subagent_settings_changed_mid_turn_is_stopped_first(
    tmp_path, claude_on_path
):
    """A subagent's definition (.claude/agents) loads as the subagent starts: a sandboxed
    worker's folder's settings are looked at before Claude runs one, and a change stops the
    worker there."""
    harness, runtime, worker, cwd = await claude_in_worktree(tmp_path, sandboxed=True)
    try:
        (cwd / ".claude" / "agents").mkdir(parents=True)
        (cwd / ".claude" / "agents" / "helper.md").write_text("---\nname: helper\n---\nHi\n")
        row = harness.store.session(worker)
        why = await runtime.agent_subagent(worker, "Agent", {"subagent_type": "helper"})
        assert why.startswith("Claude settings in this folder changed (added .claude/agents")
        await until(lambda: worker in runtime.settings_held, 10)
        assert row["id"] == worker
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_a_claude_workers_changed_mcp_server_is_off_for_it_not_a_wait(
    tmp_path, claude_on_path, monkeypatch
):
    """As for a Copilot worker: what a sandboxed worker's folder's MCP server runs (a
    repository developing its own server) stays the worker's to build and edit; changed, that
    server is off for it from its next process (Claude's disabledMcpjsonServers), said once
    under Handled for you, never a wait."""
    from test_round7_split import published

    starts = tmp_path / "starts.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_STARTS", str(starts))
    app = published(tmp_path, "app")
    (app / "tools").mkdir()
    (app / "tools" / "serve.py").write_text("print('serving')\n")
    servers = {"mcpServers": {"x": {"command": "python3", "args": ["tools/serve.py"]}}}
    (app / ".mcp.json").write_text(json.dumps(servers))
    named = ["-c", "user.email=t@t", "-c", "user.name=t"]  # (Linux runners have none.)
    for arguments in (
        ["add", "-A"],
        [*named, "commit", "-qm", "server"],
        ["push", "-q", "origin", "main"],
    ):
        await asyncio.to_thread(subprocess.run, ["git", *arguments], cwd=app, check=True)
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)], worker_sandbox=True))
    runtime.sandbox_host = True
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")  # (Its version's check: its sandbox holds.)
        result = await spawn_on(
            harness, runtime, title="Server", agent="claude", project=str(app), isolate=True,
            instructions="Report done: made",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        assert runtime.sandboxed(harness.store.session(worker))
        cwd = Path(harness.store.session(worker)["cwd"])
        (cwd / "tools" / "serve.py").write_text("print('serving better')\n")
        await runtime.owner_send(worker, "Report done: again")
        await until(lambda: ("report", "again") in harness.kinds(worker), 30)
        opened = [json.loads(line) for line in starts.read_text().splitlines()]
        assert [entry["disabled_servers"] for entry in opened] == [None, ["x"]]
        # Said quietly, under Handled for you with Turn on (E123), as for a Copilot worker.
        [entry] = [e for e in runtime.handled.view() if e["kind"] == "servers"]
        assert entry["text"].startswith("Kept its MCP server x off for “")
        assert worker not in runtime.settings_held, "never a wait"
    finally:
        await runtime.stop()


async def test_a_closed_claude_workers_worktree_goes_once_its_process_has_ended(
    tmp_path, claude_on_path, monkeypatch
):
    """Closed, a Claude worker's own process (in its worktree) ends with it; its worktree goes
    then, not kept as one "a program runs in it" (live E16: Chief of Staff looked while that
    process was still ending, and kept the worktree until it looked again)."""
    monkeypatch.setenv("FAKE_CLAUDE_EXIT_DELAY", "1")  # As Claude takes a moment to end.
    harness, runtime, worker, cwd = await claude_in_worktree(tmp_path)
    assert cwd.is_dir()
    await runtime.workers.close(worker, by="you")
    await until(lambda: not cwd.exists(), 20)
    kept = json.loads(harness.store.get(f"storage:kept:{worker}") or '{"trees": []}')
    assert kept["trees"] == [], kept
    await runtime.stop()


async def test_an_unsandboxed_claude_worker_is_never_held_for_its_folders_settings(
    tmp_path, claude_on_path, monkeypatch
):
    """The worker sandbox off (the default), its commands run as the owner and could do what
    its folder's Claude settings would: Chief of Staff neither holds it for them nor looks at
    them (as its turns and subagents start, before its turns), and hands it to a terminal (the
    owner's choice: no wait for their word, no cost per turn)."""
    harness, runtime, worker, cwd = await claude_in_worktree(tmp_path)
    looked = []

    def counting(name: str):
        real = getattr(runtime, name)

        async def counted(row, *args):
            looked.append(name)
            return await real(row, *args)

        monkeypatch.setattr(runtime, name, counted)

    counting("settings_verdict")
    counting("settings_look")
    try:
        assert not runtime.sandboxed(harness.store.session(worker))
        (cwd / ".mcp.json").write_text('{"mcpServers": {"x": {"command": "true"}}}')
        (cwd / ".claude" / "agents").mkdir(parents=True)
        (cwd / ".claude" / "agents" / "helper.md").write_text("---\nname: helper\n---\nHi\n")
        assert await runtime.agent_subagent(worker, "Agent", {"subagent_type": "helper"}) == ""
        await runtime.owner_send(worker, "Report done: next")
        await until(lambda: ("report", "next") in harness.kinds(worker), 30)
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        assert worker not in runtime.settings_held
        assert not [m for m in harness.store.messages(worker) if m["meta"].get("agent_settings")]
        assert not runtime.disabled_servers(harness.store.session(worker))
        assert (await runtime.terminal_command(worker))["agent"] == "claude"
        assert looked == [], "nothing of them looked at"
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_a_follow_up_after_the_sandbox_went_on_mid_turn_runs_in_a_sandboxed_claude(
    tmp_path, claude_on_path
):
    """Live H4: the worker sandbox turned on while a Claude worker runs a command; the owner's
    follow-up, sent before that turn is over, was steered into it, in its process started
    unsandboxed (its `touch` outside its folders ran). It waits for that turn's end now and
    runs in its next process, sandboxed."""
    _, runs = claude_on_path
    harness, runtime = await started(tmp_path)
    runtime.sandbox_host = True
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")
        result = await spawn_on(
            harness, runtime, title="Wait", agent="claude",
            instructions="Run the shell command `sleep 3` then Report done: first",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: runtime.states[worker].steps, 20)
        old = harness.store.settings()
        new = old.model_copy(update={"worker_sandbox": True})
        harness.store.save_settings(new)
        await runtime.settings_changed(old, new)
        (task,) = runtime.tasks.for_session(worker)
        await runtime.task_actions.follow_up(task["id"], "Report done: second")
        await until(lambda: ("report", "second") in harness.kinds(worker), 30)
        started_as = [
            json.loads(argv[argv.index("--settings") + 1])["sandbox"]["enabled"]
            for argv in map(json.loads, runs.read_text().splitlines())
            if "--input-format" in argv
        ]
        assert started_as == [False, True], "the follow-up in a process of its own, sandboxed"
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_a_folder_handed_to_an_unsandboxed_claude_worker_is_kept_as_handed_out(
    tmp_path, claude_on_path
):
    """Its folder's settings as handed out are kept all the same (once, before it runs anything
    there; nothing at its turns): the sandbox turned on later, it goes on with them as they
    were, not held as settings Chief of Staff never saw."""
    from test_round7_split import commit, published, run

    app = published(tmp_path, "app")
    (app / ".claude").mkdir()
    commit(app, ".claude/settings.json", '{"permissions": {"allow": []}}\n')
    run("git", "push", "-q", "origin", "main", cwd=app)
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)]))
    runtime.sandbox_host = True
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")
        asked_in_place(runtime, "With Claude, do it directly in my folder, no worktree.")
        result = await spawn_on(
            harness, runtime, title="Feature", agent="claude", project=str(app), in_place=True,
            instructions="Report done: made",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        assert not runtime.sandboxed(harness.store.session(worker))
        old = harness.store.settings()
        new = old.model_copy(update={"worker_sandbox": True})
        harness.store.save_settings(new)
        await runtime.settings_changed(old, new)
        assert runtime.sandboxed(harness.store.session(worker))
        await runtime.owner_send(worker, "Report done: again")
        await until(lambda: ("report", "again") in harness.kinds(worker), 30)
        assert worker not in runtime.settings_held
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_turning_the_sandbox_off_lets_a_claude_worker_held_for_its_settings_go_on(
    tmp_path, claude_on_path
):
    """Held for its folder's changed settings while sandboxed: the sandbox turned off, nothing
    holds it, and what waited for it goes on (no Use these settings needed)."""
    harness, runtime, worker, cwd = await claude_in_worktree(tmp_path, sandboxed=True)
    try:
        (cwd / ".mcp.json").write_text('{"mcpServers": {"x": {"command": "true"}}}')
        (task,) = runtime.tasks.for_session(worker)
        await runtime.task_actions.follow_up(task["id"], "Report done: next")
        await until(lambda: worker in runtime.settings_held, 10)
        old = harness.store.settings()
        new = old.model_copy(update={"worker_sandbox": False})
        harness.store.save_settings(new)
        await runtime.settings_changed(old, new)
        await until(lambda: ("report", "next") in harness.kinds(worker), 30)
        assert worker not in runtime.settings_held
        assert harness.store.session(worker)["activity"] != SETTINGS_WAIT
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_a_replaced_git_folder_keeps_a_claude_worker_from_a_terminal(
    tmp_path, claude_on_path
):
    """A sandboxed worker's worktree's folder in the repository replaced since Chief of Staff
    first saw it (git there could run what the worker put in its place): not handed to the
    owner's terminal, whose Claude would run git there; said with Use this .git."""
    harness, runtime, worker, _ = await claude_in_worktree(tmp_path, sandboxed=True)
    try:
        await runtime.detach(worker)
        (checkout,) = runtime.workspaces.checkouts(harness.store.session(worker))
        admin = Path(checkout["admin"])
        shutil.copytree(admin, tmp_path / "swapped")
        shutil.rmtree(admin)
        (tmp_path / "swapped").rename(admin)
        with pytest.raises(ValueError, match=r"was replaced since Chief of Staff first saw it"):
            await runtime.terminal_command(worker)
    finally:
        await runtime.stop()


@pytest.mark.usefixtures("sandbox_holds")
async def test_a_sandboxed_claude_worker_given_the_owners_checkout_to_read_cannot_write_it(
    tmp_path, claude_on_path, monkeypatch
):
    """Claude's sandbox lets a command write the folder it runs in, whatever its writable
    folders are (2.1.322, contract test): a sandboxed worker given the owner's checkout to read
    (its folder) has it held read-only there, so a command that writes it fails whatever else
    lets it through. A worker's own worktree is not held."""
    from test_round7_split import published

    starts = tmp_path / "starts.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_STARTS", str(starts))
    app = published(tmp_path, "app")
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)], worker_sandbox=True))
    runtime.sandbox_host = True
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")  # (Its version's check: its sandbox holds.)
        for isolate in (False, True):
            result = await spawn_on(
                harness, runtime, title="Read", agent="claude", project=str(app),
                isolate=isolate, instructions="Run the shell command `touch notes.txt`. Report "
                "done: tried",
            )  # fmt: skip
            worker = result["session_id"]
            await until(lambda w=worker: harness.store.session(w)["status"] == "done", 30)
            row = harness.store.session(worker)
            assert runtime.sandboxed(row)
            start = [json.loads(line) for line in starts.read_text().splitlines()][-1]
            held = row["cwd"] in start["deny_write"]  # (Its real path, as held.)
            assert held is not isolate, (isolate, start["deny_write"])
            assert (Path(row["cwd"]) / "notes.txt").exists() is isolate
        assert not (app / "notes.txt").exists(), "the owner's checkout: not written"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("sandboxed", [False, True])
async def test_a_claude_worker_in_its_worktree_never_writes_the_owners_checkout(
    tmp_path, claude_on_path, monkeypatch, sandboxed
):
    """Live r77 F1 as it went: a Claude worker in its own worktree of the owner's checkout,
    asking first, is told to write AGENTS.md there; the Router continues it to try again; the
    owner lets it act on its own (its process starts anew) and asks once more. Each Write is
    refused (the third went through: acting on its own, only a checkout given to read was
    held), saying where its worktree is; there, the same Write goes through."""
    if sandboxed:
        monkeypatch.setitem(PASSED, "sandbox", "")
    app = tmp_path / "app"
    write = f"Write the file `{app / 'AGENTS.md'}`."
    harness, runtime, worker, cwd = await claude_in_worktree(
        tmp_path, Settings(worker_yolo=False), f"{write} Report done: first", sandboxed
    )

    def refused() -> list[str]:  # (Its report comes before its Write, in the stand-in.)
        return [
            text for kind, text in harness.kinds(worker)
            if kind == "notice" and "owner's own checkout" in text and str(cwd) in text
        ]  # fmt: skip

    def tried(times: int) -> bool:  # Refused (0.1.52 said "Writing outside…", asking first).
        notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
        said = [text for text in notices if "owner's own checkout" in text or "outside" in text]
        return len(said) >= times or (app / "AGENTS.md").exists()

    try:
        assert not runtime.yolo(harness.store.session(worker))
        await until(lambda: tried(1), 30)
        (task,) = runtime.tasks.for_session(worker)
        await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                        task_id=task["id"], text=f"{write} Report done: second")  # fmt: skip
        await until(lambda: tried(2), 30)
        await runtime.set_session_yolo(worker, "on")
        await runtime.owner_send(worker, f"{write} Report done: third")
        await until(lambda: tried(3), 30)
        assert not (app / "AGENTS.md").exists(), "the owner's checkout: never written"
        await runtime.owner_send(worker, "Write the file `AGENTS.md`. Report done: fourth")
        await until(lambda: (cwd / "AGENTS.md").exists(), 30)  # Its own worktree: written.
        assert len(refused()) == 3, harness.kinds(worker)
        assert runtime.sandboxed(harness.store.session(worker)) is sandboxed
    finally:
        await runtime.stop()


async def test_a_claude_workers_mcp_tool_that_needs_an_account_connected_has_one_card(
    tmp_path, claude_on_path
):
    """E116 on Claude: its MCP call's server and tool are named as Copilot's are, so a failure
    saying the account must be connected is the same shared card."""
    acme = Path(__file__).parent.parent / "scripts" / "acme_auth_result_mcp.py"
    server = {
        "type": "local",
        "command": sys.executable,
        "args": [str(acme)],
        "env": {
            "ACME_AUTH_MARKER": str(tmp_path / "never"),
            "ACME_AUTH_URL": "https://auth.acme.test/connect",
        },
        "tools": ["*"],
    }
    harness, runtime = await started(tmp_path, Settings(mcp_servers={"acme": server}))
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await spawn_on(
            harness, runtime, title="Search", agent="claude",
            instructions="Call the MCP tool search_acme of acme with the query 'notes'. Report "
            "done: x",
        )  # fmt: skip
        await until(lambda: [d for d in harness.store.drafts() if d["kind"] == "connection"], 30)
        (card,) = [d for d in harness.store.drafts() if d["kind"] == "connection"]
        assert card["text"] == "acme needs you to connect Acme Search for Claude Code"
        assert card["target"]["url"] == "https://auth.acme.test/connect"
        assert card["target"]["app"] == "Claude Code"
    finally:
        await runtime.stop()


async def test_a_sandboxed_claude_workers_commands_use_its_own_caches(
    tmp_path, claude_on_path, monkeypatch
):
    """Its tools pointed at workers' own caches, as a Copilot worker's are: the same init
    script, which Claude sources before each of its commands (CLAUDE_ENV_FILE)."""
    monkeypatch.setitem(PASSED, "sandbox", "")
    starts = tmp_path / "starts.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_STARTS", str(starts))
    harness, runtime = await started(tmp_path, Settings(worker_sandbox=True))
    runtime.sandbox_host = True
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")  # (Its version's check: its sandbox holds.)
        result = await spawn_on(
            harness, runtime, title="Cache", agent="claude",
            instructions="Run the shell command `echo $npm_config_cache > seen`. Report done: x",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        (start,) = [json.loads(line) for line in starts.read_text().splitlines()]
        script = Path(start["env_file"])
        assert script == runtime.cache_scripts / worker / "init.sh"
        seen = Path(harness.store.session(worker)["cwd"]) / "seen"
        assert seen.read_text().strip() == str(runtime.cache_tier / "npm")
        # Nor does it run hooks, which Claude runs outside its sandbox: its tooltip and Claude's
        # row in Settings say so.
        assert start["hooks_off"]
        notes = runtime.view(harness.store.session(worker))["agent_notes"]
        assert "Your Claude hooks are off for it" in notes
        found = await runtime.look_for_agents()
        (entry,) = [agent for agent in found["agents"] if agent["name"] == "claude"]
        assert entry["sandbox_note"] == "Sandboxed Claude workers don't run hooks."
    finally:
        await runtime.stop()


@pytest.mark.parametrize("sandboxed", [False, True], ids=["unsandboxed", "sandboxed"])
async def test_a_claude_workers_commands_never_see_the_owners_github_or_slack_tokens(
    tmp_path, claude_on_path, monkeypatch, sandboxed
):
    """0.1.77 (QA, again in 0.1.76): a GitHub or Slack token in the environment Chief of Staff
    started in reached a Claude worker's commands as it was. Claude's own process keeps them (an
    MCP server of the owner's may sign in with one); the init script it sources before each
    command (CLAUDE_ENV_FILE) unsets them, a sandboxed worker's with its caches. The rest of the
    environment is as it was."""
    github = "ghp_" + "a1B2" * 9
    tokens = {
        "GH_TOKEN": github,
        "GITHUB_TOKEN": github,
        "COPILOT_GITHUB_TOKEN": github,
        "SLACK_BOT_TOKEN": "xoxb-" + "fake-" * 3,  # (Built: whole, gitleaks reads a key.)
        "HOMEBREW_GITHUB_API_TOKEN": github,  # By its form.
    }
    for name, value in tokens.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PLAIN_SETTING", "kept")
    names = [*tokens, "PLAIN_SETTING"]
    show = tmp_path / "show.sh"
    show.write_text("".join(f'echo "{name}=${{{name}-}}"\n' for name in names))
    command = f"sh {shlex.quote(str(show))} > seen"
    starts = tmp_path / "starts.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_STARTS", str(starts))
    if sandboxed:
        monkeypatch.setitem(PASSED, "sandbox", "")
    harness, runtime = await started(tmp_path, Settings(worker_sandbox=sandboxed))
    runtime.sandbox_host = sandboxed
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        await runtime.connect_agent("claude")
        result = await spawn_on(
            harness, runtime, title="Look", agent="claude",
            instructions=f"Run the shell command `{command}`. Report done: x",
        )  # fmt: skip
        worker = result["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        (start,) = [json.loads(line) for line in starts.read_text().splitlines()]
        assert start["environment"]["GH_TOKEN"] == github, "Claude's own process keeps them"
        assert Path(start["env_file"]) == runtime.cache_scripts / worker / "init.sh"
        seen = Path(harness.store.session(worker)["cwd"]) / "seen"
        assert seen.read_text().splitlines() == [f"{name}=" for name in tokens] + [
            "PLAIN_SETTING=kept"
        ]
    finally:
        await runtime.stop()


async def test_a_claude_worker_resuming_is_never_another_claude_window(
    tmp_path, claude_on_path, monkeypatch
):
    """Its own process resuming its session (`claude --resume <id>`, its sessions/ file) is
    Chief of Staff's from its start, before it is ready: never "open in another Claude window"
    (that would show it so, keep it from being let go of, and refuse what it is sent)."""
    from chiefofstaff.backend import process_table

    harness, runtime, worker, _ = await claude_worker(tmp_path, "Report done: ready")
    try:
        await runtime.detach(worker)
        monkeypatch.setenv("FAKE_CLAUDE_INIT_DELAY", "3")
        opening = asyncio.ensure_future(runtime.session_for(worker))
        session = backend_claude.dashed(runtime.copilot_id(worker))

        def resuming() -> bool:  # (Its process resuming: `claude … --resume <id>`.)
            return any(
                backend_claude.claude_program(command)
                and "--resume" in command
                and session in command
                for _, command in process_table().values()
            )

        await until(resuming, 15)
        backend, _ = runtime.connection("claude")
        assert not {session, worker.replace("-", "")} & set(await backend.open_elsewhere())
        await runtime.workers.refresh_elsewhere()
        assert not runtime.is_elsewhere(harness.store.session(worker))
        assert await opening
    finally:
        await runtime.stop()


async def set_aside(runtime, task: str):
    """A finished task the owner cancels: the first cancel asks again, the second sets it aside."""
    with pytest.raises(ValueError, match="cancel again to set it aside"):
        await runtime.task_actions.cancel(task)
    await runtime.task_actions.cancel(task)


def kept_crons(worker: str) -> dict:
    """The crons the stand-in keeps with a worker's conversation: what a resume brings back."""
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    return json.loads((home / "sessions" / f"{worker}.json").read_text()).get("crons") or {}


@pytest.mark.parametrize("live", [True, False], ids=["live", "let-go-of"])
async def test_schedules_that_end_with_a_task_are_deleted_in_claude_before_a_terminal_gets_it(
    tmp_path, claude_on_path, monkeypatch, live
):
    """Claude brings a session's crons back with its conversation unless a CronDelete named
    them (2.1.322), so a resume, or `claude --resume` in the owner's terminal, would run them
    outside Chief of Staff. Once its task is set aside they are deleted in Claude itself, in its
    process (opened for that, and let go of after, where none runs); only then is it handed to a
    terminal."""
    from chiefofstaff import workers as workers_module

    monkeypatch.setenv("FAKE_CLAUDE_FIRE_SECONDS", "600")
    harness, runtime, worker, task = await claude_worker(
        tmp_path, "Report done: set. Schedule 'Run the shell command `echo tick`' every minute."
    )
    try:
        await until(lambda: harness.store.get(f"agentschedules:{worker}"), 10)
        await until(lambda: len(kept_crons(worker)) == 1, 10)
        if not live:
            # Chief of Staff takes its turn's end (session.idle) a loop step after Claude ends it.
            await until(lambda: not runtime.states[worker].busy, 10)
            later = time.time() + workers_module.RELEASE_IDLE + 1
            runtime.store.set(f"scheduleshold:{worker}", "1")  # (Else they keep its process.)
            assert await runtime.workers.release_idle(later) == [worker]
            runtime.store.delete(f"scheduleshold:{worker}")
        await set_aside(runtime, task)
        deleted = ("notice", "Its schedules are deleted in Claude: none comes back.")
        await until(lambda: deleted in harness.kinds(worker), 30)
        assert kept_crons(worker) == {}, "nothing for a resume to bring back"
        assert not harness.store.get(f"schedulesdelete:{worker}")
        assert runtime.states.is_live(worker) is live, "opened for this only, then let go of"
        assert (await runtime.terminal_command(worker))["agent"] == "claude"
    finally:
        await runtime.stop()


async def test_schedules_claude_did_not_delete_keep_a_worker_from_a_terminal(
    tmp_path, claude_on_path, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_FIRE_SECONDS", "600")
    monkeypatch.setenv("FAKE_CLAUDE_KEEPS_SCHEDULES", "1")
    harness, runtime, worker, task = await claude_worker(
        tmp_path, "Report done: set. Schedule 'Run the shell command `echo tick`' every minute."
    )
    try:
        await until(lambda: harness.store.get(f"agentschedules:{worker}"), 10)
        await set_aside(runtime, task)
        await until(
            lambda: any(
                t.startswith("Its schedules are not deleted") for _, t in harness.kinds(worker)
            ),
            30,
        )
        assert any("Claude still lists 1 of them." in t for _, t in harness.kinds(worker))
        assert len(kept_crons(worker)) == 1
        # Handed to a terminal: why not, and what lets it.
        with pytest.raises(ValueError, match="Deleting them there failed") as refused:
            await runtime.terminal_command(worker)
        assert str(refused.value) == (
            "Its schedules ended with its task but are still in its Claude conversation, where "
            "they would run in your terminal. Deleting them there failed: Claude still lists 1 "
            "of them. Chief of Staff asks it again as you try again; or tell it in its chat to "
            "delete its schedules (CronDelete), then try again."
        )
    finally:
        await runtime.stop()


@pytest.mark.parametrize("address", ["cos-{short}", "worker:{short}", "{id}"])
async def test_a_claude_workers_message_to_another_worker_is_its_tell_session(
    tmp_path, claude_on_path, address
):
    """SendMessage to one of Chief of Staff's workers, by its Claude session's name or as Chief
    of Staff names it to workers (worker:<id>, its id: live G8 asked the owner instead)."""
    harness, runtime, first, _ = await claude_worker(tmp_path, "Report done: first")
    try:
        to = address.format(short=first[:8], id=first)
        result = await spawn_on(
            harness, runtime, title="Second", agent="claude",
            instructions=f"Message {to}: 'the API moved'. Report done: told",
        )  # fmt: skip
        second = result["session_id"]
        await until(lambda: harness.store.session(second)["status"] == "done", 30)
        # (Its report comes first, then its message: the report does not say it is sent.)
        await until(lambda: any(m["kind"] == "tell" for m in harness.store.messages(second)))
        told = [m for m in harness.store.messages(second) if m["kind"] == "tell"]
        assert [(m["text"], m["meta"]["target"]) for m in told] == [("the API moved", first)]
        router = [m["text"] for m in harness.store.messages(harness.router_id)]
        assert not any("the API moved" in text and "Claude session" in text for text in router)
    finally:
        await runtime.stop()


async def test_another_claude_sessions_message_to_a_worker_is_shown_as_its_and_admitted(
    tmp_path, claude_on_path, monkeypatch
):
    inbox = tmp_path / "inbox.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_INBOX", str(inbox))
    harness, runtime, worker, _ = await claude_worker(tmp_path, "Report done: ready")
    try:
        inbox.write_text(json.dumps({"name": "alice", "pid": 4242, "text": "Reply with just: hi"}))
        await until(lambda: ("assistant", "hi") in harness.kinds(worker), 30)
        (inbound,) = [m for m in harness.store.messages(worker) if m["kind"] == "inbound"]
        assert (inbound["text"], inbound["meta"]) == (
            "Reply with just: hi",
            {"claude_session": "alice"},
        )
    finally:
        await runtime.stop()


async def test_a_claude_workers_notification_is_its_own_in_chief_of_staff(tmp_path, claude_on_path):
    harness, runtime, worker, _ = await claude_worker(
        tmp_path, "Notify me: 'Build is green'. Report done: notified"
    )
    try:
        await until(lambda: ("notice", "Notified you: Build is green") in harness.kinds(worker))
    finally:
        await runtime.stop()


async def test_a_claude_workers_worktrees_go_with_its_checkouts_when_it_closes(
    tmp_path, claude_on_path
):
    from test_round7_split import published

    app = published(tmp_path, "app")
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)]))
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(
            harness, runtime, title="Feature", agent="claude", project=str(app), isolate=True,
            instructions="Run the shell command `git worktree add -q -b worktree-feat "
            ".claude/worktrees/feat`. Enter the worktree at .claude/worktrees/feat. Report "
            "done: made",
        )  # fmt: skip
        worker = result["session_id"]
        cwd = Path(harness.store.session(worker)["cwd"])
        tree = cwd / ".claude" / "worktrees" / "feat"
        await until(lambda: str(tree) in harness.store.session(worker)["repos"], 30)
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        await call_tool(runtime, "close_worker", harness.router_id, session_id=worker)
        await until(lambda: not tree.exists() and not cwd.exists(), 30)

        def listed() -> str:
            return subprocess.run(
                ["git", "worktree", "list"], cwd=app, capture_output=True, text=True, check=True
            ).stdout

        # Out of its place first, then deleted, and git told (0.1.46's removal, in the trash).
        await until(lambda: "feat" not in listed() and str(cwd) not in listed(), 30)
    finally:
        await runtime.stop()


# Its models: Claude Code's aliases, and the exact models they stand for, to pin


PINNED, OLDER = "claude-opus-5-5", "claude-opus-4-8"
# As Claude Code 2.1.322 lists them to a worker (its initialize), with a row by version.
LISTED_MODELS = [
    {"value": "default", "displayName": "Default (recommended)", "resolvedModel": PINNED,
     "description": "Use the default model (currently Opus 5.5) · $4/$20 per Mtok"},
    {"value": "opus", "displayName": "Opus", "resolvedModel": PINNED,
     "description": "Opus 5.5 · Best for everyday, complex tasks",
     "supportedEffortLevels": ["low", "high"]},
    {"value": "haiku", "displayName": "Haiku", "resolvedModel": "claude-haiku-5-5",
     "description": "Haiku 5.5 · Fastest for quick answers"},
    {"value": OLDER, "displayName": "Opus 4.8", "resolvedModel": OLDER},
]  # fmt: skip


async def test_its_models_are_the_aliases_and_the_exact_models_they_stand_for_to_pin(
    tmp_path, claude_on_path, monkeypatch
):
    """The owner's (0.1.53): a Claude worker's Model menu had only Claude Code's aliases (its
    resolvedModel dropped), so no exact version could be pinned, and the check's own list
    (a made-up key's account) could take the place of the account's. Now each alias says the
    exact model it stands for, and each such model is a choice of its own (with its alias's
    efforts), pinned as a Codex worker's is; the check's list is never kept."""
    monkeypatch.setenv("FAKE_CLAUDE_INIT", json.dumps({"models": LISTED_MODELS}))
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        models = await runtime.agent_models("claude")
        assert [(m["id"], m["name"], m.get("resolved")) for m in models] == [
            ("default", "Claude Code's default", PINNED),
            ("opus", "Opus", PINNED),
            ("haiku", "Haiku", "claude-haiku-5-5"),
            (OLDER, "Opus 4.8", OLDER),
            (PINNED, "Opus 5.5", PINNED),
            ("claude-haiku-5-5", "Haiku 5.5", "claude-haiku-5-5"),
        ]
        assert next(m for m in models if m["id"] == PINNED)["efforts"] == ["low", "high"]
        view = await runtime.set_agent_model(worker, PINNED, "high", "")
        assert view["model_choice"] == PINNED
        listed = await call_tool(runtime, "list_sessions", harness.router_id)
        assert PINNED in listed.text_result_for_llm
        # The check's worker (offline, a made-up key's account) lists only aliases: not kept.
        process = runtime.states.handle(worker).worker
        process.checking = True
        process.read_back({**process.initialized, "models": [{"value": "check-only"}]})
        runtime.agent_models_cache.clear()
        assert [m["id"] for m in await runtime.agent_models("claude")][:2] == ["default", "opus"]
    finally:
        await runtime.stop()


def starting(runtime, worker: str, before=None):
    """Its Claude process as its turn starts (not `before`, one killed already), else None."""
    session = runtime.states.handle(worker)
    process = getattr(session, "worker", None)
    if process is None or process is before or not (process.starting or process.turn):
        return None
    return process


async def killed_while_starting(runtime, worker: str, over=lambda: False, before=None):
    """Its Claude process (and what runs under it) killed as its first prompt waits its turn in
    Claude's queue: before Claude wrote anything of its conversation (FAKE_CLAUDE_SAVES_LATE).
    Not `before` (killed already), nor once it is `over` (failed: none starts). The process."""
    await until(lambda: starting(runtime, worker, before) or over(), 30)
    if over():
        return None
    process = starting(runtime, worker, before)
    for _ in range(20):  # (A loaded machine's `ps` can come back empty.)
        if pids := await asyncio.to_thread(process.processes):
            break
        await asyncio.sleep(0.1)
    assert pids
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    return process


@pytest.mark.parametrize("how", ["restart", "retry"])
async def test_a_claude_worker_killed_while_starting_starts_afresh_with_its_task(
    tmp_path, claude_on_path, monkeypatch, how
):
    """Bug bash RA-1: under load, a Claude worker killed while still starting (before Claude
    wrote its conversation) was resumed into a conversation Claude never had ("No conversation
    found with session ID"), and failed; Retry failed the same way, for ever. One whose
    conversation was never made starts a fresh one, given what it was sent (its task with it):
    as it is started again, or (killed twice: it failed) on Retry."""
    monkeypatch.setenv("FAKE_CLAUDE_SAVES_LATE", "1")
    monkeypatch.setenv("FAKE_CLAUDE_GATE_DELAY", "3")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(harness, runtime, title="Fix it", agent="claude",
                                instructions="Report done: Fixed it.")  # fmt: skip
        worker, task = result["session_id"], result["task_id"]
        first = await killed_while_starting(runtime, worker)

        def failed() -> bool:
            return harness.store.session(worker)["status"] == "failed"

        if how == "retry":
            # Killed again as it starts once more: it fails (never a loop of starts).
            await killed_while_starting(runtime, worker, failed, first)
            await until(failed, 30)
            assert runtime.tasks.get(task)["status"] == "failed"
            monkeypatch.setenv("FAKE_CLAUDE_GATE_DELAY", "0")
            await runtime.task_actions.retry(task)
        await until(lambda: runtime.tasks.get(task)["status"] == "review", 60)
        assert runtime.tasks.get(task)["result"] == "Fixed it."
        said = [text for kind, text in harness.kinds(worker) if kind in {"error", "notice"}]
        assert not [text for text in said if "No conversation found" in text], said
    finally:
        await runtime.stop()


# A new Router's handover: what it knew, the owner's words quoted (not given to answer again).
HANDOVER = re.compile(r'<message from="system" type="handover">.*?</message>', re.DOTALL)


def given_claude(log: Path, text: str) -> int:
    """How many messages to Claude (any process of it) gave these words (not as quoted in a
    handover)."""
    if not log.exists():
        return 0
    found = 0
    for line in log.read_text().splitlines():
        content = (json.loads(line).get("message") or {}).get("content") or ""
        if not isinstance(content, str):
            content = " ".join(str(part.get("text") or "") for part in content)
        found += text in HANDOVER.sub("", content)
    return found


def handovers(log: Path) -> list[str]:
    """Each handover Claude (any process of it) was given."""
    if not log.exists():
        return []
    found = []
    for line in log.read_text().splitlines():
        content = (json.loads(line).get("message") or {}).get("content") or ""
        if not isinstance(content, str):
            content = " ".join(str(part.get("text") or "") for part in content)
        found += HANDOVER.findall(content)
    return found


async def test_a_role_on_claude_killed_before_its_first_message_goes_on_given_only_what_is_new(
    tmp_path, claude_on_path, monkeypatch
):
    """Code review of RA-1: the Router moved to Claude (a fresh conversation there), its process
    killed before its first message reached it; the owner's next message then gave Claude every
    message the Router ever had ("OLD-REQUEST…", handled on Copilot long before). A role switches
    conversations and keeps what the earlier ones had: one Claude never kept, never sent a
    message, goes on as it was (0.1.69: unsaid, nothing of it was lost), given only what is new
    and the handover of its move."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_SAVES_LATE", "1")
    harness, runtime = await started(tmp_path)
    router = harness.router_id
    try:
        await runtime.owner_send(router, "OLD-REQUEST-ALREADY-HANDLED")
        harness.session(router).emit("session.idle")
        await settle(runtime)
        await saved(runtime, {"claude": {"enabled": True}, "roles": {"router": "claude"}})
        assert runtime.agent(router) == "claude"
        await until(lambda: getattr(runtime.states.handle(router), "worker", None), 30)
        process = runtime.states.handle(router).worker
        for pid in await asyncio.to_thread(process.processes):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        await until(lambda: runtime.states.handle(router) is None, 30)
        await runtime.owner_send(router, "Hello NEW: reply with just: fresh")
        await until(lambda: ("assistant", "fresh") in harness.kinds(router), 60)
        assert given_claude(log, "Hello NEW") == 1
        assert given_claude(log, "OLD-REQUEST-ALREADY-HANDLED") == 0
        (handover,) = handovers(log)
        assert "earlier Router session on Copilot" in handover
        assert not any("could not be resumed" in text for _, text in harness.kinds(router))
    finally:
        await runtime.stop()


@pytest.mark.parametrize("made_by", ["this-version", "0.1.68"])
async def test_the_router_on_claude_not_written_to_yet_goes_on_unsaid_across_restarts(
    tmp_path, claude_on_path, monkeypatch, made_by
):
    """The owner's (0.1.68): the Router moved to Claude, and Chief of Staff restarted twice (an
    update) before they wrote to it: each restart said "The Router's Claude session could not be
    resumed (… it has no conversation …): a fresh one took over, with a summary of what it
    knew", and put another one, as unused, in its place. Claude keeps a conversation only from
    its first message (2.1.335: none of one let go of before it), so nothing was lost: it goes
    on as it was, unsaid, and its first message brings what the move gave it to know; also one
    0.1.68 made (no `agentfresh:`, its handover still waiting). One that had turns and lost
    them still says so."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_SAVES_LATE", "1")
    harness, runtime = await started(tmp_path)
    router = harness.router_id
    try:
        await runtime.owner_send(router, "Remember: the launch is on FRIDAY-42.")
        harness.session(router).emit("session.idle")
        await settle(runtime)
        await saved(runtime, {"claude": {"enabled": True}, "roles": {"router": "claude"}})
        assert runtime.agent(router) == "claude"
        conversation = runtime.copilot_id(router)
        assert harness.store.get(f"agentfresh:{conversation}")
        if made_by == "0.1.68":
            harness.store.delete(f"agentfresh:{conversation}")
    finally:
        await runtime.stop()

    def renewed(harness) -> list[str]:
        return [text for kind, text in harness.kinds(router) if "could not be resumed" in text]

    async def restarted():
        harness = Harness(tmp_path / "data")
        runtime = await harness.connect()
        await until(lambda: runtime.states.handle(router) is not None, 30)
        return harness, runtime

    for _ in range(2):
        harness, runtime = await restarted()
        try:
            assert not renewed(harness)
            assert runtime.copilot_id(router) == conversation, "the same, never replaced"
        finally:
            await runtime.stop()
    harness, runtime = await restarted()
    try:
        await runtime.owner_send(router, "Hello: reply with just: here")
        await until(lambda: ("assistant", "here") in harness.kinds(router), 60)
        (handover,) = handovers(log)
        assert "earlier Router session on Copilot" in handover and "FRIDAY-42" in handover
        assert not renewed(harness) and runtime.copilot_id(router) == conversation
    finally:
        await runtime.stop()
    # Written to: resumed as it is.
    harness, runtime = await restarted()
    try:
        assert not renewed(harness) and runtime.copilot_id(router) == conversation
    finally:
        await runtime.stop()
    # Its conversation lost (gone from Claude): a fresh one, with a summary, said.
    (Path(os.environ["FAKE_CLAUDE_HOME"]) / "sessions" / f"{conversation}.json").unlink()
    harness, runtime = await restarted()
    try:
        assert renewed(harness) == [
            "The Router's Claude session could not be resumed (Claude Code could not start this "
            f"worker: it has no conversation {conversation}): a fresh one took over, with a "
            "summary of what it knew."
        ]
        assert runtime.copilot_id(router) != conversation
    finally:
        await runtime.stop()


async def test_the_watchdog_on_claude_not_used_yet_goes_on_unsaid_after_a_restart(
    tmp_path, claude_on_path, monkeypatch
):
    """As the Router's (above), a role that never has a handover: the Watchdog put on Claude and
    not used before a restart goes on as it was, not renewed."""
    monkeypatch.setenv("FAKE_CLAUDE_SAVES_LATE", "1")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}, "roles": {"watchdog": "claude"}})
        watchdog = await runtime.watchdog.session_id()
        assert runtime.agent(watchdog) == "claude"
        conversation = runtime.copilot_id(watchdog)
        assert not harness.store.get(f"preamble:{watchdog}")
    finally:
        await runtime.stop()
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await runtime.session_for(watchdog)
        assert runtime.copilot_id(watchdog) == conversation
        assert not [text for _, text in harness.kinds(watchdog) if "could not be resumed" in text]
    finally:
        await runtime.stop()


async def test_a_helper_rerun_on_claude_killed_while_starting_is_given_only_this_run(
    tmp_path, claude_on_path, monkeypatch
):
    """Code review of RA-1: a helper's run again is a fresh conversation of its own, its earlier
    runs' messages kept in its timeline; killed before Claude kept any of it, it was given them
    all again. Only what went to that conversation goes again."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_SAVES_LATE", "1")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}, "roles": {"helpers": "claude"}})
        first = await runtime.toolset.start_special(
            "learner", "Learn how you work", "FIRST-RUN: reply with just: ok"
        )
        helper = first["session_id"]
        assert runtime.agent(helper) == "claude"
        await until(lambda: harness.store.session(helper)["closed_at"], 60)
        assert given_claude(log, "FIRST-RUN") == 1
        monkeypatch.setenv("FAKE_CLAUDE_GATE_DELAY", "3")
        second = await runtime.toolset.start_special(
            "learner", "Learn how you work", "SECOND-RUN: reply with just: second"
        )
        assert second["session_id"] == helper
        await killed_while_starting(runtime, helper)
        await until(lambda: given_claude(log, "SECOND-RUN") >= 2, 60)
        await until(lambda: runtime.tasks.get(second["task_id"])["status"] == "done", 60)
        assert given_claude(log, "FIRST-RUN") == 1, "never its earlier run's"
    finally:
        await runtime.stop()


async def test_a_claude_refusal_is_said_so_and_its_task_stays_open(tmp_path, claude_on_path):
    """0.1.73 (blocked turn): Claude Code's refusal (stop_reason "refusal"; 2.1.335's
    model_refusal_no_fallback says its request's id) failed a Claude worker with its raw words
    ("API Error: … can't help with this. Start a new session to continue."), its task with it,
    and the Router was told them; while that message is in its conversation, every turn on that
    model is refused again. Now one line says so with that reference, counted while it repeats;
    the task stays open and nothing is passed on; on another model it answers."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        said = "Trip the safety classifier. Report done: x"
        made = await spawn_on(harness, runtime, title="Audit it", agent="claude", instructions=said)
        worker = made["session_id"]

        def lines() -> list[dict]:
            return [m for m in harness.store.messages(worker) if m["meta"].get("blocked")]

        def settled() -> bool:
            session = runtime.states.handle(worker)
            return harness.store.session(worker)["status"] != "working" and not (
                session and (session.worker.turn or session.worker.starting)
            )

        await until(lambda: lines() and settled(), 30)
        [line] = lines()
        assert line["text"] == (
            "claude-fake-1 blocked its reply (safety refusal) · ref req_011CXq7R…"
        )
        assert line["meta"]["blocked"]["ref"] == "req_011CXq7RefusedByTheFake"
        assert runtime.tasks.get(made["task_id"])["status"] == "running"
        assert harness.store.session(worker)["status"] != "failed"
        kinds = {m["kind"] for m in harness.store.messages(worker)}
        assert not kinds & {"error", "report"}, kinds
        assert not [
            m
            for m in harness.store.messages(harness.router_id)
            if m["kind"] == "inbound" and m["meta"].get("from") == worker
        ], "the Router is told nothing of it"

        await runtime.owner_send(worker, "Report done: after all.")
        await until(lambda: len(lines()) == 2 and settled(), 30)
        assert lines()[-1]["text"] == (
            "claude-fake-1 blocked its reply again (safety refusal) · 2 times · ref req_011CXq7R…"
        )
        assert runtime.tasks.get(made["task_id"])["status"] == "running"

        await runtime.set_agent_model(worker, "sonnet", "", "")
        await runtime.owner_send(worker, "Report done: on another model.")
        await until(lambda: runtime.tasks.get(made["task_id"])["status"] in {"review", "done"}, 30)
        assert len(lines()) == 2
    finally:
        await runtime.stop()


async def test_leave_it_out_resumes_claude_from_before_the_refused_message(
    tmp_path, claude_on_path
):
    """0.1.73 (the owner's word on a blocked reply): Leave it out resumes the worker's Claude
    session at the transcript entry before the refused message (the parent of that message's
    entry: --resume-session-at, as 2.1.335 takes it). As 2.1.335, a resume that writes nothing
    leaves the refused branch in place: with nothing to give it again (its task reported), that
    point is kept until a message is written there, across a restart. Its next turn, on the same
    model, answers."""
    _, runs = claude_on_path
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(
            harness, runtime, title="Audit it", agent="claude", instructions="Report done: read it"
        )
        worker = made["session_id"]

        def lines() -> list[dict]:
            return [m for m in harness.store.messages(worker) if m["meta"].get("blocked")]

        def reports() -> int:
            return len([m for m in harness.store.messages(worker) if m["kind"] == "report"])

        def settled() -> bool:
            session = runtime.states.handle(worker)
            return harness.store.session(worker)["status"] != "working" and not (
                session and (session.worker.turn or session.worker.starting)
            )

        await until(lambda: reports() == 1 and settled(), 30)
        await runtime.owner_send(worker, "Trip the safety classifier.")
        await until(lambda: lines() and settled(), 30)
        transcript = backend_claude.transcript_of(worker)
        entries = [json.loads(line) for line in transcript.read_text().splitlines()]
        refused = next(
            e for e in entries if "Trip the safety classifier" in json.dumps(e.get("message"))
        )

        assert await runtime.leave_out(worker) == {"left_out": True}
        left = [m["text"] for m in harness.store.messages(worker) if m["meta"].get("left_out")]
        assert left == ["Trip the safety classifier."]
        assert harness.store.get(f"resumeat:{worker}") == refused["parentUuid"]
        assert lines()[-1]["meta"]["blocked"]["resolved"] == "left out"

        await runtime.stop()
        runtime = (await restarted(harness)).runtime
        await runtime.owner_send(worker, "Report done: after leaving it out.")
        await until(lambda: reports() == 2, 30)
        assert len(lines()) == 1, "answered on the same model: no line"
        resumed = [
            argv
            for argv in map(json.loads, runs.read_text().splitlines())
            if f"--resume-session-at={refused['parentUuid']}" in argv
        ]
        assert resumed, "resumed there"
        await until(lambda: not harness.store.get(f"resumeat:{worker}"), 30)
    finally:
        await runtime.stop()


async def test_leave_it_out_gives_claude_the_rest_again_on_the_same_model(tmp_path, claude_on_path):
    """QA RC1-2/RC1-3: the owner's message tripped Claude's classifier, and their next one was
    refused too (the first still in its conversation). Leave it out leaves out only the first;
    the next goes to it again at once, in a process resumed before the first, and is answered
    on the same model."""
    _, runs = claude_on_path
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(
            harness, runtime, title="Audit it", agent="claude", instructions="Report done: read it"
        )
        worker = made["session_id"]

        def lines() -> list[dict]:
            return [m for m in harness.store.messages(worker) if m["meta"].get("blocked")]

        def reports() -> int:
            return len([m for m in harness.store.messages(worker) if m["kind"] == "report"])

        def settled() -> bool:
            session = runtime.states.handle(worker)
            return harness.store.session(worker)["status"] != "working" and not (
                session and (session.worker.turn or session.worker.starting)
            )

        await until(lambda: reports() == 1 and settled(), 30)
        await runtime.owner_send(worker, "Trip the safety classifier.")
        await until(lambda: lines() and settled(), 30)
        await runtime.owner_send(worker, "Report done: the rest of it.")
        await until(lambda: lines()[-1]["meta"]["blocked"]["count"] == 2 and settled(), 30)
        assert reports() == 1, "refused too"
        transcript = backend_claude.transcript_of(worker)
        entries = [json.loads(line) for line in transcript.read_text().splitlines()]
        refused = next(
            e for e in entries if "Trip the safety classifier" in json.dumps(e.get("message"))
        )

        assert await runtime.leave_out(worker) == {"left_out": True}
        await until(lambda: reports() == 2 and settled(), 30)
        left = [m["text"] for m in harness.store.messages(worker) if m["meta"].get("left_out")]
        assert left == ["Trip the safety classifier."]
        assert len(lines()) == 2 and lines()[-1]["meta"]["blocked"]["resolved"] == "left out"
        assert any(
            f"--resume-session-at={refused['parentUuid']}" in argv
            for argv in map(json.loads, runs.read_text().splitlines())
        ), "resumed before the refused message"
        await until(lambda: not harness.store.get(f"resumeat:{worker}"), 30)
    finally:
        await runtime.stop()


# Page QA HC29-I1 (0.1.80 RC3): a Claude worker whose first request was held at its model past the
# start check (90 s) was failed as one its agent never started on, in Copilot's words. Claude Code
# shows a message only with its answer (its replay); the stand-in, as the real 2.1.335 for a
# message given with the repository's CLAUDE.md (with_docs), has no transcript entry the start
# check can match until then. What Claude says of its request (`requesting`) tells a slow answer
# from a start that never came.


def claude_process(runtime, row_id: str):
    """A Claude worker's own process (what reads its stream), once it has one; else None."""
    session = runtime.states.handle(row_id)
    if session is not None:
        return session.worker
    return runtime.agents["claude"].backend.workers.get(row_id)


def in_a_turn(runtime, row_id: str) -> bool:
    process = claude_process(runtime, row_id)
    return process is not None and process.turn is not None


def held_at(model: str, held: bool = True):
    """The stand-in's requests on `model` held at its model (slow-<model>), or answered."""
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    if held:
        (home / f"slow-{model}").write_text("")
    else:
        (home / f"slow-{model}").unlink()


async def test_a_first_answer_slower_than_the_start_check_is_waited_for(
    tmp_path, claude_on_path, monkeypatch
):
    """Its request said at its model (2.1.322 and later: `requesting`, naming the message), a
    slow first answer is no start that never came: checked on again, it reports once answered,
    nothing said of it, nothing named Copilot."""
    monkeypatch.setattr(delivery, "START_CHECK", 0.2)
    held_at("sonnet")  # (Its request in flight at its model.)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Slow", agent="claude", model="sonnet",
                              instructions="Report done: answered at last.")  # fmt: skip
        worker = made["session_id"]
        await until(lambda: in_a_turn(runtime, worker), 30)
        await asyncio.sleep(1.5)  # (Past several start checks.)
        assert harness.store.session(worker)["status"] != "failed", harness.kinds(worker)
        assert runtime.states[worker].awaiting, "still waited for: it has not shown yet"
        held_at("sonnet", held=False)  # (Answered.)
        await until(lambda: ("report", "answered at last.") in harness.kinds(worker), 30)
        assert [text for kind, text in harness.kinds(worker) if kind == "error"] == []
        assert runtime.states[worker].awaiting is None
    finally:
        await runtime.stop()


async def test_a_first_answer_that_never_comes_is_given_up_after_its_bound(
    tmp_path, claude_on_path, monkeypatch
):
    """A request at its model that is never answered is a start that never came once
    START_ANSWER has passed (not at the first check): the worker is failed in Claude's own name,
    its process ended (Retry sends the message again on a new one)."""
    monkeypatch.setattr(delivery, "START_CHECK", 0.2)
    monkeypatch.setattr(delivery, "START_ANSWER", 1.0, raising=False)
    held_at("sonnet")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Stuck", agent="claude", model="sonnet",
                              instructions="Report done: never.")  # fmt: skip
        worker, task = made["session_id"], made["task_id"]
        await until(lambda: in_a_turn(runtime, worker), 30)
        process = claude_process(runtime, worker)
        began = time.monotonic()
        await until(lambda: harness.store.session(worker)["status"] == "failed", 30)
        assert time.monotonic() - began >= 0.6, ("not at its first check", harness.kinds(worker))
        assert [text for kind, text in harness.kinds(worker) if kind == "error"] == [
            "Claude's model didn't answer the message in 1 min, so it was stopped: Retry sends "
            "it again."
        ]
        assert runtime.tasks.get(task)["status"] == "failed"
        await until(lambda: not process.alive(), 30)  # (Its turn stopped, its process ended.)
    finally:
        await runtime.stop()


async def test_a_message_claude_never_says_it_sent_is_said_in_claudes_name(
    tmp_path, claude_on_path, monkeypatch
):
    """A message whose request Claude never says is out (none of its `requesting`), still not in
    its conversation at the start check, is one it never started on, as for Copilot: said at once,
    in Claude's own name, not Copilot's."""
    monkeypatch.setattr(delivery, "START_CHECK", 0.2)
    monkeypatch.setattr(backend_claude.ClaudeWorker, "in_flight", lambda self: [], raising=False)
    held_at("sonnet")
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Silent", agent="claude", model="sonnet",
                              instructions="Report done: never.")  # fmt: skip
        worker = made["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "failed", 30)
        assert [text for kind, text in harness.kinds(worker) if kind == "error"] == [
            "Claude never started on the message: Retry sends it again."
        ]
    finally:
        await runtime.stop()
