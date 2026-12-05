"""Chief of Staff with no Copilot (docs/design/agents-anywhere.md 3, 12.2, 12.6): a first run
where only Codex is ready runs everything there; Copilot signed out at a start leaves Chief of
Staff on Codex, and back once it signs in, without a restart; Copilot turned off is never
started; no agent at all, it waits and starts by itself once one can; a worker open in its own
CLI is left alone with no Copilot. Codex is the stand-in CLI (tests/fake_codex.py) on the PATH,
Copilot the harness's fake client."""

import asyncio
import json
import logging
import os
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_paths import without_agents
from by_hand import seen_by_hand
from conftest import FakeClient, Harness, call_tool, settle
from test_roles import saved, until

from chiefofstaff import agents
from chiefofstaff import runtime as runtime_module
from chiefofstaff.models import Settings
from chiefofstaff.roles import ROUTER, WORKER

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")

NOT_FOUND = (
    "Copilot CLI 'copilot' not found. Install it and sign in, or fix the command in Settings."
)


class SignedOut(FakeClient):
    """A Copilot CLI that runs but is signed out until `signed_in`."""

    def __init__(self, signed_in: bool = False):
        super().__init__()
        self.signed_in = signed_in

    async def get_auth_status(self):
        return SimpleNamespace(isAuthenticated=self.signed_in)


class Stops(SignedOut):
    """A signed-in Copilot whose connection stops answering (`dead`, as CopilotBackend's once
    its pings go unanswered); a new one, started, is signed in or not as `signed_in` says."""

    def __init__(self):
        super().__init__(signed_in=True)
        self.dead = ""

    def alive(self):
        return not self.dead and not self.crashed

    async def start(self):
        self.dead = ""


def counting(runtime, name: str) -> list:
    """Each call of the runtime's `name` (a coroutine method), counted."""
    calls: list = []
    method = getattr(runtime, name)

    async def counted(*args):
        calls.append(1)
        return await method(*args)

    setattr(runtime, name, counted)
    return calls


def not_installed(calls: list):
    def factory(settings):
        calls.append(settings.copilot_command)
        raise RuntimeError(NOT_FOUND)

    return factory


def notices(harness, session_id) -> list[str]:
    return [text for kind, text in harness.kinds(session_id) if kind == "notice"]


def copilot_status(runtime) -> dict:
    return runtime.agent_status("copilot")


def owners_codex(folder: Path) -> Path:
    """A `codex` of the owner's own, run in a terminal (it only waits)."""
    script = folder / "codex"
    folder.mkdir()
    script.write_text("#!/bin/sh\nsleep 60\n")
    script.chmod(0o755)
    return script


async def spawned(runtime, harness, title: str = "Fix it") -> str:
    made = await call_tool(runtime, "spawn_worker", harness.router_id, title=title,
                           instructions="Reply with just: done", why_new="test")  # fmt: skip
    return json.loads(made.text_result_for_llm)["session_id"]


async def test_a_first_run_with_only_codex_ready_runs_everything_there(tmp_path, codex_installed):
    calls: list = []
    harness = Harness(tmp_path / "data")
    harness.runtime.backend_factory = not_installed(calls)
    runtime = await harness.connect()
    try:
        assert runtime.status["state"] == "ready", runtime.status
        assert runtime.ready() and not runtime.copilot_ready()
        store = harness.store
        assert agents.enabled(store, "codex") and not agents.copilot_on(store)
        assert agents.default_agent(store) == "codex"
        router = harness.router_id
        assert runtime.agent(router) == "codex"
        assert notices(harness, router)[0] == (
            "Chief of Staff runs on Codex (uses your ChatGPT sign-in). Change it in Settings → "
            "Agents & models."
        )
        worker = await spawned(runtime, harness)
        assert runtime.agent(worker) == "codex"
        await until(lambda: harness.store.session(worker)["status"] in {"idle", "done"}, 30)
        status = copilot_status(runtime)
        assert (status["on"], status["status"], status["fix"]["command"]) == (
            False, "missing", "npm install -g @github/copilot"
        )  # fmt: skip
        # Copilot's own: nothing asked of it, nothing said wrong.
        assert await runtime.available_models() == []
        assert await runtime.workers.copilot_external() == []
        await runtime.recover_now()
        assert len(calls) == 1, "off from then on: never started again"
        # The second start: as the first left it, not a first run any more.
        await runtime.stop()
        again = Harness(tmp_path / "data")
        again.runtime.backend_factory = not_installed(calls)
        runtime = await again.connect()
        assert runtime.ready() and runtime.agent(router) == "codex"
        assert len(calls) == 1
        assert notices(again, router).count(notices(harness, router)[0]) == 1, "said once"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("version", ["0.173.0", "0.180.0"])
async def test_a_first_run_with_only_a_newer_codex_asks_first_there(
    tmp_path, codex_installed, monkeypatch, version
):
    """Bug (RC4): with Codex 0.168.0 or later as the only agent (npm's latest was 0.173.0),
    Ask first was refused by the version alone though the check of that build passed, so the
    Router, the Watchdog and every worker that asks first waited for good. Its check decides:
    everything runs there, asking first."""
    monkeypatch.setenv("FAKE_CODEX_VERSION", version)
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    harness.runtime.backend_factory = not_installed([])
    runtime = await harness.connect()
    try:
        assert runtime.status["state"] == "ready", runtime.status
        router = harness.router_id
        assert runtime.agent(router) == "codex"
        looked = await runtime.look_for_agents()
        assert not any(view["line"] for view in looked["roles"])
        (row,) = [entry for entry in looked["agents"] if entry["name"] == "codex"]
        newer = "newer than the versions tested; checked on this computer"
        assert row.get("version_note", "") == ("" if version == "0.173.0" else newer)
        worker = await spawned(runtime, harness)
        assert runtime.agent(worker) == "codex"
        assert runtime.agent_options(harness.store.session(worker))["ask_first"] is True
        await until(lambda: harness.store.session(worker)["status"] in {"idle", "done"}, 30)
        assert ("assistant", "done") in harness.kinds(worker)
    finally:
        await runtime.stop()


