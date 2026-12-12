"""0.1.72, the owner's (“现在home 里面的chat box 最多只能放20k个 character”, very inflexible):
what they write may hold 200,000 characters (limits.MAX_OWNER_TEXT). Sent from their page, it
reaches its agent whole, to the character, also as the Router passes it on by its ref
({owner:<ref>}) instead of copying it; an agent that can't take that much says why where the
owner looks, and nothing is cut."""

import asyncio
import json
import sys

import pytest
from conftest import call_tool, long_paste, owner_framed
from copilot.tools import ToolInvocation
from test_agent_picker import given, logging_agents, started
from test_agent_picker import until as waited
from test_agents import saved, spawn_on
from test_web import ORIGIN, app_client, sign_in

__all__ = ["app_client"]  # (The fixture, for these tests.)


def until(http, done, seconds: float = 30.0):
    """Waits, the app's loop running, until `done()` holds."""
    for _ in range(int(seconds / 0.05)):
        if done():
            return
        http.portal.call(lambda: asyncio.sleep(0.05))
    assert done()


def sent(http, path: str, text: str, **more) -> dict:
    """The owner's send from their page."""
    answer = http.post(path, json={"text": text, **more}, headers=ORIGIN)
    assert answer.status_code == 200, (answer.status_code, answer.text[:300])
    return answer.json()


def spawned(http, **arguments) -> str:
    """The Router's spawn_worker as it has it now (with `agent` while another agent is on)."""
    runtime = http.app.state.runtime
    router = runtime.store.session(runtime.router_id())
    tool = next(t for t in runtime.options(router)["tools"] if t.name == "spawn_worker")
    invocation = ToolInvocation(
        session_id=router["id"],
        tool_call_id="t1",
        tool_name="spawn_worker",
        arguments={"why_new": "t", **arguments},
    )
    result = http.portal.call(lambda: tool.handler(invocation))
    assert result.result_type != "failure", result.error
    return json.loads(result.text_result_for_llm)["session_id"]


def test_home_passes_a_long_paste_to_its_workers_by_its_ref_whole(app_client):
    """Home's 200,000 characters reach the Router, and each worker it hands them to by their ref
    (a new worker's task, a message to one at work), framed as said, never retyped."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    router = runtime.router_id()
    long, later = long_paste(), long_paste(first=7000)
    told = sent(app_client, f"/api/sessions/{router}/messages", long)
    assert told["text"] == long and long in app_client.fake.sessions[router].sent[-1]
    ref = f"{{owner:{told['meta']['ref']}}}"
    worker = spawned(app_client, title="Find the failing step", instructions=f"Find it: {ref}")
    copilot = runtime.store.get(f"copilot:{worker}") or worker
    assert owner_framed(app_client.fake.sessions[copilot].sent[-1]) == [long]
    again = sent(app_client, f"/api/sessions/{router}/messages", later)
    ref = f"{{owner:{again['meta']['ref']}}}"
    app_client.portal.call(
        lambda: call_tool(runtime, "message_session", router, session_id=worker, text=ref)
    )
    assert owner_framed(app_client.fake.sessions[copilot].sent[-1]) == [later]


@pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")
@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_a_long_message_reaches_another_agents_worker_whole(
    tmp_path, codex_installed, claude_on_path, monkeypatch, agent, app_client
):
    """On Codex and Claude, as on Copilot: passed on by the Router, and in the worker's chat."""
    logging_agents(tmp_path, monkeypatch)
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    app_client.portal.call(lambda: saved(runtime, {agent: {"enabled": True}}))
    long, later = long_paste(), long_paste(first=9000)
    told = sent(app_client, f"/api/sessions/{runtime.router_id()}/messages", long, agent=agent)
    worker = spawned(app_client, title="Find the failing step", agent=agent,
                     instructions=f"{{owner:{told['meta']['ref']}}}")  # fmt: skip
    until(app_client, lambda: any(owner_framed(words) for words in given(tmp_path, agent)))
    framed = [found for words in given(tmp_path, agent) if (found := owner_framed(words))]
    assert framed == [[long]]
    until(app_client, lambda: runtime.store.session(worker)["status"] not in {"working", "queued"})
    before = len(given(tmp_path, agent))
    assert sent(app_client, f"/api/sessions/{worker}/messages", later)["text"] == later
    until(app_client, lambda: len(given(tmp_path, agent)) > before)
    assert sum(later in words for words in given(tmp_path, agent)) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")
