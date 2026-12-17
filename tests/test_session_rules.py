"""A session keeps the rules it started with (0.1.75). Live, on 0.1.74: a worker on Codex made on
2026-11-23, when its rules said never to merge a PR, still said its rules forbid merging, though
0.1.74's let it ("source updates don't change this session's instructions"), and left the PR to
the owner. Codex keeps the developer instructions a thread started with (those thread/resume is
given are not used), and Claude Code the system prompt its session began with (one appended on
--resume is not), as each does live (offline probes, rel-0175); Copilot takes the system message
each resume gives it.

A session whose agent keeps its earlier rules is given the current ones once, on its next turn,
once they changed since it was given them: never again after a restart, nothing for one whose
rules did not change, nothing for one on Copilot (its resume gives them). Stand-ins only: Copilot
is the harness's fake client; Codex and Claude the stand-in CLIs on the PATH, which keep a
thread's instructions and a session's system prompt as those agents do."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import Harness, call_tool, settle
from test_backend_codex import turn_over
from test_restart_safe import restarted, started_with
from test_roles import PASSED, saved, until

from chiefofstaff import backend_claude
from chiefofstaff import runtime as runtime_module
from chiefofstaff.models import Settings
from chiefofstaff.roles import SLACK

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")

NEW_RULE = "- Merge the PRs your task needs merged yourself (a stand-in upgrade's rule)."
UPDATED = "Chief of Staff's rules for you were updated"


@pytest.fixture
def codex_log(tmp_path, monkeypatch, codex_installed):
    """What Chief of Staff asked the stand-in Codex, by method."""
    log = tmp_path / "codex-log.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))

    def read(method: str) -> list[dict]:
        if not log.exists():
            return []
        lines = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
        return [entry["params"] for entry in lines if entry.get("method") == method]

    return read


@pytest.fixture
def claude_log(tmp_path, monkeypatch, claude_on_path):
    """What the stand-in Claude was given (each message), and the system prompt each of its
    processes had (its session's, kept from its start)."""

    async def check(self, folder):
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    monkeypatch.setattr(backend_claude, "LISTED", {})
    given, systems = tmp_path / "claude-log.jsonl", tmp_path / "claude-systems.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(given))
    monkeypatch.setenv("FAKE_CLAUDE_SYSTEMS", str(systems))

    def read(path: Path) -> list[dict]:
        lines = path.read_text().splitlines() if path.exists() else []
        return [json.loads(line) for line in lines if line.strip()]

    def prompts() -> list[str]:
        said = []
        for entry in read(given):
            if entry.get("type") != "user":
                continue
            content = (entry.get("message") or {}).get("content")
            blocks = [{"text": content}] if isinstance(content, str) else content or []
            said.append("\n".join(str(block.get("text") or "") for block in blocks))
        return said

    def kept(session: str) -> list[str]:
        return [entry["system"] for entry in read(systems) if entry["session"] == session]

    return SimpleNamespace(prompts=prompts, systems=kept)


def upgraded(monkeypatch, role: str):
    """As an upgrade does: that role's rules (prompts.py) are others from now on."""
    monkeypatch.setitem(runtime_module.PROMPTS, role, f"{runtime_module.PROMPTS[role]}\n{NEW_RULE}")


async def spawned(runtime, harness, instructions: str) -> str:
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title=instructions[:30],
        instructions=instructions, why_new="t",
    )  # fmt: skip
    return json.loads(made.text_result_for_llm)["session_id"]


def noted(turns: list[str]) -> list[bool]:
    return [UPDATED in turn for turn in turns]


async def told(harness, runtime, session_id: str, text: str, turns):
    """The owner's message in its chat, taken up in a turn of its own."""
    await runtime.owner_send(session_id, text)
    await until(lambda: any(text in turn for turn in turns()), 30)
    await until(lambda: harness.store.session(session_id)["status"] in {"done", "idle"}, 30)
    (turn,) = [turn for turn in turns() if text in turn]
    return turn


# Codex: its thread keeps the developer instructions it started with


async def test_a_codex_worker_made_under_earlier_rules_is_given_the_current_ones_once(
    tmp_path, codex_log, monkeypatch
):
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
    worker = await spawned(runtime, harness, "Report done: Ported.")
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)
    thread = runtime.copilot_id(worker)
    turns = lambda: started_with(codex_log, thread)  # noqa: E731
    await told(harness, runtime, worker, "Report done: Checked.", turns)
    assert noted(turns()) == [False, False], "a session made under these rules: nothing more"
    await runtime.stop()
    upgraded(monkeypatch, "worker")
    again = await restarted(harness)
    runtime = again.runtime
    try:
        turn = await told(again, runtime, worker, "Report done: Merged it.", turns)
        (resumed,) = [p for p in codex_log("thread/resume") if p["threadId"] == thread]
        assert NEW_RULE in resumed["developerInstructions"], "given on resume (Codex keeps its own)"
        assert UPDATED in turn and NEW_RULE in turn, "its rules now, with what it is told"
        assert turn.index(NEW_RULE) < turn.index("Report done: Merged it.")
        assert "Follow these, not the earlier ones." in turn
        await told(again, runtime, worker, "Report done: Once more.", turns)
        assert noted(turns()) == [False, False, True, False], "once"
    finally:
        await runtime.stop()
    third = await restarted(again)
    try:
        await told(third, third.runtime, worker, "Report done: After a restart.", turns)
        assert noted(turns()) == [False, False, True, False, False], "never again after a restart"
    finally:
        await third.runtime.stop()