async def test_a_codex_that_cant_run_chief_of_staff_says_one_thing_everywhere(
    tmp_path, codex_installed, monkeypatch
):
    """RC4's Home said "none of them is ready yet" beside "Codex · Ready" while its only agent's
    check kept the Router off it. What keeps it is now its status, the same on Home's card, in
    Settings and in the @ list, with the one thing to do: here Update (its check found a
    command that ran without asking)."""
    monkeypatch.setenv("FAKE_CODEX_UNASKED", "shell")
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    harness.runtime.backend_factory = not_installed([])
    runtime = await harness.connect()
    try:
        assert runtime.status["state"] == "error" and runtime.status["setup"], runtime.status
        status = runtime.agent_status("codex")
        assert status["status"] == "problem", status
        assert "did not ask first for a command" in status["said"]
        assert "`codex update`" in status["said"]
        assert status["update"] == {"command": "codex update", "then": "", "check": True}
        shown = {entry["name"]: entry for entry in runtime.snapshot()["agents_status"]}
        assert shown["codex"]["status"] == "problem", "Home's card"
        assert (await runtime.look_for_agent("codex"))["status"] == "problem", "Settings"
        roles = (await runtime.look_for_agents())["roles"]
        router = next(view for view in roles if view["role"] == "router")
        assert router["waits"] and router["line"].startswith("Waits for Codex: ")
        # What Update runs, as its row says it: not npm's command beside it.
        for said in (status["said"], router["line"]):
            assert "Update Codex with `codex update`;" in said, said
            assert "`npm install -g" not in said, said
    finally:
        await runtime.stop()


async def test_a_codex_whose_check_could_not_run_yet_is_not_said_ready(
    tmp_path, codex_installed, monkeypatch
):
    """Its check could not run yet (a machine busy with other work): its status says so, and
    that it is tried again by itself, not Ready."""
    monkeypatch.setenv("FAKE_CODEX_FAILS_ON", "Move the file")
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.connect_agent("codex")
        status = runtime.agent_status("codex")
        assert status["status"] == "unchecked", status
        assert "could not run (The model is overloaded.)" in status["said"]
        assert status["said"].endswith("It's tried again by itself.")
    finally:
        await runtime.stop()


async def test_copilot_signed_out_at_a_start_runs_on_codex_and_back_without_a_restart(
    tmp_path, codex_installed
):
    harness = Harness(tmp_path / "data", client=SignedOut(signed_in=True))
    runtime = await harness.connect()
    router = harness.router_id
    await saved(runtime, {"codex": {"enabled": True}})
    await runtime.stop()
    client = SignedOut()
    again = Harness(tmp_path / "data", client=client)
    runtime = await again.connect()
    try:
        assert runtime.ready() and not runtime.copilot_ready(), runtime.status
        await until(lambda: runtime.agent(router) == "codex")
        assert notices(again, router)[-1] == (
            "The Router runs on Codex for now: Copilot is not signed in."
        )
        status = copilot_status(runtime)
        assert (status["on"], status["status"], status["fix"]["command"]) == (
            True, "signin", "copilot login"
        )  # fmt: skip
        worker = await spawned(runtime, again)
        assert runtime.agent(worker) == "codex", "the next agent that can"
        # Signed in: tried again by itself, the Router back where it was put.
        assert agents.copilot_on(again.store), "a later start never turns Copilot off"
        client.signed_in = True
        await runtime.recover_now()
        await settle(runtime)
        await until(lambda: runtime.agent(router) == "copilot")
        assert runtime.copilot_ready() and copilot_status(runtime)["status"] == "ready"
        assert runtime.agent(await spawned(runtime, again, "Next")) == "copilot"
    finally:
        await runtime.stop()


async def test_codex_only_native_update_keeps_the_router_and_sends_the_new_worker_task_once(
    tmp_path, codex_installed, monkeypatch
):
    from chiefofstaff.backend_codex import CodexAgent

    checked = []

    async def check(self, folder):
        checked.append(self.cli_version)
        return {"ran": True, "acting": "", "ask_first": ""}

    monkeypatch.setattr(CodexAgent, "check", check)
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    harness = Harness(tmp_path / "data")
    harness.runtime.backend_factory = runtime_module.default_backend
    runtime = await harness.connect()
    try:
        router = runtime.states.handle(harness.router_id)
        assert router is not None and runtime.agent(harness.router_id) == "codex"
        monkeypatch.setenv("FAKE_CODEX_VERSION", "0.167.3")
        made = await call_tool(
            runtime, "spawn_worker", harness.router_id, title="Count samples",
            instructions="Report done: Seven samples.", why_new="test",
        )  # fmt: skip
        result = json.loads(made.text_result_for_llm)
        worker, task = result["session_id"], result["task_id"]
        await until(lambda: runtime.tasks.get(task)["status"] in {"review", "failed"}, 30)
        assert runtime.tasks.get(task)["status"] == "review", harness.kinds(worker)
        assert checked == ["0.167.2", "0.167.3"]
        assert runtime.states.handle(harness.router_id) is router and not runtime.copilot_ready()
        assert len([m for m in harness.store.messages(worker) if m["kind"] == "report"]) == 1
    finally:
        await runtime.stop()


