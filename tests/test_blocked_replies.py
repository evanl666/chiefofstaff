"""Owner, 0.1.73: a reply its model's content filter blocked was taken as work. Live (Copilot
1.0.125, claude-opus-5.5): each filtered model call ended with finishReason "content_filter",
contentFilterTriggered and no output (in its usage: assistant.usage as it runs,
session.usage_record in its log), and Copilot wrote a stand-in reply of its own for it, as an
ordinary assistant.message: "The model returned no content because the response was blocked by
content filtering." A worker's turn that ended so had that line filed as progress, was asked to
report, had it filed as done on its next turn, and the Router was given it as the worker's
result; the Router's own filtered turns showed it as the Router's reply, 11 times.

Now a filtered call's reply is never its session's answer: never filed, no report asked for,
never passed to the Router. The chat says so in one line, with the call's reference for the
provider's support, grouped while it repeats; a worker's task stays open with that line as its
status, and the Watchdog leaves it to the owner. A helper agent's filtered call likewise never
becomes its worker's answer. Detected from the call's outcome, never from those words.
"""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from conftest import call_tool, settle
from test_restart_safe import restarted
from test_round10_lifecycle import spawn
from test_round12_checkbacks import turn

from chiefofstaff import digest
from chiefofstaff.workers import terminal_timeline

FALLBACK = "The model returned no content because the response was blocked by content filtering."
REF = "c28b0b85-63e6-48cb-8b17-c4acc20c0f5a"
LATER = "e62f6eb7-6680-4819-a3f4-b32bd7e0f08f"
LINE = "Claude Opus 5.5 blocked its reply (content filter) · ref c28b0b85…"
DONE_LIKE = (
    "Audited the login flow: the session cookie lacks SameSite and the reset link never "
    "expires; both fixed in auth.py with tests."
)


def emit(session, kind: str, agent_id: str | None = None, event_id: str = "", **data):
    """An event as the SDK gives it: a sub-agent's has its agent's id (Copilot 1.0.125 also
    says data.parentToolCallId, which the SDK marks deprecated); each its own id."""
    event = SimpleNamespace(
        type=SimpleNamespace(value=kind),
        data=SimpleNamespace(**data),
        agent_id=agent_id,
        id=event_id or str(uuid4()),
    )
    for handler in session.handlers:
        handler(event)


def usage(ref: str, call: str, **more) -> dict:
    """A model call Copilot's content filter blocked, as its usage says it."""
    return {
        "model": "claude-opus-5.5",
        "model_display_name": "Claude Opus 5.5",
        "input_tokens": 82806,
        "output_tokens": 0,
        "finish_reason": "content_filter",
        "content_filter_triggered": True,
        "service_request_id": ref,
        "api_call_id": call,
        "initiator": "agent",
        **more,
    }


def filtered(session, ref: str = REF, call: str = "msg_011Ch7S2", agent_id: str | None = None):
    """The call's usage, then Copilot's stand-in reply for it (the same call)."""
    helper = {"initiator": "sub-agent"} if agent_id else {}
    emit(session, "assistant.usage", agent_id, **usage(ref, call, **helper))
    emit(session, "assistant.message", agent_id, content=FALLBACK, api_call_id=call,
         tool_requests=[])  # fmt: skip


async def ended(runtime, session):
    session.emit("session.idle")
    await settle(runtime)


def lines(harness, session_id) -> list[dict]:
    return [m for m in harness.store.messages(session_id) if m["meta"].get("blocked")]


def answers(harness, session_id) -> list[str]:
    return [m["text"] for m in harness.store.messages(session_id) if m["kind"] == "assistant"]


def nudged(session) -> list[str]:
    return [text for text in session.sent if "report-missing" in text]


def told_router(harness, worker) -> list[dict]:
    return [
        m
        for m in harness.store.messages(harness.router_id)
        if m["kind"] == "inbound" and m["meta"].get("from") == worker
    ]


