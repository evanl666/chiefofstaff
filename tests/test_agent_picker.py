"""The agent picker (the owner's decisions of 2026-11-14): only where another coding agent is
installed does anything of agents show; a first-run card for one installed and signed in; @codex
in the composer; who chooses the agent; a worker's work continued on another agent; a named
agent that cannot run, offered alternatives on a card (never moved by itself); a plan's limit
pausing its workers; how much of each plan's limits is used. Codex and Claude are the stand-ins
(tests/fake_codex.py, tests/fake_claude.py) on the PATH."""

import asyncio
import json
import os
import time
from pathlib import Path

import pytest
from conftest import Harness, call_tool, owner_framed, settle
from test_agents import ran, router_options, saved, schema, spawn_on

from chiefofstaff import agents, backend_claude, backend_codex, prompts, task_actions
from chiefofstaff.backend_codex import CodexAgent
from chiefofstaff.roles import WORKER


async def until(check, seconds: float = 20):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


async def started(tmp_path, settings=None):
    harness = Harness(tmp_path / "data", settings)
    return harness, await harness.connect()


async def test_with_copilot_alone_nothing_of_agents_is_in_the_page(tmp_path):
    harness, runtime = await started(tmp_path)
    try:
        await runtime.offer_agents()
        state = runtime.snapshot()
        assert not {
            "agents",
            "agents_found",
            "agents_status",
            "agent_offers",
            "agent_refusals",
        } & set(state)
        assert agents.stored(harness.store) == {}
    finally:
        await runtime.stop()


async def test_an_agent_installed_and_signed_in_is_offered_once_and_allowed(
    tmp_path, codex_installed
):
    _, runs = codex_installed
    harness, runtime = await started(tmp_path)
    try:
        await until(lambda: runtime.snapshot().get("agent_offers"))
        state = runtime.snapshot()
        assert state["agents_found"] == ["codex"]
        (offer,) = state["agent_offers"]
        assert (offer["name"], offer["label"]) == ("codex", "Codex")
        assert offer["state"] == "0.167.2 · signed in with ChatGPT"
        assert ran(runs) == ["--version", "login status"], "a glance: its version, its sign-in"
        await runtime.answer_offer("codex", True)
        assert agents.turned_on(harness.store) == ["codex"]
        assert agents.new_workers(harness.store) == "copilot", "new workers stay on Copilot"
        assert "agent_offers" not in runtime.snapshot()
        runtime.offers.clear()
        await runtime.offer_agents()
        assert not runtime.offers, "asked once"
    finally:
        await runtime.stop()


async def test_an_agent_turned_on_in_settings_is_never_offered_again(tmp_path, codex_installed):
    harness, runtime = await started(tmp_path)
    try:
        await until(lambda: runtime.snapshot().get("agent_offers"))
        await saved(runtime, {"codex": {"enabled": True}})
        assert "agent_offers" not in runtime.snapshot(), "decided on there"
        await saved(runtime, {"codex": {"enabled": False}})
        await runtime.offer_agents()
        assert "agent_offers" not in runtime.snapshot(), "nor once it is off again"
        assert harness.store.get(f"{agents.OFFERED}codex") == "settings"
    finally:
        await runtime.stop()


async def test_not_now_leaves_it_off_and_it_is_not_offered_again(tmp_path, codex_installed):
    _, runs = codex_installed
    harness, runtime = await started(tmp_path)
    try:
        await until(lambda: runtime.snapshot().get("agent_offers"))
        await runtime.answer_offer("codex", False)
        assert agents.turned_on(harness.store) == []
        assert agents.stored(harness.store) == {}, "nothing of agents stored"
        await runtime.stop()
        runtime = await harness.connect()
        await asyncio.sleep(0.3)
        assert "agent_offers" not in runtime.snapshot() and len(ran(runs)) == 2, (
            "never looked at again for its card"
        )
    finally:
        await runtime.stop()


@pytest.mark.parametrize("configured", [False, True], ids=["home", "CODEX_HOME"])
async def test_a_codex_never_set_up_is_not_offered_and_nothing_of_it_runs_or_is_made(
    tmp_path, codex_installed, monkeypatch, configured
):
    # Any run of Codex 0.167.2 makes its folder (~/.codex, its databases) where it was never set
    # up: it is not run then, and Settings says why.
    _, runs = codex_installed
    home = tmp_path / "home"
    (home / ".codex").rmdir()
    if configured:
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    _, runtime = await started(tmp_path)
    try:
        await runtime.offer_agents()
        assert "agent_offers" not in runtime.snapshot()
        (entry,) = (await runtime.look_for_agents())["agents"]
        assert entry["problem"] == "Not set up: sign in to Codex from Settings → Agents & models."
        with pytest.raises(RuntimeError, match=r"^Not set up: sign in to Codex"):
            await CodexAgent("codex").start()
        assert not runs.exists(), "nothing of Codex ran"
        assert list(home.iterdir()) == [] and not (tmp_path / "codex-home").exists()
    finally:
        await runtime.stop()


async def test_settings_look_runs_codex_without_its_plugin_sync(tmp_path, codex_installed):
    # Each app-server syncs plugins as it starts, rewriting Codex's plugin cache (0.167.2): the
    # look Settings → Agents & models takes (its models, limits) turns that off for its own
    # process; workers keep it. Startup's first-run card runs no app-server at all.
    _, runs = codex_installed
    _, runtime = await started(tmp_path)
    try:
        await until(lambda: runtime.snapshot().get("agent_offers"))
        assert not [run for run in ran(runs) if run.startswith("app-server")]
        await runtime.look_for_agents()
        looked = [run for run in ran(runs) if run.startswith("app-server")]
        assert looked == [" ".join(['app-server -c approvals_reviewer="user"',
                                    *backend_codex.LOOK_SETTINGS])]  # fmt: skip
    finally:
        await runtime.stop()


async def test_claudes_first_run_card_runs_only_its_version_and_sign_in(
    tmp_path, claude_on_path, monkeypatch
):
    # Nothing else at startup: no check's key (a hash of the CLI), no models, no session.
    _, runs = claude_on_path

    def hashed(*_):
        raise AssertionError("its check's key is Settings' look's")

    monkeypatch.setattr(backend_claude, "check_key", hashed)
    _, runtime = await started(tmp_path)
    try:
        await until(lambda: runtime.snapshot().get("agent_offers"))
        (offer,) = runtime.snapshot()["agent_offers"]
        assert offer["name"] == "claude" and offer["state"].startswith("2.1.322 · signed in")
        assert [json.loads(line) for line in runs.read_text().splitlines()] == [
            ["--version"],
            ["auth", "status", "--json"],
        ]
    finally:
        await runtime.stop()


async def test_a_signed_out_agent_is_not_offered(tmp_path, codex_installed, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
    _, runtime = await started(tmp_path)
    try:
        await runtime.offer_agents()
        assert "agent_offers" not in runtime.snapshot()
        assert runtime.snapshot()["agents_found"] == ["codex"], "its tab says why, in Settings"
    finally:
        await runtime.stop()


def statuses(found: list[dict]) -> dict[str, dict]:
    return {entry["name"]: entry for entry in found}


async def test_each_agent_says_if_it_is_ready_who_pays_and_what_makes_it_ready(
    tmp_path, codex_installed, monkeypatch
):
    _, runtime = await started(tmp_path)
    try:
        found = statuses(await runtime.refresh_agent_status())
        assert list(found) == ["copilot", "codex", "claude"], "every agent, none hidden"
        assert (found["copilot"]["said"], found["copilot"]["pays"]) == (
            "Ready",
            "Uses your Copilot plan",
        )
        codex = found["codex"]
        assert (codex["status"], codex["pays"], codex["on"]) == (
            "ready",
            "Uses your ChatGPT sign-in",
            False,
        )
        claude = found["claude"]
        assert (claude["said"], claude["fix"]["command"]) == (
            "Not installed",
            "curl -fsSL https://claude.ai/install.sh | bash",
        )
        # Install runs that, word for word (agentsetup.py).
        assert claude["install"][0] == {"method": "script", "command": claude["fix"]["command"]}
        assert statuses(runtime.snapshot()["agents_status"])["codex"]["status"] == "ready"
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        found = statuses(await runtime.refresh_agent_status())
        assert found["codex"]["status"] == "ready", "glanced at lately: not run again at once"
        runtime.glanced.clear()
        codex = statuses(await runtime.refresh_agent_status())["codex"]
        assert (codex["said"], codex["fix"]) == (
            "Sign-in needed",
            {"command": "codex login", "then": ""},
        )
        assert "pays" not in codex
    finally:
        await runtime.stop()


async def test_signed_in_again_settings_says_ready_and_new_workers_start_there(
    tmp_path, codex_installed
):
    _, runtime = await started(tmp_path)
    try:
        runtime.agent_failed["codex"] = (
            "Codex is not signed in: sign in from Settings → Agents & models."
        )
        assert runtime.agent_status("codex")["said"] == "Sign-in needed"
        assert (await runtime.look_for_agent("codex"))["said"] == "Ready", "looked at again"
        assert "codex" not in runtime.agent_failed
    finally:
        await runtime.stop()


async def test_claude_on_an_api_key_says_whose_key_it_uses(tmp_path, claude_on_path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps({"authMethod": "api_key"}))
    _, runtime = await started(tmp_path)
    try:
        claude = statuses(await runtime.refresh_agent_status())["claude"]
        assert (claude["said"], claude["pays"]) == ("Ready", "Uses your Anthropic API key")
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        runtime.glanced.clear()
        claude = statuses(await runtime.refresh_agent_status())["claude"]
        assert claude["fix"] == {"command": "claude auth login", "then": ""}
        assert (await runtime.look_for_agent("claude"))["said"] == "Sign-in needed"
    finally:
        await runtime.stop()


async def test_the_agent_chosen_in_the_composer_is_the_routers_to_use(tmp_path, codex_installed):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        message = await runtime.owner_send(harness.router_id, "Fix the login test", agent="codex")
        assert message["meta"]["agent"] == "codex"
        prompt = harness.store.messages(harness.router_id)[-1]["meta"]["prompt"]
        assert 'The owner chose Codex for this: spawn_worker\'s agent is "codex"' in prompt
        with pytest.raises(ValueError, match="Claude is turned off"):
            await runtime.owner_send(harness.router_id, "Thanks", agent="claude")
    finally:
        await runtime.stop()


@pytest.mark.parametrize("owner_named", [False, True], ids=["its-pick", "named"])
async def test_the_owners_chip_wins_over_the_agent_the_router_gives(
    tmp_path, codex_installed, owner_named
):
    """The owner chose Copilot in the composer: the Router's spawn runs there, whatever agent
    it gives (its own pick, with Let the Router choose on, or one it took the owner to name)."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        agents.save(harness.store, agents.planned(harness.store, {"router_chooses": True}))
        await runtime.owner_send(harness.router_id, "Fix the login test", agent="copilot")
        result = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: x",
                                agent="codex", owner_named=owner_named)  # fmt: skip
        assert runtime.agent(result["session_id"]) == "copilot"
    finally:
        await runtime.stop()


async def test_an_agent_chosen_for_one_message_is_not_the_next_ones(tmp_path, codex_installed):
    """Bug bash D1 (also v0.1.63): @codex on one message, then another without a pick sent while
    the Router was still on the first: the newest message with a pick held for the whole turn,
    so the worker for the second started on Codex too, though the Router named no agent. Each
    pick is its own message's: the second waits for the first's turn (queued, not steered into
    it), and what the Router starts for it runs where the Router puts it."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.owner_send(harness.router_id, "In notes: report done", agent="codex")
        router = harness.session(harness.router_id)
        router.emit("user.message", content=router.raw_sent[-1])
        router.emit("assistant.turn_start")
        await settle(runtime)
        first = await spawn_on(harness, runtime, title="Notes", instructions="Report done: x")
        assert runtime.agent(first["session_id"]) == "codex"
        router.emit("assistant.message", content="Started “Notes” on Codex.")
        await runtime.owner_send(harness.router_id, "Separately, count the files in app/")
        router.emit("user.message", content=router.raw_sent[-1])
        await settle(runtime)
        carried = await spawn_on(harness, runtime, title="Count", instructions="Report done: 3",
                                 agent="codex")  # fmt: skip
        assert carried.result_type == "failure", "the Router carrying the pick over: asked once"
        assert carried.error.startswith(
            "Not started: the owner chose no agent for the message this is for. If this work "
            "follows up one where they chose Codex"
        ), carried.error
        second = await spawn_on(harness, runtime, title="Count", instructions="Report done: 3")
        assert runtime.agent(second["session_id"]) == "copilot", "no pick: not the first one's"
        again = await spawn_on(harness, runtime, title="Count 2", instructions="Report done: 3",
                               agent="codex")  # fmt: skip
        assert runtime.agent(again["session_id"]) == "codex", "asked again as it was: its call"
        assert router.modes[-1] == "enqueue", "after the first's turn, not steered into it"
        await runtime.owner_send(harness.router_id, "And the tests too")
        assert router.modes[-1] == "enqueue", "in the order sent"
        router.emit("session.idle")
        await runtime.owner_send(harness.router_id, "Have Codex count the tests")
        router.emit("user.message", content=router.raw_sent[-1])
        await settle(runtime)
        named = await spawn_on(harness, runtime, title="Tests", instructions="Report done: 2",
                               agent="codex")  # fmt: skip
        assert runtime.agent(named["session_id"]) == "codex", "named in their words: theirs"
    finally:
        await runtime.stop()


async def turn_on(harness, runtime, text: str, agent: str = "", reply: str = ""):
    """The owner's message, the Router's turn on it (its reply, `reply`), and that turn's end."""
    await runtime.owner_send(harness.router_id, text, agent=agent)
    router = harness.session(harness.router_id)
    router.emit("user.message", content=router.raw_sent[-1])
    router.emit("assistant.turn_start")
    if reply:
        router.emit("assistant.message", content=reply)
        router.emit("session.idle")
    await settle(runtime)
    return router


@pytest.mark.parametrize("chose", ["chip", "words"])
async def test_an_agent_chosen_before_the_routers_question_is_kept_with_the_answer(
    tmp_path, codex_installed, chose
):
    """Review of D1's fix: "@codex fix the flaky test" (or "Use Codex to…"), the Router asks
    which test, the owner answers "test_b": the Router's spawn_worker on Codex for it was refused
    (only the answer was read), and the worker ran on Copilot. The conversation it follows up is
    the owner's too."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        text = "fix the flaky test" if chose == "chip" else "Use Codex to fix the flaky test"
        await turn_on(harness, runtime, text, agent="codex" if chose == "chip" else "",
                      reply="Which test is flaky: test_a or test_b?")  # fmt: skip
        await turn_on(harness, runtime, "test_b")
        made = await spawn_on(harness, runtime, title="Fix test_b", instructions="Report done: x",
                              agent="codex")  # fmt: skip
        assert isinstance(made, dict), made.error
        assert runtime.agent(made["session_id"]) == "codex"
    finally:
        await runtime.stop()


async def test_an_agent_the_router_offered_and_the_owner_took_is_theirs(tmp_path, codex_installed):
    """Review of D1's fix: "Copilot is busy: run it on Codex?" "yes": refused, as the owner's
    "yes" named no agent."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await turn_on(harness, runtime, "Refactor the parser",
                      reply="Copilot is near its limit: run it on Codex instead?")  # fmt: skip
        await turn_on(harness, runtime, "yes")
        made = await spawn_on(harness, runtime, title="Refactor", instructions="Report done: x",
                              agent="codex")  # fmt: skip
        assert isinstance(made, dict), made.error
        assert runtime.agent(made["session_id"]) == "codex"
    finally:
        await runtime.stop()


