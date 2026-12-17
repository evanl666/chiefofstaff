"""0.1.77: a Codex or Claude Code outside the versions this release was tested with. An older one
(or one whose version can't be told) never runs and says how to update, with the exact command
(test_agents, test_agent_setup, test_backend_codex, test_backend_claude). A newer one runs once
its build's check on this computer passes; where that check finds what keeps its workers off it,
or can't run at all, what is said names the newest version known to work and how npm installs
it, as no update may fix it yet."""

import pytest
from test_agents import saved, spawn_on, started

from chiefofstaff import backend_claude, backend_codex, claude_check
from chiefofstaff.models import Settings

KNOWN = {
    "codex": (
        f" Codex {backend_codex.NEWEST_TESTED_CODEX} is the newest version known to work (with "
        f"npm: `npm install -g @openai/codex@{backend_codex.NEWEST_TESTED_CODEX}`)."
    ),
    "claude": (
        f" Claude Code {backend_claude.NEWEST_TESTED_CLAUDE} is the newest version known to work "
        "(with npm: `npm install -g @anthropic-ai/claude-code@"
        f"{backend_claude.NEWEST_TESTED_CLAUDE}`)."
    ),
}
VERSION = {"codex": "FAKE_CODEX_VERSION", "claude": "FAKE_CLAUDE_VERSION"}
# A version newer than those tested, and one tested, of each.
NEWER = {"codex": "0.190.0", "claude": "2.1.400"}
TESTED = {"codex": backend_codex.NEWEST_TESTED_CODEX, "claude": backend_claude.NEWEST_TESTED_CLAUDE}
UNASKED = {"codex": ("FAKE_CODEX_UNASKED", "shell"), "claude": ("FAKE_CLAUDE_UNASKED", "Bash")}


@pytest.fixture
def installed(request, monkeypatch):
    """The stand-in of the agent asked for on the PATH (its own settings reach its check)."""

    def install(agent: str):
        if agent == "codex":
            request.getfixturevalue("codex_installed")
            return
        request.getfixturevalue("claude_on_path")
        monkeypatch.setattr(
            claude_check,
            "KEPT",
            (*claude_check.KEPT, "FAKE_CLAUDE_UNASKED", "FAKE_CLAUDE_HOME", "FAKE_CLAUDE_VERSION"),
        )

    return install


async def on(tmp_path, agent: str):
    """Chief of Staff with workers that ask first, the agent on, the Router and new workers
    chosen on it, its build checked."""
    harness, runtime = await started(tmp_path, Settings(worker_yolo=False))
    await saved(runtime, {agent: {"enabled": True}})
    await saved(runtime, {"roles": {"router": agent}, "new_workers": agent})
    await runtime.connect_agent(agent)
    return harness, runtime


@pytest.mark.parametrize("agent", ["codex", "claude"])
async def test_a_newer_build_whose_check_fails_names_the_version_known_to_work(
    tmp_path, monkeypatch, installed, agent
):
    """Its check found an action not asking first: its row, the Router's line and the card of a
    worker asked of it say which version is known to work; a tested build's say to update."""
    installed(agent)
    monkeypatch.setenv(*UNASKED[agent])
    monkeypatch.setenv(VERSION[agent], NEWER[agent])
    harness, runtime = await on(tmp_path / "newer", agent)
    try:
        said = runtime.agent_status(agent)["said"]
        assert said.endswith(KNOWN[agent]), said
        router = next(
            r for r in (await runtime.look_for_agents())["roles"] if r["role"] == "router"
        )
        assert router["line"].endswith(KNOWN[agent]), router["line"]
        refused = await spawn_on(
            harness, runtime, title="Fix it", instructions="Do it.", agent=agent
        )
        assert KNOWN[agent].strip() in refused.text_result_for_llm
    finally:
        await runtime.stop()
    monkeypatch.setenv(VERSION[agent], TESTED[agent])
    harness, runtime = await on(tmp_path / "tested", agent)
    try:
        said = runtime.agent_status(agent)["said"]
        assert "did not ask first" in said and "known to work" not in said, said
    finally:
        await runtime.stop()


@pytest.mark.parametrize("agent", ["codex", "claude"])
async def test_a_newer_build_whose_check_cannot_run_names_the_version_known_to_work(
    tmp_path, monkeypatch, installed, agent
):
    """Its check could not run at all (a protocol it no longer speaks, say): its workers wait for
    it, tried again by itself, and its row and a worker's refusal say which version is known
    to work meanwhile."""
    installed(agent)
    monkeypatch.setenv(VERSION[agent], NEWER[agent])

    async def unrunnable(*_arguments):
        raise RuntimeError("its protocol changed")

    if agent == "codex":
        monkeypatch.setattr(backend_codex.CodexBackend, "check_once", unrunnable)
    else:
        monkeypatch.setattr(claude_check, "check_once", unrunnable)
    harness, runtime = await on(tmp_path, agent)
    try:
        status = runtime.agent_status(agent)
        assert status["said"].endswith(f"It's tried again by itself.{KNOWN[agent]}"), status
        refused = await spawn_on(
            harness, runtime, title="Fix it", instructions="Do it.", agent=agent
        )
        assert "no worker runs on this newer version until it does" in refused.text_result_for_llm
        assert KNOWN[agent].strip() in refused.text_result_for_llm
    finally:
        await runtime.stop()


async def test_a_newer_codex_without_what_chief_of_staff_uses_names_the_version_known_to_work(
    tmp_path, monkeypatch
):
    """Its own protocol's schema lacks a request Chief of Staff uses: no worker runs on it, and
    what says so names the version known to work."""
    from conftest import fake_codex
    from test_backend_codex import protocol_schema

    monkeypatch.setenv("FAKE_CODEX_VERSION", NEWER["codex"])
    monkeypatch.setenv(
        "FAKE_CODEX_SCHEMA", str(protocol_schema(tmp_path / "schema", ("turn/steer", "")))
    )
    codex = backend_codex.CodexBackend(fake_codex(tmp_path / "fake", monkeypatch))
    await codex.start()
    try:
        found = await codex.check(tmp_path / "check")
    finally:
        await codex.stop()
    assert found["acting"].startswith(f"Codex {NEWER['codex']} does not have what Chief of Staff")
    assert found["acting"].endswith(KNOWN["codex"]), found["acting"]