async def test_the_router_on_codex_is_given_its_current_rules_once_after_an_upgrade(
    tmp_path, codex_log, monkeypatch
):
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"codex": {"enabled": True}, "roles": {"router": "codex"}})
    router = harness.router_id
    assert runtime.agent(router) == "codex"
    await runtime.owner_send(router, "Reply with just: first")
    await until(lambda: ("assistant", "first") in harness.kinds(router), 30)
    thread = runtime.copilot_id(router)
    turns = lambda: started_with(codex_log, thread)  # noqa: E731
    await runtime.stop()
    upgraded(monkeypatch, "router")
    again = await restarted(harness)
    runtime = again.runtime
    try:
        await runtime.owner_send(router, "Reply with just: second")
        await until(lambda: ("assistant", "second") in again.kinds(router), 30)
        assert noted(turns()) == [False, True]
        assert NEW_RULE in turns()[-1]
        await runtime.owner_send(router, "Reply with just: third")
        await until(lambda: ("assistant", "third") in again.kinds(router), 30)
        assert noted(turns()) == [False, True, False]
    finally:
        await runtime.stop()
    third = await restarted(again)
    try:
        await third.runtime.owner_send(router, "Reply with just: fourth")
        await until(lambda: ("assistant", "fourth") in third.kinds(router), 30)
        assert noted(turns()) == [False, True, False, False]
    finally:
        await third.runtime.stop()


async def test_a_codex_thread_summed_up_is_given_its_updated_rules_again(
    tmp_path, codex_log, monkeypatch
):
    """Codex's summary of a long conversation keeps the instructions its thread started with,
    not what a message of it said: rules given in one are given again after it."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"codex": {"enabled": True}, "roles": {"router": "codex"}})
    router = harness.router_id
    await runtime.owner_send(router, "Reply with just: first")
    await until(lambda: ("assistant", "first") in harness.kinds(router), 30)
    thread = runtime.copilot_id(router)
    turns = lambda: started_with(codex_log, thread)  # noqa: E731
    await runtime.stop()
    upgraded(monkeypatch, "router")
    again = await restarted(harness)
    runtime = again.runtime
    try:
        await runtime.owner_send(router, "Compact the conversation. Reply with just: second")
        await until(lambda: ("assistant", "second") in again.kinds(router), 30)
        await runtime.owner_send(router, "Reply with just: third")
        await until(lambda: ("assistant", "third") in again.kinds(router), 30)
        await runtime.owner_send(router, "Reply with just: fourth")
        await until(lambda: ("assistant", "fourth") in again.kinds(router), 30)
        assert noted(turns()) == [False, True, True, False], "again once, after the summary"
    finally:
        await runtime.stop()


async def test_a_codex_thread_rewound_past_its_updated_rules_is_given_them_again(
    tmp_path, codex_log, monkeypatch
):
    """Leave it out reverts a thread to before its blocked turn (thread/revert): rules that turn
    gave go with it, and come again with the next."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
    worker = await spawned(runtime, harness, "Report done: Ported.")
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)
    thread = runtime.copilot_id(worker)
    turns = lambda: started_with(codex_log, thread)  # noqa: E731
    await runtime.stop()
    upgraded(monkeypatch, "worker")
    again = await restarted(harness)
    runtime = again.runtime
    try:
        await runtime.owner_send(worker, "Trip the cyber policy.")
        await until(lambda: any(m["meta"].get("blocked") for m in again.store.messages(worker)), 30)
        await turn_over(runtime, worker)
        assert noted(turns()) == [False, True]
        assert await runtime.leave_out(worker) == {"left_out": True}
        await turn_over(runtime, worker)
        await told(again, runtime, worker, "Report done: After all.", turns)
        after = turns()[2:]
        assert noted(after) == [True] + [False] * (len(after) - 1), "left out with that turn"
        assert NEW_RULE in after[0]
    finally:
        await runtime.stop()


# Claude Code: a resumed session keeps the system prompt it began with


