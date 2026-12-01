"""Bug E14: a message sent to a worker was taken for delivered though its conversation never
showed it (sent into a turn that was over), and nothing said so. Each message now goes queued,
sent, received (its conversation shows it), processed (that turn ended); one neither shown nor
waiting in Copilot's queue is sent again, and the owner hears when it never gets through."""

import asyncio
from dataclasses import replace

import pytest
from conftest import settle
from test_progress import busy_worker, spawn

from chiefofstaff import delivery


@pytest.fixture(autouse=True)
def promptly(monkeypatch):
    monkeypatch.setattr(delivery, "ECHO_CHECK", 0.01)


def states(runtime, harness, worker) -> dict[str, str]:
    """Where the owner's messages to it stand, as the chat API says."""
    marks = runtime.delivery.delivery_marks(worker)
    return {
        m["text"]: runtime.delivery.delivery_of(m, marks)
        for m in harness.store.messages(worker)
        if m["kind"] == "owner"
    }


async def echoing(harness):
    runtime = await harness.connect()
    harness.client.capabilities = replace(harness.client.capabilities, echoes=True)
    return runtime


async def nothing():
    return []


async def wait(runtime, seconds=0.06):
    await asyncio.sleep(seconds)
    await settle(runtime)


async def test_a_message_goes_sent_received_processed(harness):
    runtime = await echoing(harness)
    worker = await spawn(runtime, harness.router_id, "Lint")
    session = harness.session(worker)
    session.emit("session.idle")
    await settle(runtime)
    published = []
    runtime.bus.publish = lambda kind, data: published.append((kind, data))
    await runtime.owner_send(worker, "Go on")
    assert states(runtime, harness, worker)["Go on"] == "sent"
    assert ("sent", True) in [(d.get("delivery"), d.get("amended")) for _, d in published]
    session.emit("user.message", content=session.raw_sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    assert states(runtime, harness, worker)["Go on"] == "received", "Go on got through"
    session.emit("session.idle")
    await settle(runtime)
    assert states(runtime, harness, worker)["Go on"] == "processed"
    shown = [d.get("delivery") for _, d in published if d.get("text") == "Go on"]
    assert shown[-1] == "processed", shown


async def test_a_message_its_conversation_never_shows_is_sent_again_once_shown_no_more(
    harness, monkeypatch
):
    monkeypatch.setattr(delivery, "ECHO_CHECK", 0.05)
    runtime = await echoing(harness)
    worker, session, _ = await busy_worker(runtime, harness, "Lint")
    session.get_events = nothing
    await runtime.owner_send(worker, "Also fix the README")
    sent = session.raw_sent[-1]
    assert session.modes[-1] == "immediate"
    for _ in range(100):
        await asyncio.sleep(0.005)
        if session.raw_sent.count(sent) > 1:
            break
    assert session.raw_sent.count(sent) == 2, "neither shown nor queued: lost, sent again"
    assert session.modes[-1] == "immediate", "into the turn it is in"
    assert states(runtime, harness, worker)["Also fix the README"] == "resending"
    session.emit("user.message", content=sent)
    await wait(runtime, 0.1)
    assert session.raw_sent.count(sent) == 2, "shown now: not again"
    assert states(runtime, harness, worker)["Also fix the README"] == "received"


async def test_a_message_waiting_in_copilots_queue_or_shown_is_not_sent_again(harness):
    runtime = await echoing(harness)
    worker, session, _ = await busy_worker(runtime, harness, "Lint")
    await runtime.owner_send(worker, "Also fix the README")
    sent = session.raw_sent[-1]
    # Its echo was missed, but its conversation has it: received, not sent twice.
    await wait(runtime)
    assert session.raw_sent.count(sent) == 1
    assert states(runtime, harness, worker)["Also fix the README"] == "received"

    session.get_events = nothing
    await runtime.owner_send(worker, "And the CHANGELOG")
    session.queued = {"1": session.raw_sent[-1]}  # Behind its turn: it comes.
    await wait(runtime)
    assert session.raw_sent.count(session.raw_sent[-1]) == 1
    assert states(runtime, harness, worker)["And the CHANGELOG"] == "sent"


async def test_a_message_that_never_gets_through_is_said_so(harness):
    runtime = await echoing(harness)
    worker, session, _ = await busy_worker(runtime, harness, "Lint")
    session.get_events = nothing
    await runtime.owner_send(worker, "Stop pushing")
    sent = session.raw_sent[-1]
    for _ in range(10):
        await wait(runtime, 0.1)
        if states(runtime, harness, worker)["Stop pushing"] == "undelivered":
            break
    assert session.raw_sent.count(sent) == 1 + delivery.ECHO_RESENDS
    assert states(runtime, harness, worker)["Stop pushing"] == "undelivered"
    kinds = harness.kinds(worker)
    assert kinds[-1][0] == "error" and "did not reach it" in kinds[-1][1]


async def test_a_stop_takes_over_what_was_never_shown(harness):
    """Stopped, what it never saw goes with its next message (one send, not echo resends)."""
    runtime = await echoing(harness)
    worker, session, _ = await busy_worker(runtime, harness, "Lint")
    session.get_events = nothing
    await runtime.owner_send(worker, "Also fix the README")
    sent = session.raw_sent[-1]
    await runtime.workers.interrupt(worker)
    await wait(runtime)
    assert session.raw_sent.count(sent) == 1
    # Held for its next message (QA6: said as such, with Send now).
    assert states(runtime, harness, worker)["Also fix the README"] == "held"


async def test_a_cancelled_tasks_message_is_not_sent_again_after_the_cancel(harness):
    """Its aborted turn dropped what it had not taken up: sent again, it would start the
    work that was called off."""
    runtime = await echoing(harness)
    worker, session, task = await busy_worker(runtime, harness, "Deploy")
    session.get_events = nothing
    await runtime.owner_send(worker, "Also deploy it")
    sent = session.raw_sent[-1]
    await runtime.task_actions.cancel(task["id"], "not now")
    await wait(runtime)
    assert session.raw_sent.count(sent) == 1


async def test_a_message_sent_again_carries_its_image(harness, monkeypatch):
    import base64

    from chiefofstaff.models import Attachment

    monkeypatch.setattr(delivery, "ECHO_CHECK", 0.05)
    runtime = await echoing(harness)
    worker, session, _ = await busy_worker(runtime, harness, "Fix the layout")
    session.get_events = nothing
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 32).decode()
    image = Attachment(name="shot.png", type="image/png", data=png)
    await runtime.owner_send(worker, "Look at this", attachments=[image])
    sent = session.raw_sent[-1]
    for _ in range(100):
        await asyncio.sleep(0.005)
        if session.raw_sent.count(sent) > 1:
            break
    assert session.raw_sent.count(sent) == 2
    assert session.attachments[-1] and session.attachments[-1] == session.attachments[-2]


