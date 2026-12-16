"""0.1.72, the owner's (“现在home 里面的chat box 最多只能放20k个 character”, very inflexible):
what they write may hold 200,000 characters (limits.MAX_OWNER_TEXT). Sent from their page, it
reaches its agent whole, to the character, also as the Router passes it on by its ref
({owner:<ref>}) instead of copying it; the Router itself reads only the start and the end of a
message past 20,000 characters (limits.ROUTER_WHOLE). An agent that can't take that much says
why where the owner looks, and nothing is cut."""

import asyncio
import json
import sys

import pytest
from conftest import FakeSession, Harness, call_tool, long_paste, owner_framed, router_excerpt
from copilot.tools import ToolInvocation
from test_agent_picker import given, logging_agents, started
from test_agent_picker import until as waited
from test_agents import saved, spawn_on
from test_asks import spawn
from test_progress import terminal_meta
from test_web import ORIGIN, app_client, sign_in

from chiefofstaff import envelope, tools, workers
from chiefofstaff.decisions import Decisions
from chiefofstaff.limits import HEURISTIC_ENDS, MAX_OWNER_TEXT, heuristic_view
from chiefofstaff.models import DraftDecision, Settings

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
    """Home's 200,000 characters reach the Router as their start and end, and each worker it
    hands them to by their ref (a new worker's task, a message to one at work) whole, framed as
    said, never retyped."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    router = runtime.router_id()
    long, later = long_paste(), long_paste(first=7000)
    told = sent(app_client, f"/api/sessions/{router}/messages", long)
    assert told["text"] == long
    read = app_client.fake.sessions[router].sent[-1]
    assert router_excerpt(long, told["meta"]["ref"]) in read and long not in read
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


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        (long_paste(20_000), ""),
        (long_paste(20_001), "16,001"),
        (("日志😀" * 6667)[:20_001], "16,001"),
        (long_paste(), "196,000"),
    ],
    ids=["20000", "20001", "multibyte-20001", "200000"],
)
def test_the_router_reads_a_long_message_as_its_start_and_end_and_hands_it_on_whole(
    app_client, text, hidden
):
    """L-2 (0.1.72's live Copilot lane): the Router read a 150,000-character paste whole, and
    each later turn of its paid for it again once Copilot's cache had expired (~34 credits a
    turn). It reads up to 20,000 characters of the owner's whole; past that, the first and last
    2,000, how many it is not shown, and the ref that hands the message on whole. Characters as
    the owner's limit counts them (Chinese, emoji); the owner's copy and the worker's are whole."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    router = runtime.router_id()
    told = sent(app_client, f"/api/sessions/{router}/messages", text)
    ref = told["meta"]["ref"]
    (stored,) = [m for m in runtime.store.messages(router) if m["id"] == told["id"]]
    assert told["text"] == stored["text"] == text, "the owner's copy, whole"
    read = app_client.fake.sessions[router].raw_sent[-1]  # (With its envelope's ref.)
    assert f'<message from="owner" type="message" ref="{ref}"' in read
    if not hidden:
        assert text in read and "not shown to you" not in read
    else:
        assert f"[… {hidden} characters in the middle not shown to you, kept whole" in read
        assert router_excerpt(text, ref) in read and text not in read
    worker = spawned(app_client, title="Read the paste", instructions=f"Read it: {{owner:{ref}}}")
    copilot = runtime.store.get(f"copilot:{worker}") or worker
    assert owner_framed(app_client.fake.sessions[copilot].sent[-1]) == [text], "byte-exact"