async def test_a_claude_worker_made_under_earlier_rules_is_given_the_current_ones_once(
    tmp_path, claude_log, monkeypatch
):
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"claude": {"enabled": True}, "new_workers": "claude"})
    worker = await spawned(runtime, harness, "Report done: Ported.")
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)
    session = runtime.copilot_id(worker)
    await runtime.stop()
    upgraded(monkeypatch, "worker")
    again = await restarted(harness)
    runtime = again.runtime
    try:
        turn = await told(again, runtime, worker, "Report done: Merged it.", claude_log.prompts)
        assert all(NEW_RULE not in system for system in claude_log.systems(session)), (
            "its session's system prompt: the one it began with, as Claude Code keeps it"
        )
        assert UPDATED in turn and NEW_RULE in turn
        await told(again, runtime, worker, "Report done: Once more.", claude_log.prompts)
        assert sum(noted(claude_log.prompts())) == 1, "once"
        assert not noted(claude_log.prompts())[-1]
    finally:
        await runtime.stop()
    third = await restarted(again)
    try:
        await told(
            third, third.runtime, worker, "Report done: After a restart.", claude_log.prompts
        )
        assert sum(noted(claude_log.prompts())) == 1, "never again after a restart"
        assert not noted(claude_log.prompts())[-1]
    finally:
        await third.runtime.stop()


async def test_a_claude_session_summed_up_is_given_its_updated_rules_again(
    tmp_path, claude_log, monkeypatch
):
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"claude": {"enabled": True}, "new_workers": "claude"})
    worker = await spawned(runtime, harness, "Report done: Ported.")
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)
    await runtime.stop()
    upgraded(monkeypatch, "worker")
    again = await restarted(harness)
    runtime = again.runtime
    try:
        for text in (
            "Compact the conversation. Report done: Summed up.",
            "Report done: After the summary.",
            "Report done: Once more.",
        ):
            await told(again, runtime, worker, text, claude_log.prompts)
        mine = [prompt for prompt in claude_log.prompts() if "Report done: " in prompt]
        assert noted(mine) == [False, True, True, False], "again once, after the summary"
    finally:
        await runtime.stop()


async def test_rules_whose_turn_a_restart_cut_short_unread_are_given_again(
    tmp_path, claude_log, monkeypatch
):
    """0.1.76: the turn its rules came with, cut short by a restart before Claude took it (it
    waits a little at its gate), is given again after the restart, as its messages are: the
    rules with it."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"claude": {"enabled": True}, "roles": {"router": "claude"}})
    router = harness.router_id
    await runtime.owner_send(router, "Reply with just: first")
    await until(lambda: ("assistant", "first") in harness.kinds(router), 30)
    await until(lambda: harness.store.session(router)["status"] == "idle", 30)
    await runtime.stop()
    upgraded(monkeypatch, "router")
    monkeypatch.setenv("FAKE_CLAUDE_GATE_DELAY", "3")  # Each prompt waits at the gate.
    again = await restarted(harness)
    await again.runtime.owner_send(router, "Reply with just: second")
    await until(lambda: any("Reply with just: second" in p for p in claude_log.prompts()), 30)
    await again.runtime.stop()  # Before Claude took it.
    monkeypatch.delenv("FAKE_CLAUDE_GATE_DELAY")
    third = await restarted(again)
    try:
        await until(lambda: ("assistant", "second") in third.kinds(router), 30)
        given = [p for p in claude_log.prompts() if "Reply with just: second" in p]
        assert len(given) == 2, "given again once, after the restart"
        assert noted(given) == [True, True], "its rules with it, as it never had them"
        assert NEW_RULE in given[-1]
        await third.runtime.owner_send(router, "Reply with just: third")
        await until(lambda: ("assistant", "third") in third.kinds(router), 30)
        (later,) = [p for p in claude_log.prompts() if "Reply with just: third" in p]
        assert UPDATED not in later, "once it had them"
    finally:
        await third.runtime.stop()


async def test_a_settings_change_to_the_routers_rules_reaches_it_on_codex_with_its_next_turn(
    tmp_path, codex_log
):
    """A Settings change that alters the Router's rules (Send to Chief of Staff, here) lets its
    session go at rest (Runtime.refresh); on Copilot its resume gives the new system message
    (test_send: the Router takes its new prompt from its next turn), on Codex its next turn."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}, "roles": {"router": "codex"}})
        router = harness.router_id
        await runtime.owner_send(router, "Reply with just: first")
        await until(lambda: ("assistant", "first") in harness.kinds(router), 30)
        await until(lambda: harness.store.session(router)["status"] == "idle", 30)
        thread = runtime.copilot_id(router)
        off = harness.store.settings()
        on = off.model_copy(update={"send_to_chief": True})
        harness.store.save_settings(on)
        await runtime.settings_changed(off, on)
        await runtime.owner_send(router, "Reply with just: second")
        await until(lambda: ("assistant", "second") in harness.kinds(router), 30)
        turns = started_with(codex_log, thread)
        assert noted(turns) == [False, True]
        assert 'from="capture" type="delegated"' in turns[-1], "the rule it was given now"
    finally:
        await runtime.stop()


