"""Other coding agents as the owner sees and sets them (more-agents.md 5.9-5.11, section 8): the
Agents & models page in Settings and what it saves, the Router's choice of an agent,
workers on one in the page, and an agent turned off. Codex is the stand-in CLI
(tests/fake_codex.py) on the PATH, under the real supervisor."""

import asyncio
import json
import os
import re
import signal
import sqlite3
import sys
import threading
import time

import pytest
from conftest import (
    FakeClient,
    FakeSlackMcp,
    FakeTokens,
    Harness,
    call_tool,
    fake_codex,
    settle,
)
from copilot.tools import ToolInvocation
from fastapi.testclient import TestClient

from chiefofstaff import agents, backend, processes, prompts
from chiefofstaff.__main__ import lock_data_file, main
from chiefofstaff.backend import copilot_records, process_table
from chiefofstaff.backend_codex import LOOK_SETTINGS
from chiefofstaff.digest import digest
from chiefofstaff.models import Settings
from chiefofstaff.roles import ROUTER
from chiefofstaff.runtime import Runtime
from chiefofstaff.sources.github import GitHubSource
from chiefofstaff.sources.slack import SlackSource
from chiefofstaff.store import Store
from chiefofstaff.web import create_app, stopped_text

TOKEN = "launch-token"
ORIGIN = {"origin": "http://127.0.0.1:8765"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home of the test's own (where ~/.codex would be), never the owner's."""
    folder = tmp_path / "home"
    (folder / ".codex").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return folder


@pytest.fixture
def codex_on_path(tmp_path, monkeypatch, home):
    """The stand-in Codex CLI as `codex` on the PATH; each of its runs is listed."""
    command = fake_codex(tmp_path / "fake", monkeypatch)
    monkeypatch.setenv("PATH", f"{tmp_path / 'fake'}:{os.environ['PATH']}")
    runs = tmp_path / "codex-runs"
    monkeypatch.setenv("FAKE_CODEX_RUNS", str(runs))
    return command, runs


def ran(runs) -> list[str]:
    return runs.read_text().splitlines() if runs.exists() else []


@pytest.fixture
def web(tmp_path, home):
    def factory(store, bus):
        async def notifier(title, text):
            pass

        runtime = Runtime(
            store, bus, backend_factory=lambda settings: FakeClient(), notifier=notifier
        )

        async def gh(*arguments, payload=None, token=""):
            raise RuntimeError("not signed in")  # Not the owner's gh.

        runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
        runtime.github = GitHubSource(store, runtime, gh_command=gh)
        runtime.sandbox_host = True
        return runtime

    app = create_app(tmp_path / "data", TOKEN, 8765, runtime_factory=factory)
    with TestClient(app, base_url="http://127.0.0.1:8765") as http:
        assert http.post("/api/auth", json={"token": TOKEN}, headers=ORIGIN).status_code == 200
        http.headers["X-Chief-Key"] = TOKEN
        http.headers.update(ORIGIN)
        http.data = tmp_path / "data"
        yield http


def save(http, agents_part: dict, **settings):
    return http.post("/api/settings", json={**settings, "agents": agents_part})


def tables(data) -> set[str]:
    with sqlite3.connect(data / "chiefofstaff.db") as db:
        return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def stored(data) -> dict:
    with sqlite3.connect(data / "chiefofstaff.db") as db:
        row = db.execute("SELECT value FROM kv WHERE key='agents'").fetchone()
    return json.loads(row[0]) if row else {}


# Settings' Agents & models page


def test_agents_are_looked_for_only_once_the_group_is_opened(web, codex_on_path):
    _, runs = codex_on_path
    state = web.get("/api/state").json()
    assert "agents" not in state, "nothing of agents in the page while none is on"
    assert ran(runs) == [], "no agent CLI runs before the owner opens the group"
    found = web.get("/api/agents").json()
    assert found["new_workers"] == "copilot" and found["sandboxed"] is False
    (codex,) = found["agents"]
    assert codex["name"] == "codex" and codex["label"] == "Codex" and codex["found"]
    assert codex["state"] == "0.167.2 · signed in with ChatGPT" and codex["problem"] == ""
    assert [model["id"] for model in codex["models"]] == ["gpt-test", "gpt-mini"]
    assert codex["enabled"] is False and codex["model"] == "" and codex["limit"] == 0
    assert ran(runs) == [" ".join(['app-server -c approvals_reviewer="user"', *LOOK_SETTINGS])]
    assert stored(web.data) == {} and "agent_usage" not in tables(web.data), (
        "looking stores nothing"
    )
    wire = [json.loads(line)["message"] for line in (runs.parent / "fake" / "wire.jsonl").open()]
    (hello,) = [m["params"] for m in wire if m.get("method") == "initialize"]
    assert hello["capabilities"] == {"experimentalApi": False}, "Codex's stable API is enough"


@pytest.mark.parametrize(
    ("env", "problem"),
    [
        (
            {"FAKE_CODEX_SIGNED_OUT": "1"},
            "Codex is not signed in: sign in from Settings → Agents & models.",
        ),
        ({"FAKE_CODEX_VERSION": "0.166.0"}, "Codex 0.166.0 is older than the versions tested"),
        (
            {"FAKE_CODEX_REQUIREMENTS": json.dumps({"allowedApprovalsReviewers": ["auto_review"]})},
            "Your organization's Codex settings do not allow the approvals reviewer",
        ),
    ],
)
def test_an_agent_that_cannot_run_here_says_why_in_its_row(
    web, codex_on_path, monkeypatch, env, problem
):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    (codex,) = web.get("/api/agents").json()["agents"]
    assert codex["found"] and codex["problem"].startswith(problem) and codex["state"] == ""


def test_with_no_agent_found_the_group_lists_none(web, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert web.get("/api/agents").json()["agents"] == []


def test_on_windows_codex_is_found_but_not_offered_and_never_run(web, codex_on_path, monkeypatch):
    _, runs = codex_on_path
    monkeypatch.setattr(sys, "platform", "win32")
    # Said of each agent Chief of Staff runs, without looking for it.
    codex, claude = web.get("/api/agents").json()["agents"]
    assert codex["problem"] == "Codex workers need macOS or Linux for now."
    assert claude["problem"] == "Claude workers need macOS or Linux for now."
    assert ran(runs) == []
    refused = save(web, {"codex": {"enabled": True}})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        "Codex, Use for workers: Codex workers need macOS or Linux for now."
    )


def test_turning_codex_on_stores_its_configuration_and_nothing_of_the_settings(web, codex_on_path):
    before = web.get("/api/state").json()["settings"]
    saved = save(web, {"codex": {"enabled": True, "limit": 50000}, "new_workers": "codex"})
    assert saved.status_code == 200, saved.text
    snapshot = saved.json()
    assert snapshot["settings"] == before, "the settings stay as they were"
    assert snapshot["agents"] == {
        "on": ["codex"],
        "names": {"codex": "Codex"},
        "new_workers": "codex",
        "router_chooses": False,
        "router_on": "copilot",  # (The @ list marks the agent the Router runs on.)
    }
    assert "stopped" not in snapshot
    assert stored(web.data) == {
        "codex": {"enabled": True, "limit": 50000},
        "new_workers": "codex",
    }
    assert "agent_usage" in tables(web.data)
    assert web.get("/api/state").json()["agents"]["on"] == ["codex"]
    off = save(web, {"codex": {"enabled": False}}).json()
    assert "agents" not in off, "none on: the page is as without agents"
    assert stored(web.data)["codex"] == {"enabled": False, "limit": 50000}, "kept, marked off"
    assert stored(web.data)["new_workers"] == "copilot"


def test_saving_the_group_with_nothing_turned_on_stores_nothing(web, codex_on_path):
    saved = save(
        web, {"codex": {"enabled": False, "model": "", "limit": 0}, "new_workers": "copilot"}
    )
    assert saved.status_code == 200 and "agents" not in saved.json()
    assert stored(web.data) == {} and "agent_usage" not in tables(web.data)


@pytest.mark.parametrize(
    ("part", "detail"),
    [
        ({"codex": {"enabled": True, "limit": -1}}, "Limit per worker: a whole number"),
        ({"codex": {"enabled": True, "limit": 1.5}}, "Limit per worker: a whole number"),
        ({"codex": {"enabled": True, "limit": True}}, "Limit per worker: a whole number"),
        ({"codex": {"enabled": True, "limit": 10**12 + 1}}, "Limit per worker: at most"),
        ({"codex": {"enabled": "yes"}}, "Codex, Use: on or off."),
        ({"codex": {"enabled": True, "model": 5}}, "Model: a model's name"),
        ({"codex": {"enabled": True, "effort": "loud"}}, "Effort: none, low, medium, high,"),
        ({"codex": {"enabled": True, "effort": 3}}, "Effort: none, low, medium, high,"),
        ({"codex": {"enabled": True, "speed": "high"}}, "Agents & models: unknown setting"),
        ({"gemini": {"enabled": True}}, "Agents & models: Chief of Staff does not run 'gemini'."),
        (
            {"new_workers": "codex"},
            "New workers run on: Last used, or an agent turned on below.",
        ),
        ([], "Agents & models: expected each agent's settings."),
    ],
)
def test_the_group_is_checked_field_by_field(web, codex_on_path, part, detail):
    refused = web.post("/api/settings", json={"agents": part})
    assert refused.status_code == 400 and refused.json()["detail"].startswith(detail)
    assert stored(web.data) == {}


def test_an_agents_effort_is_saved_kept_and_shown_in_its_row(web, codex_on_path):
    """Settings v2 (§9.1): an agent's effort, which its workers and the roles on it already
    take, can be set; a save that does not name it keeps it."""
    assert save(web, {"codex": {"enabled": True, "effort": "high"}}).status_code == 200
    assert stored(web.data)["codex"] == {"enabled": True, "effort": "high"}
    assert save(web, {"codex": {"limit": 9000}}).status_code == 200
    assert stored(web.data)["codex"] == {"enabled": True, "effort": "high", "limit": 9000}
    (codex,) = web.get("/api/agents").json()["agents"]
    assert codex["effort"] == "high"
    assert save(web, {"codex": {"effort": ""}}).status_code == 200
    assert stored(web.data)["codex"]["effort"] == ""
    (codex,) = web.get("/api/agents").json()["agents"]
    assert codex["effort"] == ""


def test_the_look_never_starts_an_agent_or_lists_its_models_by_starting_it(
    web, codex_on_path, monkeypatch
):
    """Settings v2 (§3.6): opening Agents & models looks (a short process of its own); it
    never starts an agent's backend, even with the agent on and its models not known yet."""
    assert save(web, {"codex": {"enabled": True}}).status_code == 200
    runtime = web.app.state.runtime
    runtime.agent_models_cache.clear()
    started = []

    async def connect_agent(name, *args, **kwargs):
        started.append(name)
        raise AssertionError("an agent's backend started for Settings")

    monkeypatch.setattr(runtime, "connect_agent", connect_agent)
    (codex,) = web.get("/api/agents").json()["agents"]
    assert [model["id"] for model in codex["models"]] == ["gpt-test", "gpt-mini"]
    assert all("efforts" in model for model in codex["models"]), "its efforts come with it"
    assert started == []


@pytest.mark.parametrize(
    ("kept", "line"),
    [
        (
            {"status": "limited"},
            "Codex is refusing requests for a rate limit; it didn't say for how long",
        ),
        (
            {"status": "rejected", "window": "seven_day"},
            "Codex's weekly limit is used up; it didn't say when it resets",
        ),
    ],
)
def test_a_limit_the_meter_cannot_show_is_said_beside_known_percentages(
    web, codex_on_path, kept, line
):
    """Settings v2 (§3.3, finding 16): a rate limit, or a limit used up with no reset known,
    reached Settings only when no percentage was known: beside Codex's it was dropped."""
    web.app.state.runtime.store.set("agentlimit:codex", json.dumps(kept))
    (codex,) = web.get("/api/agents").json()["agents"]
    assert codex["usage"], "Codex says how much of its plan is used"
    assert codex["limit_line"] == line


def test_a_close_limit_is_left_to_the_meter_beside_known_percentages(web, codex_on_path):
    web.app.state.runtime.store.set(
        "agentlimit:codex", json.dumps({"status": "allowed_warning", "window": "five_hour"})
    )
    (codex,) = web.get("/api/agents").json()["agents"]
    assert codex["usage"] and "limit_line" not in codex


def test_a_model_codex_does_not_offer_is_refused_once_its_models_are_known(web, codex_on_path):
    web.get("/api/agents")  # The group opened: its models are known.
    refused = save(web, {"codex": {"enabled": True, "model": "gpt-nope"}})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        "Model: Codex offers no model 'gpt-nope'. Available: gpt-test, gpt-mini."
    )
    assert save(web, {"codex": {"enabled": True, "model": "gpt-mini"}}).status_code == 200