async def test_codex_only_a_refused_new_build_leaves_live_sessions_on_their_checked_build(
    tmp_path, codex_installed, monkeypatch
):
    """Codex updates under a running Router and a worker that asks first, and the new build
    fails its check: their processes, still on the build that passed, take their next turns;
    the Router is not moved; only a process started on the new build is refused, saying why."""
    from chiefofstaff.backend_codex import CodexAgent

    refused = "The new Codex build ran a command without asking first."

    async def check(self, folder):
        found = {"ran": True, "acting": "", "ask_first": ""}
        return found | ({"ask_first": refused} if self.cli_version == "0.167.3" else {})

    monkeypatch.setattr(CodexAgent, "check", check)
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    harness = Harness(tmp_path / "data", Settings(worker_yolo=False))
    harness.runtime.backend_factory = runtime_module.default_backend
    runtime = await harness.connect()
    try:
        router = harness.router_id
        router_handle = runtime.states.handle(router)
        assert router_handle is not None and runtime.agent(router) == "codex"
        made = await call_tool(
            runtime, "spawn_worker", router, title="Count", instructions="Report done: 7.",
            why_new="test",
        )  # fmt: skip
        result = json.loads(made.text_result_for_llm)
        worker = result["session_id"]
        await until(lambda: runtime.tasks.get(result["task_id"])["status"] == "review", 30)
        worker_handle = runtime.states.handle(worker)
        assert worker_handle is not None and runtime.agent(worker) == "codex"

        monkeypatch.setenv("FAKE_CODEX_VERSION", "0.167.3")
        await runtime.glance_agent("codex")  # Sees the new build: checked, refused.
        await settle(runtime)
        backend, _ = runtime.connection("codex")
        assert backend.cli_version == "0.167.3" and backend.ask_first_refused == refused

        assert runtime.agent_block(harness.store.session(router)) == ""
        assert runtime.agent_block(harness.store.session(worker)) == ""
        await runtime.owner_send(router, "Reply with just: present")
        await until(lambda: ("assistant", "present") in harness.kinds(router), 30)
        await runtime.owner_send(worker, "Reply with just: here")
        await until(lambda: ("assistant", "here") in harness.kinds(worker), 30)
        assert runtime.states.handle(router) is router_handle
        assert runtime.states.handle(worker) is worker_handle
        assert runtime.agent(router) == "codex" and not runtime.role_line("router")

        # A new worker would start a process on the new build: refused, saying why.
        later = await call_tool(
            runtime, "spawn_worker", router, title="Next", instructions="Report done: 8.",
            why_new="test",
        )  # fmt: skip
        assert later.result_type == "failure" and refused in later.text_result_for_llm, later
    finally:
        await runtime.stop()


async def test_a_later_start_without_copilot_keeps_the_owners_choices(tmp_path, codex_installed):
    """Only a true first start turns Copilot off: a later one where Copilot is gone (not
    installed) runs on the agents the owner turned on, Copilot still on and their choices as
    they were; with none but Copilot ever on, nothing is turned on: it waits for Copilot."""
    harness = Harness(tmp_path / "data")
    await (await harness.connect()).stop()
    router = harness.router_id
    calls: list = []
    alone = Harness(tmp_path / "data")
    alone.runtime.backend_factory = not_installed(calls)
    runtime = await alone.connect()
    try:
        assert runtime.status["state"] == "error" and runtime.status.get("waits")
        assert not runtime.status.get("setup"), "Copilot's own card, as before"
        assert alone.store.get(agents.CONFIG) is None, "Codex, ready here, is not turned on"
        assert agents.copilot_on(alone.store)
    finally:
        await runtime.stop()
    on = Harness(tmp_path / "data")
    await (await on.connect()).stop()  # (Copilot back: Codex turned on, nothing else.)
    store = on.store
    store.set(agents.CONFIG, json.dumps({"codex": {"enabled": True}}))
    later = Harness(tmp_path / "data")
    later.runtime.backend_factory = not_installed(calls)
    runtime = await later.connect()
    try:
        assert runtime.ready()
        await until(lambda: runtime.agent(router) == "codex")
        assert agents.copilot_on(later.store) and copilot_status(runtime)["on"]
        assert json.loads(later.store.get(agents.CONFIG)) == {"codex": {"enabled": True}}
        assert not [
            line for line in notices(later, router) if line.startswith("Chief of Staff runs")
        ]
        assert runtime.role_line(ROUTER).startswith("On Codex for now: Copilot CLI")
    finally:
        await runtime.stop()


async def test_stored_settings_make_a_start_no_first_one(tmp_path, codex_installed):
    """A data folder with no Router yet but the owner's choices of models (Settings: kept in the
    agents' configuration from the start, agents.migrate) is not a first start: Copilot not
    ready, it waits for Copilot, nothing turned on or off."""
    harness = Harness(tmp_path / "data", Settings(role_models={"worker": "smart-model"}))
    harness.runtime.backend_factory = not_installed([])
    runtime = await harness.connect()
    try:
        assert runtime.status["state"] == "error" and runtime.status["error"] == NOT_FOUND
        assert not agents.turned_on(harness.store) and agents.copilot_on(harness.store)
    finally:
        await runtime.stop()