async def test_a_workers_filtered_reply_is_never_filed_asked_for_again_nor_passed_on(harness):
    """The live sequence: a filtered turn, the Router's next message, filtered again."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await turn(runtime, session)
    filtered(session)
    await ended(runtime, session)
    shown = runtime.tasks.get(task["id"])
    assert (shown["status"], shown["progress"], shown["result"]) == ("running", "", "")
    assert not [m for m in harness.store.messages(worker) if m["kind"] == "report"]
    assert not nudged(session), "no report asked for: it would only be blocked again"
    assert FALLBACK not in answers(harness, worker), "Copilot's stand-in is no answer"
    assert not harness.store.get(f"said:{worker}"), "nor its latest word"
    [line] = lines(harness, worker)
    assert (line["kind"], line["text"]) == ("notice", LINE)
    assert (line["meta"]["blocked"]["ref"], line["meta"]["blocked"]["count"]) == (REF, 1)
    assert harness.store.session(worker)["activity"] == LINE, "its task's status says it"

    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="continue", task_id=task["id"], text="Go on with the audit.")  # fmt: skip
    await turn(runtime, session)
    filtered(session, LATER, "msg_011Ch7SQ")
    await ended(runtime, session)
    shown = runtime.tasks.get(task["id"])
    assert (shown["status"], shown["result"]) == ("running", ""), "never done nor in Review"
    assert not told_router(harness, worker), "the Router is given nothing of it"
    assert not nudged(session)
    first, again = lines(harness, worker)
    assert first["text"] == LINE, "below the Router's message: a line of its own"
    assert again["text"] == (
        "Claude Opus 5.5 blocked its reply again (content filter) · 2 times · ref e62f6eb7…"
    )
    assert harness.store.session(worker)["activity"] == again["text"]
    assert worker not in await runtime.watchdog.check(10**10), "the owner's to decide"


async def test_the_routers_filtered_replies_are_one_line_on_home_with_their_reference(harness):
    runtime = await harness.connect()
    router = harness.session(harness.router_id)
    await runtime.owner_send(harness.router_id, "How safe is our login flow?")
    await turn(runtime, router)
    filtered(router)
    await ended(runtime, router)
    assert FALLBACK not in answers(harness, harness.router_id), "never the Router's reply"
    [line] = lines(harness, harness.router_id)
    assert line["text"] == LINE

    # Its turns on events, blocked again and again: the same line, counted (11 live).
    for number in range(2, 4):
        router.emit("user.message", content='<message from="system" type="news">A worker '
                    "finished.</message>")  # fmt: skip
        await settle(runtime)
        filtered(router, f"{number}b0b85-ref", f"msg_{number}")
        await ended(runtime, router)
    [line] = lines(harness, harness.router_id)
    assert line["text"] == (
        "Claude Opus 5.5 blocked its reply again (content filter) · 3 times · ref 3b0b85…"
    )
    assert line["meta"]["blocked"]["ref"] == "3b0b85-ref"

    # The owner wrote again: blocked once more, said under their message.
    await runtime.owner_send(harness.router_id, "Any news?")
    await turn(runtime, router)
    filtered(router, LATER, "msg_4")
    await ended(runtime, router)
    assert [m["text"] for m in lines(harness, harness.router_id)][-1] == (
        "Claude Opus 5.5 blocked its reply again (content filter) · 4 times · ref e62f6eb7…"
    )

    # Switched to a model that answers: its reply as ever, and the next block starts anew.
    await runtime.owner_send(harness.router_id, "And now?")
    await turn(runtime, router)
    router.emit("assistant.message", content="All fine: the login flow is safe.")
    await ended(runtime, router)
    assert answers(harness, harness.router_id)[-1] == "All fine: the login flow is safe."
    await runtime.owner_send(harness.router_id, "One more.")
    await turn(runtime, router)
    filtered(router, REF, "msg_5")
    await ended(runtime, router)
    assert lines(harness, harness.router_id)[-1]["text"] == LINE


async def test_a_helper_agents_filtered_reply_never_becomes_its_workers_answer(harness):
    """Live (Nov 16): a worker's sub-agent call was filtered (30,953 output tokens, its partial
    reply dropped); Copilot said its stand-in as that sub-agent's message. The worker went on and
    answered itself: that answer is its own, as ever."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await turn(runtime, session)
    filtered(session, agent_id="2356f151-a89c-43b8-97b1-0bdad25fbeb7")
    session.emit("assistant.message", content=DONE_LIKE)
    await ended(runtime, session)
    assert FALLBACK not in answers(harness, worker)
    assert json.loads(harness.store.get(f"said:{worker}"))["text"] == DONE_LIKE
    shown = runtime.tasks.get(task["id"])
    assert (shown["status"], shown["progress"]) == ("running", DONE_LIKE), "as ever"
    [line] = lines(harness, worker)
    assert line["text"] == (
        "Claude Opus 5.5 blocked a helper agent's reply (content filter) · ref c28b0b85…"
    )
    assert harness.store.session(worker)["activity"] != line["text"], "its own turn answered"