def test_codex_is_not_turned_on_while_workers_are_sandboxed(web, codex_on_path):
    assert web.post("/api/settings", json={"worker_sandbox": True}).status_code == 200
    (codex,) = web.get("/api/agents").json()["agents"]
    assert web.get("/api/agents").json()["sandboxed"] is True
    assert codex["sandbox"] == (
        "Can't run while workers are sandboxed: its sandbox has not passed Chief of Staff's "
        "checks yet."
    ), "its row says why"
    refused = save(web, {"codex": {"enabled": True}})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        "Codex, Use for workers: Codex can't run while workers are sandboxed: its sandbox "
        "has not passed Chief of Staff's checks yet."
    )
    assert codex["found"]


def test_codex_folder_stays_out_of_what_the_sandbox_may_write(web, codex_on_path, home):
    folder = str(home / ".codex")
    assert web.post("/api/settings", json={"sandbox_writable": [folder]}).status_code == 200
    refused = save(web, {"codex": {"enabled": True}})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        f"Codex, Use for workers: first take {folder} out of Also writable in the sandbox: "
        "it holds Codex's settings and hooks."
    )
    assert web.post("/api/settings", json={"sandbox_writable": []}).status_code == 200
    assert save(web, {"codex": {"enabled": True}}).status_code == 200
    refused = web.post("/api/settings", json={"sandbox_writable": [str(home)]})
    assert refused.status_code in (400, 422)  # Home itself is refused as before.
    refused = web.post("/api/settings", json={"sandbox_writable": [folder]})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        f"Also writable in the sandbox: the sandbox cannot open {folder}: it holds keys or "
        "settings."
    )
    # Turned off, it may be listed again (as before agents).
    assert save(web, {"codex": {"enabled": False}}).status_code == 200
    assert web.post("/api/settings", json={"sandbox_writable": [folder]}).status_code == 200


def test_the_folder_codex_home_names_is_kept_out_too(web, codex_on_path, monkeypatch, tmp_path):
    other = tmp_path / "codex-home"
    other.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(other))
    assert save(web, {"codex": {"enabled": True}}).status_code == 200
    refused = web.post("/api/settings", json={"sandbox_writable": [str(other)]})
    assert refused.status_code == 400 and "cannot open" in refused.json()["detail"]


def test_without_agents_a_save_checks_nothing_of_them(web, monkeypatch):
    def unexpected(*args):
        raise AssertionError("checked")

    monkeypatch.setattr(Runtime, "check_agents", unexpected)
    assert web.post("/api/settings", json={"max_workers": 3}).status_code == 200
    assert stored(web.data) == {}


# The Router's choice of an agent (5.9)


async def started(tmp_path, settings=None):
    harness = Harness(tmp_path / "data", settings)
    runtime = await harness.connect()
    return harness, runtime


async def saved(runtime, part: dict) -> list[str]:
    """The Agents & models group saved, as the page's Save does."""
    before = agents.configured(runtime.store)
    plan = agents.planned(runtime.store, part)
    runtime.check_agents(plan, runtime.store.settings())
    return await runtime.agents_saved(before) if agents.save(runtime.store, plan) else []


def router_options(harness, runtime) -> dict:
    return runtime.options(harness.store.session(harness.router_id))


def schema(options, name="spawn_worker") -> dict:
    return next(tool for tool in options["tools"] if tool.name == name).parameters


async def spawn_on(harness, runtime, **arguments):
    """The Router's spawn_worker as it has it now (with `agent` while one is on)."""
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