# The Watchdog and the Slack session, placed on another agent (0.1.76)


async def role_told(harness, runtime, session_id: str, text: str, turns):
    """A message for one of Chief of Staff's own sessions, taken up in a turn of its own."""
    await runtime.delivery.deliver(session_id, text, kind="inbound")
    await until(lambda: any(text in turn for turn in turns()), 30)
    await until(lambda: harness.store.session(session_id)["status"] == "idle", 30)


async def test_the_watchdog_on_codex_is_given_its_current_rules_once_after_an_upgrade(
    tmp_path, codex_log, monkeypatch
):
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"codex": {"enabled": True}, "roles": {"watchdog": "codex"}})
    watchdog = await runtime.watchdog.session_id()
    thread = runtime.copilot_id(watchdog)
    turns = lambda: started_with(codex_log, thread)  # noqa: E731
    await role_told(harness, runtime, watchdog, "Reply with just: first", turns)
    await runtime.stop()
    upgraded(monkeypatch, "watchdog")
    again = await restarted(harness)
    try:
        await role_told(again, again.runtime, watchdog, "Reply with just: second", turns)
        assert noted(turns()) == [False, True] and NEW_RULE in turns()[-1]
        await role_told(again, again.runtime, watchdog, "Reply with just: third", turns)
        assert noted(turns()) == [False, True, False], "once"
    finally:
        await again.runtime.stop()


async def test_the_slack_session_on_claude_is_given_its_current_rules_once_after_an_upgrade(
    tmp_path, claude_log, monkeypatch
):
    harness = Harness(tmp_path / "data", Settings(slack_enabled=True))
    runtime = await harness.connect()
    await runtime.slack.discover()
    (slack,) = harness.store.open_sessions(SLACK)
    await saved(runtime, {"claude": {"enabled": True}, "roles": {"slack": "claude"}})
    await until(lambda: runtime.agent(slack["id"]) == "claude")
    session = runtime.copilot_id(slack["id"])
    await role_told(harness, runtime, slack["id"], "Reply with just: first", claude_log.prompts)
    await runtime.stop()
    upgraded(monkeypatch, "slack")
    again = await restarted(harness)
    try:
        await role_told(
            again, again.runtime, slack["id"], "Reply with just: second", claude_log.prompts
        )
        assert all(NEW_RULE not in system for system in claude_log.systems(session))
        mine = [prompt for prompt in claude_log.prompts() if "Reply with just: " in prompt]
        assert noted(mine) == [False, True] and NEW_RULE in mine[-1]
        await role_told(
            again, again.runtime, slack["id"], "Reply with just: third", claude_log.prompts
        )
        mine = [prompt for prompt in claude_log.prompts() if "Reply with just: " in prompt]
        assert noted(mine) == [False, True, False], "once"
    finally:
        await again.runtime.stop()


# Copilot: each resume gives a session the system message it runs with


async def test_a_copilot_session_resumed_after_an_upgrade_runs_with_its_current_rules(
    harness, monkeypatch
):
    runtime = await harness.connect()
    router = harness.router_id
    worker = await spawned(runtime, harness, "Port it.")
    await settle(runtime)
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    await runtime.stop()
    upgraded(monkeypatch, "worker")
    upgraded(monkeypatch, "router")
    again = Harness(harness.store.directory, client=harness.client)
    runtime = await again.connect()
    try:
        await runtime.owner_send(worker, "Merge it now.")
        await runtime.owner_send(router, "How is it going?")
        await settle(runtime)
        for session_id in (worker, router):
            resumed = again.session(session_id)
            assert NEW_RULE in resumed.options["system_message"]["content"]
            assert resumed.sent and not any(UPDATED in text for text in resumed.sent)
    finally:
        await runtime.stop()


async def test_a_copilot_session_opened_again_in_the_same_runtime_runs_with_its_current_rules(
    harness, monkeypatch
):
    runtime = await harness.connect()
    router = harness.router_id
    worker = await spawned(runtime, harness, "Port it.")
    await settle(runtime)
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    upgraded(monkeypatch, "worker")
    upgraded(monkeypatch, "router")
    try:
        for session_id in (worker, router):
            await runtime.detach(session_id)  # Its next use resumes it, with its options now.
        await runtime.owner_send(worker, "Merge it now.")
        await runtime.owner_send(router, "How is it going?")
        await settle(runtime)
        for session_id in (worker, router):
            resumed = harness.session(session_id)
            assert NEW_RULE in resumed.options["system_message"]["content"]
            assert resumed.sent and not any(UPDATED in text for text in resumed.sent)
    finally:
        await runtime.stop()