async def test_a_filtered_call_said_as_its_logged_usage_record_is_seen_too(harness):
    """The SDK has no type for session.usage_record: one that comes is an unknown event, its
    data as sent."""
    runtime = await harness.connect()
    router = harness.session(harness.router_id)
    await runtime.owner_send(harness.router_id, "How safe is our login flow?")
    await turn(runtime, router)
    record = {
        "usage": {
            "model": "claude-opus-5.5",
            "modelDisplayName": "Claude Opus 5.5",
            "finishReason": "content_filter",
            "contentFilterTriggered": True,
            "outputTokens": 0,
            "serviceRequestId": REF,
            "apiCallId": "msg_011Ch7S2",
            "initiator": "agent",
        }
    }
    event = SimpleNamespace(
        type=SimpleNamespace(value="unknown"),
        raw_type="session.usage_record",
        data=SimpleNamespace(raw=record),
        agent_id=None,
    )
    for handler in router.handlers:
        handler(event)
    router.emit("assistant.message", content=FALLBACK, api_call_id="msg_011Ch7S2")
    await ended(runtime, router)
    assert FALLBACK not in answers(harness, harness.router_id)
    assert [m["text"] for m in lines(harness, harness.router_id)] == [LINE]


async def test_only_the_calls_outcome_says_a_reply_was_blocked(harness):
    """Those words from a call that was not filtered (a model quoting them) are an answer; a call
    cut short for its length is no block; a turn that went on after a filtered call (Copilot
    tried again on another model) answered."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await turn(runtime, session)
    emit(session, "assistant.usage", **usage(REF, "msg_1", finish_reason="stop",
                                             content_filter_triggered=False))  # fmt: skip
    session.emit("assistant.message", content=FALLBACK + " That is what the log says.")
    await ended(runtime, session)
    assert not lines(harness, worker)
    assert runtime.tasks.get(task["id"])["progress"] == FALLBACK + " That is what the log says."

    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="continue", task_id=task["id"], text="Go on.")  # fmt: skip
    await turn(runtime, session)
    emit(session, "assistant.usage", **usage(REF, "msg_2", finish_reason="length",
                                             content_filter_triggered=False))  # fmt: skip
    session.emit("assistant.message", content=DONE_LIKE, api_call_id="msg_2")
    await ended(runtime, session)
    assert not lines(harness, worker)

    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="continue", task_id=task["id"], text="Once more.")  # fmt: skip
    await turn(runtime, session)
    filtered(session, LATER, "msg_3")
    emit(session, "assistant.usage", **usage(REF, "msg_4", model="gpt-5.5",
                                             model_display_name="GPT-5.5", finish_reason="stop",
                                             content_filter_triggered=False))  # fmt: skip
    session.emit("assistant.message", content="Re-checked: all fixed.", api_call_id="msg_4")
    await ended(runtime, session)
    assert answers(harness, worker)[-1] == "Re-checked: all fixed."
    assert FALLBACK not in answers(harness, worker)
    assert harness.store.session(worker)["activity"] == ""


async def test_a_turn_failed_after_its_filtered_call_is_blocked_not_tried_again(harness):
    """Copilot may end a filtered turn with an error instead of its stand-in reply (it had no
    reply to give): the call's outcome says why, so it is never tried again for a report. The
    same error after a call that was not filtered is tried again, as ever."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await turn(runtime, session)
    emit(session, "assistant.usage", **usage(REF, "msg_1"))
    session.emit("session.error", error_type="query", message="no response was returned")
    await settle(runtime)
    assert [m["text"] for m in lines(harness, worker)] == [LINE]
    assert runtime.tasks.get(task["id"])["status"] == "running"
    assert harness.store.session(worker)["status"] == "idle"
    assert not [m for m in harness.store.messages(worker) if m["kind"] == "error"]
    assert not harness.store.get(f"retries:{worker}"), "never tried again"

    other, _ = await spawn(runtime, harness.router_id, "Audit the signup flow")
    second = harness.session(other)
    await turn(runtime, second)
    emit(second, "assistant.usage", **usage(REF, "msg_2", finish_reason="stop",
                                            content_filter_triggered=False))  # fmt: skip
    second.emit("session.error", error_type="query", message="no response was returned")
    await settle(runtime)
    assert harness.store.get(f"retries:{other}"), "tried again, as ever"
    assert not lines(harness, other)