async def test_an_agent_named_in_a_message_before_one_steered_in_is_kept(tmp_path, codex_installed):
    """Review of D1's fix: "Use Codex to refactor the parser", then "Also, what is open?" steered
    into that turn: only the second was read, and the Router's Codex worker for the first was
    refused. Messages steered into one turn are that turn's together."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        router = await turn_on(harness, runtime, "Use Codex to refactor the parser")
        await runtime.owner_send(harness.router_id, "Also, what is open?")
        assert router.modes[-1] == "immediate", "the same pick (none): into the turn"
        router.emit("user.message", content=router.raw_sent[-1])
        await settle(runtime)
        made = await spawn_on(harness, runtime, title="Refactor", instructions="Report done: x",
                              agent="codex")  # fmt: skip
        assert isinstance(made, dict), made.error
        assert runtime.agent(made["session_id"]) == "codex"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("on", ["message", "report"])
async def test_an_agent_chosen_for_a_message_sent_mid_turn_is_kept_for_it(
    tmp_path, codex_installed, on
):
    """The other way round (0.1.64 live M10): @codex on a message sent while the Router was on
    another message (or a report); that turn ended (its idle mark went past the new message)
    before the Router took the message up, and the worker for it started without the pick."""
    from conftest import call_tool

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        if on == "message":
            await runtime.owner_send(harness.router_id, "What is open?")
        else:
            other = await spawn_on(harness, runtime, title="List", instructions="Report done: 2")
            await call_tool(runtime, "report", other["session_id"], status="done", summary="2.")
            await settle(runtime)
        router = harness.session(harness.router_id)
        router.emit("user.message", content=router.raw_sent[-1])
        router.emit("assistant.turn_start")
        await settle(runtime)
        await runtime.owner_send(harness.router_id, "Count the files", agent="codex")
        assert router.modes[-1] == "enqueue", "after the turn it is on, not steered into it"
        router.emit("session.idle")
        await settle(runtime)
        router.emit("user.message", content=router.raw_sent[-1])
        router.emit("assistant.turn_start")
        await settle(runtime)
        made = await spawn_on(harness, runtime, title="Count", instructions="Report done: 3")
        assert runtime.agent(made["session_id"]) == "codex"
    finally:
        await runtime.stop()


async def test_messages_of_different_picks_waiting_together_go_one_pick_at_a_time(
    tmp_path, codex_installed
):
    """Several messages waiting for the Router at once (it was reconnecting, say) go as one:
    with different picks, each pick goes in a turn of its own, in the order sent."""
    from chiefofstaff.envelope import wrap

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        router_id = harness.router_id
        router = await runtime.session_for(router_id)
        waiting = (("A", "o0000a1", "codex"), ("B", "o0000b2", ""), ("C", "o0000c3", ""))
        for text, ref, pick in waiting:
            prompt = wrap("owner", "message", text, ref=ref)
            meta = {"prompt": prompt, "ref": ref, **({"agent": pick} if pick else {})}
            runtime.add_message(router_id, "owner", text, meta)
        await runtime.delivery.flush(router_id, router)
        assert 'ref="o0000a1"' in router.raw_sent[-1] and "o0000b2" not in router.raw_sent[-1]
        router.emit("user.message", content=router.raw_sent[-1])
        await settle(runtime)
        made = await spawn_on(harness, runtime, title="A", instructions="Report done: a")
        assert runtime.agent(made["session_id"]) == "codex"
        router.emit("session.idle")
        await settle(runtime)
        assert "o0000b2" in router.raw_sent[-1] and "o0000c3" in router.raw_sent[-1]
        router.emit("user.message", content=router.raw_sent[-1])
        await settle(runtime)
        made = await spawn_on(harness, runtime, title="B", instructions="Report done: b")
        assert runtime.agent(made["session_id"]) == "copilot"
    finally:
        await runtime.stop()


async def test_a_turn_cut_short_goes_again_whole_with_its_note(tmp_path, codex_installed):
    """Review of D1's fix: Chief of Staff stopped while the Router was on an @codex message, with
    a message of no pick queued behind it. Opened again, what that turn was given goes again with
    its note ("…they come again. Continue where you left off…"), the newest message of all: the
    split by pick sent the @codex message bare, and the note with the other one after it."""
    from chiefofstaff.envelope import wrap

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        router_id = harness.router_id
        router = await turn_on(harness, runtime, "Port the parser", agent="codex")
        await runtime.owner_send(router_id, "Separately, count the files in app/")
        assert router.modes[-1] == "enqueue"
        given = len(router.raw_sent)
        runtime.cut_short(router_id)
        await runtime.delivery.flush(router_id, router)
        assert len(router.raw_sent) == given + 1
        again = router.raw_sent[-1]
        assert wrap("system", "restart", "").split(">")[0] in again, again
        assert "Port the parser" in again and "count the files" in again, "as that turn had them"
    finally:
        await runtime.stop()


async def test_last_used_starts_new_workers_on_the_agent_the_owner_last_chose(
    tmp_path, codex_installed
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "last"})
        assert (await runtime.look_for_agents())["new_workers"] == "last"
        first = await spawn_on(harness, runtime, title="One", instructions="Report done: x")
        assert runtime.agent(first["session_id"]) == "copilot", "none chosen yet: Copilot"
        await runtime.owner_send(harness.router_id, "Fix the login test", agent="codex")
        named = await spawn_on(harness, runtime, title="Two", instructions="Report done: x")
        assert runtime.agent(named["session_id"]) == "codex"
        last = harness.store.messages(harness.router_id)[-1]["id"]
        harness.store.set(f"idle:{harness.router_id}", str(last))  # Its turn over: no chip.
        later = await spawn_on(harness, runtime, title="Three", instructions="Report done: x")
        assert runtime.agent(later["session_id"]) == "codex", "the one last chosen"
        await saved(runtime, {"codex": {"enabled": False}})
        assert agents.new_workers(harness.store) == "copilot", "off: Copilot"
    finally:
        await runtime.stop()


async def test_new_work_the_owner_chose_an_agent_for_is_not_given_to_a_worker_on_another(
    tmp_path, codex_installed
):
    """The owner's @codex (its chip) on new work: the Router may not give it as a task to a
    worker on another agent that knows the project (live, 0.1.55: @claude's went to a Codex
    worker); it starts it there with spawn_worker. Their worker on that agent may have it."""
    from conftest import call_tool

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        other = await spawn_on(harness, runtime, title="One", instructions="Report done: x")
        await runtime.owner_send(harness.router_id, "Count the rows", agent="codex")
        refused = await call_tool(
            runtime, "message_session", harness.router_id, session_id=other["session_id"],
            text="Count the rows.", task="new", title="Count the rows · data", why_new="Another.",
        )  # fmt: skip
        assert refused.result_type == "failure"
        assert refused.error == (
            "Not sent: the owner chose Codex for this (their @codex in the message), and this "
            "worker runs on Copilot. Start it on Codex with spawn_worker."
        )
        assert [t["title"] for t in runtime.tasks.for_session(other["session_id"])] == ["One"]
        mine = await spawn_on(harness, runtime, title="Count it", instructions="Report done: 5")
        assert runtime.agent(mine["session_id"]) == "codex"
        await until(lambda: harness.store.session(mine["session_id"])["status"] == "done", 30)
        given = await call_tool(
            runtime, "message_session", harness.router_id, session_id=mine["session_id"],
            text="Also the columns.", task="new", title="Count the columns · data",
            why_new="Another.",
        )  # fmt: skip
        assert given.result_type != "failure", given.error
    finally:
        await runtime.stop()


async def test_work_the_owner_chose_an_agent_for_is_not_more_of_a_task_on_another(
    tmp_path, codex_installed
):
    """0.1.64 live M10: the owner asked again with @codex what a worker on another agent had
    just been asked (with @claude), and the Router gave it to that worker as more of its task
    (message_session task="continue"): only new tasks were held to the owner's pick. Refused the
    same way; a note to it is not work, and goes."""
    from conftest import call_tool

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        other = await spawn_on(harness, runtime, title="One", instructions="Report done: x")
        await runtime.owner_send(harness.router_id, "Count the rows again", agent="codex")
        refused = await call_tool(
            runtime, "message_session", harness.router_id, session_id=other["session_id"],
            text="Count the rows again.", task="continue",
        )  # fmt: skip
        assert refused.result_type == "failure"
        assert refused.error == (
            "Not sent: the owner chose Codex for this (their @codex in the message), and this "
            "worker runs on Copilot. Start it on Codex with spawn_worker (context_from its "
            "task, to carry on from what it did)."
        )
        given = [m["text"] for m in harness.store.messages(other["session_id"])]
        assert not any("Count the rows again" in text for text in given), "nothing sent"
        noted = await call_tool(
            runtime, "message_session", harness.router_id, session_id=other["session_id"],
            text="FYI: the owner is on it with Codex.", task="note",
        )  # fmt: skip
        assert noted.result_type != "failure", noted.error
    finally:
        await runtime.stop()


async def test_the_page_names_each_model_as_its_agent_does_and_last_used(tmp_path, codex_installed):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        assert "model_names" not in runtime.agents_view(), "nothing started to list them"
        looked = await runtime.look_for_agents()
        assert looked["last_used"] == "copilot"
        assert runtime.agents_view()["model_names"] == {
            "codex": {"gpt-test": "GPT-TEST", "gpt-mini": "GPT-MINI"}
        }
        agents.used(harness.store, "codex")
        assert (await runtime.look_for_agents())["last_used"] == "codex"
    finally:
        await runtime.stop()


async def test_letting_the_router_choose_changes_its_rule_and_only_then(tmp_path, codex_installed):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        rule = router_options(harness, runtime)["system_message"]["content"]
        assert "set spawn_worker's agent only when the owner names one" in rule
        before = agents.configured(harness.store)
        chose = agents.router_chooses(harness.store)
        agents.save(harness.store, agents.planned(harness.store, {"router_chooses": True}))
        await runtime.agents_saved(before, chose)
        chooses = router_options(harness, runtime)["system_message"]["content"]
        assert "the owner lets you choose" in chooses and "Say which you chose and why" in chooses
        assert runtime.snapshot()["agents"]["router_chooses"] is True
        with pytest.raises(ValueError, match="Let the Router choose: on or off"):
            agents.planned(harness.store, {"router_chooses": "yes"})
    finally:
        await runtime.stop()


def test_the_routers_choosing_rule_never_runs_work_on_another_agent_unasked():
    rule = prompts.with_agents_rule("<chiefofstaff_role>\n</chiefofstaff_role>", ["Codex"], True)
    assert "never start it on another unless they say so" in rule


async def test_a_workers_work_continues_on_another_agent_in_its_folders(tmp_path, claude_on_path):
    from test_claude_workers import claude_worker

    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        await runtime.set_session_yolo(worker, "off")  # Ask first, chosen for this worker.
        with pytest.raises(ValueError, match="already runs on Claude"):
            await runtime.continue_on(worker, "claude")
        row = harness.store.session(worker)
        made = await runtime.continue_on(worker, "copilot")
        new = harness.store.session(made["session_id"])
        assert runtime.agent(new["id"]) == "copilot"
        assert (new["repos"], new["task"]) == (row["repos"], row["task"])
        assert new["cwd"] != row["cwd"], "a folder of its own"
        assert new["yolo"] == "off" and not runtime.yolo(new), "it asks first too"
        old = harness.store.session(worker)
        assert not old["closed_at"] and old["repos"] == row["repos"], "left open, as it was"
        assert await asyncio.to_thread(Path(row["cwd"]).is_dir)
        task = runtime.tasks.get(made["task_id"])
        assert task["goal"].startswith(
            "You continue the work of another worker, “Fix it”, which ran on Claude"
        )
        assert "say so in your first reply" in task["goal"]
        given = [m for m in harness.store.messages(new["id"]) if m["kind"] == "router"]
        assert given[0]["meta"]["prompt"].startswith('<message from="router" type="task"')
        assert (
            "notice",
            "Continued on Copilot by a new worker, “Fix it”; this one stays open.",
        ) in harness.kinds(worker)
    finally:
        await runtime.stop()


async def test_a_worker_that_starts_work_while_its_handover_is_written_is_not_handed_over(
    tmp_path, claude_on_path, monkeypatch
):
    from test_claude_workers import claude_worker

    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        repos = harness.store.session(worker)["repos"]
        summary = runtime.handoff_summary

        async def meanwhile(row, agent):
            written = await summary(row, agent)
            runtime.update_session(worker, status="working")  # A message it got meanwhile.
            return written

        monkeypatch.setattr(runtime, "handoff_summary", meanwhile)
        with pytest.raises(ValueError, match="It is at work"):
            await runtime.continue_on(worker, "copilot")
        assert [r["id"] for r in harness.store.open_sessions(WORKER)] == [worker], "none made"
        assert harness.store.session(worker)["repos"] == repos, "nothing handed over"
        assert not harness.store.get(f"continued:{worker}")
    finally:
        await runtime.stop()


async def test_a_continued_workers_process_ends_before_the_new_one_and_its_folder_stays(
    tmp_path, claude_on_path, monkeypatch
):
    """Never two writing in its folders: the worker it continues has closed and its process
    ended before the new worker is made; its workspace, now the new one's, stays (even empty)."""
    from test_claude_workers import claude_worker

    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        claude = runtime.agents["claude"].backend
        made = harness.store.create_session
        seen = []

        def creating(session_id, *arguments, **more):
            old = claude.workers.get(worker)
            seen.append(bool(old and old.ending_or_alive()))
            return made(session_id, *arguments, **more)

        monkeypatch.setattr(harness.store, "create_session", creating)
        # (One writing in the owner's folder: handed over, not copied.)
        monkeypatch.setattr(runtime, "stays_open", lambda checkouts: False)
        workspace = runtime.workspaces.workspace(harness.store.session(worker))
        done = await runtime.continue_on(worker, "copilot")
        assert seen == [False], "its process had ended"
        await runtime.workers.release(worker)  # As closing it does, in the background.
        assert await asyncio.to_thread(workspace.is_dir), "the new worker's now"
        assert runtime.workspaces.workspace(harness.store.session(done["session_id"])) == workspace
    finally:
        await runtime.stop()