def test_the_router_reads_a_long_reason_for_a_cancel_as_its_start_and_end(app_client):
    """The owner's reason for cancelling a task is the Router's to read (its worker is told only
    to stop): past 20,000 characters, as a message of theirs, its start and its end."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    router = runtime.router_id()
    worker = spawned(app_client, title="Tidy the logs", instructions="Tidy the logs")
    task = runtime.tasks.for_session(worker)[-1]["id"]
    reason = long_paste(30_000)
    answer = app_client.post(f"/api/tasks/{task}/cancel", json={"text": reason}, headers=ORIGIN)
    assert answer.status_code == 200, answer.text[:300]
    (note,) = [
        prompt
        for message in runtime.store.messages(router)
        if 'type="cancelled"' in (prompt := message["meta"].get("prompt", ""))
    ]
    assert f"Reason: {router_excerpt(reason)}" in note and reason not in note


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
    assert sent(app_client, f"/api/sessions/{worker}/messages", later)["text"] == later
    # (Until it is given, not until the stand-in is given anything: its turn ended without
    # report(), so it is also asked once to report, which may come first on a slow machine,
    # RC3's CI on macOS.)
    until(app_client, lambda: any(later in words for words in given(tmp_path, agent)))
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


async def test_a_long_question_or_answer_between_sessions_says_how_much_more_it_had(harness):
    """0.1.72 RC1 QA, HX-4: what a session asks another (ask_session) or answers it
    (answer_session), the Router's answers too, keeps 4,000 characters; past them it was cut
    unsaid. Now it says how many more there were, where it is sent and where it shows."""
    runtime = await harness.connect()
    expert = await spawn(runtime, harness.router_id, "Billing research")
    asker = await spawn(runtime, harness.router_id, "Invoice bug")
    question = "Which table holds invoices? " + "q" * 4_972
    asked = await call_tool(runtime, "ask_session", asker, session_id=expert, question=question)
    question_id = asked.text_result_for_llm.split("(")[1].split(")")[0]
    assert f"{question[:4000]}\n[… 1,000 more characters]" in harness.session(expert).sent[-1]
    answer = "billing.invoices, " + "a" * 4_982
    await call_tool(runtime, "answer_session", expert, question_id=question_id, answer=answer)
    said = f"{answer[:4000]}\n[… 1,000 more characters]"
    assert said in harness.session(asker).sent[-1]
    shown = [
        m["text"]
        for m in harness.store.messages(asker)
        if m["kind"] == "inbound" and m["meta"].get("question_id") == question_id
    ]
    assert shown == [said]


async def test_a_long_message_to_a_session_continued_here_goes_to_it_whole(harness):
    """0.1.72 RC1 QA, HX-4: the Router's message for one of the owner's own sessions, written
    out (no {owner:<ref>}), waits on a card for their OK: past 4,000 characters, the card cut it
    unsaid, and so did what the session got. Its card says how many more there are, and the
    session gets it whole."""
    runtime = await harness.connect()
    harness.client.metas = [terminal_meta("old-1", "Old work", 1)]
    harness.client.sessions["old-1"] = FakeSession("old-1", {})
    text = "Rerun the old eval with these settings. " + "e" * 4_960
    await call_tool(runtime, "message_session", harness.router_id, session_id="old-1", text=text)
    [card] = [draft for draft in harness.store.drafts() if draft["kind"] == "adopt"]
    assert card["target"]["text"] == f"{text[:4000]}\n[… 1,000 more characters, sent whole]"
    await runtime.drafts.resolve(card["id"], DraftDecision(action="answer"))
    assert text in harness.session("old-1").sent[-1]


FILL = "the build log line is fine here\n"


def ends_apart(start_ends: str, end_starts: str, before: str = "", fill: str = FILL) -> str:
    """The most the owner may write, its start (the first 10,000 characters a guess reads, with
    `before` written first: what a message around it says) ending `start_ends` and its end (the
    last 10,000) starting `end_starts`: words 180,000 characters apart."""
    head = (fill * 400)[: HEURISTIC_ENDS - len(before) - len(start_ends)] + start_ends
    head += (fill * 2)[: len(before)]
    tail = end_starts + (fill * 400)[: HEURISTIC_ENDS - len(end_starts)]
    return head + (fill * 7000)[: MAX_OWNER_TEXT - 2 * HEURISTIC_ENDS] + tail


def test_no_guess_reads_a_phrase_across_a_long_texts_start_and_end():
    """0.1.72 RC4 QA, R4-4: a guess from a text over 20,000 characters reads its first and last
    10,000 (heuristic_view), and read them as one: "gh pr" ending the start and "merge" starting
    the end, 180,000 characters apart, were "gh pr merge", and a "Do not" ending the start hid a
    "gh pr merge" starting the end. No rule reads a phrase across them now (HEURISTIC_SEAM, and
    each end on its own for rules that read past any mark: words in a row, a phrase with any
    words between, what comes before a match, a code block); what one end says, it reads."""
    assert tools.risky(ends_apart("Notes about gh repo", " delete rules below.")) is None
    found = tools.risky(ends_apart("Do not", " gh repo delete acme/scratch now."))
    assert found.group(0) == "gh repo delete"
    message = "alpha bravo charlie delta echo"
    assert not tools.quotes(ends_apart("Words: alpha bravo", " charlie delta echo."), message)
    assert tools.quotes(ends_apart("Words:", " alpha bravo charlie delta echo."), message)
    assert not workers.says_it_waits(ends_apart("The build runs once", " it is green."))
    assert workers.says_it_waits(ends_apart("The build runs", " once it is green."))
    options = {"options": [{"choice": "Use 8080"}, {"choice": "Use 9090"}]}
    assert Decisions.named(options, ends_apart("Then we could use", " 8080 later.")) == ""
    assert Decisions.named(options, ends_apart("Then we", " use 8080 later.")) == "Use 8080"
    assert not tools.OWNER_ANSWER.search(heuristic_view(ends_apart("the owner", " said yes.")))
    # A code block the start opens is not closed by the end's.
    chinese, digits = "这个日志里有错误，帮我看看哪里出了问题。" * 40, "1 2 3 4 5 6 7 8 9\n"  # noqa: RUF001
    said = ends_apart("Please look: ```", chinese + "```", fill=digits)
    assert envelope.language(said) == "Chinese"


async def test_a_long_messages_ends_read_apart_hand_it_on_or_refuse_it_as_they_say(
    tmp_path, git_repo
):
    """RC4 QA, R4-4, as the Router hands on the owner's 200,000 characters by its ref: a start
    that ends "Notes about gh pr" and an end that starts "merge queue settings" ask no merge
    (RC4 refused its worker: "workers never do this"); a start that ends "Do not" says nothing
    of the "gh pr merge #12 now" its end starts with (RC4 started that worker). Since Dec 15 a
    merge is ordinary work: a repository's deletion is read so instead."""
    harness = Harness(tmp_path / "data", Settings(projects=[str(git_repo)]))
    runtime = await harness.connect()
    router = harness.router_id
    said = "Read these notes and list what to change: "
    for words, refused in (
        (ends_apart("Notes about gh repo", " delete rules below.", before=said), False),
        (
            ends_apart("Do not", " gh repo delete acme/scratch now, then tell me.", before=said),
            True,
        ),
    ):
        await runtime.owner_send(router, words)
        owners = [m for m in harness.store.messages(router) if m["kind"] == "owner"]
        told = await call_tool(
            runtime, "spawn_worker", router, title="Read the notes · repo", why_new="t",
            instructions=f"{said}{{owner:{owners[-1]['meta']['ref']}}}", project=str(git_repo),
        )  # fmt: skip
        assert (told.result_type == "failure") is refused, told.error
        assert not refused or "('gh repo delete')" in told.error