async def test_without_an_agent_on_the_routers_tools_and_prompt_are_as_before(
    tmp_path, codex_on_path
):
    harness, runtime = await started(tmp_path)
    try:
        before = router_options(harness, runtime)
        tools_before = [(t.name, t.description, t.parameters) for t in before["tools"]]
        prompt_before = before["system_message"]["content"]
        assert "agent" not in schema(before)["properties"]
        await saved(runtime, {"codex": {"enabled": True}})
        on = router_options(harness, runtime)
        properties = schema(on)["properties"]
        assert properties["agent"]["enum"] == ["", "copilot", "codex"]
        assert "only when the owner named one" in properties["agent"]["description"]
        # (And compare_with: the same task on several agents, when the owner asks.)
        assert properties["compare_with"]["items"]["enum"] == ["copilot", "codex"]
        added_fields = {"agent", "compare_with"}
        assert {k: v for k, v in properties.items() if k not in added_fields} == schema(before)[
            "properties"
        ]
        # And one more, to move a worker's work to another agent when the owner asks.
        assert [t.name for t in on["tools"]] == [
            *(name for name, _, _ in tools_before),
            ("continue_worker"),
        ]
        (moving,) = [t for t in on["tools"] if t.name == "continue_worker"]
        assert moving.parameters["properties"]["agent"]["enum"] == ["copilot", "codex"]
        added = on["system_message"]["content"].replace(
            prompt_before.rpartition("\n</chiefofstaff_role>")[0], ""
        )
        assert added.startswith("\n- Workers can run on Codex as well as Copilot")
        assert on["system_message"]["content"].count("spawn_worker's agent") == 1
        await saved(runtime, {"codex": {"enabled": False}})
        off = router_options(harness, runtime)
        assert [(t.name, t.description, t.parameters) for t in off["tools"]] == tools_before
        assert off["system_message"]["content"] == prompt_before
    finally:
        await runtime.stop()


async def test_turning_an_agent_on_or_off_refreshes_the_router(tmp_path, codex_on_path):
    _, runtime = await started(tmp_path)
    try:
        refreshed = []
        original = runtime.refresh

        async def refresh(*roles):
            refreshed.append(roles)
            await original(*roles)

        runtime.refresh = refresh  # type: ignore[method-assign]
        await saved(runtime, {"codex": {"enabled": True}})
        await saved(runtime, {"codex": {"enabled": True, "limit": 9}})
        await saved(runtime, {"codex": {"enabled": False}})
        assert refreshed == [(ROUTER,), (ROUTER,)], "not when the agents on stay the same"
    finally:
        await runtime.stop()


async def test_a_task_runs_on_the_agent_the_owner_named(tmp_path, codex_on_path):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        result = await spawn_on(
            harness, runtime, title="Fix it", instructions="Report done: Fixed it.", agent="codex"
        )
        worker = result["session_id"]
        assert runtime.agent(worker) == "codex"
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        copilot = await spawn_on(
            harness, runtime, title="Other", instructions="Do it.", agent="copilot"
        )
        assert runtime.agent(copilot["session_id"]) == "copilot"
        assert harness.store.get(f"agent:{copilot['session_id']}") is None, "Copilot's: no entry"
        listed = await call_tool(runtime, "list_sessions", harness.router_id)
        listed = json.loads(listed.text_result_for_llm)
        entries = {entry["session_id"]: entry for entry in listed["sessions"]}
        assert entries[worker]["agent"] == "codex" and "agent" not in entries[copilot["session_id"]]
        read = await call_tool(runtime, "read_session", harness.router_id, session_id=worker)
        assert json.loads(read.text_result_for_llm)["agent"] == "codex"
        other = await call_tool(
            runtime, "read_session", harness.router_id, session_id=copilot["session_id"]
        )
        assert "agent" not in json.loads(other.text_result_for_llm)
        assert listed["agents"] == {
            "new_workers": "copilot",
            "models": {"codex": ["gpt-test", "gpt-mini"]},
            "available": ["copilot", "codex"],
        }
    finally:
        await runtime.stop()


@pytest.mark.parametrize("slow", ["once", "always"])
async def test_a_codex_start_not_answered_in_time_is_tried_once_more(
    tmp_path, codex_on_path, monkeypatch, slow
):
    """Bug bash RA-2: Codex sometimes did not answer a new worker's thread/start within its
    time (its start stuck on the network), and the worker failed at once. It is tried once
    more, in a process of its own; still unanswered, its error says so plainly."""
    from chiefofstaff import backend_codex

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        first = await spawn_on(
            harness, runtime, title="First", instructions="Report done: First.", agent="codex"
        )
        await until(lambda: harness.store.session(first["session_id"])["status"] == "done", 30)
        # Codex checked (its first worker's start): from now on its thread/start is slow.
        monkeypatch.setattr(backend_codex, "REQUEST_TIMEOUT", 1.0)
        monkeypatch.setenv("FAKE_CODEX_SLOW_START", "30")
        if slow == "once":
            monkeypatch.setenv("FAKE_CODEX_SLOW_STARTS", "1")
        log = tmp_path / "codex-log"
        monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
        result = await spawn_on(
            harness, runtime, title="Fix it", instructions="Report done: Fixed it.", agent="codex"
        )
        worker = result["session_id"]
        ended = "done" if slow == "once" else "failed"
        await until(lambda: harness.store.session(worker)["status"] in {"done", "failed"}, 30)
        assert harness.store.session(worker)["status"] == ended
        methods = [json.loads(line)["method"] for line in log.read_text().splitlines()]
        assert methods.count("thread/start") == 2, "tried once more, and only once"
        if slow == "always":
            [error] = [m["text"] for m in harness.store.messages(worker) if m["kind"] == "error"]
            assert error == (
                "Could not start: Codex didn't answer in time, twice. Try again in a minute."
            )
    finally:
        await runtime.stop()