def late(session, ref: str = REF, call: str = "msg_011Ch7S2"):
    """The same in the order Copilot's docs give a call's events: its message, then its usage."""
    emit(session, "assistant.message", content=FALLBACK, api_call_id=call, tool_requests=[])
    emit(session, "assistant.usage", **usage(ref, call))


async def test_a_stand_in_shown_before_its_calls_usage_is_taken_back(harness):
    """Copilot's docs order a call's message before its usage: its stand-in reply was shown as
    the reply by the time the usage says the call was blocked. It is taken back, what the Router
    said on the way stays its reply, and all goes as in the other order."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await turn(runtime, session)
    late(session)
    await ended(runtime, session)
    shown = runtime.tasks.get(task["id"])
    assert (shown["status"], shown["progress"], shown["result"]) == ("running", "", "")
    assert not nudged(session) and not told_router(harness, worker)
    assert FALLBACK not in answers(harness, worker)
    assert not harness.store.get(f"said:{worker}")
    assert [m["text"] for m in lines(harness, worker)] == [LINE]

    router = harness.session(harness.router_id)
    await runtime.owner_send(harness.router_id, "How safe is our login flow?")
    await turn(runtime, router)
    router.emit("assistant.message", content="Looking at the login flow.",
                tool_requests=[SimpleNamespace()])  # fmt: skip
    late(router, LATER, "msg_r1")
    await ended(runtime, router)
    assert answers(harness, harness.router_id) == ["Looking at the login flow."]
    for number in range(2, 4):
        router.emit("user.message", content='<message from="system" type="news">A worker '
                    "finished.</message>")  # fmt: skip
        await settle(runtime)
        late(router, LATER, f"msg_r{number}")
        await ended(runtime, router)
    [line] = lines(harness, harness.router_id)
    assert line["text"] == (
        "Claude Opus 5.5 blocked its reply again (content filter) · 3 times · ref e62f6eb7…"
    )
    assert FALLBACK not in " ".join(answers(harness, harness.router_id))


# The owner's decisions (0.1.73): a Router blocked twice in a row holds what it is told until
# they switch its model or write; Leave it out, on their word, takes the blocked exchange out of
# the conversation by each agent's own means; a worker whose reply was blocked is theirs to
# decide (Needs you) until that is resolved; the terminal's mirror shows no stand-in.

HOLDING = "Holding {}until you switch model or write"
READ, FOUND, FIXED, PASS = (
    "Read the login code.",
    "Found the cookie flag.",
    "Fixed it.",
    "Tests pass.",
)


def given(session, text: str) -> int:
    """How many sends to a session carried these words."""
    return sum(text in sent for sent in session.sent)


def said_by(session, words: list[str]) -> list[int]:
    """Where each of these words is in the last send to a session (-1: not there)."""
    return [session.sent[-1].find(word) for word in words]


async def blocked_turn(runtime, session, event_id: str, ref: str = REF, call: str = ""):
    """A turn on what it was sent last (its user.message with that id), its reply blocked."""
    emit(session, "user.message", event_id=event_id, content=session.sent[-1])
    await settle(runtime)
    filtered(session, ref, call or f"msg_{event_id}")
    await ended(runtime, session)


async def test_a_router_blocked_twice_holds_what_it_is_told_until_the_owner_writes(harness):
    """Each turn on a worker's report would only be blocked again: after two blocked turns in a
    row they wait, said on its line, counted. The owner's own message always goes, and with it,
    in order and once each, what was held."""
    runtime = await harness.connect()
    router_id = harness.router_id
    router = harness.session(router_id)
    worker, task = await spawn(runtime, router_id, "Audit the login flow")
    row = harness.store.session(worker)
    await runtime.owner_send(router_id, "How safe is our login flow?")
    await blocked_turn(runtime, router, "ev-1")
    await runtime.tell_router(row, "progress", READ, task)
    await settle(runtime)
    assert given(router, READ) == 1, "blocked once: what it is told goes on to it, as ever"
    await blocked_turn(runtime, router, "ev-2", LATER)
    [line] = lines(harness, router_id)
    assert line["meta"]["blocked"]["holding"] == HOLDING.format("updates ")
    before = len(router.sent)
    for said in (FOUND, FIXED, PASS):
        await runtime.tell_router(row, "progress", said, task)
        await settle(runtime)
    assert len(router.sent) == before, "held"
    [line] = lines(harness, router_id)
    assert line["meta"]["blocked"]["holding"] == HOLDING.format("3 updates ")
    assert line["text"] == (
        "Claude Opus 5.5 blocked its reply again (content filter) · 2 times · ref e62f6eb7…"
    )

    await runtime.owner_send(router_id, "Any news?")
    await settle(runtime)
    assert len(router.sent) == before + 1, "theirs goes, with what was held"
    where = said_by(router, [FOUND, FIXED, PASS, "Any news?"])
    assert -1 not in where and where == sorted(where), "in order"
    assert [given(router, said) for said in (READ, FOUND, FIXED, PASS)] == [1, 1, 1, 1]
    assert "holding" not in lines(harness, router_id)[0]["meta"]["blocked"]


async def test_what_a_blocked_router_holds_outlasts_a_restart_and_goes_once_it_is_switched(
    harness,
):
    runtime = await harness.connect()
    router_id = harness.router_id
    router = harness.session(router_id)
    worker, task = await spawn(runtime, router_id, "Audit the login flow")
    row = harness.store.session(worker)
    for number, text in enumerate(("How safe is our login flow?", "Any news?")):
        await runtime.owner_send(router_id, text)
        await blocked_turn(runtime, router, f"ev-{number}")
    for said in (FOUND, FIXED):
        await runtime.tell_router(row, "progress", said, task)
        await settle(runtime)
    assert not given(router, FOUND) and not given(router, FIXED)
    await runtime.stop()
    again = await restarted(harness)
    runtime = again.runtime
    await settle(runtime)
    router = harness.session(router_id)
    assert not given(router, FOUND) and not given(router, FIXED), "still held"
    line = lines(harness, router_id)[-1]
    assert line["meta"]["blocked"]["holding"] == HOLDING.format("2 updates ")

    await runtime.set_session_model(router_id, "fast-model")
    await settle(runtime)
    router = harness.session(router_id)
    # On the other model, a turn on what its blocked turns were given, then what it held: in
    # order, once each.
    asked = ["How safe is our login flow?", "Any news?"]
    assert [given(router, said) for said in [*asked, FOUND, FIXED]] == [2, 2, 1, 1]
    where = said_by(router, [*asked, FOUND, FIXED])
    assert -1 not in where and where == sorted(where)
    line = lines(harness, router_id)[-1]
    assert line["meta"]["blocked"]["resolved"] == "switched"
    assert "holding" not in line["meta"]["blocked"]
    assert not harness.store.get(f"blocked:{router_id}")


async def test_leave_it_out_rewinds_the_routers_conversation_to_before_the_blocked_turn(harness):
    """Copilot's own rewind (session.history.rewind, conversation only) from the user.message
    that began the first blocked turn of the run. The owner's messages in it stay in the chat,
    marked left out; what else those turns had been given (a worker's report) goes to it again,
    with what was held, in order; its line is settled and its hold over."""
    runtime = await harness.connect()
    router_id = harness.router_id
    router = harness.session(router_id)
    worker, task = await spawn(runtime, router_id, "Audit the login flow")
    row = harness.store.session(worker)
    await runtime.owner_send(router_id, "How safe is our login flow?")
    await blocked_turn(runtime, router, "ev-first")
    await runtime.tell_router(row, "progress", READ, task)
    await settle(runtime)
    await blocked_turn(runtime, router, "ev-second", LATER)
    await runtime.tell_router(row, "progress", FOUND, task)
    await settle(runtime)
    assert not given(router, FOUND), "held"
    assert lines(harness, router_id)[-1]["meta"]["blocked"]["ask"] == (
        "Leave your message out of Claude Opus 5.5's conversation? It stays here, marked left "
        "out; the 1 other message taken out with it is sent again."
    )

    assert await runtime.leave_out(router_id) == {"left_out": True}
    await settle(runtime)
    router = harness.session(router_id)
    assert router.rewinds == [("ev-first", "conversation")]
    [owners] = [m for m in harness.store.messages(router_id) if m["kind"] == "owner"]
    assert (owners["text"], owners["meta"].get("left_out")) == (
        "How safe is our login flow?",
        True,
    )
    assert [given(router, READ), given(router, FOUND)] == [2, 1], "its report given again"
    where = said_by(router, [READ, FOUND])
    assert -1 not in where and where == sorted(where)
    assert "How safe is our login flow?" not in router.sent[-1], "never theirs again"
    line = lines(harness, router_id)[-1]
    assert line["meta"]["blocked"]["resolved"] == "left out"
    assert not harness.store.get(f"blocked:{router_id}")
    assert not harness.store.get(f"blockhold:{router_id}")

    # Its next turn is its own again, on the same model.
    await runtime.owner_send(router_id, "How do sessions expire?")
    await turn(runtime, router)
    router.emit("assistant.message", content="After an hour idle.")
    await ended(runtime, router)
    assert answers(harness, router_id)[-1] == "After an hour idle."
    assert lines(harness, router_id)[-1]["id"] == line["id"]


async def test_leave_it_out_says_why_not_where_copilot_cannot_and_the_block_stays(harness):
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    with pytest.raises(ValueError, match=r"^Nothing was blocked in this chat\.$"):
        await runtime.leave_out(worker)
    await blocked_turn(runtime, session, "ev-1")
    session.rewind_outcome = "truncation-failed"
    said = await runtime.leave_out(worker)
    assert said == {
        "left_out": False,
        "why": "Copilot couldn't take it out of this conversation (truncation failed). "
        "Switch model to go on.",
    }
    [line] = lines(harness, worker)
    assert line["meta"]["blocked"]["cant"] == said["why"]
    assert "resolved" not in line["meta"]["blocked"]
    assert harness.store.get(f"blocked:{worker}"), "still blocked"
    assert not [m for m in harness.store.messages(worker) if m["meta"].get("left_out")]
    assert runtime.task_actions.attention(runtime.tasks.get(task["id"]))[0] == "reply-blocked"


async def test_a_worker_whose_reply_was_blocked_needs_the_owner_until_that_is_resolved(harness):
    """Under Needs you with its line (Switch model, Leave it out) until the owner switches its
    model, leaves it out, or a turn of it answers."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)

    def attention():
        return runtime.task_actions.attention(runtime.tasks.get(task["id"]))

    await turn(runtime, session)
    filtered(session)
    await ended(runtime, session)
    assert attention() == ("reply-blocked", LINE)
    assert digest.needs(runtime).markers[task["id"]] == "reply-blocked"
    assert runtime.task_actions.view(runtime.tasks.get(task["id"]))["attention"] == "reply-blocked"

    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="continue", task_id=task["id"], text="Go on.")  # fmt: skip
    await turn(runtime, session)
    session.emit("assistant.message", content="Went on: the cookie flag is set now.")
    await ended(runtime, session)
    assert attention()[0] != "reply-blocked", "a turn of it answered"
    assert lines(harness, worker)[0]["meta"]["blocked"]["resolved"] == "answered"

    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="continue", task_id=task["id"], text="Once more.")  # fmt: skip
    await blocked_turn(runtime, session, "ev-3", LATER)
    assert attention() == (
        "reply-blocked",
        "Claude Opus 5.5 blocked its reply (content filter) · ref e62f6eb7…",
    )
    await runtime.set_session_model(worker, "fast-model")
    await settle(runtime)
    assert attention()[0] != "reply-blocked", "switched"
    assert lines(harness, worker)[-1]["meta"]["blocked"]["resolved"] == "switched"
    assert harness.store.session(worker)["status"] == "working", "it goes on, on that model"
    await turn(runtime, session)
    session.emit("assistant.message", content="Once more: the cookie flag holds.")
    await ended(runtime, session)

    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="continue", task_id=task["id"], text="And again.")  # fmt: skip
    await blocked_turn(runtime, session, "ev-4")
    assert attention()[0] == "reply-blocked"
    assert await runtime.leave_out(worker) == {"left_out": True}
    await settle(runtime)
    assert attention()[0] != "reply-blocked", "left out"
    assert harness.store.session(worker)["status"] == "working", "it goes on"