async def test_copilot_turned_off_is_never_started_and_turned_on_starts_at_once(
    tmp_path, codex_installed
):
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    router = harness.router_id
    try:
        await saved(runtime, {"codex": {"enabled": True}, "copilot": {"enabled": False}})
        await until(lambda: runtime.agent(router) == "codex")
        assert runtime.backend is None and runtime.ready()
        # (Codex is the default agent now: where everything runs, not "for now".)
        assert notices(harness, router)[-1] == (
            "The Router runs on Codex now, with a summary of what it knew."
        )
    finally:
        await runtime.stop()
    calls: list = []
    again = Harness(tmp_path / "data")
    factory = again.runtime.backend_factory

    def counted(settings):
        calls.append(1)
        return factory(settings)

    again.runtime.backend_factory = counted
    runtime = await again.connect()
    try:
        assert calls == [] and runtime.ready() and runtime.agent(router) == "codex"
        assert copilot_status(runtime)["on"] is False
        await saved(runtime, {"copilot": {"enabled": True}})
        await until(lambda: runtime.copilot_ready())
        await until(lambda: runtime.agent(router) == "copilot")
        assert calls == [1]
    finally:
        await runtime.stop()


async def test_with_no_agent_it_waits_and_starts_by_itself_once_one_can(
    tmp_path, codex_installed, monkeypatch
):
    """agents-anywhere.md 12.2: nothing ready at a first run (Copilot not installed, Codex
    signed out): Chief of Staff says why each can't, and starts by itself once Codex is signed
    in, without a restart."""
    monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
    calls: list = []
    harness = Harness(tmp_path / "data")
    harness.runtime.backend_factory = not_installed(calls)
    runtime = await harness.connect()
    try:
        status = runtime.status
        assert (status["state"], status.get("waits"), status.get("setup")) == ("error", True, True)
        assert status["error"].startswith(NOT_FOUND), status["error"]
        assert not runtime.ready() and not harness.router_id
        await runtime.recover_now()
        assert runtime.status["state"] == "error", "still none"
        monkeypatch.delenv("FAKE_CODEX_SIGNED_OUT")
        await runtime.recover_now()
        await settle(runtime)
        assert runtime.ready(), runtime.status
        assert runtime.agent(harness.router_id) == "codex"
        assert not agents.copilot_on(harness.store)
    finally:
        await runtime.stop()


class ListsSignedIn(SignedOut):
    """As the Copilot CLI does: signed out, it lists no models (its request fails)."""

    async def list_models(self):
        if not self.signed_in:
            raise RuntimeError(
                "JSON-RPC Error -32603: Request models.list failed with message: Not "
                "authenticated. Please authenticate first."
            )
        return await super().list_models()


async def test_copilot_signed_out_lists_no_models_and_the_page_gets_no_error(tmp_path):
    """QA 0.1.61 U11: Copilot alone and signed out, its CLI runs all the same: the page's ask
    for Copilot's models (GET /api/models) got a 500 and the terminal a traceback. Now none, as
    while Chief of Staff runs without Copilot; signed in, they are listed."""
    harness = Harness(tmp_path / "data")
    await (await harness.connect()).stop()
    client = ListsSignedIn()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        assert runtime.status["error"] == "Copilot is not signed in."
        assert runtime.backend is not None, "its CLI runs, signed out"
        assert await runtime.available_models() == []
        client.signed_in = True
        await runtime.recover_now()
        await settle(runtime)
        assert runtime.copilot_ready()
        assert [model["id"] for model in await runtime.available_models()]
    finally:
        await runtime.stop()


async def test_copilot_alone_signed_out_starts_by_itself_once_signed_in(tmp_path):
    """Copilot the only agent, signed out: its own error, as before, and Chief of Staff starts by
    itself once it is signed in (no Retry, no restart)."""
    harness = Harness(tmp_path / "data")
    await (await harness.connect()).stop()
    client = SignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        assert runtime.status["error"] == "Copilot is not signed in."
        assert runtime.status.get("waits") and not runtime.status.get("setup")
        await runtime.recover_now()
        assert not runtime.ready()
        client.signed_in = True
        await runtime.recover_now()
        await settle(runtime)
        assert runtime.copilot_ready() and harness.router_id
    finally:
        await runtime.stop()


async def test_with_codex_alone_a_worker_open_in_its_cli_is_left_alone(
    tmp_path, codex_installed, monkeypatch
):
    """agents-anywhere.md 12.6: Copilot off, a worker the owner resumed in their own Codex CLI
    (`codex resume <id>`) is seen as open there (Workers.refresh_elsewhere) and the Watchdog
    leaves it alone."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    terminal = None
    try:
        await saved(runtime, {"codex": {"enabled": True}, "copilot": {"enabled": False}})
        assert runtime.backend is None
        worker = await spawned(runtime, harness)
        assert runtime.agent(worker) == "codex"
        await until(lambda: harness.store.session(worker)["status"] in {"idle", "done"}, 30)
        script = owners_codex(tmp_path / "owner")
        terminal = await asyncio.create_subprocess_exec(
            str(script), "resume", runtime.copilot_id(worker)
        )
        await seen_by_hand(runtime, worker, terminal)  # (Its command line shows a moment later.)
        row = harness.store.session(worker)
        assert runtime.is_elsewhere(row) == terminal.pid
        harness.store.update_session(worker, status="working")
        assert worker not in await runtime.watchdog.check(), "its owner works with it there"
        assert harness.store.session(worker)["role"] == WORKER
    finally:
        if terminal:
            terminal.kill()
            await terminal.wait()
        await runtime.stop()


async def test_the_router_and_new_workers_follow_copilots_own_problems(tmp_path, codex_installed):
    """Copilot off: the Router's tools offer only the agents that are on (no Copilot), and new
    workers in Settings' view start on the default agent."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}, "copilot": {"enabled": False}})
        router = harness.store.session(harness.router_id)
        (spawn,) = [t for t in runtime.session_tools(router) if t.name == "spawn_worker"]
        schema = json.dumps(spawn.parameters)
        assert '"codex"' in schema and '"copilot"' not in schema
        view = runtime.new_workers_view()
        assert (view["chosen"], view["now"], view["why"]) == ("codex", "codex", "")
    finally:
        await runtime.stop()