def git(*arguments, cwd):
    import subprocess

    found = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *arguments],
                           cwd=cwd, check=True, capture_output=True, text=True)  # fmt: skip
    return found.stdout.strip()


async def project_worker(tmp_path, *agents_on: str, **arguments):
    from test_round7_split import published

    from chiefofstaff.models import Settings

    app = published(tmp_path, "app")
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)]))
    await saved(runtime, {name: {"enabled": True} for name in agents_on})
    result = await spawn_on(
        harness, runtime, title="Feature", project=str(app), isolate=True,
        instructions="Report done: x", **arguments,
    )  # fmt: skip
    return harness, runtime, result


async def test_continued_on_another_agent_it_stays_open_and_the_new_one_has_a_copy(
    tmp_path, codex_installed
):
    harness, runtime, result = await project_worker(tmp_path, "codex")
    worker = result["session_id"]
    try:
        runtime.update_session(worker, status="idle")
        (checkout,) = json.loads(harness.store.session(worker)["repos"])
        tree = Path(checkout["worktree"])
        (tree / "a.txt").write_text("one\n")
        git("add", "a.txt", cwd=tree)
        git("commit", "-qm", "a", cwd=tree)
        (tree / "a.txt").write_text("two\n")
        (tree / "new.txt").write_text("new\n")
        preview = await runtime.continue_preview(worker, "codex")
        assert preview["line"] == (
            f"Sends a summary ({preview['words']} words) and its changes (2 files, +1 −0) to a "
            "new Codex worker in a copy of its worktree; this one stays open."
        )
        made = await runtime.continue_on(worker, "codex")
        old = harness.store.session(worker)
        assert not old["closed_at"] and json.loads(old["repos"]) == [checkout], "as it was"
        new = harness.store.session(made["session_id"])
        assert runtime.agent(new["id"]) == "codex"
        (copy,) = json.loads(new["repos"])
        copied = Path(copy["worktree"])
        assert copied != tree and copy["branch"] != checkout["branch"]
        assert git("rev-parse", "HEAD", cwd=copied) == git("rev-parse", "HEAD", cwd=tree)
        assert (copied / "a.txt").read_text() == "two\n", "its uncommitted change"
        assert (copied / "new.txt").read_text() == "new\n", "its new file"
        assert copy["base_ref"] == checkout["base_ref"]
        assert (tree / "a.txt").read_text() == "two\n", "the first one's untouched"
        goal = runtime.tasks.get(made["task_id"])["goal"]
        assert str(copied) in goal and str(tree) not in goal, "told of its own folder"
    finally:
        await runtime.stop()


async def test_before_its_first_step_a_worker_restarts_on_another_agent_with_its_task(
    tmp_path, codex_installed
):
    harness, runtime, result = await project_worker(tmp_path, "codex")
    worker, task = result["session_id"], result["task_id"]
    try:
        assert runtime.view(harness.store.session(worker))["untouched"]
        first = next(m for m in harness.store.messages(worker) if m["kind"] == "router")
        repos = harness.store.session(worker)["repos"]
        made = await runtime.restart_on(worker, "codex", model="", effort="high")
        new = harness.store.session(made["session_id"])
        assert harness.store.session(worker)["closed_at"], "the first one closed"
        assert runtime.agent(new["id"]) == "codex" and new["repos"] == repos, "its folders"
        assert made["task_id"] == task and runtime.tasks.get(task)["session_id"] == new["id"]
        assert runtime.tasks.get(task)["status"] == "queued", "its task goes on, not ended"
        given = next(m for m in harness.store.messages(new["id"]) if m["kind"] == "router")
        assert (given["text"], given["meta"]["prompt"]) == (first["text"], first["meta"]["prompt"])
        assert runtime.agent_choice(new["id"])["effort"] == "high"
        assert ("notice", "Restarted “Feature” on Codex") in harness.kinds(harness.router_id)
        assert agents.stored(harness.store) and harness.store.get(agents.LAST_USED) == "codex"
        # Once it did something, only Continue with….
        runtime.add_message(new["id"], "tool", "Ran `ls`")
        assert "untouched" not in runtime.view(harness.store.session(new["id"]))
        with pytest.raises(ValueError, match="use Continue with"):
            await runtime.restart_on(new["id"], "copilot")
    finally:
        await runtime.stop()


async def test_two_agents_chosen_run_the_task_on_each_side_by_side(tmp_path, codex_installed):
    from test_round7_split import published

    from chiefofstaff.models import Settings

    app = published(tmp_path, "app")
    harness, runtime = await started(tmp_path, Settings(projects=[str(app)]))
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        message = await runtime.owner_send(
            harness.router_id, "Fix the login test", compare=["copilot", "codex"]
        )
        assert message["meta"]["agents"] == ["copilot", "codex"]
        found = await spawn_on(harness, runtime, title="Fix the login test",
                               instructions="Report done: x", project=str(app))  # fmt: skip
        assert found["compare"] == "Fix the login test" and "side by side" in found["note"]
        made = [worker["session_id"] for worker in found["workers"]]
        assert [runtime.agent(made_id) for made_id in made] == ["copilot", "codex"]
        trees = [json.loads(harness.store.session(i)["repos"])[0]["worktree"] for i in made]
        assert len(set(trees)) == 2, "each in a worktree of its own"
        groups = [runtime.view(harness.store.session(i))["compare"] for i in made]
        assert groups[0] == groups[1] and groups[0]["title"] == "Fix the login test"
        assert groups[0]["agents"] == ["copilot", "codex"]
    finally:
        await runtime.stop()


async def test_the_router_compares_when_asked_in_words(tmp_path, codex_installed):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        assert "compare_with" in schema(router_options(harness, runtime))["properties"]
        found = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: x",
                               agent="codex", compare_with=["copilot"])  # fmt: skip
        assert not hasattr(found, "result_type"), found.text_result_for_llm
        assert [w["agent"] for w in found["workers"]] == ["codex", "copilot"]
    finally:
        await runtime.stop()


def first_prompts(harness, worker: str) -> list[str]:
    """What a worker was given by the Router, as its agent read it."""
    return [m["meta"]["prompt"] for m in harness.store.messages(worker) if m["kind"] == "router"]