def instructed(session, text: str) -> int:
    """How many sends to a worker carried its task's instructions (the Router's message)."""
    return given(session, text)


async def test_a_blocked_worker_goes_on_with_its_task_once_switched_to_another_model(harness):
    """QA RC1-2: settled by Switch model, a worker whose turn on its task was blocked was given
    nothing: no turn, its task running and off Needs you, the Router never told. Now a turn on
    the other model starts at once, on what the blocked turn was given (its task's
    instructions); its report reaches the Router as ever."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await blocked_turn(runtime, session, "ev-w1")
    assert runtime.task_actions.attention(runtime.tasks.get(task["id"]))[0] == "reply-blocked"
    assert instructed(session, "Audit the login flow") == 1

    await runtime.set_session_model(worker, "fast-model")
    await settle(runtime)
    session = harness.session(worker)
    assert instructed(session, "Audit the login flow") == 2, "given again, on the other model"
    assert harness.store.session(worker)["status"] == "working"
    assert runtime.tasks.get(task["id"])["status"] == "running"
    assert lines(harness, worker)[-1]["meta"]["blocked"]["resolved"] == "switched"
    await turn(runtime, session)
    await call_tool(runtime, "report", worker, status="done", summary="Audited: one fix.")
    await ended(runtime, session)
    assert [m["meta"]["status"] for m in told_router(harness, worker)] == ["done"]


async def test_a_blocked_worker_goes_on_with_its_task_once_its_reply_is_left_out(harness):
    """QA RC1-2: Leave it out took a worker's own task instructions (the Router's message) out of
    its conversation and never gave them again. Only the owner's own words that were blocked are
    left out; the rest is given again, in order, and the worker goes on. Its confirm says so."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await blocked_turn(runtime, session, "ev-w1")
    assert lines(harness, worker)[-1]["meta"]["blocked"]["ask"] == (
        "Take the blocked reply out of Claude Opus 5.5's conversation? The message it was given "
        "is sent again."
    )

    assert await runtime.leave_out(worker) == {"left_out": True}
    await settle(runtime)
    session = harness.session(worker)
    assert session.rewinds == [("ev-w1", "conversation")]
    assert not [m for m in harness.store.messages(worker) if m["meta"].get("left_out")]
    assert instructed(session, "Audit the login flow") == 2, "its task's instructions again"
    assert harness.store.session(worker)["status"] == "working"
    assert runtime.tasks.get(task["id"])["status"] == "running"

    # Blocked again on them (its model's provider still refuses them): under Needs you again.
    await blocked_turn(runtime, session, "ev-w2", LATER)
    assert runtime.task_actions.attention(runtime.tasks.get(task["id"]))[0] == "reply-blocked"