async def test_copilot_that_stops_answering_comes_back_by_the_one_recovery_path(
    tmp_path, codex_installed, monkeypatch
):
    """0.1.59's client restart and agents-anywhere.md 12.2 as one path (Runtime.recover):
    Copilot stops answering while Codex is on, and the new Copilot is signed out: Chief of
    Staff goes on on Codex meanwhile, and back on Copilot once it is signed in, by one recovery
    task, connecting again once (no restart, nothing else connecting meanwhile)."""
    for name, value in (("PROCESS_CHECK", 0.02), ("RECONNECT_DELAY", 0.05)):
        monkeypatch.setattr(runtime_module, name, value)
    monkeypatch.setattr(runtime_module, "COPILOT_RETRY", 0.05)
    client = Stops()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    router = harness.router_id
    reconnects = counting(runtime, "reconnect")
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        assert runtime.copilot_ready() and not runtime.recovery
        client.signed_in = False
        client.dead = "Copilot stopped answering."
        await until(lambda: runtime.ready() and runtime.agent(router) == "codex")
        task = runtime.recovery
        assert task and not task.done(), "Copilot is tried again"
        assert copilot_status(runtime)["status"] == "signin"
        client.signed_in = True
        await until(lambda: runtime.copilot_ready() and runtime.agent(router) == "copilot")
        await until(task.done)
        assert runtime.recovery is task, "one recovery task throughout"
        assert reconnects == [1], "connected again once; Copilot came back by itself"
    finally:
        await runtime.stop()


async def test_waiting_for_an_agent_the_one_recovery_task_looks_and_connects_once_one_can(
    tmp_path, codex_installed, monkeypatch
):
    """No agent ready at a first start: the recovery task only looks (agent_found), nothing
    connecting again meanwhile, and connects once Codex is signed in."""
    monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
    monkeypatch.setattr(runtime_module, "RECONNECT_DELAY", 0.05)
    monkeypatch.setattr(runtime_module, "RECONNECT_MOST", 0.1)
    harness = Harness(tmp_path / "data")
    harness.runtime.backend_factory = not_installed([])
    runtime = await harness.connect()
    looks = counting(runtime, "agent_found")
    reconnects = counting(runtime, "reconnect")
    try:
        task = runtime.recovery
        assert task and not task.done() and runtime.status.get("waits")
        await until(lambda: len(looks) >= 3)
        assert reconnects == [] and not runtime.ready()
        monkeypatch.delenv("FAKE_CODEX_SIGNED_OUT")
        await until(runtime.ready)
        assert reconnects == [1] and runtime.recovery is task
        assert runtime.agent(harness.router_id) == "codex"
        await until(task.done)
    finally:
        await runtime.stop()


def terminal(caplog) -> list[logging.LogRecord]:
    """What reaches the terminal: warnings and above (no handler of Chief of Staff's own)."""
    return [record for record in caplog.records if record.levelno >= logging.WARNING]


