import asyncio
import json
import time

import pytest
from conftest import Harness, call_tool, env, settle

from chiefofstaff import asks
from chiefofstaff.asks import form_values
from chiefofstaff.digest import needs_you
from chiefofstaff.models import DraftDecision, Settings
from chiefofstaff.store import Store


async def spawn(runtime, router, title, **extra):
    result = await call_tool(
        runtime, "spawn_worker", router, title=title, instructions=title, why_new="test", **extra
    )
    return json.loads(result.text_result_for_llm)["session_id"]


async def pending(harness, kind):
    for _ in range(20):
        await asyncio.sleep(0)
        drafts = [d for d in harness.store.drafts() if d["kind"] == kind]
        if drafts:
            return drafts[-1]
    raise AssertionError(f"no pending {kind}")


async def test_a_worker_asks_the_owner_and_waits_for_the_answer(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Pick a color")
    request = {"question": "Red or blue?", "choices": ["red", "blue"], "allowFreeform": True}
    answer = asyncio.create_task(runtime.asks.on_user_input(request, {"sessionId": worker}))
    draft = await pending(harness, "question")
    assert draft["target"]["choices"] == ["red", "blue"] and draft["session_id"] == worker
    assert runtime.view(harness.store.session(worker))["status"] == "waiting"
    assert harness.store.messages(worker)[-1]["meta"]["label"] == "Question"

    with pytest.raises(ValueError, match="Write an answer"):
        await runtime.drafts.resolve(draft["id"], DraftDecision(action="answer", text=" "))
    await runtime.drafts.resolve(draft["id"], DraftDecision(action="answer", text="blue"))
    assert await answer == {"answer": "blue", "wasFreeform": False}
    assert runtime.view(harness.store.session(worker))["status"] == "working"
    assert harness.store.draft(draft["id"])["status"] == "answered"


async def test_forms_and_links_from_mcp_tools(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "File a ticket")
    schema = {
        "type": "object",
        "properties": {"key": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["key"],
    }
    context = {
        "session_id": worker,
        "message": "Which project?",
        "requestedSchema": schema,
        "mode": "form",
        "elicitationSource": "jira",
    }
    form = asyncio.create_task(runtime.asks.on_elicitation(context))
    draft = await pending(harness, "form")
    assert draft["text"] == "jira: Which project?"
    with pytest.raises(ValueError, match="key is required"):
        await runtime.drafts.resolve(draft["id"], DraftDecision(action="answer", content={}))
    decision = DraftDecision(action="answer", content={"key": "ABC", "count": "3"})
    await runtime.drafts.resolve(draft["id"], decision)
    assert await form == {"action": "accept", "content": {"key": "ABC", "count": 3}}
    assert harness.store.draft(draft["id"])["outcome"] == "Submitted", "values stay private"

    bad = {"session_id": worker, "message": "Go", "mode": "url", "url": "javascript:alert(1)"}
    assert await runtime.asks.on_elicitation(bad) == {"action": "decline"}
    link = {**bad, "url": "https://example.com/consent"}
    opened = asyncio.create_task(runtime.asks.on_elicitation(link))
    draft = await pending(harness, "link")
    await runtime.drafts.resolve(draft["id"], DraftDecision(action="reject"))
    assert await opened == {"action": "decline"}


async def test_mcp_sign_in_asks_once_and_closes_by_itself(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Read the launch doc")
    session = harness.session(worker)
    request = {"requestId": "r1", "serverName": "docs", "serverUrl": "https://docs.example.com"}
    signing = asyncio.create_task(runtime.asks.on_mcp_auth(request, {"sessionId": worker}))
    draft = await pending(harness, "signin")
    assert draft["target"] == {"server": "docs", "url": session.login_url}
    assert session.sent[-1].startswith(env("system", "system", "docs needs sign-in")[:-11])
    assert session.modes[-1] == "immediate", "a working worker hears it in its current turn"
    session.emit("session.mcp_server_tools_loaded", server_name="docs", tool_count=1)
    assert await signing == {"kind": "cancelled"}
    await settle(runtime)
    assert harness.store.draft(draft["id"])["status"] == "answered"
    assert session.sent[-1] == env(
        "system", "system", "You are signed in to docs; its tools are available now."
    )

    session.login_url = ""  # Copilot kept the credentials: nothing to ask.
    assert await runtime.asks.on_mcp_auth(request, {"sessionId": worker}) == {"kind": "cancelled"}
    assert not [d for d in harness.store.drafts() if d["kind"] == "signin"]
    router = harness.session(harness.router_id)
    assert await runtime.asks.on_mcp_auth(request, {"sessionId": harness.router_id})
    assert router.logins == [], "only workers sign in"


async def test_requests_do_not_survive_a_restart(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Ask")
    asking = asyncio.create_task(
        runtime.asks.on_user_input({"question": "Ok?"}, {"sessionId": worker})
    )
    draft = await pending(harness, "question")
    runtime.asks.requests.clear()  # As after a restart: nobody waits for this answer any more.
    runtime.asks.expire_requests()
    assert harness.store.draft(draft["id"])["status"] == "expired"
    with pytest.raises(ValueError, match="already handled"):
        await runtime.drafts.resolve(draft["id"], DraftDecision(action="answer", text="yes"))
    asking.cancel()


async def test_a_watch_card_lost_at_a_restart_is_told_and_a_watch_is_added_once(harness):
    """Bug bash 4 (R9): the Router's proposed watch expired at a restart and it never heard;
    the same watch confirmed twice was added twice."""
    runtime = await harness.connect()
    router = harness.router_id
    what = "Deploy questions in #deploys"
    await call_tool(runtime, "add_watch", router, what=what)
    again = await call_tool(runtime, "add_watch", router, what=what.upper())
    assert "proposed this watch already" in again.text_result_for_llm
    [card] = [d for d in harness.store.drafts() if d["kind"] == "form"]
    runtime.asks.expire_requests()  # As at a restart.
    assert harness.store.draft(card["id"])["status"] == "expired"
    [told] = [m for m in harness.store.messages(router)
              if "expired unanswered" in m["meta"].get("prompt", "")]  # fmt: skip
    assert told["meta"]["deferred"] and what in told["meta"]["prompt"]

    accepted = {"action": "accept", "content": {"what": what, "how": ""}}
    await runtime.toolset.watch_answered(router, accepted)
    await runtime.toolset.watch_answered(router, accepted)
    assert [watch.what for watch in harness.store.settings().watches] == [what]


async def test_environment_notes_are_shared(harness):
    runtime = await harness.connect()
    router = harness.router_id
    setup = await spawn(runtime, router, "Set up docs access")
    note = "company MCP server 'docs' (read_doc); signed in via its card on Nov 1"
    await call_tool(runtime, "record_setup", setup, topic="Google Docs", note=note)
    assert runtime.asks.setup_notes()["Google Docs"]["note"] == note
    assert harness.store.messages(router)[-1]["text"].startswith("Environment note “Google Docs”")
    later = await spawn(runtime, router, "Summarize the plan")
    prompt = harness.session(later).options["system_message"]["content"]
    assert "<environment_notes>" in prompt and f"- Google Docs: {note}" in prompt

    reader = await spawn(runtime, router, "Answer Alice", slack=True)
    harness.store.execute("UPDATE sessions SET slack=1 WHERE id=?", (reader,))
    refused = await call_tool(runtime, "record_setup", reader, topic="x", note="y")
    assert "cannot record" in refused.text_result_for_llm
    shown = f"Google Docs: {note}"
    await call_tool(runtime, "record_setup", setup, topic="Figma", note="desktop app only")
    await runtime.asks.edit_setup_notes(
        "Google Docs: use the docs MCP\nnot a note\nJira: via jira CLI", shown
    )
    notes = runtime.asks.setup_notes()
    assert notes["Google Docs"]["note"] == "use the docs MCP" and notes["Jira"]["by"] == "owner"
    assert "Figma" in notes, "a note recorded while the owner edited is kept"
    await runtime.asks.edit_setup_notes(
        "Jira: via jira CLI", "Google Docs: use the docs MCP\nJira: via jira CLI"
    )
    assert sorted(runtime.asks.setup_notes()) == ["Figma", "Jira"]


async def test_sessions_ask_each_other(harness):
    runtime = await harness.connect()
    router = harness.router_id
    expert = await spawn(runtime, router, "Billing research")
    asker = await spawn(runtime, router, "Invoice bug")
    found = json.loads(
        (await call_tool(runtime, "find_sessions", asker, query="billing")).text_result_for_llm
    )
    assert [m["session_id"] for m in found["matches"]] == [expert]
    assert found["router_id"] == router

    result = await call_tool(
        runtime, "ask_session", asker, session_id=expert, question="Which table holds invoices?"
    )
    question_id = result.text_result_for_llm.split("(")[1].split(")")[0]
    assert harness.session(expert).sent[-1] == env(
        f"worker:{asker[:8]}",
        "question",
        "Which table holds invoices?",
        question=question_id,
        title="Invoice bug",
    )
    assert harness.store.messages(asker)[-1]["kind"] == "ask"
    wrong = await call_tool(runtime, "answer_session", asker, question_id=question_id, answer="x")
    assert "No such question" in wrong.text_result_for_llm
    await call_tool(
        runtime, "answer_session", expert, question_id=question_id, answer="billing.inv"
    )
    assert harness.session(asker).sent[-1] == env(
        f"worker:{expert[:8]}",
        "answer",
        "billing.inv",
        question=question_id,
        title="Billing research",
    )
    again = await call_tool(runtime, "answer_session", expert, question_id=question_id, answer="y")
    assert "already" in again.text_result_for_llm

    await call_tool(runtime, "ask_session", asker, session_id=router, question="Who owns billing?")
    sent = harness.session(router).sent[-1]
    # Who of the two workers asked and answered whom rides along with the Router's next turn,
    # not their words (E129: a team-digest; Home has a line each).
    assert sent.startswith('<message from="system" type="team-digest">')
    assert "1 answered, 1 asked." in sent
    assert "Which table holds invoices?" not in sent and "billing.inv" not in sent
    assert f'<message from="worker:{asker[:8]}" type="question"' in sent
    lines = [m["text"] for m in harness.store.messages(router) if m["kind"] == "peer"]
    assert lines == [
        "“Invoice bug” asked “Billing research”: Which table holds invoices?",
        "“Billing research” answered “Invoice bug”: billing.inv",
    ]
    reader = await spawn(runtime, router, "Slack reader", slack=True)
    harness.store.execute("UPDATE sessions SET slack=1 WHERE id=?", (reader,))
    refused = await call_tool(runtime, "ask_session", asker, session_id=reader, question="?")
    assert "Slack access differs" in refused.text_result_for_llm


async def test_messages_during_a_card_do_not_leave_the_worker_waiting(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Deploy")
    session = harness.session(worker)
    session.emit("session.idle")
    await settle(runtime)
    asking = asyncio.create_task(
        runtime.asks.on_user_input({"question": "Ship?"}, {"sessionId": worker})
    )
    draft = await pending(harness, "question")
    sent = len(session.sent)
    # Written in its chat while it waits on the card: that answers the card (as a message, it
    # would wait unread until the card timed out).
    message = await runtime.owner_send(worker, "Yes, and also update the changelog")
    assert message["meta"]["answered"] == draft["id"] and len(session.sent) == sent
    assert (await asking)["answer"] == "Yes, and also update the changelog"
    assert harness.store.draft(draft["id"])["status"] != "pending"
    session.emit("session.idle")
    await settle(runtime)
    assert runtime.view(harness.store.session(worker))["status"] != "waiting"
    assert await runtime.watchdog.check() is not None


async def test_a_worker_resumed_during_startup_can_sign_in(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Read the launch doc")
    runtime.status["state"] = "starting"  # Workers resume before the runtime is ready.
    request = {"requestId": "r1", "serverName": "docs", "serverUrl": "https://docs.example.com"}
    signing = asyncio.create_task(runtime.asks.on_mcp_auth(request, {"sessionId": worker}))
    draft = await pending(harness, "signin")
    assert draft["target"]["url"] == harness.session(worker).login_url
    signing.cancel()


async def test_closing_a_worker_ends_its_cards_and_frees_the_sign_in(harness):
    runtime = await harness.connect()
    first = await spawn(runtime, harness.router_id, "Read docs one")
    second = await spawn(runtime, harness.router_id, "Read docs two")
    request = {"requestId": "r", "serverName": "docs", "serverUrl": "https://docs.example.com"}
    one = asyncio.create_task(runtime.asks.on_mcp_auth(request, {"sessionId": first}))
    card = await pending(harness, "signin")
    two = asyncio.create_task(runtime.asks.on_mcp_auth(request, {"sessionId": second}))
    await asyncio.sleep(0)
    assert harness.session(second).logins == [], "one card per server"
    await runtime.workers.close(first)
    assert await one == {"kind": "cancelled"}
    assert harness.store.draft(card["id"])["status"] == "expired"
    card = await pending(harness, "signin")
    assert card["session_id"] == second, "closing is not 'not now': the next session asks"
    await runtime.drafts.resolve(card["id"], DraftDecision(action="answer"))
    assert await two == {"kind": "cancelled"}
    await settle(runtime)
    assert "You are signed in to docs" in harness.session(second).sent[-1]

    third = await spawn(runtime, harness.router_id, "Read docs three")
    asking = asyncio.create_task(runtime.asks.on_mcp_auth(request, {"sessionId": third}))
    card = await pending(harness, "signin")
    await runtime.drafts.resolve(card["id"], DraftDecision(action="reject"))
    assert await asking == {"kind": "cancelled"}
    fourth = await spawn(runtime, harness.router_id, "Read docs four")
    assert await runtime.asks.on_mcp_auth(request, {"sessionId": fourth}) == {"kind": "cancelled"}
    assert harness.session(fourth).logins == [], "after 'not now', others do not ask for a while"


async def test_a_failed_question_does_not_use_up_a_slot(harness, tmp_path):
    runtime = await harness.connect()
    asker = await spawn(runtime, harness.router_id, "Invoice bug")
    gone = await spawn(runtime, harness.router_id, "Old research")
    await runtime.workers.close(gone)
    harness.store.update_session(gone, cwd=str(tmp_path / "deleted"))
    for _ in range(6):
        failed = await call_tool(runtime, "ask_session", asker, session_id=gone, question="?")
        assert "directory is gone" in failed.text_result_for_llm
    assert runtime.asks.open_questions(asker) == []
    assert not harness.store.all("SELECT key FROM kv WHERE key LIKE 'question:%'")


async def test_a_broken_scratch_folder_is_refused_and_does_not_break_the_router(harness, tmp_path):
    runtime = await harness.connect()
    file = tmp_path / "a-file"
    file.write_text("x")
    with pytest.raises(ValueError, match="cannot be used"):
        runtime.workspaces.check_scratch(Settings(scratch_directory=str(file)))
    harness.store.save_settings(Settings(scratch_directory=str(file / "inside")))
    await runtime.owner_send(harness.router_id, "What is running?")
    refused = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Research", instructions="r"
    )
    assert "Fix the workspaces folder in Settings" in refused.text_result_for_llm


def test_form_choices_and_lists():
    schema = {
        "properties": {
            "tags": {
                "type": "array",
                "items": {"anyOf": [{"const": "a", "title": "A"}, {"const": "b", "title": "B"}]},
            },
            "size": {"type": "string", "oneOf": [{"const": "s"}, {"const": "m"}]},
        }
    }
    assert form_values(schema, {"tags": "a", "size": "m"}) == {"tags": ["a"], "size": "m"}
    with pytest.raises(ValueError, match="must be one of"):
        form_values(schema, {"tags": ["a", "z"]})


async def test_questions_expire_or_end_with_their_session(harness):
    runtime = await harness.connect()
    router = harness.router_id
    asker = await spawn(runtime, router, "Invoice bug")
    billing = await spawn(runtime, router, "Billing research")
    audit = await spawn(runtime, router, "Audit research")

    async def ask(target, text):
        result = await call_tool(runtime, "ask_session", asker, session_id=target, question=text)
        return result.text_result_for_llm.split("(")[1].split(")")[0]

    first = await ask(billing, "Which table?")
    second = await ask(audit, "Which log?")
    assert [q["id"] for q in runtime.asks.open_questions(asker)] == [first, second]
    await runtime.workers.close(billing)
    assert runtime.asks.question(first)["status"] == "cancelled"
    assert "will not be answered: that session closed" in harness.session(asker).sent[-1]
    assert await runtime.asks.expire_questions(time.time() + 3 * 3600) == [second]
    assert runtime.asks.question(second)["status"] == "expired"
    assert "got no answer in 2 hours" in harness.session(asker).sent[-1]
    assert runtime.asks.open_questions(asker) == []


def test_old_questions_move_into_their_table(tmp_path):
    store = Store(tmp_path)
    store.set("question:qold", json.dumps({"asker": "a", "target": "b", "text": "Which?"}))
    store.set("asking:a", "1")
    moved = Store(tmp_path)
    assert moved.one("SELECT status, text FROM questions WHERE id='qold'") == {
        "status": "open",
        "text": "Which?",
    }
    assert not moved.all("SELECT key FROM kv WHERE key LIKE 'question:%' OR key LIKE 'asking:%'")


async def test_workers_that_work_together_tell_each_other(harness):
    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token scout")
    scout_task = runtime.tasks.current(scout)["id"]
    writer = await spawn(runtime, router, "Token writer", works_with=[scout_task])
    first = harness.session(writer).sent[0]
    assert '<message from="system" type="peers">' in first
    assert f"“Token scout” (worker:{scout[:8]}), on task {scout_task}" in first
    assert (
        f"“Token writer” (worker:{writer[:8]}) now works at the same time"
        in (harness.session(scout).sent[-1])
    ), "the one already at work hears of the new one"
    listed = json.loads((await call_tool(runtime, "list_sessions", router)).text_result_for_llm)
    entry = next(s for s in listed["sessions"] if s["session_id"] == writer)
    assert entry["works_with"] == [scout[:8]]

    # The writer waits for the token: no report asked for while its peer is at it.
    writer_session = harness.session(writer)
    writer_session.emit("assistant.message", content="Waiting for the Token scout's token.")
    writer_session.emit("session.idle")
    await settle(runtime)
    assert not any("report-missing" in sent for sent in writer_session.sent)
    assert harness.store.session(writer)["activity"] == "waiting for “Token scout”"

    told = await call_tool(runtime, "tell_session", scout, session_id=f"worker:{writer[:8]}",
                           text="The token is 48d6e521.")  # fmt: skip
    assert told.text_result_for_llm == "Told “Token writer”."
    assert writer_session.sent[-1] == env(
        f"worker:{scout[:8]}", "note", "The token is 48d6e521.", title="Token scout",
        task=scout_task,
    )  # fmt: skip
    assert harness.store.messages(scout)[-1]["kind"] == "tell"
    copy = harness.store.messages(router)[-1]
    # A line on Home; the Router's next turn gets who told whom, not the words (E129).
    assert copy["kind"] == "peer" and not copy["meta"].get("prompt"), "a line, no Router turn"
    assert copy["text"] == "“Token scout” told “Token writer”: The token is 48d6e521."
    assert not runtime.delivery.has_unsent(router)

    await call_tool(runtime, "report", scout, status="done", summary="Token 48d6e521 made.")
    await settle(runtime)
    assert "“Token scout” finished “Token scout”:\nToken 48d6e521 made." in writer_session.sent[-1]

    for refused, target, why in [
        ("me", scout, "That is you."),
        ("router", router, "for other workers"),
    ]:
        result = await call_tool(runtime, "tell_session", scout, session_id=target, text="x")
        assert why in result.text_result_for_llm, refused


async def test_telling_a_finished_or_closed_worker_does_not_start_it(harness):
    runtime = await harness.connect()
    router = harness.router_id
    done = await spawn(runtime, router, "Finished one")
    teller = await spawn(runtime, router, "Teller")
    await call_tool(runtime, "report", done, status="done", summary="Done.")
    harness.session(done).emit("session.idle")
    await settle(runtime)
    sent = len(harness.session(done).sent)
    result = await call_tool(runtime, "tell_session", teller, session_id=done, text="FYI: v2.")
    assert "has finished its task" in result.text_result_for_llm
    assert len(harness.session(done).sent) == sent, "held for its next message, no turn"
    for _ in range(11):
        await call_tool(runtime, "tell_session", teller, session_id=done, text="more")
    flood = await call_tool(runtime, "tell_session", teller, session_id=done, text="more")
    assert "report to the Router" in flood.text_result_for_llm
    await runtime.workers.close(done)
    closed = await call_tool(runtime, "tell_session", teller, session_id=done, text="x")
    assert "closed" in closed.text_result_for_llm


async def test_tasks_that_name_each_other_work_together_unless_told(harness):
    runtime = await harness.connect()
    router = harness.router_id

    async def start(title, instructions, why_new="test"):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=instructions, why_new=why_new)  # fmt: skip
        return json.loads(result.text_result_for_llm)["session_id"]

    scout = await start("Token Scout", "Make a token and pass it to the Token Writer.")
    # Not refused as related to the scout: they are two parts of one request.
    writer = await start("Token Writer", "Wait for the Token Scout's token, then write it.", "")
    assert runtime.peers.of(writer) == [scout], "the scout's task names the writer"
    haiku = await start("Haiku Writer", "Write a haiku about autumn.")
    primes = await start("Prime Counter", "Count the primes below 1000.")
    assert runtime.peers.of(haiku) == [] and runtime.peers.of(primes) == []
    both = "Two tasks: 'Alpha Report' sums a.csv; 'Beta Report' sums b.csv."
    alpha = await start("Alpha Report", both)
    await start("Beta Report", both)
    assert runtime.peers.of(alpha) == [], "the same message of the owner's is no link"

    # Waiting for a worker it names, linked or not: no report asked for.
    session = harness.session(haiku)
    session.emit("assistant.message", content="Waiting for the Prime Counter to finish.")
    session.emit("session.idle")
    await settle(runtime)
    assert not any("report-missing" in sent for sent in session.sent)


async def test_tasks_started_at_once_are_linked_by_title(harness):
    runtime = await harness.connect()
    router = harness.router_id

    def start(title, instructions, works_with):
        return call_tool(runtime, "spawn_worker", router, title=title, instructions=instructions,
                         works_with=works_with, why_new="test")  # fmt: skip

    # In parallel calls, neither exists when the other starts: each names the other by title.
    api, client = await asyncio.gather(
        start("Orders API", "Add GET /orders.", ["Orders client"]),
        start("Orders client", "Call GET /orders.", ["Orders API"]),
    )
    api, client = (json.loads(r.text_result_for_llm)["session_id"] for r in (api, client))
    assert runtime.peers.of(api) == [client] and runtime.peers.of(client) == [api]
    await settle(runtime)
    told = harness.session(api).sent + harness.session(client).sent
    assert any(f"(worker:{client[:8]})" in sent for sent in told)
    assert any(f"(worker:{api[:8]})" in sent for sent in told)


async def test_only_the_workers_it_names_hold_its_report_and_a_stopped_one_says_so(harness):
    runtime = await harness.connect()
    router = harness.router_id
    api = await spawn(runtime, router, "Orders API")
    client = await spawn(runtime, router, "Orders client", works_with=["Orders API"])
    session = harness.session(client)
    session.emit("assistant.message", content="Done with my part, waiting for CI on the PR.")
    session.emit("session.idle")
    await settle(runtime)
    assert any("report-missing" in sent for sent in session.sent), "CI is no peer"

    await call_tool(runtime, "cancel_task", router, task_id=runtime.tasks.current(api)["id"])
    await settle(runtime)
    assert "“Orders API”'s task “Orders API” was cancelled" in session.sent[-1]
    assert 'type="peer-stopped"' in session.sent[-1]


async def test_a_question_card_outlives_its_cancelled_task(harness):
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Pick a port")
    request = {"question": "8080 or 9090?", "choices": ["8080", "9090"]}
    answer = asyncio.create_task(runtime.asks.on_user_input(request, {"sessionId": worker}))
    card = await pending(harness, "question")
    await runtime.task_actions.cancel(runtime.tasks.current(worker)["id"])
    await asyncio.wait_for(answer, 2)
    assert harness.store.draft(card["id"])["status"] == "expired"
    [question] = runtime.snapshot()["questions"]
    assert "8080 or 9090?" in question["text"] and "Choices: 8080, 9090" in question["text"]
    assert question["task_status"] == "cancelled"


@pytest.mark.parametrize(
    "said",
    [
        "我在等 Column Maker(worker:{id})告诉我列名,收到后再写 query.sql。",
        "正在等待 Column Maker 告知列名,收到后再写入 query.sql。",
        "还没收到列名:等 Column Maker 发来后我再写 query.sql。",
    ],
    ids=["zai-deng", "dengdai", "deng-name"],
)
async def test_a_peer_waited_for_in_chinese_is_waited_for(harness, said):
    """Live E3 (r71, r71b): told to wait for Column Maker's column name, Query Writer said so
    in Chinese and ended its turn. The words for waiting were English only: it was asked for a
    report, wrote one saying it had no name yet as the name reached it, and the Router passed
    the name on itself. Waiting in Chinese is waiting too: no report is asked for meanwhile."""
    runtime = await harness.connect()
    maker = await spawn(runtime, harness.router_id, "Column Maker")
    made = runtime.tasks.current(maker)["id"]
    writer = await spawn(runtime, harness.router_id, "Query Writer", works_with=[made])
    session = harness.session(writer)
    session.emit("assistant.message", content=said.format(id=maker[:8]))
    session.emit("session.idle")
    await settle(runtime)
    assert not any("report-missing" in sent for sent in session.sent), said
    assert harness.store.session(writer)["activity"] == "waiting for “Column Maker”"
    # The name, told by Column Maker itself, starts its next turn; the Router has heard of no
    # wait to answer, only of the two results.
    await call_tool(runtime, "tell_session", maker, session_id=f"worker:{writer[:8]}",
                    text="列名是 col_377a85。")  # fmt: skip
    assert "col_377a85" in session.sent[-1]
    session.emit("user.message", content=session.sent[-1])
    await settle(runtime)
    for worker, task, text in ((maker, made, "列名 col_377a85。"),
                               (writer, None, "已写入 query.sql。")):  # fmt: skip
        await call_tool(runtime, "report", worker, status="done", summary=text,
                        **({"task_id": task} if task else {}))  # fmt: skip
    heard = [(m["meta"]["from"], m["meta"]["status"])
             for m in harness.store.messages(harness.router_id)
             if m["kind"] == "inbound" and m["meta"].get("status")]  # fmt: skip
    assert heard == [(maker, "done"), (writer, "done")]


async def test_a_peer_waited_for_by_its_name_or_id_under_a_long_title(harness):
    """Titles say what a task delivers ("Token Scout: generate a token into token.txt"); a
    worker waiting for it names it shortly, or by its id: still a peer it waits for, so no
    report is asked for meanwhile."""
    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token Scout: generate a token into token.txt")
    scout_task = runtime.tasks.current(scout)["id"]
    for said in (
        "Waiting for the Token Scout worker's token.",
        f"Waiting for the token from worker:{scout[:8]}.",
    ):
        writer = await spawn(
            runtime, router, "Token Writer: write the token into result.txt",
            works_with=[scout_task],
        )  # fmt: skip
        session = harness.session(writer)
        session.emit("assistant.message", content=said)
        session.emit("session.idle")
        await settle(runtime)
        assert not any("report-missing" in sent for sent in session.sent), said
        assert harness.store.session(writer)["activity"].startswith("waiting for “Token Scout")
    from chiefofstaff.peers import mentions

    assert not mentions("Fix the bug", "Fix: the login bug", by_name=True), "one word: no name"
    assert not mentions("Token Scout", "Token Scout: generate"), (
        "only when it says whom it waits for"
    )


@pytest.mark.parametrize(
    ("partner", "said", "asks"),
    [
        ("Run build check", "Waiting for the Build check worker's answer…", True),
        ("Run build check", "I'll continue once it replies.", True),
        ("Find footer text", "Waiting for the footer text worker to tell me the text.", False),
        ("Beta", "Still waiting for Beta's south total revenue.", False),
    ],
    ids=["open-ask", "open-ask-unnamed", "declared", "short-name"],
)
async def test_a_worker_waiting_for_a_teammates_answer_waits_quietly(harness, partner, said, asks):
    """Bug bash WK2 (and RA-5): a worker that asked a teammate (ask_session) and ended its turn
    "Waiting for the Build check worker's answer…" was told "It stopped without a report: asked
    for one", filed a red Blocked report (Home: "couldn't go on"), and spent a turn. Only a
    teammate named by its exact title counted. Its open question to that teammate, or its words
    naming the teammate it works with, say it waits: no report is asked for meanwhile."""
    runtime = await harness.connect()
    router = harness.router_id
    build = await spawn(runtime, router, partner)
    build_task = runtime.tasks.current(build)["id"]
    editor = await spawn(runtime, router, "Change h1 in site/index.html", works_with=[build_task])
    if asks:
        await call_tool(runtime, "ask_session", editor, session_id=build,
                        question="Which h1 text does the build check expect?")  # fmt: skip
    session = harness.session(editor)
    session.emit("assistant.message", content=said)
    session.emit("session.idle")
    await settle(runtime)
    assert not any("report-missing" in sent for sent in session.sent), said
    notices = [m["text"] for m in harness.store.messages(editor) if m["kind"] == "notice"]
    assert not any("asked for one" in notice for notice in notices)
    assert harness.store.session(editor)["activity"] == f"waiting for “{partner}”"
    assert runtime.peers.word_waits(harness.store.session(editor)) == [build]


async def test_a_worker_waiting_on_something_else_beside_a_teammate_is_asked(harness):
    """WK2's other side: words that wait on no teammate (CI, a deploy), with a teammate at work
    and no question open to it, still ask for a report; so does a question answered already."""
    runtime = await harness.connect()
    router = harness.router_id
    build = await spawn(runtime, router, "Run build check")
    checking = runtime.tasks.current(build)["id"]
    editor = await spawn(runtime, router, "Change h1", works_with=[checking])
    session = harness.session(editor)
    asked = await call_tool(runtime, "ask_session", editor, session_id=build, question="Which h1?")
    question = asked.text_result_for_llm.split("(")[1].split(")")[0]
    await call_tool(runtime, "answer_session", build, question_id=question, answer="Hello")
    session.emit("assistant.message", content="Waiting for the deploy to go out.")
    session.emit("session.idle")
    await settle(runtime)
    assert any("report-missing" in sent for sent in session.sent)


@pytest.mark.parametrize(
    "said",
    [
        "Waiting for the login page deploy to finish before I check it.",
        "Done with the login page tests; waiting for CI on the PR.",
        "Waiting for the staging login page to come back up.",
    ],
    ids=["deploy", "ci", "staging"],
)
async def test_a_teammates_subject_words_are_not_whom_a_worker_waits_for(harness, said):
    """Code review of WK2: teammates share their request's words ("Update login page tests" and
    "Fix login page layout"); a worker waiting for the login page deploy was taken to wait for
    its teammate, so never asked for a report, and could sit there while that teammate waited on
    it. A teammate counts only named as the one waited for ("the X worker", "X's answer", "X to
    …"), or asked something still open."""
    runtime = await harness.connect()
    router = harness.router_id
    tests = await spawn(runtime, router, "Update login page tests")
    layout = await spawn(
        runtime, router, "Fix login page layout", works_with=[runtime.tasks.current(tests)["id"]]
    )
    session = harness.session(layout)
    session.emit("assistant.message", content=said)
    session.emit("session.idle")
    await settle(runtime)
    assert any("report-missing" in sent for sent in session.sent), said
    assert not (harness.store.session(layout)["activity"] or "").startswith("waiting for")


async def test_a_peer_with_a_short_name_is_waited_for(harness):
    """Bug bash RA-5 (live C5): Gamma said "Still waiting for Beta's south total revenue" and
    was asked for a report, then asked what next: a name under five letters never counted. One
    it works with counts as written; the same word in lower case, or a short name it does not
    work with, does not."""
    runtime = await harness.connect()
    beta = await spawn(runtime, harness.router_id, "Beta")
    docs = await spawn(runtime, harness.router_id, "Docs")
    gamma = await spawn(
        runtime, harness.router_id, "Gamma", works_with=[runtime.tasks.current(beta)["id"]]
    )
    session = harness.session(gamma)
    session.emit("assistant.message", content="Still waiting for Beta's south total revenue.")
    session.emit("session.idle")
    await settle(runtime)
    assert not any("report-missing" in sent for sent in session.sent)
    assert harness.store.session(gamma)["activity"] == "waiting for “Beta”"
    peers = runtime.peers
    assert [row["id"] for row in peers.waiting_on(gamma, "Waiting for Beta.")] == [beta]
    assert not peers.waiting_on(gamma, "Waiting for the beta of the app.")
    assert not peers.waiting_on(gamma, "Waiting for Docs."), "not one it works with"
    assert docs not in peers.of(gamma)


async def went_on(runtime, worker, question="8080 or 9090?", choices=("8080", "9090")):
    """The worker asks on a card that nobody answers in time: what its ask_user gets."""
    request = {"question": question, "choices": list(choices)}
    return await asyncio.wait_for(runtime.asks.on_user_input(request, {"sessionId": worker}), 5)


async def test_a_question_nobody_answers_in_time_stays_until_answered(harness, monkeypatch):
    """A worker's question card nobody answered within the hour expired and left Needs you:
    the owner, back later, never saw it, and an answer could no longer reach the worker. Its
    turn still goes on after the hour; the question stays, saying so, until it is answered:
    the worker then hears, on its task, which question the answer is to."""
    monkeypatch.setattr(asks, "REQUEST_TIMEOUT", 0.05)
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Pick a port")
    task = runtime.tasks.current(worker)
    said = await went_on(runtime, worker)
    assert said["answer"].startswith("(No answer from the owner yet. Go on without it")
    assert "comes to you as a message on this task" in said["answer"]
    [question] = runtime.snapshot()["questions"]
    assert question["text"] == "8080 or 9090?" and question["options"] == ["8080", "9090"]
    assert question["went_on"] and question["task_id"] == task["id"]
    assert question["task_status"] == "running" and needs_you(runtime) == 1
    assert runtime.view(harness.store.session(worker))["status"] != "waiting", "not blocked"
    # It goes on and reports: the question is still the owner's (as is one asked again later
    # on another card, which stays one of its own).
    await call_tool(runtime, "report", worker, status="progress", summary="On 8080 for now.")
    assert [q["id"] for q in runtime.snapshot()["questions"]] == [question["id"]]

    session = harness.session(worker)
    await runtime.task_actions.answer_question(question["id"], "9090")
    await settle(runtime)
    told = session.sent[-1]
    assert "9090" in told and "“8080 or 9090?”" in told and "went on without" in told
    assert runtime.snapshot()["questions"] == []
    assert runtime.tasks.get(task["id"])["status"] == "running"
    closed = [text for kind, text in harness.kinds(harness.router_id) if kind == "notice"]
    assert closed[-1] == "You answered “Pick a port”'s question: 9090", "what they said (E151)"


async def test_a_question_gone_on_without_is_dismissed_or_asked_again(harness, monkeypatch):
    monkeypatch.setattr(asks, "REQUEST_TIMEOUT", 0.05)
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Pick a port")
    await went_on(runtime, worker)
    [question] = runtime.snapshot()["questions"]
    runtime.asks.dismiss(question["id"])
    assert runtime.snapshot()["questions"] == []
    # Asked again on a new card, the one it went on without gives way to it.
    await went_on(runtime, worker)
    asking = asyncio.create_task(
        runtime.asks.on_user_input({"question": "8080 or 9090?"}, {"sessionId": worker})
    )
    await pending(harness, "question")
    assert runtime.snapshot()["questions"] == [], "the card is the question now"
    asking.cancel()


async def test_a_question_gone_on_without_ends_with_its_task(harness, monkeypatch):
    """It is moot once its task is accepted, failed or cancelled; the owner's Go on to that task
    is no answer to it."""
    monkeypatch.setattr(asks, "REQUEST_TIMEOUT", 0.05)
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Pick a port")
    task = runtime.tasks.current(worker)
    await went_on(runtime, worker)
    await runtime.workers.interrupt(worker)
    await runtime.task_actions.follow_up(task["id"], "Go on where you stopped.")
    assert len(runtime.snapshot()["questions"]) == 1
    await call_tool(runtime, "report", worker, status="done", summary="Port 8080 is set.")
    [question] = runtime.snapshot()["questions"]
    assert question["task_status"] == "review", "a result to accept may still change"
    runtime.task_actions.accept(task["id"])
    assert runtime.snapshot()["questions"] == []

    other = await spawn(runtime, harness.router_id, "Pick a host")
    await went_on(runtime, other, "Which host?", ())
    await runtime.task_actions.cancel(runtime.tasks.current(other)["id"], "Not needed")
    assert runtime.snapshot()["questions"] == []


async def test_a_result_whose_question_is_open_is_not_accepted_for_the_owner(harness, monkeypatch):
    """Accepted for the owner (a report only, read, or a day on: settle_reports), its task took
    the question its worker went on without with it: unanswered, never said to them. A report
    that still asks them something is not a report only: theirs to accept, or the question
    theirs to answer or dismiss first."""
    from datetime import UTC, datetime, timedelta

    monkeypatch.setattr(asks, "REQUEST_TIMEOUT", 0.05)
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Pick a port")
    task = runtime.tasks.current(worker)
    await went_on(runtime, worker)
    await call_tool(runtime, "report", worker, status="done", summary="Port 8080 is set.")
    await settle(runtime)
    runtime.task_actions.mark_read(task["id"])
    days = datetime.now(UTC) + timedelta(days=2)
    assert runtime.task_actions.settle_reports(days) == []
    [question] = runtime.snapshot()["questions"]
    assert runtime.tasks.get(task["id"])["status"] == "review"
    assert not runtime.task_actions.view(runtime.tasks.get(task["id"]))["report_only"]
    runtime.asks.dismiss(question["id"])
    assert runtime.task_actions.settle_reports(days) == [task["id"]]


async def test_a_question_gone_on_without_follows_its_work(harness, monkeypatch):
    """Its task done instead by another (replaced, or superseded by a new task of its worker):
    the question goes there, and the answer to that task's worker. Its worker closed: it
    stays, and the answer reopens the worker."""
    monkeypatch.setattr(asks, "REQUEST_TIMEOUT", 0.05)
    runtime = await harness.connect()
    router = harness.router_id
    worker = await spawn(runtime, router, "Pick a port")
    task = runtime.tasks.current(worker)
    await went_on(runtime, worker)
    again = {"title": "Pick a port again", "instructions": "Pick a port", "why_new": "test"}
    made = await call_tool(runtime, "spawn_worker", router, replaces=[task["id"]], **again)
    new = json.loads(made.text_result_for_llm)
    [question] = runtime.snapshot()["questions"]
    assert question["session_id"] == new["session_id"] and question["task_id"] == new["task_id"]
    assert question["moved_from"] == {"task_id": task["id"], "title": "Pick a port"}
    await runtime.task_actions.answer_question(question["id"], "9090")
    await settle(runtime)
    told = harness.session(new["session_id"]).sent[-1]
    assert "9090" in told and f"asked earlier on task {task['id']} “Pick a port”" in told
    assert runtime.snapshot()["questions"] == []

    # Superseded by a new task of its worker: it goes there too (dropped only with none).
    picking = await spawn(runtime, router, "Pick a color")
    first = runtime.tasks.current(picking)
    await went_on(runtime, picking, "Red or blue?", ())
    await call_tool(runtime, "message_session", router, session_id=picking, task="new",
                    title="Pick a shade", text="Pick a shade instead", earlier="superseded",
                    why_new="test")  # fmt: skip
    shade = runtime.tasks.current(picking)
    assert shade["id"] != first["id"] and runtime.tasks.get(first["id"])["status"] == "cancelled"
    [question] = runtime.snapshot()["questions"]
    assert question["text"] == "Red or blue?" and question["task_id"] == shade["id"]
    assert question["moved_from"] == {"task_id": first["id"], "title": "Pick a color"}
    runtime.asks.dismiss(question["id"])

    closing = await spawn(runtime, router, "Pick a host")
    await went_on(runtime, closing, "Which host?", ())
    await runtime.workers.close(closing, by="you")
    [question] = runtime.snapshot()["questions"]
    assert question["closed"] and question["text"] == "Which host?"
    await runtime.task_actions.answer_question(question["id"], "db-1")
    await settle(runtime)
    assert not harness.store.session(closing)["closed_at"], "reopened for the answer"
    assert "db-1" in harness.session(closing).sent[-1]


async def test_a_question_open_at_a_restart_stays_and_its_worker_goes_on(tmp_path):
    first = Harness(tmp_path / "data")
    runtime = await first.connect()
    worker = await spawn(runtime, first.router_id, "Pick a port")
    task = runtime.tasks.current(worker)
    asking = asyncio.create_task(
        runtime.asks.on_user_input({"question": "8080 or 9090?"}, {"sessionId": worker})
    )
    card = await pending(first, "question")
    # One a version before this one showed (its card says nothing of its task): on the task
    # its worker is on.
    older = first.store.create_draft(worker, "question", {"question": "Tabs?"}, "Tabs?")
    await runtime.stop()
    asking.cancel()

    second = Harness(tmp_path / "data", client=first.client)
    second.runtime.asks.expire_requests()  # As it starts.
    restarted = await second.connect()
    await restarted.resume_working()
    await settle(restarted)
    assert second.store.draft(card["id"])["status"] == "expired"
    question, before = restarted.snapshot()["questions"]
    assert question["went_on"] and question["task_id"] == task["id"]
    assert before["text"] == "Tabs?" and before["task_id"] == task["id"]
    assert second.store.draft(older["id"])["status"] == "expired"
    sent = "\n".join(second.session(worker).sent[-3:])
    assert "restarted while you waited for the owner's answer to “8080 or 9090?”" in sent
    # Answered from away with the code the card was told with: the same item still.
    items = [i["id"] for i in restarted.connector.waiting_items() if i.get("question")]
    assert items == [f"draft:{card['id']}", f"draft:{older['id']}"]