async def test_each_compared_worker_reads_the_owners_words_framed_once(tmp_path, codex_installed):
    """The owner's message given to a compare ({owner:<ref>}): each worker reads it as said to
    the Router, once (a worker each, through one spawn each)."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        said = "Fix the login test on Codex and on Copilot, then tell me which fix you keep."
        told = await runtime.owner_send(harness.router_id, said)
        found = await spawn_on(harness, runtime, title="Fix it", agent="codex",
                               instructions=f"{{owner:{told['meta']['ref']}}}",
                               compare_with=["copilot"])  # fmt: skip
        made = [w["session_id"] for w in found["workers"]]
        assert len(made) == 2
        for worker in made:
            assert [owner_framed(prompt) for prompt in first_prompts(harness, worker)] == [[said]]
    finally:
        await runtime.stop()


@pytest.mark.parametrize("held", [False, True])
async def test_work_held_on_a_refusal_card_keeps_the_owners_words_framed(
    tmp_path, codex_installed, monkeypatch, held
):
    """Given on the card's answer (Run on Copilot instead; Continue with Copilot), the owner's
    message the Router passed by its ref is read as said to the Router there too, once: the card
    kept the ref, not only its words."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: Fixed.",
                              agent="codex")  # fmt: skip
        worker = made["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        said = "Count the rows in data.csv with Codex, then tell me once a worker has it."
        ref = f"{{owner:{(await runtime.owner_send(harness.router_id, said))['meta']['ref']}}}"
        if held:
            await spawn_on(harness, runtime, title="Count the rows · data", instructions=ref,
                           agent="codex")  # fmt: skip
        else:
            from conftest import call_tool

            await call_tool(
                runtime, "message_session", harness.router_id, session_id=worker, text=ref,
                task="new", title="Count the rows · data", why_new="Another deliverable.",
            )  # fmt: skip
        (card,) = [
            m for m in harness.store.messages(harness.router_id) if m["meta"].get("agent_refused")
        ]
        before = {r["id"] for r in harness.store.open_sessions(WORKER)}
        await runtime.answer_refusal(card["meta"]["agent_refused"], "copilot")
        await until(lambda: len(harness.store.open_sessions(WORKER)) > len(before), 10)
        await settle(runtime)
        (new,) = {r["id"] for r in harness.store.open_sessions(WORKER)} - before
        given = [prompt for prompt in first_prompts(harness, new) if said in prompt]
        assert [owner_framed(prompt) for prompt in given] == [[said]]
    finally:
        await runtime.stop()


async def test_a_worker_at_work_is_not_continued_elsewhere(tmp_path, claude_on_path):
    from test_claude_workers import claude_worker

    _, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        runtime.update_session(worker, status="working")
        with pytest.raises(ValueError, match="It is at work"):
            await runtime.continue_on(worker, "copilot")
        runtime.update_session(worker, status="idle")
        with pytest.raises(ValueError, match="already runs on Claude"):
            await runtime.continue_on(worker, "claude")
    finally:
        await runtime.stop()


async def test_a_named_agent_that_cannot_run_offers_choices_and_starts_nothing_else(
    tmp_path, codex_installed, monkeypatch
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        result = await spawn_on(
            harness, runtime, title="Fix the login test", instructions="Fix it", agent="codex"
        )
        assert result.result_type == "failure"
        # The card says why: the Router hears so, and does not say it again.
        assert "on a card in this chat" in result.text_result_for_llm
        assert "do not say it again" in result.text_result_for_llm
        assert harness.store.open_sessions(WORKER) == [], "never started on another"
        (card,) = [
            m for m in harness.store.messages(harness.router_id) if m["meta"].get("agent_refused")
        ]
        key = card["meta"]["agent_refused"]
        assert card["text"] == (
            "Codex needs you to sign in. Your message is saved: “Fix the login test” starts on "
            "Codex once you have."
        )
        # The command that makes it ready, for the owner to run; Copilot offered instead.
        assert card["meta"]["fix"] == {"command": "codex login", "then": ""}
        assert card["meta"]["instead"] == "copilot"
        assert runtime.snapshot()["agent_refusals"] == [key]
        await runtime.answer_refusal(key, "copilot")
        (started_on,) = harness.store.open_sessions(WORKER)
        assert runtime.agent(started_on["id"]) == "copilot"
        assert started_on["title"] == "Fix the login test"
        said = [
            m["text"].split(" · ")[0]  # (Why it is new, on hover.)
            for m in harness.store.messages(harness.router_id)
            if m["kind"] == "notice" and m["text"].startswith("Started")
        ]
        assert said == ["Started “Fix the login test” on Copilot instead"], "one line, where"
        assert "agent_refusals" not in runtime.snapshot()
        with pytest.raises(ValueError, match="answered already"):
            await runtime.answer_refusal(key, "wait")
    finally:
        await runtime.stop()


async def test_work_for_a_worker_whose_agent_is_signed_out_continues_on_copilot_in_one_click(
    tmp_path, codex_installed, monkeypatch
):
    """The owner names Codex and the Router gives the work to a Codex worker they have, but
    Codex is signed out now: one line with the fix and Continue with Copilot (a new worker
    there, from that worker's summary, with what it was given), as for a new worker."""
    from conftest import call_tool

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: Fixed.",
                              agent="codex")  # fmt: skip
        worker = made["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        tasks = [task["id"] for task in runtime.tasks.for_session(worker)]
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        refused = await call_tool(
            runtime, "message_session", harness.router_id, session_id=worker,
            text="Also count the rows.", task="new", title="Count the rows · data",
            why_new="Another deliverable.",
        )  # fmt: skip
        assert refused.error.startswith("Not sent: Codex is not signed in"), refused
        assert "on a card in this chat" in refused.error and "do not say it again" in refused.error
        assert [task["id"] for task in runtime.tasks.for_session(worker)] == tasks, "none given"
        (card,) = [
            m for m in harness.store.messages(harness.router_id) if m["meta"].get("agent_refused")
        ]
        assert card["text"] == (
            "Codex needs you to sign in. Your message is saved: “Fix it” gets it on Codex once you "
            "have."
        )
        assert card["meta"]["worker"] == worker and card["meta"]["instead"] == "copilot"
        assert card["meta"]["fix"] == {"command": "codex login", "then": ""}
        moved = await runtime.answer_refusal(card["meta"]["agent_refused"], "copilot")
        new = harness.store.session(moved["session_id"])
        assert runtime.agent(new["id"]) == "copilot"
        goal = runtime.tasks.get(moved["task_id"])["goal"]
        assert "Also count the rows." in goal and "did not reach it" in goal, goal
        assert not harness.store.session(worker)["closed_at"], "the first one stays open"
        assert ("notice", "Continued “Fix it” on Copilot") in harness.kinds(harness.router_id)
        assert "agent_refusals" not in runtime.snapshot()
    finally:
        await runtime.stop()


@pytest.mark.parametrize("held", [False, True])
async def test_a_refusal_card_is_answered_once(tmp_path, codex_installed, monkeypatch, held):
    """Two answers at once on an agent refusal's card (a double click, two tabs): one is
    taken, the other finds the card answered; nothing is made twice. For a worker's card:
    Continue with Copilot; for new work held for a sign-in: Run on Copilot instead."""
    from conftest import call_tool

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: Fixed.",
                              agent="codex")  # fmt: skip
        worker = made["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        if held:
            await spawn_on(harness, runtime, title="Count the rows · data",
                           instructions="Report done: 42 rows.", agent="codex")  # fmt: skip
        else:
            await call_tool(
                runtime, "message_session", harness.router_id, session_id=worker,
                text="Also count the rows.", task="new", title="Count the rows · data",
                why_new="Another deliverable.",
            )  # fmt: skip
        (card,) = [
            m for m in harness.store.messages(harness.router_id) if m["meta"].get("agent_refused")
        ]
        before = {r["id"] for r in harness.store.open_sessions(WORKER)}
        key = card["meta"]["agent_refused"]
        answers = await asyncio.gather(
            runtime.answer_refusal(key, "copilot"),
            runtime.answer_refusal(key, "copilot"),
            return_exceptions=True,
        )
        failed = [a for a in answers if isinstance(a, Exception)]
        assert len(failed) == 1 and "answered already" in str(failed[0]), answers
        await until(lambda: len(harness.store.open_sessions(WORKER)) > len(before), 10)
        await settle(runtime)
        new = {r["id"] for r in harness.store.open_sessions(WORKER)} - before
        assert len(new) == 1, "one worker made"
        assert "agent_refusals" not in runtime.snapshot()
    finally:
        await runtime.stop()


async def test_a_card_for_a_worker_continued_already_sends_its_message_to_the_new_one(
    tmp_path, codex_installed, monkeypatch
):
    """A worker of the owner's on Codex, continued on Copilot already (its ⋯), then given more
    while Codex is signed out: Continue with Copilot on its card sends that to the worker it
    went to, makes no other."""
    from conftest import call_tool

    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: Fixed.",
                              agent="codex")  # fmt: skip
        worker = made["session_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        first = await runtime.continue_on(worker, "copilot")
        await until(lambda: harness.store.session(first["session_id"])["status"] != "queued", 30)
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        await call_tool(
            runtime, "message_session", harness.router_id, session_id=worker,
            text="Also count the rows.", task="new", title="Count the rows · data",
            why_new="Another deliverable.",
        )  # fmt: skip
        (card,) = [
            m for m in harness.store.messages(harness.router_id) if m["meta"].get("agent_refused")
        ]
        before = {r["id"] for r in harness.store.open_sessions(WORKER)}
        sent = await runtime.answer_refusal(card["meta"]["agent_refused"], "copilot")
        assert sent["session_id"] == first["session_id"]
        assert {r["id"] for r in harness.store.open_sessions(WORKER)} == before, "none made"
        tasks = runtime.tasks.for_session(first["session_id"])
        assert [t["title"] for t in tasks][-1] == "Count the rows · data", "given to it"
        assert "Also count the rows." in tasks[-1]["goal"]
        meta = harness.store.message(card["id"])["meta"]
        assert meta["resumed"] == "Sent to “Fix it” on Copilot"
        assert "agent_refusals" not in runtime.snapshot()
    finally:
        await runtime.stop()


async def test_the_routers_own_pick_that_cannot_run_starts_on_copilot_an_owners_does_not(
    tmp_path, codex_installed, monkeypatch
):
    """Letting the Router choose: it hears which agents can run now (and why another can't),
    and says whether the owner named its pick: one it chose itself that cannot run starts on
    Copilot, saying why; one the owner named is never replaced."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}, "router_chooses": True})
        assert "owner_named" in schema(router_options(harness, runtime))["properties"]
        assert (await runtime.toolset.agents_listed(["codex"]))["available"] == [
            "copilot", "codex"
        ]  # fmt: skip
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        chose = await spawn_on(
            harness, runtime, title="Lint it", instructions="Lint", agent="codex"
        )
        assert runtime.agent(chose["session_id"]) == "copilot"
        assert runtime.view(harness.store.session(chose["session_id"]))[
            "agent_fallback"
        ].startswith("Started on Copilot: Codex could not start: Codex is not signed in")
        listed = await runtime.toolset.agents_listed(["codex"])
        assert listed["available"] == ["copilot"] and "not signed in" in listed["not_now"]["codex"]
        named = await spawn_on(harness, runtime, title="Fix it", instructions="Fix",
                               agent="codex", owner_named=True)  # fmt: skip
        assert named.result_type == "failure", "the owner named it: never replaced"
    finally:
        await runtime.stop()


async def test_the_router_hears_where_copilot_stands_as_each_other_agent(
    tmp_path, codex_installed, claude_on_path
):
    """0.1.68 (the owner's, its Router on Claude): list_sessions().agents named only the agents
    beside Copilot, and the Router took Copilot, which ran, for one that could not ("Copilot
    isn't listed as available right now, only Claude and Codex"). Every agent a new worker can
    run on is there with where it stands, Copilot too: available, or why not now (signed out,
    turned off in Settings)."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}, "claude": {"enabled": True}})

        async def listed() -> dict:
            said = await call_tool(runtime, "list_sessions", harness.router_id)
            return json.loads(said.text_result_for_llm)["agents"]

        found = await listed()
        assert found["new_workers"] == "copilot" and found["available"][0] == "copilot"
        assert {*found["available"], *found.get("not_now", {})} == {"copilot", "codex", "claude"}
        runtime.copilot_problem = "Copilot is not signed in."
        found = await listed()
        assert found["not_now"]["copilot"] == "Copilot is not signed in."
        assert "copilot" not in found["available"]
        runtime.copilot_problem = ""
        agents.save(harness.store, agents.planned(harness.store, {"copilot": {"enabled": False}}))
        found = await listed()
        assert found["not_now"]["copilot"] == "Copilot is turned off in Settings → Agents & models."
        assert "copilot" not in found["available"] and found["new_workers"] == "codex"
    finally:
        await runtime.stop()


async def test_an_agent_chosen_in_the_composer_is_kept_or_refused_never_dropped(
    tmp_path, codex_installed
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.owner_send(harness.router_id, "Port the parser", agent="codex")
        # The Router leaves agent empty for that turn: the owner's choice holds.
        made = await spawn_on(harness, runtime, title="Port it", instructions="Port")
        assert runtime.agent(made["session_id"]) == "codex"
        await saved(runtime, {"codex": {"enabled": False}})
        before = len(harness.store.messages(harness.router_id))
        with pytest.raises(ValueError, match="Codex is turned off in Settings → Agents & models"):
            await runtime.owner_send(harness.router_id, "And the lexer", agent="codex")
        assert len(harness.store.messages(harness.router_id)) == before, "nothing sent"
    finally:
        await runtime.stop()


async def test_the_default_agent_unable_to_run_starts_it_on_copilot_and_says_why(
    tmp_path, codex_installed, monkeypatch
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        made = await spawn_on(harness, runtime, title="Fix the login test", instructions="Fix it")
        worker = made["session_id"]
        assert runtime.agent(worker) == "copilot"
        view = runtime.view(harness.store.session(worker))
        assert view["agent_fallback"].startswith("Started on Copilot: ")
    finally:
        await runtime.stop()


async def limited(harness, runtime, agent: str, instructions: str):
    """A task on `agent` whose turn a limit ends: once it is paused, its worker, task and what
    its timeline said last (its notice, and the notice's tooltip)."""
    result = await spawn_on(harness, runtime, title="Fix it", instructions=instructions,
                            agent=agent)  # fmt: skip
    worker, task = result["session_id"], result["task_id"]
    await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
    await until(lambda: harness.store.session(worker)["status"] == "idle")
    last = harness.store.messages(worker)[-1]
    return worker, task, last


def paused_as_by_stop(harness, runtime, worker, task, last, line: str):
    assert harness.store.get(f"stopped:{task}") == agents.PLAN_STOP
    assert last["kind"] == "notice" and last["text"] == f"Paused: {line}", last["text"]
    assert runtime.tasks.get(task)["progress"] == last["text"]
    kinds = [kind for kind, _ in harness.kinds(worker)]
    assert "error" not in kinds, "paused, not failed"
    router = " ".join(text for _, text in harness.kinds(harness.router_id))
    assert "failed" not in router, "nor told the Router as a failure"


async def test_a_claude_plans_limit_mid_task_pauses_it_with_its_reset_not_failing_it(
    tmp_path, claude_on_path, monkeypatch
):
    resets = int(time.time()) + 5400
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, last = await limited(harness, runtime, "claude", "Hit the usage limit")
        line = f"Claude's 5-hour limit is used up · resets {agents.reset_words(resets)}"
        paused_as_by_stop(harness, runtime, worker, task, last, line)
        assert last["meta"]["full"].startswith("API Error: Request rejected (429)")
        assert json.loads(harness.store.get("agentlimit:claude"))["status"] == "rejected"
        # Go on before it resets: refused at once, saying so; still paused, nothing sent.
        with pytest.raises(Exception, match="5-hour limit is used up · resets "):
            await runtime.task_actions.follow_up(task, "Go on where you stopped.")
        assert runtime.tasks.get(task)["status"] == "waiting"
        assert harness.store.get(f"stopped:{task}") == agents.PLAN_STOP
    finally:
        await runtime.stop()


async def test_a_paused_task_says_its_reset_first_and_goes_on_by_itself_then(
    tmp_path, claude_on_path, monkeypatch
):
    """Its row: "Claude's 5-hour limit is used up · resets <time>", under Monitoring: it goes on
    by itself then, unasked (Go on at <time> again for a reset said later); nothing sent
    before; once it resets, it goes on as the owner's Go on would."""
    resets = int(time.time()) + 3600
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0.2)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        line = f"Claude's 5-hour limit is used up · resets {agents.reset_words(resets)}"
        paused = {"agent": "claude", "resets_at": resets, "rate": False, "agent_name": "Claude",
                  "window": "5-hour limit"}  # fmt: skip
        view = runtime.task_actions.view(runtime.tasks.get(task))
        assert view["paused"] == {**paused, "line": line, "go_on_at": resets}
        assert view["attention"] == "", "it goes on by itself: not the owner's to do now"
        # Its reset near now (as its stream would say it later on).
        resets = int(time.time()) + 3
        runtime.agents["claude"].backend.limit["resets_at"] = resets
        runtime.record_pause(worker, "claude", runtime.agents["claude"].backend.limit)
        sent = len(harness.store.messages(worker))
        await runtime.task_actions.go_on_at(task)
        view = runtime.task_actions.view(runtime.tasks.get(task))
        assert view["paused"]["go_on_at"] == resets
        assert view["attention"] == "", "not the owner's to do now"
        await asyncio.sleep(1)
        assert runtime.tasks.get(task)["status"] == "waiting", "nothing before its reset"
        assert len(harness.store.messages(worker)) == sent
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        assert harness.store.get(f"goonat:{task}") is None
        assert harness.store.get(f"stopped:{task}") is None
        assert "Go on where you stopped." in [m["text"] for m in harness.store.messages(worker)]
    finally:
        await runtime.stop()


async def test_work_a_limit_paused_goes_on_elsewhere_once_and_its_card_leaves_needs_you(
    tmp_path, claude_on_path, monkeypatch
):
    """The owner's (0.1.53): Continue on another agent… on a task Claude's plan limit paused
    made the new worker, but the paused card stayed in Needs you, still to go on at the reset,
    and a second click made a second worker. Now the task is replaced by the new one's (what
    waited for it waits for that), its card goes, nothing goes on at the reset; asked again (a
    double click, a stale card, another tab), nothing new is made: the same continuation."""
    resets = int(time.time()) + 3600
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        assert harness.store.get(f"goonat:{task}") == str(resets), "to go on at its reset"
        other = harness.store.create_session("w-next", WORKER, "Use it", str(tmp_path))
        waiting = runtime.tasks.create(other["id"], "Use it", "Use what it made.", after=[task])
        first, again = await asyncio.gather(
            runtime.continue_on(worker, "copilot"), runtime.continue_on(worker, "copilot")
        )
        assert again == {**first, "already": True, "agent": "copilot"}, "one continuation"
        later = await runtime.continue_on(worker, "copilot")  # A stale card.
        assert later["session_id"] == first["session_id"] and later["already"]
        preview = await runtime.continue_preview(worker, "copilot")
        assert preview == {
            "line": "Already continued on Copilot by a new worker, “Fix it”.",
            "already": first["session_id"],
        }
        mine = [r["id"] for r in harness.store.open_sessions(WORKER) if r["id"] != other["id"]]
        assert sorted(mine) == sorted([worker, first["session_id"]]), "one new worker"
        old = runtime.tasks.get(task)
        assert old["status"] == "cancelled", "not left paused in Needs you"
        assert old["progress"] == (
            f"Cancelled by you: Continued on Copilot by a new worker, as {first['task_id']} "
            "“Fix it”."
        )
        assert harness.store.get(f"replacedby:{task}") == first["task_id"]
        assert {d["id"] for d in runtime.tasks.deps(waiting["id"])} == {first["task_id"]}
        assert harness.store.get(f"goonat:{task}") is None
        await asyncio.sleep(0.05)
        assert not [job for job in runtime.jobs if "going_on_at" in repr(job)]
        assert not harness.store.session(worker)["closed_at"], "left open, for reference"
        said = "It was continued on Copilot by a new worker, as"
        with pytest.raises(ValueError, match=said):
            await runtime.task_actions.go_on_at(task)  # Its stale card's Go on at…
        with pytest.raises(ValueError, match=said):
            await runtime.task_actions.follow_up(task, "Go on where you stopped.")
        sent = len(harness.store.messages(worker))
        await runtime.task_actions.going_on_at(task, resets - 7200)  # Its reset come: nothing.
        assert len(harness.store.messages(worker)) == sent
    finally:
        await runtime.stop()


@pytest.mark.parametrize("said_by", ["owner", "worker"])
async def test_a_task_set_to_go_on_at_its_reset_does_not_once_told_something_else(
    tmp_path, claude_on_path, monkeypatch, said_by
):
    """What the owner (in its chat) or another worker (tell_session) says to its worker, once
    taken, takes the place of going on by itself at its reset."""
    from chiefofstaff.peers import TellSession

    resets = int(time.time()) + 3600
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        await runtime.task_actions.go_on_at(task)
        assert harness.store.get(f"goonat:{task}") == str(resets)
        # Its limit reset early (as its stream would say it): what it is told now is taken.
        runtime.agents["claude"].backend.limit = {"status": "allowed", "resets_at": 0}
        harness.store.delete("agentlimit:claude")
        if said_by == "owner":
            await runtime.owner_send(worker, "Do the other part instead.")
        else:
            other = await spawn_on(harness, runtime, title="Other", instructions="Report done: o.")
            await runtime.peers.t_tell_session(
                TellSession(session_id=worker, text="Do the other part instead."),
                other["session_id"],
            )
        assert harness.store.get(f"goonat:{task}") is None
        assert runtime.task_actions.view(runtime.tasks.get(task))["paused"]["go_on_at"] == 0
        # Its wait for the reset ended too (not left asleep for an hour among the jobs).
        await asyncio.sleep(0.05)
        assert not [job for job in runtime.jobs if "going_on_at" in repr(job)]
        await runtime.task_actions.going_on_at(task, resets - 7200)  # Its time come: nothing.
        said = [m["text"] for m in harness.store.messages(worker)]
        assert "Go on where you stopped." not in said
    finally:
        await runtime.stop()


async def test_a_task_asked_to_go_on_at_its_reset_still_does_after_a_restart(
    tmp_path, claude_on_path, monkeypatch
):
    """Asked to go on at its reset, and Chief of Staff was not running then: it goes on at the
    next start; anything the owner says to it first takes the place of that."""
    info = {"status": "limited"}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        _worker, task, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        view = runtime.task_actions.view(runtime.tasks.get(task))
        assert view["paused"]["line"] == (
            "Claude is refusing requests for a rate limit; it didn't say for how long"
        ), "no reset said: said plainly"
        # As one that was to go on while Chief of Staff was not running.
        harness.store.set(f"goonat:{task}", str(int(time.time()) - 60))
        runtime.task_actions.arm_scheduled()
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        assert harness.store.get(f"goonat:{task}") is None
    finally:
        await runtime.stop()


def logging_agents(tmp_path, monkeypatch):
    """What each stand-in is given is kept (given)."""
    for name in ("codex", "claude"):
        monkeypatch.setenv(f"FAKE_{name.upper()}_LOG", str(tmp_path / f"{name}-log.jsonl"))


def given(tmp_path, agent: str) -> list[str]:
    """The words of each message the stand-in `agent` was given, in order (Claude's: but the
    probe a resumed process is sent first, stopped before its model sees it)."""
    log = tmp_path / f"{agent}-log.jsonl"
    # Only whole lines: one the stand-in is writing now (a long message) may be read in part.
    written = log.read_text().split("\n")[:-1] if log.exists() else []
    lines = [json.loads(line) for line in written]

    def words(content) -> str:
        if isinstance(content, str):
            return content
        return "\n".join(str(p.get("text") or "") for p in content or [] if isinstance(p, dict))

    if agent == "codex":
        turns = [e["params"] for e in lines if e.get("method") in {"turn/start", "turn/steer"}]
        return [words(params.get("input")) for params in turns]
    users = [e.get("message") or {} for e in lines if e.get("type") == "user"]
    told = [words(message.get("content")) for message in users]
    return [words for words in told if words != backend_claude.PROBE]


ASKED = "In one line: what did you fix?"
# Seconds from the chat to its limit's reset: still ahead once its turn is refused and paused,
# on CI too.
RESET = 15


async def let_go(runtime, worker: str):
    """Its process let go of, as one quiet a while is (Workers.release_idle): its next message
    starts a new one."""
    deadline = time.monotonic() + 30
    while runtime.states.is_live(worker):
        if worker in await runtime.workers.release_idle(time.time() + 86400):
            return
        assert time.monotonic() < deadline, "its process let go of"
        await asyncio.sleep(0.05)


async def chat_refused(
    harness, runtime, tmp_path, monkeypatch, agent: str, seconds: int | None = RESET
):
    """A worker on `agent` that finished its task, and the owner's chat about it that its plan's
    limit refuses, used up for `seconds` from then (Codex: every turn meanwhile; Claude: a turn
    that says so, in a process started then; None: Claude's rate limit, no reset said, as on an
    API key): once paused, its worker, task, the chat's words, and when its limit resets."""
    made = await spawn_on(harness, runtime, title="Fix it", instructions="Report done: Fixed.",
                          agent=agent)  # fmt: skip
    worker, task = made["session_id"], made["task_id"]
    await until(lambda: runtime.tasks.get(task)["status"] == "review", 30)
    # Its turn over, not only its report made (its row says done from then): a turn that ends
    # late, on a slow runner, took the chat in the process from before the limit, which never
    # says it (macOS CI: "it didn't say for how long", nothing to go on at).
    await until(lambda: not runtime.states[worker].busy and worker not in runtime.begun, 30)
    # (Counted from here: a slow start eats none of it.)
    resets = 0 if seconds is None else int(time.time()) + seconds
    asked = ASKED
    if agent == "codex":
        limit = {"minutes": 300, "resets_at": resets}
        (tmp_path / "fake" / "home" / "limit.json").write_text(json.dumps(limit))
    else:
        if resets:
            info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
            monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
        await let_go(runtime, worker)  # Its chat starts a process that says the limit.
        asked = f"Hit the usage limit. {ASKED}"
    await runtime.owner_send(worker, asked)

    def paused() -> bool:
        return any(m["text"].startswith("Paused: ") for m in harness.store.messages(worker))

    await until(paused, 30)
    await until(lambda: harness.store.session(worker)["status"] != "working", 30)
    return worker, task, asked, resets


def went_on_once(harness, runtime, tmp_path, agent: str, task: str, before: list[str]) -> str:
    """What its agent was given since `before`: one Go on, after its reset."""
    since = given(tmp_path, agent)[len(before) :]
    assert len(since) == 1, since
    (went,) = since
    assert "Go on where you stopped." in went, went
    assert runtime.tasks.get(task)["status"] == "review", "back as it was"
    assert harness.store.get(f"goonat:{task}") is None
    return went


async def said_it_went(harness, runtime, worker: str, task: str, agent: str):
    """Handled for you says the chat went, then the turn its Go on began is over. That line comes
    once the Go on's send returns (TaskActions.going_on_at), on a slow runner after its agent has
    it, the worker's row still idle until then (macOS CI: no line yet)."""
    await until(lambda: runtime.handled.latest("resumed", task) is not None, 30)
    entry = runtime.handled.latest("resumed", task)
    said = f"Your message about “Fix it” went to {agents.display(agent)} once its limit reset"
    assert entry["text"] == said, entry
    await until(lambda: harness.store.session(worker)["status"] != "working", 30)


@pytest.mark.parametrize("agent", ["codex", "claude"])
async def test_a_chat_its_agents_limit_refused_goes_on_by_itself_once_that_resets(
    tmp_path, codex_installed, claude_on_path, monkeypatch, agent
):
    """The owner's (0.1.71; live M7 of 0.1.65): their chat with a worker about work it finished,
    refused by its agent's plan limit, was never answered: a paused task goes on by itself at
    the reset, a chat did not. It waits as a paused task does (its row says when it goes on),
    and goes on at that reset, once, to that worker on that agent: its words reach the agent
    once, its task is back as it was, and Handled for you says the message went."""
    logging_agents(tmp_path, monkeypatch)
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {agent: {"enabled": True}})
        worker, task, asked, resets = await chat_refused(harness, runtime, tmp_path, monkeypatch,
                                                         agent)  # fmt: skip
        name = agents.display(agent)
        line = f"{name}'s 5-hour limit is used up · resets {agents.reset_words(resets)}"
        assert f"Paused: {line}" in [m["text"] for m in harness.store.messages(worker)]
        assert runtime.tasks.get(task)["status"] == "waiting", "it waits, as a paused task"
        assert harness.store.get(f"stopped:{task}") == agents.PLAN_STOP
        paused = runtime.task_actions.view(runtime.tasks.get(task))["paused"]
        assert (paused["resets_at"], paused["go_on_at"]) == (resets, resets), paused
        before = given(tmp_path, agent)
        assert sum(asked in words for words in before) == 1
        await until(lambda: len(given(tmp_path, agent)) > len(before), RESET + 30)
        assert time.time() >= resets, "not before its reset"
        await said_it_went(harness, runtime, worker, task, agent)
        assert asked not in went_on_once(harness, runtime, tmp_path, agent, task, before)
        assert runtime.agent(worker) == agent
        await asyncio.sleep(0.3)
        assert len(given(tmp_path, agent)) == len(before) + 1, "once"
    finally:
        await runtime.stop()


async def test_the_owners_message_after_a_refused_chat_goes_too_in_order(
    tmp_path, codex_installed, monkeypatch
):
    """Another message the owner sends it before the reset (Codex takes it, and refuses it too):
    both reach its agent, in order, each once, and one Go on at the reset answers them."""
    logging_agents(tmp_path, monkeypatch)
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        worker, task, asked, resets = await chat_refused(harness, runtime, tmp_path, monkeypatch,
                                                         "codex")  # fmt: skip
        later = "And which file did you change?"
        await runtime.owner_send(worker, later)
        await until(lambda: later in "".join(given(tmp_path, "codex")), 30)
        await until(lambda: harness.store.get(f"goonat:{task}") == str(resets), 30)
        await until(lambda: harness.store.session(worker)["status"] != "working", 30)
        before = given(tmp_path, "codex")
        mine = [words for words in before if asked in words or later in words]
        assert len(mine) == 2 and asked in mine[0] and later in mine[1], mine
        await until(lambda: len(given(tmp_path, "codex")) > len(before), RESET + 30)
        await said_it_went(harness, runtime, worker, task, "codex")
        went = went_on_once(harness, runtime, tmp_path, "codex", task, before)
        assert asked not in went and later not in went, "each once"
    finally:
        await runtime.stop()


async def test_a_message_claude_refuses_before_the_reset_comes_back_and_the_chat_still_goes(
    tmp_path, claude_on_path, monkeypatch
):
    """Claude, its limit known once it refused the chat, refuses another message at once (its
    words back in the box, as for any of its workers until the reset): the chat still goes at
    the reset, once."""
    logging_agents(tmp_path, monkeypatch)
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, asked, resets = await chat_refused(harness, runtime, tmp_path, monkeypatch,
                                                         "claude")  # fmt: skip
        before = given(tmp_path, "claude")
        later = "And which file did you change?"
        with pytest.raises(RuntimeError, match="Claude's 5-hour limit is used up"):
            await runtime.owner_send(worker, later)
        assert harness.store.get(f"goonat:{task}") == str(resets), "it still goes then"
        await until(lambda: len(given(tmp_path, "claude")) > len(before), RESET + 30)
        await said_it_went(harness, runtime, worker, task, "claude")
        went = went_on_once(harness, runtime, tmp_path, "claude", task, before)
        assert asked not in went and later not in went
    finally:
        await runtime.stop()


async def test_a_refused_chat_still_goes_on_once_after_a_restart_before_its_reset(
    tmp_path, claude_on_path, monkeypatch
):
    """Chief of Staff stopped, and started again, before the reset: it goes on then, once."""
    logging_agents(tmp_path, monkeypatch)
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, asked, resets = await chat_refused(harness, runtime, tmp_path, monkeypatch,
                                                         "claude")  # fmt: skip
        assert harness.store.get(f"goonat:{task}") == str(resets)
    finally:
        await runtime.stop()
    assert time.time() < resets, "(stopped before its reset)"
    before = given(tmp_path, "claude")
    again = Harness(tmp_path / "data")
    runtime = await again.connect()
    try:
        runtime.task_actions.arm_scheduled()  # (As its start does.)
        await until(lambda: len(given(tmp_path, "claude")) > len(before), RESET + 30)
        assert time.time() >= resets, "not before its reset"
        await said_it_went(again, runtime, worker, task, "claude")
        assert asked not in went_on_once(again, runtime, tmp_path, "claude", task, before)
        await asyncio.sleep(0.3)
        assert len(given(tmp_path, "claude")) == len(before) + 1, "once"
    finally:
        await runtime.stop()


async def test_a_refused_chat_the_owner_cancelled_does_not_go_on(
    tmp_path, codex_installed, monkeypatch
):
    """Cancelled before its reset: it is over (the task's result stands, as for a follow-up), and
    nothing goes to its worker when its time comes."""
    logging_agents(tmp_path, monkeypatch)
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        _worker, task, _, _ = await chat_refused(harness, runtime, tmp_path, monkeypatch, "codex",
                                                 3600)  # fmt: skip
        cancelled = await runtime.task_actions.cancel(task)
        assert cancelled["status"] == "review" and cancelled["result"] == "Fixed."
        assert cancelled["progress"] == "Follow-up cancelled (Cancelled by you.)"
        before = given(tmp_path, "codex")
        harness.store.set(f"goonat:{task}", str(int(time.time())))  # Its time come.
        runtime.task_actions.arm_scheduled()
        await until(lambda: harness.store.get(f"goonat:{task}") is None, 30)
        await asyncio.sleep(0.3)
        assert given(tmp_path, "codex") == before, "nothing goes"
        assert runtime.tasks.get(task)["status"] == "review"
    finally:
        await runtime.stop()


async def test_a_chat_refused_with_no_reset_said_waits_for_go_on(
    tmp_path, claude_on_path, monkeypatch
):
    """Refused for a rate limit that said no reset (an API key's, a passing throttle's; a plan's
    limit says when, before its refusal): nothing to go on at, so it waits under Needs you for
    Go on, as a paused task does, and is never lost: Go on answers it, once."""
    logging_agents(tmp_path, monkeypatch)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, asked, _ = await chat_refused(harness, runtime, tmp_path, monkeypatch,
                                                    "claude", None)  # fmt: skip
        line = "Claude is refusing requests for a rate limit; it didn't say for how long"
        assert f"Paused: {line}" in [m["text"] for m in harness.store.messages(worker)]
        view = runtime.task_actions.view(runtime.tasks.get(task))
        assert (view["status"], view["stopped"]) == ("waiting", agents.PLAN_STOP)
        assert (view["paused"]["resets_at"], view["paused"]["go_on_at"]) == (0, 0)
        before = given(tmp_path, "claude")
        await runtime.task_actions.follow_up(task, "Go on where you stopped.")
        await until(lambda: len(given(tmp_path, "claude")) > len(before), 30)
        await until(lambda: not runtime.states[worker].busy and worker not in runtime.begun, 30)
        assert asked not in went_on_once(harness, runtime, tmp_path, "claude", task, before)
    finally:
        await runtime.stop()


async def test_a_rate_limit_with_an_api_key_pauses_a_claude_worker_and_is_not_retried(
    tmp_path, claude_on_path
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, last = await limited(harness, runtime, "claude", "Hit the usage limit")
        line = "Claude is refusing requests for a rate limit; it didn't say for how long"
        paused_as_by_stop(harness, runtime, worker, task, last, line)
        await asyncio.sleep(0.5)  # Nothing tried again: one turn, the one refused.
        assert harness.store.get(f"retries:{worker}") is None
        assert harness.store.get("agentlimit:claude") is None, "no plan's limit known"
    finally:
        await runtime.stop()


async def test_a_codex_plans_usage_limit_mid_task_pauses_it_with_its_reset(
    tmp_path, codex_installed
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        worker, task, last = await limited(harness, runtime, "codex", "Hit the usage limit")
        resets = json.loads(harness.store.get("agentlimit:codex"))["resets_at"]
        assert resets > time.time()
        line = f"Codex's 5-hour limit is used up · resets {agents.reset_words(resets)}"
        paused_as_by_stop(harness, runtime, worker, task, last, line)
        assert last["meta"]["full"].startswith("You've hit your usage limit.")
        # Kept for Settings, in Codex's name.
        assert agents.limit_line(agents.live_limit(harness.store, "codex"), name="codex") == line
    finally:
        await runtime.stop()


async def test_a_rate_limit_codex_gave_up_on_pauses_its_worker_and_is_not_retried(
    tmp_path, codex_installed
):
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        worker, task, last = await limited(harness, runtime, "codex", "Hit the rate limit")
        paused_as_by_stop(
            harness,
            runtime,
            worker,
            task,
            last,
            "Codex is refusing requests for a rate limit; it didn't say for how long",
        )
        assert harness.store.get(f"retries:{worker}") is None
        assert harness.store.get("agentlimit:codex") is None
    finally:
        await runtime.stop()


async def test_a_plans_limit_with_extra_usage_on_pauses_nothing_and_refuses_nothing(
    tmp_path, claude_on_path, monkeypatch
):
    resets = int(time.time()) + 5400
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets,
            "overageStatus": "allowed", "isUsingOverage": True}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        result = await spawn_on(harness, runtime, title="Fix it", agent="claude",
                                instructions="Report done: Fixed it.")  # fmt: skip
        worker, task = result["session_id"], result["task_id"]
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        assert runtime.tasks.get(task)["status"] == "review"
        assert harness.store.get(f"stopped:{task}") is None
        line = (await runtime.look_for_agent("claude"))["limit_line"]
        assert line == (
            "Your Claude plan's 5-hour limit is reached; workers go on with extra usage until it "
            f"resets at {agents.clock(resets)}."
        )
    finally:
        await runtime.stop()


def fake_claude_home() -> Path:
    """The stand-in Claude Code's own folder (FAKE_CLAUDE_HOME: limit.json, refused.json)."""
    return Path(os.environ["FAKE_CLAUDE_HOME"])


async def test_a_model_claude_refuses_for_usage_credits_holds_only_its_own_worker(
    tmp_path, claude_on_path, monkeypatch
):
    """The owner's report (0.1.79, 12-25): one worker's model was Fable, which needs usage
    credits their organization has turned off. Claude Code 2.1.335 refused its turns (a frame
    rejected with no rateLimitType, its reset the billing month's start, then a 429 typed
    model_requires_usage_credits); Chief of Staff said Claude's usage limit was used up until
    the month's start, held every Claude worker (those on its default model ran all along),
    refused the owner's own messages (Not sent) and paused that task until then. It is that
    model refused for that worker: nothing else waits; the worker waits for the owner, told
    plainly in Claude's words, with one click back to its default model; that model is marked
    in its menus (Settings' too: page QA's HC27-L1), and the Router can't pick it. 0.1.80 RC1's
    live lane (F1, F2): 2.1.335's stream
    carries no server body (no model name nor notice), only its result's words ("Fable 5.2
    requires usage credits. Switch to another model to continue."), and refused again by the
    same process, no frame: the card said "fable needs usage credits", never the raw alias now,
    and the owner's message refused again says so in the same words."""
    monkeypatch.setenv("FAKE_CLAUDE_CREDITS", "fable")
    monkeypatch.setenv("FAKE_CLAUDE_FRAMES", "2.1.335")
    monkeypatch.setattr(backend_claude, "LISTED", {})  # (Its models as this stand-in lists them.)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Other", agent="claude",
                              instructions="Report done: Other done.")  # fmt: skip
        other = made["session_id"]
        await until(lambda: harness.store.session(other)["status"] == "done", 30)
        made = await spawn_on(harness, runtime, title="Fix it", agent="claude", model="fable",
                              instructions="Report done: Fixed it.")  # fmt: skip
        worker, task = made["session_id"], made["task_id"]
        await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
        await until(lambda: harness.store.session(worker)["status"] == "idle")
        # Nothing else waits (0.1.79: "Claude's usage limit is used up · resets <the month's
        # start>" for every Claude worker): its other worker takes the owner's message at once.
        assert runtime.agent_block(harness.store.session(other)) == ""
        assert runtime.agent_status("claude")["status"] == agents.READY
        assert "limit_line" not in await runtime.look_for_agent("claude")
        await runtime.owner_send(other, "Report done: Other again.")
        await until(lambda: ("report", "Other again.") in harness.kinds(other), 30)
        # Its worker waits for the owner (no reset to wait for), told plainly, Claude's own name
        # for its model first; never "used up".
        line = (
            "Fable 5.2 requires usage credits, which your organization has turned off. Switch "
            "this worker back to its default model, or turn on usage credits."
        )
        notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
        assert notices[-1] == f"Paused: {line}"
        # The owner's own message goes, and refused again (no frame now), it says so alike.
        await runtime.owner_send(worker, "Report done: Fixed it now.")

        def paused() -> list[str]:
            return [text for kind, text in harness.kinds(worker) if text.startswith("Paused: ")]

        await until(lambda: len(paused()) == 2, 30)
        assert paused() == [f"Paused: {line}"] * 2
        assert harness.store.get(f"goonat:{task}") is None
        view = runtime.task_actions.view(runtime.tasks.get(task))
        assert view["paused"]["line"] == line and view["attention"] == "stopped"
        assert "used up" not in json.dumps(view)
        # Marked in its model menu; the Router can't pick it for a worker, nor finds it listed.
        listed = {model["id"]: model for model in await runtime.agent_models("claude")}
        assert listed["fable"].get("needs_credits") and not listed["sonnet"].get("needs_credits")
        # And in Settings' menus (New workers on Claude, each role's), as its look lists them:
        # page QA's HC27-L1, plain "Fable" there.
        look = await runtime.look_for_agent("claude")
        shown = {model["id"]: model for model in look["models"]}
        assert shown["fable"].get("needs_credits") and not shown["sonnet"].get("needs_credits")
        said = await call_tool(runtime, "list_sessions", harness.router_id)
        models = json.loads(said.text_result_for_llm)["agents"]["models"]
        assert models == {"claude": ["default", "sonnet", "haiku"]}, "no Fable"
        again = await spawn_on(harness, runtime, title="Again", agent="claude", model="fable",
                               instructions="Report done: Again.")  # fmt: skip
        assert again.result_type == "failure" and "needs usage credits" in again.error
        # One click: back to its default model, where it goes on.
        await runtime.task_actions.default_model(task)
        assert runtime.agent_choice(worker).get("model", "") == ""
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        working = {"working", "queued", "starting"}
        await until(lambda: harness.store.session(worker)["status"] not in working, 30)
        assert harness.store.get(f"stopped:{task}") is None, "not refused there"
        assert len(paused()) == 2
        # The owner choosing it again: tried again, no longer marked.
        await runtime.set_session_model(worker, "fable")
        listed = {model["id"]: model for model in await runtime.agent_models("claude")}
        assert not listed["fable"].get("needs_credits")
    finally:
        await runtime.stop()


async def test_a_worker_whose_own_default_needs_usage_credits_is_told_where_it_switches(
    tmp_path, claude_on_path, monkeypatch
):
    """Server QA's L-credits-default on 0.1.80 RC1: Settings' model for new Claude workers is
    Fable, which Claude refuses for usage credits. A new worker on it was paused, and its card
    said "Switch this worker back to its default model", which for that worker is Fable, while
    its one click went to Claude's own default. It names that model now, and goes on there."""
    monkeypatch.setenv("FAKE_CLAUDE_CREDITS", "fable")
    monkeypatch.setenv("FAKE_CLAUDE_DEFAULT", "claude-opus-5-5")
    monkeypatch.setattr(backend_claude, "LISTED", {})  # (Its models as this stand-in lists them.)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True, "model": "fable"}})
        made = await spawn_on(harness, runtime, title="Fix it", agent="claude",
                              instructions="Report done: Fixed it.")  # fmt: skip
        worker, task = made["session_id"], made["task_id"]
        await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
        await until(lambda: harness.store.session(worker)["status"] == "idle")
        paused = runtime.task_actions.view(runtime.tasks.get(task))["paused"]
        assert paused["default_name"] == "Opus 5.5 (Claude's default)"  # (Switch to <it>.)
        assert paused["line"] == (
            "Fable 5.2 requires usage credits, which your organization has turned off. Switch "
            "this worker to Opus 5.5 (Claude's default), or turn on usage credits."
        )
        await runtime.task_actions.default_model(task)
        assert runtime.agent_choice(worker).get("model") == "default"
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        working = {"working", "queued", "starting"}
        await until(lambda: harness.store.session(worker)["status"] not in working, 30)
        assert harness.store.get(f"stopped:{task}") is None, "not refused there"
    finally:
        await runtime.stop()


# A frame rejected naming no plan window, its plan's windows all allowing (the owner's report,
# 0.1.79, 12-25), its reset 6 days out.
def unnamed_refusal(now: int) -> dict:
    windows = {"five_hour": {"utilization": 0, "resetsAt": now + 3600, "status": "allowed"},
               "seven_day": {"utilization": 0.09, "resetsAt": now + 3 * 86400,
                             "status": "allowed"}}  # fmt: skip
    return {"status": "rejected", "resetsAt": now + 6 * 86400, "isUsingOverage": False,
            "overageStatus": "rejected", "overageDisabledReason": "org_level_disabled",
            "unifiedWindows": windows}  # fmt: skip


async def test_a_refusal_naming_no_plan_window_holds_nothing_and_says_so(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.79 took a frame rejected with no plan window, its reset 6 days out, for Claude's
    plan's limit: At its limit until then, every Claude worker held, the owner's own message
    Not sent, the task paused until then, nothing asked again. Now nothing else waits, the task
    tries again by itself in 5 minutes, the owner's own message goes at once, and Settings says
    what Claude said."""
    info = unnamed_refusal(int(time.time()))
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        began = time.time()
        worker, task, last = await limited(harness, runtime, "claude", "Hit the usage limit")
        assert runtime.agent_status("claude")["status"] == agents.READY, "not At its limit"
        assert runtime.agent_block(harness.store.session(worker)) == "", "nothing held"
        again = int(harness.store.get(f"goonat:{task}") or 0)
        assert began + 299 <= again <= time.time() + 301, "by itself in 5 minutes, not at its reset"
        line = (
            "Claude refused a request for a limit it didn't name · tries again "
            f"{agents.reset_words(again)}"
        )
        paused_as_by_stop(harness, runtime, worker, task, last, line)
        assert json.loads(harness.store.get("agentlimit:claude"))["resets_at"] == again
        assert (await runtime.look_for_agent("claude"))["limit_line"] == line
        # The owner's own message goes at once; refused, it says so (its wait as it was).
        await runtime.owner_send(worker, "Hit the usage limit again")
        refused_again = f"Paused: {line.replace('a request', 'a request again')}"
        await until(lambda: harness.kinds(worker)[-1] == ("notice", refused_again), 30)
        # Claude allows it now: it goes.
        (fake_claude_home() / "limit.json").write_text(json.dumps(info | {"status": "allowed"}))
        await runtime.owner_send(worker, "Report done: Carried on.")
        await until(lambda: ("report", "Carried on.") in harness.kinds(worker), 30)
    finally:
        await runtime.stop()


async def test_a_task_a_refusal_paused_tries_again_by_itself_and_goes_on_once_allowed(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.80: a task a refusal paused (no plan window) tries again by itself after its wait;
    refused again, it waits twice as long; a frame that allows, from any worker's stream, lets
    it go on at once."""
    info = unnamed_refusal(int(time.time()))
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    # A wait a slow runner arms well within (RC4's CI armed it after the pause showed).
    monkeypatch.setattr(backend_claude, "REFUSED_WAIT", 5.0, raising=False)
    # Its first try again is held past its wait till its first refusal is looked at (0.1.81 RC1's
    # CI: a slow runner's tried again, and was refused again, before then).
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 600)
    refused = fake_claude_home() / "refused.json"
    refused.parent.mkdir(parents=True, exist_ok=True)
    refused.write_text(json.dumps({"status": 429, "error": "rate_limit",
                                   "result": "API Error: Request rejected (429)"}))  # fmt: skip
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, _ = await limited(harness, runtime, "claude", "Report done: Fixed it.")
        # Its wait is armed just after the pause shows (RC4's CI, ubuntu 3.12: not yet, then).
        await until(lambda: harness.store.get(f"goonat:{task}"), 30)
        goes_on = int(harness.store.get(f"goonat:{task}"))
        assert goes_on <= time.time() + 30, "tries again by itself after its wait, not its reset"
        assert json.loads(harness.store.get("agentlimit:claude"))["tries"] == 1
        assert task in runtime.task_actions.going, "by itself"
        monkeypatch.setattr(backend_claude, "REFUSED_WAIT", 600.0, raising=False)
        monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
        runtime.task_actions.arm_go_on(task, goes_on)  # Its wait as it was, held no longer.

        def paused_twice() -> bool:
            notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
            return len([text for text in notices if text.startswith("Paused: ")]) >= 2

        await until(paused_twice, 30)
        await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
        kept = json.loads(harness.store.get("agentlimit:claude"))
        assert kept["tries"] == 2 and 1199 <= kept["resets_at"] - kept["at"] <= 1201
        await until(lambda: harness.store.get(f"goonat:{task}") == str(kept["resets_at"]), 30)
        notices = [text for kind, text in harness.kinds(worker) if kind == "notice"]
        assert notices[-1] == (
            "Paused: Claude refused a request again for a limit it didn't name · tries again "
            f"{agents.reset_words(kept['resets_at'])}"
        ), "said so"
        # Claude allows its requests again, as another worker's stream says: it goes on now.
        refused.unlink()
        allowed = info | {"status": "allowed"}
        (fake_claude_home() / "limit.json").write_text(json.dumps(allowed))
        runtime.agents["claude"].backend.limit_seen(allowed)
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
    finally:
        await runtime.stop()


@pytest.mark.parametrize("untyped", [False, True], ids=["typed", "untyped"])
async def test_a_refusal_said_again_with_no_frame_keeps_its_meaning(
    tmp_path, claude_on_path, monkeypatch, untyped
):
    """0.1.80 RC1's live lane (F2): Claude Code 2.1.335 sends a frame only when its process's
    status changes, so a worker refused again by the same process gets none. RC1 then said
    "Claude is refusing requests for a rate limit; it didn't say for how long" and stopped
    trying (4 runs of 6: another worker's request had said meanwhile that Claude allows them). A
    refusal with no new frame keeps that worker's last meaning, no plan window's, on its retry
    schedule: said by its error's own record (api_error_params.rate_limit_info), or (untyped:
    none) as its worker's last frame said it."""
    monkeypatch.setenv("FAKE_CLAUDE_FRAMES", "2.1.335")
    if untyped:
        monkeypatch.setenv("FAKE_CLAUDE_UNTYPED", "1")
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    info = unnamed_refusal(int(time.time()))
    home = fake_claude_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "limit.json").write_text(json.dumps(info))
    (home / "refused.json").write_text(json.dumps({"status": 429, "error": "rate_limit",
                                                   "result": "You've hit your limit"}))  # fmt: skip
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        worker, task, last = await limited(harness, runtime, "claude", "Report done: Fixed it.")
        again = int(harness.store.get(f"goonat:{task}") or 0)
        when = agents.reset_words(again)
        line = f"Claude refused a request for a limit it didn't name · tries again {when}"
        assert last["text"] == f"Paused: {line}"

        def paused() -> list[str]:
            return [text for _, text in harness.kinds(worker) if text.startswith("Paused: ")]

        # Another worker's request goes (its stream: Claude allows them): this one goes on at
        # once, and is refused again by its process, with no frame.
        runtime.agents["claude"].backend.limit_seen(info | {"status": "allowed"})
        await until(lambda: len(paused()) == 2, 30)
        await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
        assert paused()[-1] == (
            "Paused: Claude refused a request again for a limit it didn't name · tries again "
            f"{when}"
        ), "said so, its wait as it was"
        assert harness.store.get(f"goonat:{task}") == str(again)
        # The owner's own message, refused again by that process: alike.
        await runtime.owner_send(worker, "Report done: Carried on.")
        await until(lambda: len(paused()) == 3, 30)
        assert paused()[-1] == paused()[-2]
        assert harness.store.get(f"goonat:{task}") == str(again)
    finally:
        await runtime.stop()


async def test_a_plan_limit_said_before_its_turn_shows_goes_on_by_itself(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.80 RC1's live lane (F3; v0.1.79 alike): Claude Code 2.1.335 says a turn's first
    request's frame before it replays the turn's message, so a plan window's limit holds before
    the turn shows, and the worker is stopped then as one that may not run (stop_blocked):
    paused for that limit, but never to go on by itself, not at its reset, nor when a frame that
    allows clears the hold; the owner had to press Go on (they met a real 5-hour limit that
    day). Paused so, it goes on by itself as one refused then does; one the owner stopped stays
    stopped."""
    monkeypatch.setenv("FAKE_CLAUDE_FRAMES", "2.1.335")
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    resets = int(time.time()) + 3600
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    home = fake_claude_home()
    home.mkdir(parents=True, exist_ok=True)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Mine", agent="claude",
                              instructions="Report done: Mine done.")  # fmt: skip
        await until(lambda: harness.store.session(made["session_id"])["status"] == "done", 30)
        mine = made["task_id"]
        harness.store.set(f"stopped:{mine}", "you")  # (Stopped by the owner, as Stop leaves it.)
        runtime.tasks.move(mine, "waiting", progress="Stopped by you.")
        (home / "limit.json").write_text(json.dumps(info))
        _worker, task, last = await limited(harness, runtime, "claude", "Hit the usage limit")
        line = f"Claude's 5-hour limit is used up · resets {agents.reset_words(resets)}"
        assert last["text"] == f"Paused: {line}"
        assert harness.store.get(f"stopped:{task}") == agents.PLAN_STOP
        assert harness.store.get(f"goonat:{task}") == str(resets), "on by itself at its reset"
        # A frame that allows (another worker's request went): it goes on now.
        allowed = info | {"status": "allowed"}
        (home / "limit.json").write_text(json.dumps(allowed))
        runtime.agents["claude"].backend.limit_seen(allowed)
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        assert harness.store.get(f"stopped:{mine}") == "you", "the owner's stop stands"
        assert runtime.tasks.get(mine)["status"] == "waiting"
    finally:
        await runtime.stop()


def five_hour(resets: int, status: str = "rejected") -> dict:
    return {"status": status, "rateLimitType": "five_hour", "resetsAt": resets}


async def test_a_request_in_flight_as_another_sets_a_hold_is_judged_by_its_own_frame(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.80 RC2's live lane (F4, 3 runs of 3): worker A's request was in flight when worker B's
    was refused and Claude's 5-hour limit held. 2.1.335 replays an answered request's message
    and its reply before that request's frame (a refused one's frame comes first), so A's turn
    showed while the hold stood: A was stopped as one that may not run (Paused: Claude's 5-hour
    limit is used up), its answer dropped; 9-42 ms later its own frame, allowed, ended the hold,
    B went on at once, and A waited for the reset while Claude was Ready. A turn sent before the
    hold is judged by its own request: A's answer stands, it reports, unpaused."""
    monkeypatch.setenv("FAKE_CLAUDE_FRAMES", "2.1.335")
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    resets = int(time.time()) + 3600
    home = fake_claude_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "limit-sonnet.json").write_text(json.dumps(five_hour(resets, "allowed")))
    (home / "limit-haiku.json").write_text(json.dumps(five_hour(resets)))
    (home / "slow-sonnet").write_text("")  # (A's request in flight at its model.)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="In flight", agent="claude", model="sonnet",
                              instructions="Report done: In flight done.")  # fmt: skip
        flying, flying_task = made["session_id"], made["task_id"]
        await until(lambda: claude_process(runtime, flying).turn is not None, 30)
        # B's request refused: Claude's 5-hour limit holds, B paused for it.
        made = await spawn_on(harness, runtime, title="Fix it", agent="claude", model="haiku",
                              instructions="Hit the usage limit")  # fmt: skip
        task = made["task_id"]
        await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
        assert runtime.agent_status("claude")["status"] == agents.LIMITED
        # A's request answered: its replay and reply, then its own frame (allowed).
        (home / "limit-haiku.json").write_text(json.dumps(five_hour(resets, "allowed")))
        (home / "slow-sonnet").unlink()
        await until(lambda: runtime.agent_status("claude")["status"] == agents.READY, 30)
        working = {"working", "queued", "starting"}
        await until(lambda: harness.store.session(flying)["status"] not in working, 30)
        paused = [text for _, text in harness.kinds(flying) if text.startswith("Paused: ")]
        assert paused == [], "judged by its own request, not by the hold set after it was sent"
        assert ("report", "In flight done.") in harness.kinds(flying), "its answer stands"
        assert harness.store.get(f"stopped:{flying_task}") is None
        # B goes on at once (go_on_now), as before.
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
    finally:
        await runtime.stop()


async def test_a_limit_stop_that_ends_after_its_hold_did_goes_on_at_once(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.80 RC2's live lane (F4), the safety net: a worker stopped for Claude's 5-hour limit,
    whose stop finished after that hold had ended (a frame letting requests go, heard as it
    stopped), was set to go on at the reset only after what the hold paused went on (go_on_now):
    it waited for the reset, up to 5 hours, while Claude was Ready. Its stop over and the hold it
    was stopped for gone (limit_refusal), it goes on at once."""
    monkeypatch.setenv("FAKE_CLAUDE_FRAMES", "2.1.335")
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    resets = int(time.time()) + 3600
    home = fake_claude_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "slow-sonnet").write_text("")  # (Its request in flight at its model.)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Stopped", agent="claude", model="sonnet",
                              instructions="Report done: Stopped done.")  # fmt: skip
        worker, task = made["session_id"], made["task_id"]
        await until(lambda: claude_process(runtime, worker).turn is not None, 30)
        backend = runtime.agents["claude"].backend
        backend.limit_seen(five_hour(resets), "haiku")  # (Another worker's request refused.)
        why = runtime.agent_block(harness.store.session(worker))
        assert why.startswith("Claude's 5-hour limit is used up"), why
        stopping = runtime.workers.interrupt

        async def heard_as_it_stops(*args, **kwargs):
            backend.limit_seen(five_hour(resets, "allowed"), "haiku")  # (The hold ends.)
            await stopping(*args, **kwargs)

        monkeypatch.setattr(runtime.workers, "interrupt", heard_as_it_stops)
        await runtime.stop_blocked(worker, why)
        assert runtime.agent_status("claude")["status"] == agents.READY
        assert harness.store.get(f"stopped:{task}") == agents.PLAN_STOP
        (home / "slow-sonnet").unlink()
        # It goes on now, not at the reset an hour out.
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        assert harness.store.get(f"goonat:{task}") is None
    finally:
        await runtime.stop()


async def test_an_allowed_frame_lets_what_a_plan_limit_paused_go_on_at_once(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.80: a plan's limit holds work until its reset, as before; a frame that allows, from
    any worker's stream, clears it at once, and what it paused goes on then, as at its reset."""
    resets = int(time.time()) + 3600
    info = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": resets}
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        _worker, task, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        assert harness.store.get(f"goonat:{task}") == str(resets)
        assert runtime.agent_status("claude")["status"] == agents.LIMITED
        allowed = info | {"status": "allowed"}
        fake_claude_home().mkdir(parents=True, exist_ok=True)
        (fake_claude_home() / "limit.json").write_text(json.dumps(allowed))
        runtime.agents["claude"].backend.limit_seen(allowed)
        assert runtime.agent_status("claude")["status"] == agents.READY
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        assert harness.store.get(f"goonat:{task}") is None
    finally:
        await runtime.stop()


def claude_process(runtime, row_id: str):
    """A Claude worker's own process (what reads its stream), as its session has it."""
    session = runtime.states.handle(row_id)
    return session.worker if session else runtime.agents["claude"].backend.workers[row_id]


async def test_a_models_own_limit_holds_until_a_frame_says_that_model_runs(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.80: a frame that lets requests go clears only a hold it covers. While Opus's own
    weekly limit is used up, a Sonnet worker's request going through says nothing of it: what
    that limit paused stays paused, unasked again and saying nothing new (else each Sonnet frame
    sent it to be refused again). A frame of a request on Opus that goes through releases it, as
    at its reset; a shared window's hold ends on any such frame (above)."""
    monkeypatch.setenv("FAKE_CLAUDE_MODELS", "opus")
    monkeypatch.setattr(backend_claude, "LISTED", {})  # (Its models as this stand-in lists them.)
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0)
    now = int(time.time())
    resets = now + 3 * 86400
    windows = {
        "five_hour": {"utilization": 0.1, "resetsAt": now + 3600, "status": "allowed"},
        "seven_day": {"utilization": 0.3, "resetsAt": resets, "status": "allowed"},
    }
    allowed = {"status": "allowed", "rateLimitType": "five_hour", "resetsAt": now + 3600,
               "unifiedWindows": windows}  # fmt: skip
    opus_used_up = {"status": "rejected", "rateLimitType": "seven_day_opus", "resetsAt": resets}
    home = fake_claude_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "limit-sonnet.json").write_text(json.dumps(allowed))
    (home / "limit-opus.json").write_text(json.dumps(opus_used_up))
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="On Sonnet", agent="claude",
                              model="sonnet", instructions="Report done: Sonnet done.")  # fmt: skip
        await until(lambda: harness.store.session(made["session_id"])["status"] == "done", 30)
        sonnet = claude_process(runtime, made["session_id"])
        made = await spawn_on(harness, runtime, title="On Opus", agent="claude", model="opus",
                              instructions="Hit the usage limit")  # fmt: skip
        worker, task = made["session_id"], made["task_id"]
        await until(lambda: runtime.tasks.get(task)["status"] == "waiting", 30)
        await until(lambda: harness.store.session(worker)["status"] == "idle")
        assert harness.store.get(f"goonat:{task}") == str(resets)
        # Held: the Opus worker, not Claude as a whole (M-3: a model's own limit).
        opus_held = "Claude's weekly Opus limit is used up"
        assert runtime.agent_block(harness.store.session(worker)).startswith(opus_held)
        assert runtime.agent_status("claude")["status"] == agents.READY
        said = harness.kinds(worker)
        # The Sonnet worker's request went: Opus's own limit stands.
        sonnet.limit_heard(allowed)
        await asyncio.sleep(1)
        assert runtime.tasks.get(task)["status"] == "waiting", "not sent to be refused again"
        assert harness.kinds(worker) == said, "nothing sent, nothing new said"
        assert harness.store.get(f"goonat:{task}") == str(resets)
        assert runtime.agent_block(harness.store.session(worker)).startswith(opus_held)
        assert json.loads(harness.store.get("agentlimit:claude"))["window"] == "seven_day_opus"
        # A request on Opus went (its stream's frame): released, and the task goes on.
        (home / "limit-opus.json").write_text(json.dumps(allowed))
        claude_process(runtime, worker).limit_heard(allowed)
        assert runtime.agent_block(harness.store.session(worker)) == ""
        await until(lambda: runtime.tasks.get(task)["status"] != "waiting", 30)
        assert harness.store.get(f"goonat:{task}") is None
    finally:
        await runtime.stop()


async def test_a_models_own_limit_holds_only_the_workers_on_that_model(
    tmp_path, claude_on_path, monkeypatch
):
    """Server QA's M-3 on 0.1.80 RC1: while Opus's weekly limit was used up, every Claude worker
    waited until its reset, days out: the owner's message to a Sonnet worker wasn't delivered,
    and no new Sonnet worker started (on v0.1.79 a Sonnet frame released the hold by accident;
    2033048a rightly kept it). A model's own window holds only the workers on that model, those
    on Claude's default among them while it stands for that model; those on another, and new
    ones there, run. A shared window still holds them all."""
    monkeypatch.setenv("FAKE_CLAUDE_MODELS", "opus")
    monkeypatch.setenv("FAKE_CLAUDE_DEFAULT", "claude-opus-5-5")
    monkeypatch.setattr(backend_claude, "LISTED", {})  # (Its models as this stand-in lists them.)
    now = int(time.time())
    resets = now + 3 * 86400
    opus_used_up = {"status": "rejected", "rateLimitType": "seven_day_opus", "resetsAt": resets}
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="On Sonnet", agent="claude",
                              model="sonnet", instructions="Report done: Sonnet done.")  # fmt: skip
        sonnet = made["session_id"]
        await until(lambda: harness.store.session(sonnet)["status"] == "done", 30)
        backend = runtime.agents["claude"].backend
        backend.limit_seen(opus_used_up, "claude-opus-5-5")
        line = f"Claude's weekly Opus limit is used up · resets {agents.reset_words(resets)}"
        # Claude as a whole isn't held, nor its Sonnet worker: the owner's message goes.
        assert runtime.agent_status("claude")["status"] == agents.READY
        assert runtime.agent_block(harness.store.session(sonnet)) == ""
        await runtime.owner_send(sonnet, "Report done: Sonnet again.")
        await until(lambda: ("report", "Sonnet again.") in harness.kinds(sonnet), 30)
        # A new worker on Sonnet starts and runs.
        made = await spawn_on(harness, runtime, title="New Sonnet", agent="claude",
                              model="sonnet", instructions="Report done: New.")  # fmt: skip
        await until(lambda: ("report", "New.") in harness.kinds(made["session_id"]), 30)
        # One on Opus waits for its reset, and so does one on Claude's default (Opus 5.5 now).
        for model in ("opus", ""):
            held = await spawn_on(harness, runtime, title=f"On {model or 'the default'}",
                                  agent="claude", model=model,
                                  instructions="Report done: Held.")  # fmt: skip
            assert held.result_type == "failure" and line in held.error, (model, held)
        # A shared window's limit holds every worker.
        five_hour = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": now + 3600}
        backend.limit_seen(five_hour, "sonnet")
        assert runtime.agent_status("claude")["status"] == agents.LIMITED
        block = runtime.agent_block(harness.store.session(sonnet))
        assert block.startswith("Claude's 5-hour limit is used up"), block
    finally:
        await runtime.stop()