async def test_a_named_agent_that_cannot_run_is_an_error_not_copilot(
    tmp_path, codex_on_path, monkeypatch
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        before = len(harness.store.open_sessions())
        result = await spawn_on(
            harness, runtime, title="Fix it", instructions="Do it.", agent="codex"
        )
        assert result.result_type == "failure"
        assert result.error.startswith(
            "Not started: Codex could not start: Codex is not signed in: sign in from Settings → "
            "Agents & models. The owner sees this on a card in this chat"
        )
        assert len(harness.store.open_sessions()) == before, "no worker made"
        slack = await spawn_on(
            harness, runtime, title="Answer", instructions="Do it.", agent="codex", slack=True
        )
        assert slack.result_type == "failure"
    finally:
        await runtime.stop()


async def test_when_the_default_agent_cannot_run_a_new_worker_starts_on_copilot_and_says_why(
    tmp_path, codex_on_path, monkeypatch
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        monkeypatch.setenv("FAKE_CODEX_VERSION", "0.160.0")
        result = await spawn_on(harness, runtime, title="Fix it", instructions="Do it.")
        worker = result["session_id"]
        assert runtime.agent(worker) == "copilot"
        notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
        assert notices == [
            "Started on Copilot: Codex could not start: Codex 0.160.0 is older than the versions "
            "tested (0.167.0): update it with `codex update`."
        ], "what its Update runs, as its row says"
        named = await spawn_on(
            harness, runtime, title="Fix that", instructions="Do it.", agent="codex"
        )
        assert named.result_type == "failure"
        card = harness.store.messages(harness.router_id)[-1]
        assert card["meta"].get("agent_refused") and card["text"].endswith(
            "update it with `codex update`."
        ), card["text"]
    finally:
        await runtime.stop()


async def test_what_an_earlier_chief_of_staff_found_of_an_agent_is_found_again(
    tmp_path, codex_on_path, monkeypatch
):
    """Bug (0.1.66 candidate): 0.1.63 to 0.1.65 kept their refusal of Ask first on Codex
    0.168.0 and later, by its version alone (`agentrefused:codex`), read before Codex starts
    again: after the update, a new worker that asks first still started on Copilot, saying
    Codex had not passed the checks for Ask first (tested before 0.168.0). What another version
    of Chief of Staff found is not taken as found: Codex starts, its build's check decides."""
    monkeypatch.setenv("FAKE_CODEX_VERSION", "0.173.0")
    harness, runtime = await started(tmp_path, Settings(worker_yolo=False))
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
    finally:
        await runtime.stop()
    left = {
        "version": "0.173.0",
        "acting": "",
        "ask_first": "Codex 0.173.0 has not passed Chief of Staff's checks for Ask first "
        "(tested from 0.167.2, before 0.168.0): let this worker act on its own, or use a tested "
        "version.",
        "sandbox": "its sandbox has not passed Chief of Staff's checks yet",
        "ran": True,
    }
    harness.store.set("agentrefused:codex", json.dumps(left))
    again = Harness(harness.store.directory, client=harness.client)
    runtime = await again.connect()
    try:
        result = await spawn_on(again, runtime, title="Fix it", instructions="Do it.")
        worker = result["session_id"]
        assert runtime.agent(worker) == "codex"
        assert runtime.agent_options(again.store.session(worker))["ask_first"] is True
        assert [text for kind, text in again.kinds(worker) if kind == "notice"] == []
        assert "0.168.0" not in again.store.get("agentrefused:codex")
    finally:
        await runtime.stop()


async def test_new_workers_use_the_default_agent_also_those_that_read_slack(
    tmp_path, codex_on_path
):
    """agents-anywhere.md 4: a worker that reads Slack runs where new workers do (here Codex,
    which has no sandbox Chief of Staff checked: it asks first), not on Copilot by itself."""
    harness, runtime = await started(tmp_path, Settings(slack_enabled=True))
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        worker = (await spawn_on(harness, runtime, title="Fix it", instructions="Do it."))[
            "session_id"
        ]
        assert runtime.agent(worker) == "codex"
        assert [k for k, _ in harness.kinds(worker)].count("notice") == 0
        reads = await spawn_on(harness, runtime, title="Answer", instructions="Do it.", slack=True)
        assert runtime.agent(reads["session_id"]) == "codex"
        assert "notice" not in [k for k, _ in harness.kinds(reads["session_id"])], "nothing to say"
        row = harness.store.session(reads["session_id"])
        if row["slack"]:
            assert runtime.agent_options(row)["ask_first"] is True
    finally:
        await runtime.stop()


async def test_a_model_for_a_worker_on_codex_is_one_codex_offers_and_kept_apart(
    tmp_path, codex_on_path
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        refused = await spawn_on(
            harness,
            runtime,
            title="Fix it",
            instructions="Do it.",
            agent="codex",
            model="claude-sonnet-4.5",
        )
        assert refused.result_type == "failure"
        assert refused.error.startswith("Unknown model 'claude-sonnet-4.5' for Codex. Available:")
        result = await spawn_on(
            harness, runtime, title="Fix it", instructions="Do it.", agent="codex",
            model="gpt-mini", effort="high",
        )  # fmt: skip
        worker = result["session_id"]
        row = harness.store.session(worker)
        assert row["model"] == "" and row["effort"] == "", "its row's are Copilot's"
        assert runtime.agent_choice(worker) == {"model": "gpt-mini", "effort": "high"}
        assert runtime.agent_options(row)["model"] == "gpt-mini"
        dropped = await spawn_on(
            harness, runtime, title="Other", instructions="Do it.", agent="codex",
            model="gpt-mini", effort="max",
        )  # fmt: skip
        assert dropped["warning"] == "Effort max is not offered by this model (low, medium, high)."
        assert runtime.agent_choice(dropped["session_id"]) == {"model": "gpt-mini", "effort": ""}
    finally:
        await runtime.stop()


async def until(check, seconds: float = 20):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


# An agent turned off after use (5.11)


def database(data) -> dict[str, dict]:
    """Every table's rows as they are now, by their first column (an id or a key)."""
    with sqlite3.connect(data / "chiefofstaff.db") as db:
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        found = {}
        for name in names:
            cursor = db.execute(f"SELECT * FROM {name}")  # noqa: S608
            columns = [column[0] for column in cursor.description]
            found[name] = {row[0]: dict(zip(columns, row, strict=True)) for row in cursor}
        return found


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_turning_codex_off_drains_it_to_as_without_agents(tmp_path, codex_on_path):
    harness, runtime = await started(tmp_path)
    try:
        plain = router_options(harness, runtime)
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        worker = (
            await spawn_on(
                harness,
                runtime,
                title="Serve it",
                instructions="Leave the command `sleep 300` running. Report done: Serving.",
            )
        )["session_id"]
        await until(lambda: runtime.held(worker), 30)
        backend = runtime.agents["codex"].backend
        processes = backend.processes()
        assert any("sleep 300" in command for command in processes.values())
        before = database(harness.store.directory)
        generation = runtime.admission_generation

        stopped = await saved(runtime, {"codex": {"enabled": False}})
        await settle(runtime)

        assert stopped == ["Codex is turned off in Settings → Agents & models."]
        assert runtime.admission_generation > generation, "nothing admitted before begins"
        assert runtime.connection("codex") == (None, 1) and not backend.alive()
        await until(lambda: not any(alive(pid) for pid in processes), 10)
        row = harness.store.session(worker)
        assert runtime.agent_block(row) == "Codex is turned off in Settings → Agents & models."
        with pytest.raises(RuntimeError, match="turned off"):
            await runtime.session_for(worker)
        off = router_options(harness, runtime)
        assert [(t.name, t.parameters) for t in off["tools"]] == [
            (t.name, t.parameters) for t in plain["tools"]
        ]
        assert off["system_message"]["content"] == plain["system_message"]["content"]
        listed = json.loads(
            (await call_tool(runtime, "list_sessions", harness.router_id)).text_result_for_llm
        )
        assert "agents" not in listed
        assert all("agent" not in entry for entry in listed["sessions"])
        changed = changes(before, database(harness.store.directory))
        assert drained_only(changed) == [], "only the stop and what settles with it"
        assert ("kv", "agentpids:codex", "*") in {change[:3] for change in changed}
        assert any(change[:3] == ("messages", change[1], "*") for change in changed)
        (ended,) = harness.store.all("SELECT ended_at FROM commands WHERE session_id=?", (worker,))
        assert ended["ended_at"], "its command ended with its process"
    finally:
        await runtime.stop()


def changes(before: dict, after: dict) -> list[tuple[str, object, str, object, object]]:
    """Each value that changed: (table, row, column, before, after); a row gone or new is its
    column "*"."""
    found = []
    for table in sorted(set(before) | set(after)):
        old, new = before.get(table, {}), after.get(table, {})
        for key in sorted(set(old) | set(new), key=str):
            if key not in old or key not in new:
                found.append((table, key, "*", old.get(key), new.get(key)))
                continue
            for column, value in new[key].items():
                if old[key][column] != value:
                    found.append((table, key, column, old[key][column], value))
    return found


# What turning an agent off may write (5.11): the stop itself (the worker's status, its stopped
# tasks, the "Stopped by Settings" notice); what settles as its processes stop (usage, commands
# and task ends); news held for its workers; its process records, cleared; its configuration,
# marked off.
DRAIN_WRITES = {
    ("sessions", "status"), ("sessions", "activity"), ("sessions", "updated_at"),
    ("tasks", "status"), ("tasks", "progress"), ("tasks", "updated_at"), ("tasks", "ended_at"),
    ("commands", "ended_at"), ("commands", "exit_code"), ("commands", "output"),
}  # fmt: skip
DRAIN_KEYS = re.compile(r"^(agents|agentpids:\w+|agentepoch:.+|stopped:.+|goingon:.+|heldnews:.+)$")


def drained_only(changed: list) -> list:
    """Of these changes, those turning an agent off may not make."""
    return [
        change
        for change in changed
        if not (
            (change[0], change[2]) in DRAIN_WRITES
            or (change[0] == "kv" and DRAIN_KEYS.match(str(change[1])))
            or (change[0] == "agent_usage" and change[2] == "*" and change[3] is None)
            or (
                change[0] == "messages"
                and change[2] == "*"
                and change[3] is None
                and (change[4]["kind"], change[4]["text"]) == ("notice", "Stopped by Settings.")
            )
        )
    ]


# Workers on Codex in the page and the Router's tools (5.4, 5.8, 5.10)


async def codex_worker(tmp_path, instructions="Report done: Fixed it.", settings=None):
    harness, runtime = await started(tmp_path, settings)
    await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
    result = await spawn_on(harness, runtime, title="Fix it", instructions=instructions)
    worker = result["session_id"]
    await until(lambda: harness.store.session(worker)["status"] == "done", 30)

    def over() -> bool:  # Its report comes before its turn's end, and what that turn spent.
        session = runtime.states.handle(worker)
        return not (session and session.turn) and harness.store.agent_spent(worker) > 0

    await until(over, 30)
    return harness, runtime, worker, result["task_id"]


async def test_a_codex_worker_resumed_by_hand_is_let_go_and_its_closing_said_once(
    tmp_path, codex_on_path
):
    from by_hand import opened_by_hand, resumed_by_hand_is_let_go_and_said_closed_once

    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        assert runtime.states.is_live(worker)
        terminal = await opened_by_hand(tmp_path, "codex", "resume", runtime.copilot_id(worker))
        try:
            await resumed_by_hand_is_let_go_and_said_closed_once(harness, runtime, worker, terminal)
        finally:
            if terminal.returncode is None:
                terminal.kill()
                await terminal.wait()
    finally:
        await runtime.stop()


def test_a_codex_worker_is_told_in_codex_terms_what_copilot_is_told_in_its_own():
    for copilot in prompts.AGENT_WORDS["codex"]:
        assert prompts.WORKER.count(copilot) == 1, copilot
    said = prompts.worker_on("codex", prompts.WORKER)
    for word in ("Copilot", 'mode="async"', "detach: true"):
        assert word not in said, word
    # ask_user is Chief of Staff's own tool for Codex workers (backend_codex.ASK_USER).
    assert "ask_user is for quick facts" in said and "codex mcp login" in said
    assert said.count('report(status="question")') == prompts.WORKER.count(
        'report(status="question")'
    )
    # What keeps running is Codex's to keep (a background terminal), not the shell's.
    assert "as a plain command, without `&`,\n  `nohup`, `setsid` or `disown`" in said
    assert prompts.worker_on("copilot", prompts.WORKER) == prompts.WORKER


def test_a_command_the_task_asks_for_is_run_not_skipped_as_waiting():
    """ "Never sit and wait" is about CI, deploys, reviews and runs: a Codex worker (live C5)
    skipped the `sleep 240` the owner asked for, citing it. A command the task itself asks to
    run, a sleep included, runs as asked, on every agent."""
    for agent in ("copilot", "codex"):
        said = " ".join(prompts.worker_on(agent, prompts.WORKER).split())
        rule = said[said.index("Never sit and wait") :]
        assert (
            "A command the task itself asks you to run, a sleep included, is not waiting: run"
            " it as asked." in rule[:400]
        ), agent


async def test_a_codex_worker_has_its_words_and_a_copilot_worker_its_own(tmp_path, codex_on_path):
    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        copilot = (
            await spawn_on(harness, runtime, title="Other", instructions="Do it.", agent="copilot")
        )["session_id"]
        on_codex = runtime.agent_options(harness.store.session(worker))
        assert on_codex["system_message"]["content"].startswith(
            prompts.worker_on("codex", prompts.WORKER)
        )
        own = runtime.options(harness.store.session(copilot))["system_message"]["content"]
        assert own.startswith(prompts.WORKER), "a Copilot worker's prompt is as it was"
    finally:
        await runtime.stop()


async def test_a_codex_workers_view_says_its_agent_model_and_tokens(tmp_path, codex_on_path):
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        view = runtime.view(harness.store.session(worker))
        assert view["agent"] == "codex" and view["agent_name"] == "Codex"
        assert view["model"] == "gpt-test", "the model Codex runs it on"
        assert view["credits"] == 0 and view["tokens"] > 0
        assert view["agent_notes"] == [] and view["ask_first_refused"] == ""
        task = runtime.task_actions.view(runtime.tasks.get(task_id))
        assert task["agent"] == "codex" and task["agent_name"] == "Codex"
        assert task["tokens"] == view["tokens"] and task["credits"] == 0
        router = runtime.view(harness.store.session(harness.router_id))
        assert "agent" not in router and "tokens" not in router
        usage = runtime.usage(0, time.time() + 1)
        (part,) = usage["agents"]
        assert part["agent"] == "codex" and part["name"] == "Codex" and part["unknown"] == []
        assert [(row["model"], row["tokens"]) for row in part["models"]] == [
            ("gpt-test", view["tokens"])
        ]
        assert usage["total"]["credits"] == 0, "Copilot's totals have none of it"
    finally:
        await runtime.stop()


async def test_without_agents_views_and_usage_are_as_before(tmp_path):
    harness, runtime = await started(tmp_path)
    try:
        assert "agents" not in runtime.usage(0, time.time() + 1)
        assert "agents" not in runtime.snapshot()
        assert "agent" not in runtime.view(harness.store.session(harness.router_id))
        assert "agent_usage" not in tables(harness.store.directory)
    finally:
        await runtime.stop()


async def test_the_daily_summary_says_codex_tokens_only_on_a_day_it_spent_some(
    tmp_path, codex_on_path
):
    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        tokens = harness.store.agent_spent(worker)
        said = digest(runtime, 0, time.time() + 1)
        assert said.splitlines()[-1].endswith(f"credits and {tokens:,} tokens on Codex")
        quiet = digest(runtime, time.time() + 10, time.time() + 20)
        assert "tokens on" not in quiet
    finally:
        await runtime.stop()


async def test_a_codex_workers_model_is_chosen_from_codex_and_kept_apart(tmp_path, codex_on_path):
    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        refused_models = harness.store.get("refused_models")
        with pytest.raises(ValueError, match="Unknown model 'gpt-5' for Codex"):
            await runtime.set_session_model(worker, "gpt-5")
        with pytest.raises(ValueError, match=r"That model's thinking efforts: low, medium, high\."):
            await runtime.set_session_model(worker, "gpt-mini", "max")
        with pytest.raises(ValueError, match="no long-context option"):
            await runtime.set_session_model(worker, "gpt-mini", "", "long_context")
        view = await runtime.set_session_model(worker, "gpt-mini", "high")
        assert view["model"] == "gpt-mini" and view["model_choice"] == "gpt-mini"
        assert view["effort_choice"] == "high"
        row = harness.store.session(worker)
        assert row["model"] == "" and row["effort"] == ""
        assert harness.store.get("refused_models") == refused_models
        assert runtime.agent_options(row)["model"] == "gpt-mini"
        await runtime.set_session_model(worker, "")
        assert harness.store.get(f"agentmodel:{worker}") is None
        assert "model" not in runtime.agent_options(harness.store.session(worker))
    finally:
        await runtime.stop()


async def test_a_settings_model_change_leaves_codex_workers_on_their_model(tmp_path, codex_on_path):
    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        session = runtime.states.handle(worker)
        assert session is not None
        old = harness.store.settings()
        new = old.model_copy(update={"model": "claude-test"})
        harness.store.save_settings(new)
        await runtime.settings_changed(old, new)
        assert session.model == "", "Copilot's default model is not a Codex worker's"
        assert harness.store.get(f"pinned:{worker}") is None
    finally:
        await runtime.stop()


async def test_news_for_a_codex_worker_that_cannot_run_waits_for_it(tmp_path, codex_on_path):
    from by_hand import opened_by_hand, seen_by_hand

    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        key = "github:acme/api#7"
        runtime.follow(worker, [key], task_id=task_id)
        await saved(runtime, {"codex": {"enabled": False}})
        took = await runtime.on_thread("github", key, ["github:issuecomment:1"], "bob: a test?")
        assert took and harness.store.follows(worker) == [key], "it still follows the PR"
        (held,) = json.loads(harness.store.get(f"heldnews:{worker}"))
        assert "bob: a test?" in held["display"]
        await runtime.workers.refresh_elsewhere()
        assert harness.store.get(f"heldnews:{worker}"), "kept while it cannot run"
        await saved(runtime, {"codex": {"enabled": True}})
        assert runtime.connection("codex")[0] is None, "on, with no process of its own yet"
        # Open in the owner's terminal meanwhile: seen without Codex running here; kept.
        terminal = await opened_by_hand(tmp_path, "codex", "resume", runtime.copilot_id(worker))
        try:
            await seen_by_hand(runtime, worker, terminal)
            await runtime.workers.refresh_elsewhere()
            assert harness.store.get(f"heldnews:{worker}"), "kept while open in a terminal"
        finally:
            terminal.kill()
            await terminal.wait()
        # Delivered once a look sees it closed (one that could not read the processes, under
        # load, decides nothing: RC9 lost the news on one).
        for _ in range(20):
            await runtime.workers.refresh_elsewhere()
            await settle(runtime)
            if not harness.store.get(f"heldnews:{worker}"):
                break
        assert not harness.store.get(f"heldnews:{worker}"), "delivered once it can"
        await until(
            lambda: any("bob: a test?" in m["text"] for m in harness.store.messages(worker))
        )
    finally:
        await runtime.stop()


class ElsewhereScans:
    """The processes as Chief of Staff's look for conversations open in a terminal reads them
    (backend.resumed_elsewhere), not as anything else does: the next looks as `script` says, one
    each, "unread" (none: ps failed, or passed its time under load) or "closed" (the owner's
    terminal, `hidden`, missing: closed then, opened again since); then as they are."""

    def __init__(self, monkeypatch):
        self.real = backend.process_table
        self.script: list[str] = []
        self.hidden: set[int] = set()
        monkeypatch.setattr(backend, "process_table", self.table)

    def table(self) -> dict[int, tuple[int, str]]:
        if sys._getframe(1).f_code.co_name != "resumed_elsewhere":
            return self.real()
        step = self.script.pop(0) if self.script else ""
        if step == "unread":
            return {}
        found = self.real()
        for _ in range(5):  # (Read for real: as a test decides, not as a loaded runner may.)
            if found:
                break
            found = self.real()
        if step == "closed":
            found = {pid: entry for pid, entry in found.items() if pid not in self.hidden}
        return found


NEWS = "bob: a test?"
KEY_7 = "github:acme/api#7"


async def news_held_while_codex_was_off(runtime, harness, worker, task_id):
    """News on the PR it follows came while Codex was off (held), and Codex is on again with no
    process of its own yet."""
    runtime.follow(worker, [KEY_7], task_id=task_id)
    await saved(runtime, {"codex": {"enabled": False}})
    assert await runtime.on_thread("github", KEY_7, ["github:issuecomment:1"], NEWS)
    assert harness.store.get(f"heldnews:{worker}")
    await saved(runtime, {"codex": {"enabled": True}})
    assert runtime.connection("codex")[0] is None


def news_lines(harness, worker) -> list[dict]:
    return [
        m for m in harness.store.messages(worker) if m["kind"] == "inbound" and NEWS in m["text"]
    ]


def failed_lines(harness, worker) -> list[str]:
    return [t for k, t in harness.kinds(worker) if k == "error" and t.startswith("Delivery failed")]


async def delivered_once_when_closed(runtime, harness, worker, terminal):
    """Its terminal closed: the news goes, once (its chat line's prompt sent), as a look reads
    it closed (one under load may not read the processes, and decides nothing)."""
    terminal.kill()
    await terminal.wait()
    deadline = time.monotonic() + 10
    while True:
        await runtime.workers.refresh_elsewhere()
        await settle(runtime)
        if not harness.store.get(f"heldnews:{worker}") or time.monotonic() > deadline:
            break
    assert not harness.store.get(f"heldnews:{worker}"), "delivered once it can"
    sent = [m for m in news_lines(harness, worker) if "prompt" in m["meta"]]
    assert len(sent) == 1, news_lines(harness, worker)
    await until(lambda: runtime.delivery.delivery_for(worker, sent)[0] in {"received", "processed"})


LOOKS = {
    "unread": ["unread"],
    # Missed by the look before, seen by the next one (or only on opening it).
    "seen-on-the-fresh-check": ["closed"],
    "seen-on-opening": ["closed", "closed"],
    # Read closed (closed there, then opened again), then not read.
    "closed-then-unread": ["closed", "unread", "unread"],
    # Read closed by both looks before it went, opened there again, not read as it opened.
    "unread-on-opening": ["closed", "closed", "unread"],
}
# Those its opening refused (its try says so: Delivery failed, its line not sent).
ON_OPENING = {"seen-on-opening", "unread-on-opening"}


@pytest.mark.parametrize("how", LOOKS)
async def test_news_held_for_a_terminal_stays_held_until_it_is_seen_closed(
    tmp_path, codex_on_path, monkeypatch, how
):
    """RC9's full run, under load: Chief of Staff's look for the owner's terminal could not read
    the processes (ps failed, or took over 5 s), which read as none open; the news held for
    the worker was taken to deliver, refused (the terminal was open: process seen by a later
    look), and lost. Not known is not closed: it stays held. Seen closed by one look but open
    by the next: it stays held, never tried and dropped (opening it may find it open even then:
    kept all the same). Independent QA of RC10: read closed, the terminal opened again, then
    the looks before it went could not read the processes: the last read stood, and the news
    went to the worker open in a terminal. Independent QA of RC12: read closed by both looks
    before it went, opened again, and the look as it opened could not read: the same. It goes
    only once a read shows the terminal closed: once, once it is."""
    from by_hand import opened_by_hand, seen_by_hand

    scans = ElsewhereScans(monkeypatch)
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        await news_held_while_codex_was_off(runtime, harness, worker, task_id)
        terminal = await opened_by_hand(tmp_path, "codex", "resume", runtime.copilot_id(worker))
        try:
            await seen_by_hand(runtime, worker, terminal)
            assert harness.store.get(f"heldnews:{worker}"), "seen open: kept"
            scans.hidden, scans.script = {terminal.pid}, list(LOOKS[how])
            await runtime.workers.refresh_elsewhere()
            await settle(runtime)
            assert harness.store.get(f"heldnews:{worker}"), "kept while open in a terminal"
            assert not [m for m in news_lines(harness, worker) if "prompt" in m["meta"]], "sent"
            if how not in ON_OPENING:
                assert not news_lines(harness, worker), "never tried"
                assert not failed_lines(harness, worker)
            await runtime.workers.refresh_elsewhere()
            assert harness.store.get(f"heldnews:{worker}"), "kept while open in a terminal"
        except BaseException:
            terminal.kill()
            raise
        await delivered_once_when_closed(runtime, harness, worker, terminal)
    finally:
        await runtime.stop()


async def test_news_held_while_its_agent_could_not_run_goes_without_ps(
    tmp_path, codex_on_path, monkeypatch
):
    """On a computer where the processes are never read (its ps fails), news held while its
    agent could not run still goes once it can, and news that comes then goes at once: nothing
    open in a terminal is all it can know."""
    failing = tmp_path / "no-ps"
    failing.mkdir()
    (failing / "ps").write_text("#!/bin/sh\nexit 1\n")
    (failing / "ps").chmod(0o755)
    monkeypatch.setenv("PATH", f"{failing}:{os.environ['PATH']}")
    monkeypatch.setattr(processes, "READ", threading.Event(), raising=False)  # (Not read yet.)
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        await news_held_while_codex_was_off(runtime, harness, worker, task_id)
        await runtime.workers.refresh_elsewhere()
        await settle(runtime)
        assert not processes.process_table(), "no ps here"
        assert not harness.store.get(f"heldnews:{worker}")
        sent = [m for m in news_lines(harness, worker) if "prompt" in m["meta"]]
        assert len(sent) == 1 and not failed_lines(harness, worker)
        later = "carol: and the docs?"
        assert await runtime.on_thread("github", KEY_7, ["github:issuecomment:2"], later)
        assert not harness.store.get(f"heldnews:{worker}")
        assert [m for m in harness.store.messages(worker) if later in m["text"]]
    finally:
        await runtime.stop()


async def test_news_for_a_worker_opened_in_a_terminal_as_it_comes_is_held_not_dropped(
    tmp_path, codex_on_path, monkeypatch
):
    """News for a worker not open here, its terminal missed by the look before it was sent and
    seen as it was opened: it was dropped, and the worker stopped following the PR. Held."""
    from by_hand import opened_by_hand, shown_resuming

    scans = ElsewhereScans(monkeypatch)
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        key = "github:acme/api#7"
        runtime.follow(worker, [key], task_id=task_id)
        await saved(runtime, {"codex": {"enabled": False}})
        await saved(runtime, {"codex": {"enabled": True}})
        terminal = await opened_by_hand(tmp_path, "codex", "resume", runtime.copilot_id(worker))
        try:
            await until(lambda: shown_resuming(terminal.pid, "codex"))  # Not `(sh)` yet.
            scans.hidden, scans.script = {terminal.pid}, ["closed"]
            await runtime.on_thread("github", key, ["github:issuecomment:1"], NEWS)
            assert harness.store.follows(worker) == [key], "it still follows the PR"
            assert harness.store.get(f"heldnews:{worker}"), "held, not dropped"
        except BaseException:
            terminal.kill()
            raise
        await delivered_once_when_closed(runtime, harness, worker, terminal)
    finally:
        await runtime.stop()


@pytest.mark.parametrize("live", [True, False], ids=["live", "opened-for-it"])
async def test_news_for_a_worker_waits_while_its_terminal_cannot_be_read(
    tmp_path, codex_on_path, monkeypatch, live
):
    """Independent QA of RC10: a worker live here, read not open in a terminal; the owner
    opened it in one, and the look before news on its PR went could not read the processes.
    The last read stood (closed), and the news went to it, open in a terminal (two programs on
    one conversation). Independent QA of RC12: one not live here, read closed by the look
    before it went, then opened in a terminal; the look as it was opened for the news could not
    read, and the same. News goes only once a read shows the terminal closed: it waits (the
    Router told so), following the PR still, and goes once, once it is."""
    from by_hand import opened_by_hand, shown_resuming

    scans = ElsewhereScans(monkeypatch)
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        runtime.follow(worker, [KEY_7], task_id=task_id)
        if not live:
            await runtime.detach(worker)
        await runtime.workers.refresh_elsewhere()  # Read: not open in a terminal.
        terminal = await opened_by_hand(tmp_path, "codex", "resume", runtime.copilot_id(worker))
        try:
            await until(lambda: shown_resuming(terminal.pid, "codex"))  # Not `(sh)` yet.
            assert runtime.states.is_live(worker) == live, "live here: nothing opens it to go"
            scans.hidden = {terminal.pid}
            scans.script = ["unread"] if live else ["closed", "unread"]
            assert await runtime.on_thread("github", KEY_7, ["github:issuecomment:1"], NEWS)
            await settle(runtime)
            assert not scans.script, "each look read as said"
            assert harness.store.follows(worker) == [KEY_7], "it still follows the PR"
            assert harness.store.get(f"heldnews:{worker}"), "held until a read shows it closed"
            assert not [m for m in news_lines(harness, worker) if "prompt" in m["meta"]], "sent"
            if live:
                assert not news_lines(harness, worker), "never tried"
            told = [m["text"] for m in harness.store.messages(runtime.router_id())]
            assert "(held:" in told[-1], told[-1]
        except BaseException:
            terminal.kill()
            raise
        await delivered_once_when_closed(runtime, harness, worker, terminal)
    finally:
        await runtime.stop()


async def test_an_owners_message_goes_while_a_look_cannot_read_the_processes(
    tmp_path, codex_on_path, monkeypatch
):
    """Only news waits for a read that shows a worker's terminal closed: the owner's own message
    to a worker not live here goes while the look as it opens cannot read the processes (the
    last read, closed, stands), as before; also right after news opened it for itself, in the
    same task (nothing of the news' care stays)."""
    scans = ElsewhereScans(monkeypatch)
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        runtime.follow(worker, [KEY_7], task_id=task_id)
        await runtime.detach(worker)
        await runtime.workers.refresh_elsewhere()  # Read: not open in a terminal.
        assert await runtime.on_thread("github", KEY_7, ["github:issuecomment:1"], NEWS)
        sent = [m for m in news_lines(harness, worker) if "prompt" in m["meta"]]
        assert len(sent) == 1 and runtime.states.is_live(worker), "news opened it, and went"
        await until(lambda: runtime.delivery.delivery_for(worker, sent)[0] == "processed", 30)
        await until(lambda: not ((s := runtime.states.handle(worker)) and s.turn), 30)
        await runtime.detach(worker)
        scans.script = ["unread"]
        await runtime.owner_send(worker, "Reply with just: back")
        assert not scans.script, "opening it looked, and could not read them"
        await until(lambda: ("assistant", "back") in harness.kinds(worker), 30)
    finally:
        await runtime.stop()


async def test_ask_first_on_a_codex_worker_asks_its_agent_first(
    tmp_path, codex_on_path, monkeypatch
):
    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        await runtime.disconnect_agent("codex")
        # A build whose check finds a command not asking first (checked as it starts again).
        monkeypatch.setenv("FAKE_CODEX_VERSION", "0.174.0")
        monkeypatch.setenv("FAKE_CODEX_UNASKED", "shell")
        with pytest.raises(ValueError, match="did not ask first for a command"):
            await runtime.set_session_yolo(worker, "off")
        assert runtime.view(harness.store.session(worker))["ask_first_refused"]
    finally:
        await runtime.stop()


def test_a_save_that_stops_workers_says_how_many_and_why():
    assert stopped_text(["Codex is turned off in Settings → Coding agents."]) == (
        "Stopped 1 worker because Codex is off. Turn Codex on again, then press Go on under "
        "Needs you."
    )
    # A release that says Agents & models: a stop in flight from the one before is said alike.
    assert stopped_text(["Codex is turned off in Settings → Agents & models."]) == (
        "Stopped 1 worker because Codex is off. Turn Codex on again, then press Go on under "
        "Needs you."
    )
    assert stopped_text(
        [
            "Codex is turned off in Settings → Coding agents.",
            "Codex is turned off in Settings → Agents & models.",
        ]
    ) == (
        "Stopped 2 workers because Codex is off. Turn Codex on again, then press Go on under "
        "Needs you."
    )
    assert stopped_text(["Codex is turned off in Settings → Agents & models."] * 2) == (
        "Stopped 2 workers because Codex is off. Turn Codex on again, then press Go on under "
        "Needs you."
    )
    sandboxed = "Codex can't run while workers are sandboxed."
    assert stopped_text([sandboxed]) == (
        f"Stopped 1 worker: {sandboxed} Tell it to go on from Needs you once that changes."
    )


async def test_codex_that_stopped_by_itself_and_could_not_start_again_says_so(
    tmp_path, codex_on_path, monkeypatch
):
    """A worker's own Codex process stopped by itself in the middle of its turn and could not
    start again (signed out meanwhile): that worker fails, with why, and the group says so
    until a worker's process starts again."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        result = await spawn_on(harness, runtime, title="Fix it", instructions="Wait 30 s.")
        worker = result["session_id"]
        backend = runtime.agents["codex"].backend
        await until(lambda: harness.store.session(worker)["status"] == "working", 20)
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        os.kill(backend.workers[worker].process.pid, signal.SIGKILL)
        await until(lambda: runtime.agents["codex"].offline, 20)
        assert harness.store.session(worker)["status"] == "failed"
        assert "Codex is not signed in" in str(harness.kinds(worker))
        assert runtime.agents["codex"].backend is backend, "the agent itself goes on"
        monkeypatch.delenv("FAKE_CODEX_SIGNED_OUT")
        (codex,) = (await runtime.look_for_agents())["agents"]
        assert codex["problem"] == (
            "Stopped unexpectedly; starts again with its next worker's message."
        )
        await runtime.owner_send(worker, "Reply with just: back")
        assert not runtime.agents["codex"].offline
        (codex,) = (await runtime.look_for_agents())["agents"]
        assert codex["state"] == "0.167.2 · signed in with ChatGPT", "asked of the one running"
    finally:
        await runtime.stop()


async def test_a_codex_whose_check_found_edits_not_asking_says_why(tmp_path, codex_on_path):
    harness, runtime = await started(tmp_path)
    try:
        why = "Codex 0.167.2 applied an edit without asking Chief of Staff first."
        harness.store.set("agentcheck:codex:0.167.2", json.dumps({"ran": True, "acting": why}))
        (codex,) = (await runtime.look_for_agents())["agents"]
        assert codex["problem"] == why and codex["state"] == ""
    finally:
        await runtime.stop()


def test_new_workers_use_an_agent_only_while_it_is_on(tmp_path):
    store = Store(tmp_path / "data")
    assert agents.new_workers(store) == "copilot"
    agents.save(store, agents.planned(store, {"codex": {"enabled": True}, "new_workers": "codex"}))
    assert agents.new_workers(store) == "codex"
    agents.configure(store, "codex", enabled=False)  # Its choice is left as it was.
    assert agents.stored(store)["new_workers"] == "codex"
    assert agents.new_workers(store) == "copilot"


async def test_an_agent_never_turned_on_is_said_to_be_off(tmp_path, codex_on_path):
    harness, runtime = await started(tmp_path)
    try:
        assert "codex" not in runtime.agents
        refused = await runtime.toolset.spawn_on(["codex"]).handler(
            ToolInvocation(
                session_id=harness.router_id,
                tool_call_id="t1",
                tool_name="spawn_worker",
                arguments={"title": "Fix it", "instructions": "Do it.", "agent": "codex"},
            )
        )
        assert refused.error.startswith(
            "Not started: Codex is turned off in Settings → Agents & models. The owner sees this"
        )
    finally:
        await runtime.stop()


async def test_the_router_gives_no_task_to_a_worker_whose_agent_is_off(tmp_path, codex_on_path):
    harness, runtime, worker, task_id = await codex_worker(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": False}})
        for how in (
            {"task": "continue", "task_id": task_id},
            {"task": "new", "title": "Count the rows · data", "why_new": "Another deliverable."},
        ):
            refused = await call_tool(
                runtime, "message_session", harness.router_id, session_id=worker,
                text="Also count the rows.", **how,
            )  # fmt: skip
            assert refused.error.startswith(
                "Not sent: Codex is turned off in Settings → Agents & models."
            ), refused
        assert [t["id"] for t in runtime.tasks.for_session(worker)] == [task_id]
        assert runtime.tasks.get(task_id)["status"] == "review", "not reopened"
    finally:
        await runtime.stop()


async def test_codex_workers_keep_the_model_and_effort_they_started_with(tmp_path, codex_on_path):
    """Live QA L6 (RC4), as on Copilot: New workers' model or effort on Codex, changed, reached
    every open Codex worker without its own (reconnected at rest, its next turn on them). They
    are what workers started after use: one started before keeps those it started with (one an
    earlier version started, those it had), its own stay, and its ⋯ still changes them
    (Default: back to those it started with)."""
    harness, runtime, worker, _ = await codex_worker(tmp_path)
    try:
        own = (await spawn_on(harness, runtime, title="Own", instructions="Report done: Ok.",
                              model="gpt-test", effort="medium"))["session_id"]  # fmt: skip
        await until(lambda: harness.store.session(own)["status"] == "done", 30)
        session = runtime.states.handle(worker)
        assert session and runtime.states.handle(own)
        harness.store.delete(f"startmodel:{worker}")  # As an earlier version left it.
        await saved(runtime, {"codex": {"enabled": True, "model": "gpt-mini", "effort": "high"}})
        assert runtime.states.handle(worker) is session, "not reconnected"
        assert runtime.states.handle(own), "its own stay"
        options = runtime.agent_options(harness.store.session(worker))
        assert "model" not in options and "reasoning_effort" not in options, "Codex's own still"
        options = runtime.agent_options(harness.store.session(own))
        assert (options["model"], options["reasoning_effort"]) == ("gpt-test", "medium")
        later = (await spawn_on(harness, runtime, title="Later",
                                instructions="Report done: Ok."))["session_id"]  # fmt: skip
        await until(lambda: harness.store.session(later)["status"] == "done", 30)
        started = runtime.states.handle(later)
        await saved(runtime, {"codex": {"enabled": True, "model": "gpt-test", "effort": "low"}})
        assert runtime.states.handle(later) is started
        options = runtime.agent_options(harness.store.session(later))
        assert (options["model"], options["reasoning_effort"]) == ("gpt-mini", "high")

        await runtime.set_session_model(worker, "gpt-mini", "low")
        assert (session.model, session.effort) == ("gpt-mini", "low")
        await runtime.set_session_model(worker, "")
        assert session.model == "gpt-test", "Codex's own default, as it started"
        assert "model" not in runtime.agent_options(harness.store.session(worker))
    finally:
        await runtime.stop()


def test_an_agents_models_are_listed_only_while_it_is_on(web, codex_on_path):
    assert web.get("/api/models?agent=codex").status_code == 404
    assert web.get("/api/models?agent=claude").status_code == 404
    assert save(web, {"codex": {"enabled": True}}).status_code == 200
    listed = web.get("/api/models?agent=codex")
    assert listed.status_code == 200, listed.text
    assert [model["id"] for model in listed.json()] == ["gpt-test", "gpt-mini"]


# Before a downgrade (section 8)


def prepare(monkeypatch, directory):
    """`chiefofstaff --prepare-downgrade --data-dir directory`."""
    arguments = ["chiefofstaff", "--prepare-downgrade", "--data-dir", str(directory)]
    monkeypatch.setattr(sys, "argv", arguments)
    main()


async def test_prepare_downgrade_stops_codex_workers_at_work_and_leaves_copilots(
    tmp_path, codex_on_path, monkeypatch, capsys
):
    harness, runtime = await started(tmp_path, Settings(max_workers=1))
    await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
    done = await spawn_on(harness, runtime, title="Done", instructions="Report done: Fixed it.")
    await until(lambda: harness.store.session(done["session_id"])["status"] == "done", 30)
    working = await spawn_on(harness, runtime, title="Busy", instructions="Wait 60 s")
    await until(lambda: harness.store.session(working["session_id"])["status"] == "working", 30)
    queued = await spawn_on(harness, runtime, title="Later", instructions="Report done: Later.")
    copilot = await spawn_on(harness, runtime, title="Mine", instructions="Do it.", agent="copilot")
    assert harness.store.session(queued["session_id"])["status"] == "queued"
    rows = {key: harness.store.session(key) for key in harness.store.items("agent:")}
    # Chief of Staff stops (the supervisor ends Codex), leaving the store as it was.
    harness.store.set("agentpids:codex", harness.store.get("agentpids:codex") or "{}")
    runtime.stopping = True
    if watch := runtime.agents["codex"].watch:
        watch.cancel()  # As Chief of Staff stops: its watch first.
    await runtime.agents["codex"].backend.stop()
    copilot_before = harness.store.session(copilot["session_id"])
    monkeypatch.setattr(
        sys,
        "argv",
        ["chiefofstaff", "--prepare-downgrade", "--data-dir", str(harness.store.directory)],
    )
    with pytest.raises(SystemExit) as ended:
        main()
    assert ended.value.code == 0
    said = capsys.readouterr().out
    assert "Stopped 2 worker(s) on other coding agents: “Busy”, “Later”." in said
    assert "No process of another coding agent is running." in said
    store = Store(harness.store.directory)
    for key in (working["session_id"], queued["session_id"]):
        assert store.session(key)["status"] == "idle"
        assert store.messages(key)[-1]["text"] == "Stopped by you, before a downgrade."
    for task in (working["task_id"], queued["task_id"]):
        assert store.one("SELECT status FROM tasks WHERE id=?", (task,))["status"] == "waiting"
        assert store.get(f"stopped:{task}") == "you"
    assert store.session(done["session_id"]) == rows[done["session_id"]], "an idle one stays"
    assert store.session(copilot["session_id"]) == copilot_before, "Copilot's are not touched"
    assert store.get("agentpids:codex") is None
    await runtime.stop()


@pytest.mark.parametrize("hashed", [True, False], ids=["hashed", "as-0.1.46-kept-them"])
async def test_prepare_downgrade_says_what_is_left_running_and_fails(
    tmp_path, monkeypatch, capsys, hashed
):
    store = Store(tmp_path / "data")
    left = await asyncio.create_subprocess_exec("sleep", "30")
    try:
        command = process_table()[left.pid][1]
        records = copilot_records({left.pid: command}, store.directory, hashed=hashed)
        assert (command in json.dumps(records)) is not hashed
        store.set("agentpids:codex", json.dumps(records))
        monkeypatch.setattr(backend, "end_processes", lambda tree, wait=3.0: None)
        monkeypatch.setattr(
            sys, "argv", ["chiefofstaff", "--prepare-downgrade", "--data-dir", str(store.directory)]
        )
        with pytest.raises(SystemExit) as ended:
            main()
        assert ended.value.code == 1
        assert f"  {left.pid} {command}" in capsys.readouterr().err
        assert store.get("agentpids:codex"), "kept for the next start to end"
        monkeypatch.undo()
        stopped, found = agents.prepare_downgrade(store)
        assert stopped == [] and found == {}, "ended now"
        assert await asyncio.wait_for(left.wait(), 10) is not None
    finally:
        if left.returncode is None:
            left.kill()
            await left.wait()


def test_prepare_downgrade_waits_for_chief_of_staff_to_stop(tmp_path, monkeypatch):
    store = Store(tmp_path / "data")
    held = (store.directory / "service.lock").open("a")
    lock_data_file(held)
    try:
        monkeypatch.setattr(
            sys, "argv", ["chiefofstaff", "--prepare-downgrade", "--data-dir", str(store.directory)]
        )
        with pytest.raises(SystemExit) as ended:
            main()
        assert ended.value.code == 2
    finally:
        held.close()


async def test_a_queued_codex_worker_reads_as_made_to_earlier_versions_and_is_made_at_its_start(
    tmp_path, codex_on_path
):
    harness, runtime = await started(tmp_path, Settings(max_workers=1))
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        first = await spawn_on(harness, runtime, title="First", instructions="Wait 2 s")
        later = (await spawn_on(harness, runtime, title="Later", instructions="Report done: Ok."))[
            "session_id"
        ]
        assert harness.store.session(later)["status"] == "queued"
        assert harness.store.get(f"created:{later}") == "1", "an earlier version resumes it"
        assert not runtime.made(later) and harness.store.get(f"copilot:{later}") is None
        never = (await spawn_on(harness, runtime, title="Never", instructions="Wait 9 s"))[
            "session_id"
        ]
        await runtime.workers.close(never, by="you")
        with pytest.raises(ValueError, match="never started"):
            await runtime.workers.reopen(never)
        await until(lambda: harness.store.session(later)["status"] == "done", 30)
        assert runtime.made(later) and harness.store.get(f"copilot:{later}")
        assert runtime.made(first["session_id"])
    finally:
        await runtime.stop()


async def test_each_agent_continues_in_a_terminal_with_its_own_command_and_is_seen_there(tmp_path):
    from chiefofstaff.backend import resumed_elsewhere

    assert agents.resume_command("copilot", "abc", "/w") == "copilot --resume abc"
    assert agents.resume_command("codex", "019a-thread", "/w") == "codex resume 019a-thread"
    # Claude refuses a worker's own id (32 hex digits, "not a UUID"): it is given as Claude has it.
    assert (
        agents.resume_command("claude", "0123456789abcdef0123456789abcdef", "/my w")
        == "cd '/my w' && claude --resume 01234567-89ab-cdef-0123-456789abcdef"
    )
    fake = tmp_path / "codex"
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(0o755)
    thread = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
    opened = await asyncio.create_subprocess_exec(str(fake), "resume", thread)
    try:
        # Only its own thread is looked at: any other session open on this computer meanwhile
        # (the owner's in a terminal, a second test run's) is not this one.
        for _ in range(100):
            if thread in (found := resumed_elsewhere("codex", set())):
                break
            await asyncio.sleep(0.02)
        assert found.get(thread) == opened.pid
        assert thread not in resumed_elsewhere("codex", {opened.pid}), "never one of its own"
        assert thread not in resumed_elsewhere("claude", set())
    finally:
        opened.kill()
        await opened.wait()