async def test_a_start_with_no_agent_ready_says_why_in_a_line_and_a_fault_its_traceback(
    tmp_path, monkeypatch, caplog
):
    """Launch bug bash (NU1, RS-5): a first start with no agent ready printed two chained
    tracebacks ("Copilot runtime failed to start", RuntimeError, then NoAgentError), again once
    Copilot was installed and still signed out, and a signed-out later start one more. Those are
    expected: one calm line each, saying why and what to do. Copilot failing to start for
    another reason still logs its traceback."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(
        "PATH", without_agents(os.environ["PATH"], tmp_path / "bin", frozenset({"copilot"}))
    )
    harness = Harness(tmp_path / "data")
    harness.runtime.backend_factory = runtime_module.default_backend  # (Its own: none on PATH.)
    runtime = await harness.connect()
    calm = "Set one up on the page; Chief of Staff goes on by itself once one is ready."
    try:
        assert runtime.status.get("setup") and runtime.status.get("waits"), runtime.status
        said = [record.getMessage() for record in terminal(caplog)]
        assert said == [f"No coding agent is ready yet: {NOT_FOUND} {calm}"], said
        assert not [record for record in caplog.records if record.exc_info]
        # Installed now (from the page), signed out: why, once more, in a line.
        caplog.clear()
        runtime.backend_factory = lambda settings: SignedOut()
        await runtime.reconnect()
        said = [record.getMessage() for record in terminal(caplog)]
        assert said == [f"No coding agent is ready yet: Copilot is not signed in. {calm}"], said
        caplog.clear()
        await runtime.reconnect()
        assert not terminal(caplog), "the same reason is said once"
    finally:
        await runtime.stop()

    # A later start, Copilot alone and signed out: one line too.
    caplog.clear()
    later = Harness(tmp_path / "later")
    await (await later.connect()).stop()
    later = Harness(tmp_path / "later", client=SignedOut())
    runtime = await later.connect()
    try:
        assert runtime.status["error"] == "Copilot is not signed in."
        said = [record.getMessage() for record in terminal(caplog)]
        assert said == [f"No coding agent is ready yet: Copilot is not signed in. {calm}"], said
        assert not [record for record in caplog.records if record.exc_info]
    finally:
        await runtime.stop()

    # A fault, not a state the owner sets right: its traceback, as before.
    caplog.clear()
    broken = Harness(tmp_path / "broken")
    await (await broken.connect()).stop()

    class Breaks(FakeClient):
        async def start(self):
            raise KeyError("session_id")

    broken = Harness(tmp_path / "broken", client=Breaks())
    runtime = await broken.connect()
    try:
        faults = [record for record in terminal(caplog) if record.exc_info]
        assert [record.getMessage() for record in faults] == ["Copilot runtime failed to start"]
    finally:
        await runtime.stop()


async def test_a_native_only_install_says_why_autopilot_leaves_its_results_for_you(
    tmp_path, codex_installed, git_repo
):
    """Live RC8 (real Claude and real Codex, each alone): Autopilot left every committed fix for
    the owner, saying only “Couldn't verify offline: it waits for you”. Its own check of a result
    runs offline in Copilot's sandbox (autopilot/verify.py, run_offline), and this install has no
    Copilot: it says so, and Settings → Autopilot can too (the page's sandbox.copilot)."""
    harness = Harness(tmp_path / "data", Settings(projects=[str(git_repo)]))
    harness.runtime.backend_factory = not_installed([])
    runtime = await harness.connect()
    try:
        assert runtime.ready() and not agents.copilot_on(harness.store)
        runtime.sandbox_host = True  # This computer has its OS sandbox: what's missing is Copilot.
        old = runtime.store.settings()
        new = old.model_copy(update={"autopilot": True})
        runtime.store.save_settings(new)
        await runtime.settings_changed(old, new)
        await runtime.autopilot.start(None, by="home")
        made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Fix add",
                               instructions="Report done: Fixed add().", project=str(git_repo),
                               isolate=True, why_new="test")  # fmt: skip
        task = json.loads(made.text_result_for_llm)["task_id"]
        actions = runtime.task_actions
        await until(lambda: runtime.tasks.get(task)["status"] == "review", 30)
        await until(lambda: task not in actions.receipts_due, 30)
        await runtime.autopilot.check_results()
        await until(lambda: task in (runtime.autopilot.snapshot() or {}).get("set_aside", {}), 30)
        assert runtime.tasks.get(task)["status"] == "review"
        assert runtime.snapshot()["autopilot"]["set_aside"][task] == (
            "Not accepted for you: Autopilot checks results offline in GitHub Copilot's sandbox, "
            "which isn't set up here: it waits for you"
        )
        assert runtime.snapshot()["sandbox"]["copilot"] is False
    finally:
        await runtime.stop()


# Independent QA (RC9, signed-out-agent-lifecycle): Copilot the only agent, installed but signed
# out. Its backend started and stays (connect raises no_agent before drop_copilot), and
# Autopilot's offline check took that for a Copilot it could run in: sandbox.copilot true, no
# note in Settings, and refusal went on to a probe that had passed before (eligible). Signed out
# is "isn't set up here" (NO_COPILOT); a kept backend with any other problem is OFFLINE, never
# eligible; signed in again, eligible again.


async def signed_out_alone(tmp_path):
    harness = Harness(tmp_path / "data")
    await (await harness.connect()).stop()
    client = SignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    assert runtime.status["error"] == "Copilot is not signed in."
    assert runtime.backend is not None, "its CLI runs, signed out"
    runtime.sandbox_host = True

    async def passed_before():
        return ""  # Its sandbox's check passed for this Copilot version (cached).

    runtime.shepherd.probe_refusal = passed_before
    return client, runtime


async def test_a_signed_out_sole_copilot_isnt_set_up_for_autopilots_checks(tmp_path):
    from chiefofstaff.autopilot import verify

    _, runtime = await signed_out_alone(tmp_path)
    try:
        assert runtime.snapshot()["sandbox"]["copilot"] is False
        assert await verify.refusal(runtime) == verify.NO_COPILOT
    finally:
        await runtime.stop()


@pytest.mark.parametrize(
    "problem", ["Copilot CLI exited with code 1.", runtime_module.COPILOT_STARTING]
)
async def test_a_kept_copilot_that_cant_start_is_never_eligible(tmp_path, problem):
    from chiefofstaff.autopilot import verify

    _, runtime = await signed_out_alone(tmp_path)
    try:
        runtime.copilot_problem = problem
        assert await verify.refusal(runtime) == verify.OFFLINE
    finally:
        await runtime.stop()


async def test_a_copilot_signed_in_again_is_eligible_again(tmp_path):
    from chiefofstaff.autopilot import verify

    client, runtime = await signed_out_alone(tmp_path)
    try:
        client.signed_in = True
        await runtime.recover_now()
        await settle(runtime)
        assert runtime.copilot_ready() and runtime.copilot_problem == ""
        assert runtime.snapshot()["sandbox"]["copilot"] is True
        assert await verify.refusal(runtime) == ""
    finally:
        await runtime.stop()