async def test_a_long_paste_for_a_signed_out_agents_worker_goes_on_whole_on_copilot(
    tmp_path, codex_installed, monkeypatch
):
    """The Router passes the owner's long paste (by its ref) to their Codex worker while Codex
    is signed out: Continue with Copilot on its card gives the new worker the paste whole, as
    the owner's (0.1.71 gave it the first 3,000 characters of what the Router wrote, unsaid)."""
    harness, runtime = await started(tmp_path)
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        made = await spawn_on(harness, runtime, title="Read the logs", agent="codex",
                              instructions="Report done: Ready.")  # fmt: skip
        worker = made["session_id"]
        await waited(lambda: harness.store.session(worker)["status"] == "done", 30)
        long = long_paste(150_000)
        told = await runtime.owner_send(harness.router_id, long)
        monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
        await runtime.disconnect_agent("codex")
        refused = await call_tool(
            runtime, "message_session", harness.router_id, session_id=worker,
            text=f"Find the failing step in it: {{owner:{told['meta']['ref']}}}", task="new",
            title="Find the failing step", why_new="Another deliverable.",
        )  # fmt: skip
        assert refused.error.startswith("Not sent: Codex is not signed in"), refused
        (card,) = [
            m for m in harness.store.messages(harness.router_id) if m["meta"].get("agent_refused")
        ]
        new = (await runtime.answer_refusal(card["meta"]["agent_refused"], "copilot"))["session_id"]
        (first,) = [m for m in harness.store.messages(new) if m["kind"] == "router"]
        assert "did not reach it" in first["text"] and owner_framed(first["text"]) == [long]

        def prompts() -> list[str]:
            copilot = harness.client.sessions.get(harness.store.get(f"copilot:{new}") or new)
            return copilot.sent if copilot else []

        await waited(prompts, 30)
        assert [framed for prompt in prompts() if (framed := owner_framed(prompt))] == [[long]]
    finally:
        await runtime.stop()


# What Copilot says of a prompt its model's context can't hold (CAPI's 400), as the session's
# error.
COPILOT_TOO_LONG = "CAPIError: 400 prompt token count of 61234 exceeds the limit of 32000"


def test_copilot_refusing_a_long_message_says_why_where_it_was_sent(app_client):
    """Home's Router, or a worker, whose model can't take it: the agent's words, plainly, in that
    chat; the owner's message stays there whole."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    router = runtime.router_id()
    worker = spawned(app_client, title="Find the failing step", instructions="Report done.")
    for session_id, text in ((router, long_paste()), (worker, long_paste(first=4000))):
        assert sent(app_client, f"/api/sessions/{session_id}/messages", text)["text"] == text
        copilot = runtime.store.get(f"copilot:{session_id}") or session_id
        app_client.fake.sessions[copilot].emit("session.error", message=COPILOT_TOO_LONG)

        def said(session_id=session_id) -> list[dict]:
            return runtime.store.messages(session_id)

        until(app_client, lambda: said()[-1]["kind"] == "error")
        assert said()[-1]["text"] == COPILOT_TOO_LONG
        assert [m["text"] for m in said() if m["kind"] == "owner"][-1] == text


@pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")
def test_codex_refusing_a_long_message_says_why_and_gives_it_back(
    tmp_path, codex_installed, monkeypatch, app_client
):
    """Codex refuses a turn longer than it takes (its 1,048,576 characters; 150,000 here): the
    send says Codex's words (the page gives the words back to the box), and so does its chat."""
    monkeypatch.setenv("FAKE_CODEX_MAX_INPUT", "150000")
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    app_client.portal.call(lambda: saved(runtime, {"codex": {"enabled": True}}))
    sent(app_client, f"/api/sessions/{runtime.router_id()}/messages", "Fix it", agent="codex")
    worker = spawned(app_client, title="Fix it", agent="codex", instructions="Report done: Fixed.")
    until(app_client, lambda: runtime.store.session(worker)["status"] == "done")
    answer = app_client.post(f"/api/sessions/{worker}/messages", json={"text": long_paste()},
                             headers=ORIGIN)  # fmt: skip
    refused = "Input exceeds the maximum length of 150000 characters."
    assert answer.status_code == 409 and refused in answer.json()["detail"], answer.json()
    assert refused in runtime.store.messages(worker)[-1]["text"]


@pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")
def test_claude_refusing_a_long_message_says_why_in_its_chat(
    tmp_path, claude_on_path, monkeypatch, app_client
):
    """Claude's “Prompt is too long” (its API's refusal of a request its model's context can't
    hold) is the worker's line, plainly; the owner's message stays there whole."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    app_client.portal.call(lambda: saved(runtime, {"claude": {"enabled": True}}))
    sent(app_client, f"/api/sessions/{runtime.router_id()}/messages", "Fix it", agent="claude")
    worker = spawned(app_client, title="Fix it", agent="claude", instructions="Report done: Fixed.")
    until(app_client, lambda: runtime.store.session(worker)["status"] == "done")
    refused = {"status": 400, "error": "invalid_request", "result": "Prompt is too long"}
    (tmp_path / "fake-claude" / "home" / "refused.json").write_text(json.dumps(refused))
    text = long_paste()
    assert sent(app_client, f"/api/sessions/{worker}/messages", text)["text"] == text
    until(app_client, lambda: runtime.store.messages(worker)[-1]["kind"] == "error")
    assert runtime.store.messages(worker)[-1]["text"] == "Prompt is too long"
    assert [m["text"] for m in runtime.store.messages(worker) if m["kind"] == "owner"][-1] == text