@pytest.mark.parametrize("says_taken", [True, False], ids=["copilot-says", "host-silent"])
async def test_a_message_taken_for_the_next_turn_is_not_sent_again(harness, says_taken):
    """Bug bash D6: one owner message reached the Router twice. Sent while it was busy, Copilot
    took it from its queue for the Router's next turn just as the echo check looked: no longer
    queued, not in its conversation yet (Copilot writes it down a moment later, as that turn
    starts), so it went again, and the Router read it twice ("That message (the same one, ref
    …) is already handled"). Copilot names the turn message it holds so; where it does not, a
    message found missing is looked at again before it goes twice."""
    from types import SimpleNamespace

    runtime = await echoing(harness)
    await runtime.owner_send(harness.router_id, "Start a worker for each line below")
    router = harness.session(harness.router_id)
    router.emit("user.message", content=router.raw_sent[-1])
    router.emit("assistant.turn_start")
    await settle(runtime)
    shown = list(router.raw_sent)

    async def conversation():
        return [SimpleNamespace(type=SimpleNamespace(value="user.message"),
                                data=SimpleNamespace(content=text)) for text in shown]  # fmt: skip

    router.get_events = conversation
    await runtime.owner_send(harness.router_id, "Report done: one\nReport done: two")
    sent = router.raw_sent[-1]

    async def taken_for_its_turn():
        # Out of the queue, its turn starting: written down (and shown) right after this look.
        def starts():
            shown.append(sent)
            router.emit("user.message", content=sent)

        asyncio.get_running_loop().call_soon(starts)
        return SimpleNamespace(
            items=[], steering_messages=[], in_flight_steering_count=0,
            withdrawable_turn_message_id="m2" if says_taken else None,
        )  # fmt: skip

    router.rpc.queue.pending_items = taken_for_its_turn
    await wait(runtime, 0.1)
    assert router.raw_sent.count(sent) == 1, "once"
    assert (
        states(runtime, harness, harness.router_id)["Report done: one\nReport done: two"]
        == "received"
    )


async def test_the_routers_words_for_the_owner_carry_no_refs_of_their_messages(harness):
    """Bug bash D6: the Router's reply named an owner's message by its ref ("ref oa9c2cd"),
    which is only for passing a message on. Its replies and notes show none; other words that
    look like one stay."""
    from conftest import call_tool

    runtime = await harness.connect()
    message = await runtime.owner_send(harness.router_id, "Start 8 workers")
    ref = message["meta"]["ref"]
    router = harness.session(harness.router_id)
    router.emit("user.message", content=router.raw_sent[-1])
    said = (
        f"That message (the same one, ref {ref}) is already handled; I passed {{owner:{ref}}} "
        f"on. (ref {ref}) Offaced: ok."
    )
    router.emit("assistant.message", content=said)
    await settle(runtime)
    said = harness.kinds(harness.router_id)[-1]
    assert said == (
        "assistant",
        "That message (the same one) is already handled; I passed your message on. Offaced: ok.",
    )
    await call_tool(runtime, "notify_owner", harness.router_id, text=f"Ref {ref}, the 8 lines: "
                    "resend them.", urgent=True)  # fmt: skip
    assert harness.kinds(harness.router_id)[-1] == ("update", "the 8 lines: resend them.")
    chinese = f"这条消息\uff08ref {ref}\uff09已处理\uff0c同一条\uff0cref {ref}。"
    await call_tool(runtime, "notify_owner", harness.router_id, text=chinese, urgent=True)
    said = harness.kinds(harness.router_id)[-1]
    assert said == ("update", "这条消息已处理\uff0c同一条。")