# 0.1.68 live F1 (real Copilot CLI 1.0.121): Copilot the only agent and signed out, its CLI kept
# running (above). A message to a worker from Home was answered as sent, and Copilot failed it in
# the worker's session: the worker turned failed, and nothing went once Copilot was signed in.

NOT_SIGNED_IN = "This session is not signed in."
ASKED = "In one line: which file did you create, and what is in it?"


class SendsSignedOut(SignedOut):
    """As Copilot CLI 1.0.121 is while signed out: it resumes a session and takes a message all
    the same, which that session then fails (NOT_SIGNED_IN) before its model reads it. Its CLI
    let go of (`stop`), started (`start`, counted) or asked whether it is signed in (`auth`)
    waits where a test says (`hold`) until `go`."""

    def __init__(self):
        super().__init__(signed_in=True)
        self.hold = ""
        self.held = asyncio.Event()
        self.go = asyncio.Event()
        self.starts = 0

    async def at(self, step: str):
        if self.hold == step:
            self.held.set()
            await self.go.wait()

    async def start(self):
        self.starts += 1
        await self.at("start")

    async def stop(self):
        await self.at("stop")
        await super().stop()

    async def get_auth_status(self):
        await self.at("auth")
        return await super().get_auth_status()

    async def resume_session(self, session_id, **options):
        session = await super().resume_session(session_id, **options)
        send = session.send

        async def taken(prompt, mode=None, attachments=None):
            said = await send(prompt, mode=mode, attachments=attachments)
            if not self.signed_in:
                asyncio.get_running_loop().call_soon(
                    partial(session.emit, "session.error", message=NOT_SIGNED_IN)
                )
            return said

        session.send = taken
        return session


async def done_worker(runtime, harness) -> str:
    """A worker that reported its task done, between turns."""
    worker = await spawned(runtime, harness, "Write 3 Mars facts in mars.md")
    await call_tool(runtime, "report", worker, status="done", summary="Wrote mars.md.")
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    assert harness.store.session(worker)["status"] == "done"
    return worker


def asked(harness, worker) -> int:
    return sum(ASKED in prompt for prompt in harness.session(worker).sent)


async def test_a_message_to_a_worker_while_copilot_alone_is_signed_out_is_refused_not_lost(
    tmp_path,
):
    """Signed out (Home's Retry: its CLI runs), a message to a worker from Home is refused with
    why (the page answered 409 keeps the words), never given to Copilot: the worker stays as it
    was; so is one to the Router. Signed in, nothing goes by itself, and the same words sent
    again go once."""
    client = SendsSignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        worker = await done_worker(runtime, harness)
        client.signed_in = False
        await runtime.reconnect()
        assert runtime.status["error"] == "Copilot is not signed in." and runtime.status["waits"]
        assert runtime.backend is not None, "its CLI runs, signed out"
        with pytest.raises(RuntimeError, match="Copilot is not signed in"):
            await runtime.owner_send_to(harness.router_id, worker, ASKED, client_id="f1" * 16)
        with pytest.raises(RuntimeError, match="Copilot is not signed in"):
            await runtime.owner_send(harness.router_id, "What is 6 times 7?")
        await settle(runtime)
        assert asked(harness, worker) == 0, "never given to Copilot signed out"
        assert not any("6 times 7" in p for s in client.sessions.values() for p in s.sent)
        assert harness.store.session(worker)["status"] == "done", "not failed for it"
        assert NOT_SIGNED_IN not in str(harness.kinds(worker) + harness.kinds(harness.router_id))
        client.signed_in = True
        await runtime.recover_now()
        await settle(runtime)
        assert runtime.copilot_ready() and asked(harness, worker) == 0
        await runtime.owner_send_to(harness.router_id, worker, ASKED, client_id="f2" * 16)
        await settle(runtime)
        assert asked(harness, worker) == 1
    finally:
        await runtime.stop()


async def test_a_refused_message_to_the_router_is_never_said_to_be_kept(tmp_path, codex_installed):
    """0.1.70 RC1 live N-1: Codex installed but off, Copilot signed out, so Chief of Staff waits
    for an agent. A message to the Router was refused (its words back in the box), and with it
    came the card of a role that waits: "The Router waits for Copilot. … What it is sent is
    kept until then." Nothing was kept. Refused, it is said as it is, with no such card."""
    client = SendsSignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    router = harness.router_id
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await saved(runtime, {"codex": {"enabled": False}})
        client.signed_in = False
        await runtime.reconnect()
        assert runtime.status["waits"] and runtime.status["setup"], runtime.status
        with pytest.raises(RuntimeError, match="not connected: Copilot is not signed in"):
            await runtime.owner_send(router, "What is 2+2? Answer with just the number.")
        await settle(runtime)
        said = [text for kind, text in harness.kinds(router) if kind == "notice"]
        assert not any("kept until then" in text for text in said), said
        assert not runtime.role_wait(ROUTER)
    finally:
        await runtime.stop()