async def test_a_worker_whose_owners_message_is_left_out_is_asked_to_go_on(harness):
    """The owner's message to a worker at work on its task was blocked; left out, nothing else
    was in the blocked turn: the worker is asked to go on with its task, said in its chat."""
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Audit the login flow")
    session = harness.session(worker)
    await turn(runtime, session)
    await call_tool(runtime, "report", worker, status="progress", summary="Reading auth.py.")
    session.emit("assistant.message", content="Reading auth.py first.")
    await ended(runtime, session)
    await runtime.owner_send(worker, "TRIP: the message that trips the filter")
    await settle(runtime)
    await blocked_turn(runtime, session, "ev-w2")
    sent = len(session.sent)

    assert await runtime.leave_out(worker) == {"left_out": True}
    await settle(runtime)
    session = harness.session(worker)
    left = [m["text"] for m in harness.store.messages(worker) if m["meta"].get("left_out")]
    assert left == ["TRIP: the message that trips the filter"]
    assert len(session.sent) == sent + 1 and "TRIP" not in session.sent[-1]
    assert "Go on with your task" in session.sent[-1]
    assert harness.kinds(worker)[-1] == ("notice", "Asked it to go on with its task.")
    assert harness.store.session(worker)["status"] == "working"
    assert runtime.tasks.get(task["id"])["status"] == "running"