async def test_a_refusal_kept_by_0_1_79_holds_nothing_after_a_restart(tmp_path, claude_on_path):
    """0.1.79 kept the owner's refusal as Claude's plan's limit (rejected, no window, its reset
    6 days out), holding every Claude worker until then, also after a restart. Read now, it holds
    nothing."""
    harness = Harness(tmp_path / "data")
    kept = {"status": "rejected", "window": "", "resets_at": int(time.time()) + 6 * 86400,
            "at": time.time() - 60}  # fmt: skip
    harness.store.set("agentlimit:claude", json.dumps(kept))
    runtime = await harness.connect()
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        assert runtime.limit_held("claude") == ""
        assert runtime.agent_status("claude")["status"] == agents.READY
        made = await spawn_on(harness, runtime, title="Fix it", agent="claude",
                              instructions="Report done: Fixed it.")  # fmt: skip
        await until(lambda: harness.store.session(made["session_id"])["status"] == "done", 30)
    finally:
        await runtime.stop()


def test_a_codex_failure_is_a_limit_only_for_its_limits():
    from chiefofstaff.backend_codex import limit_failure

    windows = {
        "primary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 9},
        "secondary": {"usedPercent": 30, "windowDurationMins": 300, "resetsAt": 5},
    }
    plan = limit_failure({"codexErrorInfo": "usageLimitExceeded"}, windows)
    assert plan == {"status": "rejected", "label": "weekly limit", "resets_at": 9}
    assert limit_failure({"codexErrorInfo": "usageLimitExceeded"}, {}) == {
        "status": "rejected",
        "resets_at": 0,
    }
    too_many = {"codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}}
    assert limit_failure(too_many, {})["status"] == "limited"
    for other in ("serverOverloaded", "contextWindowExceeded", None,
                  {"httpConnectionFailed": {"httpStatusCode": 502}}):  # fmt: skip
        assert limit_failure({"codexErrorInfo": other}, windows) is None, other


async def test_each_plans_usage_is_in_its_row(tmp_path, codex_installed, claude_on_path):
    harness, runtime = await started(tmp_path)
    try:
        codex = await runtime.look_for_agent("codex")
        assert codex["usage"][0]["label"] == "5-hour limit" and codex["usage"][0]["used"] == 42
        harness.store.set(
            "agentlimit:claude",
            json.dumps({"status": "allowed_warning", "window": "seven_day", "used": 85,
                        "resets_at": int(time.time()) + 86400}),
        )  # fmt: skip
        claude = await runtime.look_for_agent("claude")
        assert [(u["label"], u["used"]) for u in claude["usage"]] == [("weekly limit", 85)]
        assert "limit_line" not in claude, "said once: its usage line says it"
        reached = {"status": "rejected", "window": "seven_day", "resets_at": int(time.time()) + 60}
        harness.store.set("agentlimit:claude", json.dumps(reached))
        claude = await runtime.look_for_agent("claude")
        assert claude["limit_line"].startswith("Claude's weekly limit is used up · resets "), (
            "no percent said: in words"
        )
        # Its meter as Usage says it: the reading before (QA's RC10-1: not its look's own).
        assert [(u["label"], u["used"]) for u in claude["usage"]] == [("weekly limit", 85)]
    finally:
        await runtime.stop()


async def test_a_workers_tokens_show_against_its_limit(tmp_path, claude_on_path):
    from test_claude_workers import claude_worker

    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        agents.configure(harness.store, "claude", limit=50000)
        view = runtime.view(harness.store.session(worker))
        assert view["token_limit"] == 50000 and view["tokens"] > 0
    finally:
        await runtime.stop()


async def test_a_question_open_when_its_work_continues_on_another_agent_moves_with_it(
    tmp_path, claude_on_path
):
    """QA 0.1.61 Q6: a worker's open question stayed with it when its work went on to another
    agent (Continue with…), and the owner's answer went to the closed worker. The question
    moves with the work: one item under Needs you, its answer to the worker doing it now."""
    from chiefofstaff.digest import needs

    asking = "Call the report tool with arguments " + json.dumps(
        {"status": "question", "summary": "Port 8080 or 9090?", "options": ["8080", "9090"]}
    )
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Ports", instructions=asking, agent="claude")
        worker = made["session_id"]
        await until(lambda: runtime.asks.session_questions(worker), 30)
        await until(lambda: harness.store.session(worker)["status"] != "working", 30)
        moved = await runtime.continue_on(worker, "copilot")
        await settle(runtime)
        now = moved["session_id"]
        assert not runtime.asks.session_questions(worker), "never answered to a closed worker"
        [question] = runtime.asks.session_questions(now)
        assert needs(runtime).count() == 1
        before = len(harness.session(now).sent)
        await runtime.task_actions.answer_question(question["id"], "9090")
        await settle(runtime)
        assert any("9090" in sent for sent in harness.session(now).sent[before:])
        assert not runtime.asks.session_questions(now) and needs(runtime).count() == 0
    finally:
        await runtime.stop()