@pytest.mark.parametrize("signed_in", [False, True], ids=["signed-out", "signed-in"])
@pytest.mark.parametrize("hold", ["stop", "start"], ids=["letting-go", "starting"])
async def test_a_message_to_a_worker_as_copilot_connects_again_waits_for_it(
    tmp_path, hold, signed_in
):
    """F1's first reproduction: Copilot's CLI killed, the owner's message to a worker came as
    Copilot connected again, signed out. Sent as its old CLI is let go of (no backend) or as the
    new one starts (there, not signed in yet), it waits for that connection; then it goes once,
    or, signed out, is refused with why and never given to Copilot."""
    client = SendsSignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        worker = await done_worker(runtime, harness)
        client.signed_in, client.hold = signed_in, hold
        connecting = asyncio.ensure_future(runtime.reconnect())
        await asyncio.wait_for(client.held.wait(), 10)
        sending = asyncio.ensure_future(runtime.owner_send_to(harness.router_id, worker, ASKED))
        await asyncio.sleep(0.2)
        assert not sending.done(), "it waits for Copilot's connection"
        client.hold = ""
        client.go.set()
        await connecting
        if signed_in:
            await sending
        else:
            with pytest.raises(RuntimeError, match="Copilot is not signed in"):
                await sending
        await settle(runtime)
        assert asked(harness, worker) == (1 if signed_in else 0)
        assert harness.store.session(worker)["status"] != "failed"
        assert NOT_SIGNED_IN not in str(harness.kinds(worker))
    finally:
        client.go.set()
        await runtime.stop()


async def on_codex_signed_out(runtime, harness, monkeypatch) -> tuple[str, asyncio.Event]:
    """Chief of Staff on Codex as Copilot signed out, with a Copilot worker done before: that
    worker, and an event set as a session opening waits for Copilot (until_connected). Recovery
    never starts Copilot by itself here: each test takes its step."""
    monkeypatch.setattr(runtime_module, "COPILOT_RETRY", 3600.0)
    worker = await done_worker(runtime, harness)
    await saved(runtime, {"codex": {"enabled": True}})
    harness.client.signed_in = False
    await runtime.reconnect()
    assert runtime.ready() and runtime.backend is None, "on Codex, Copilot signed out"
    assert runtime.copilot_problem == "Copilot is not signed in."
    opening = asyncio.Event()
    until_connected = runtime.until_connected

    async def opened_when_connected():
        opening.set()
        await until_connected()

    monkeypatch.setattr(runtime, "until_connected", opened_when_connected)
    return worker, opening


@pytest.mark.parametrize("signed_in", [True, False], ids=["signed-in", "signed-out"])
@pytest.mark.parametrize("start", ["recover_step", "reconnect"], ids=["recovery", "Reconnect"])
async def test_a_message_as_copilot_starts_again_beside_codex_waits_for_that_start(
    tmp_path, codex_installed, monkeypatch, start, signed_in
):
    """RC1 QA (R69-AUTOMATIC-COPILOT-START-DOES-NOT-WAIT): Chief of Staff on Codex as Copilot
    is signed out, and Copilot started again by recovery (restart_copilot) or Reconnect. A
    message to a Copilot worker as that start asked for its sign-in was refused with the sign-out
    before it, though the new CLI was signed in (recovery); or, signed out still, kept as if
    Copilot had stopped (Reconnect: "Copilot stopped; reconnecting."). It waits for that start
    now: signed in, it goes once; else it is refused with why. Copilot starts once."""
    client = SendsSignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        worker, opening = await on_codex_signed_out(runtime, harness, monkeypatch)
        client.hold, client.starts = "auth", 0
        starting = asyncio.ensure_future(getattr(runtime, start)())
        await asyncio.wait_for(client.held.wait(), 10)
        sending = asyncio.ensure_future(runtime.owner_send_to(harness.router_id, worker, ASKED))
        await asyncio.wait_for(opening.wait(), 10)
        assert not sending.done(), f"it waits for that start, not {sending.exception()!r}"
        client.signed_in, client.hold = signed_in, ""
        client.go.set()
        await starting
        if signed_in:
            await sending
            assert runtime.copilot_ready()
        else:
            with pytest.raises(RuntimeError, match="not connected: Copilot is not signed in"):
                await sending
        await settle(runtime)
        assert asked(harness, worker) == (1 if signed_in else 0)
        assert harness.store.session(worker)["status"] != "failed"
        assert client.starts == 1, "Copilot started once"
    finally:
        client.go.set()
        await runtime.stop()


async def test_a_message_waits_for_a_retry_pressed_as_recovery_starts_copilot(
    tmp_path, codex_installed, monkeypatch
):
    """Retry pressed as recovery's start of Copilot asks for its sign-in: a message sent before
    waits for both starts, then goes once. Recovery's start is not one a reconnect takes over
    (`restarting`, not `connecting`): over, it would wake the message before Retry's start has
    run, which refused it."""
    client = SendsSignedOut()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        worker, opening = await on_codex_signed_out(runtime, harness, monkeypatch)
        client.hold = "auth"
        recovering = asyncio.ensure_future(runtime.recover_step())
        await asyncio.wait_for(client.held.wait(), 10)
        sending = asyncio.ensure_future(runtime.owner_send_to(harness.router_id, worker, ASKED))
        await asyncio.wait_for(opening.wait(), 10)
        assert not sending.done(), f"it waits for that start, not {sending.exception()!r}"
        reconnecting = asyncio.ensure_future(runtime.reconnect())
        await asyncio.sleep(0)  # (Retry's first step: it lets go of recovery's Copilot.)
        assert runtime.backend is None
        client.signed_in, client.hold = True, ""
        client.go.set()
        await asyncio.gather(recovering, reconnecting)
        await sending
        await settle(runtime)
        assert runtime.copilot_ready() and asked(harness, worker) == 1
    finally:
        client.go.set()
        await runtime.stop()