async def test_leave_it_out_gives_again_the_owners_later_messages_and_says_so(harness):
    """QA RC1-3: the owner's message tripped the filter; a report was blocked too (the Router
    held what came next); the owner then wrote something else, which went with what was held and
    was blocked as well. Leave it out left out both of theirs, though it asked about "your
    message". Only the one blocked first is left out now; the rest goes again, in order, and the
    question says so."""
    runtime = await harness.connect()
    router_id = harness.router_id
    router = harness.session(router_id)
    worker, task = await spawn(runtime, router_id, "Audit the login flow")
    row = harness.store.session(worker)
    await runtime.owner_send(router_id, "TRIP: the message that trips the filter")
    await blocked_turn(runtime, router, "ev-1")
    await runtime.tell_router(row, "progress", READ, task)
    await settle(runtime)
    await blocked_turn(runtime, router, "ev-2", LATER)
    await runtime.tell_router(row, "progress", FOUND, task)
    await settle(runtime)
    later = "NEW: never mind that, what is the status of the API work?"
    await runtime.owner_send(router_id, later)
    await settle(runtime)
    await blocked_turn(runtime, router, "ev-3")
    assert lines(harness, router_id)[-1]["meta"]["blocked"]["ask"] == (
        "Leave your message out of Claude Opus 5.5's conversation? It stays here, marked left "
        "out; the 3 other messages taken out with it are sent again."
    )

    assert await runtime.leave_out(router_id) == {"left_out": True}
    await settle(runtime)
    router = harness.session(router_id)
    owners = [(m["text"], bool(m["meta"].get("left_out")))
              for m in harness.store.messages(router_id) if m["kind"] == "owner"]  # fmt: skip
    assert owners == [("TRIP: the message that trips the filter", True), (later, False)]
    where = said_by(router, [READ, FOUND, later])
    assert -1 not in where and where == sorted(where), "all of it again, in order"
    assert "TRIP" not in router.sent[-1]
    assert [given(router, said) for said in (READ, FOUND, later)] == [2, 2, 2]


