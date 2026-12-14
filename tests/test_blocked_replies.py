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

import json
from types import SimpleNamespace

from conftest import call_tool, settle
from test_round10_lifecycle import spawn
from test_round12_checkbacks import turn

FALLBACK = "The model returned no content because the response was blocked by content filtering."
REF = "c28b0b85-63e6-48cb-8b17-c4acc20c0f5a"
LATER = "e62f6eb7-6680-4819-a3f4-b32bd7e0f08f"
LINE = "Claude Opus 5.5 blocked its reply (content filter) · ref c28b0b85…"
DONE_LIKE = (
    "Audited the login flow: the session cookie lacks SameSite and the reset link never "
    "expires; both fixed in auth.py with tests."
)


def emit(session, kind: str, agent_id: str | None = None, **data):
    """An event as the SDK gives it: a sub-agent's has its agent's id (Copilot 1.0.125 also
    says data.parentToolCallId, which the SDK marks deprecated)."""
    event = SimpleNamespace(
        type=SimpleNamespace(value=kind), data=SimpleNamespace(**data), agent_id=agent_id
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