async def test_leave_it_out_twice_at_once_rewinds_once_and_says_so(harness):
    """QA RC1-4: two Leave it out at once (two tabs) each ran its agent's rewind. One rewind per
    blocked exchange; the other says it was left out already, and so does a later one."""
    runtime = await harness.connect()
    router_id = harness.router_id
    router = harness.session(router_id)
    worker, task = await spawn(runtime, router_id, "Audit the login flow")
    row = harness.store.session(worker)
    await runtime.owner_send(router_id, "How safe is our login flow?")
    await blocked_turn(runtime, router, "ev-first")
    await runtime.tell_router(row, "progress", READ, task)
    await settle(runtime)
    await blocked_turn(runtime, router, "ev-second", LATER)
    line = lines(harness, router_id)[-1]["id"]

    both = await asyncio.gather(runtime.leave_out(router_id), runtime.leave_out(router_id))
    await settle(runtime)
    already = {"left_out": True, "already": True, "said": "Already left out."}
    assert sorted(both, key=len) == [{"left_out": True}, already]
    assert harness.session(router_id).rewinds == [("ev-first", "conversation")]
    assert given(harness.session(router_id), READ) == 2, "given again once"
    assert await runtime.leave_out(router_id, line) == already
    assert await runtime.leave_out(router_id) == already

    # Blocked again since: asked of the line settled before, it says so, the new one untouched.
    await runtime.owner_send(router_id, "How do sessions expire?")
    await settle(runtime)
    await blocked_turn(runtime, harness.session(router_id), "ev-third")
    assert await runtime.leave_out(router_id, line) == already
    assert harness.session(router_id).rewinds == [("ev-first", "conversation")]
    assert harness.store.get(f"blocked:{router_id}"), "the new block stands"


def test_the_terminal_mirror_shows_a_blocked_reply_as_such_never_copilots_stand_in():
    """A session open in a terminal (others.py, Workers.show) is shown from its log: a call the
    filter blocked (its usage record) is said in its line, not as the stand-in reply."""
    at = "2026-11-16T23:01:00.000Z"
    usage_record = {
        "model": "claude-opus-5.5",
        "finishReason": "content_filter",
        "contentFilterTriggered": True,
        "outputTokens": 0,
        "serviceRequestId": REF,
        "apiCallId": "msg_1",
    }
    events = [
        {"type": "user.message", "data": {"content": "Audit the login flow"}, "timestamp": at},
        {"type": "session.usage_record", "data": {"usage": usage_record}, "timestamp": at},
        {
            "type": "assistant.message",
            "data": {"content": FALLBACK, "apiCallId": "msg_1"},
            "timestamp": at,
        },
        {
            "type": "assistant.message",
            "data": {"content": FALLBACK, "apiCallId": "msg_2"},
            "timestamp": at,
        },
    ]
    assert terminal_timeline(events) == [
        ("owner", "Audit the login flow", at),
        ("notice", "claude-opus-5.5 blocked its reply (content filter) · ref c28b0b85…", at),
        ("assistant", FALLBACK, at),  # Not a blocked call's: as ever.
    ]
