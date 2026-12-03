"""Bug E14: a message sent to a worker was taken for delivered though its conversation never
showed it (sent into a turn that was over), and nothing said so. Each message now goes queued,
sent, received (its conversation shows it), processed (that turn ended); one neither shown nor
waiting in Copilot's queue is sent again, and the owner hears when it never gets through."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import settle
from test_progress import busy_worker, spawn

from chiefofstaff import delivery, events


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


NO_ANSWER = "No response was returned. Send your message again to retry."
FIRST, SECOND, REPORT = "First: what is open?", "Second: and what is blocked?", "Counted: 42 rows."


class RouterAgent:
    """The Router's agent as it runs its turns, each message sent while it is idle a turn of its
    own. Copilot (its 1.0.118 CLI on a local stand-in model, no account): one sent while a turn
    runs waits (queued, or a steer held for its next step); a turn whose model call returns
    nothing ends with session.error, then what waited runs as a turn of its own (user.message
    "queued"), with no session.idle between. Codex's and Claude's adapters ("adapter", their
    end_turn): a failed turn drops what they queued, for Chief of Staff to send again, and ends
    with session.error alone; Codex takes a steer into its turn at once ("codex-steer")."""

    def __init__(self, harness, kind: str):
        self.session = harness.session(harness.router_id)
        self.kind = kind
        self.turn = False
        self.by_hand = False  # The next message sent: its turn run by the test.
        self.waiting: list[str] = []
        self.shown: list[str] = []
        self.unanswered: dict[str, int] = {}  # Words -> how many turns with them get no answer.
        self.loop = asyncio.get_running_loop()
        given = self.session.send

        async def send(prompt, mode=None, attachments=None):
            result = await given(prompt, mode=mode, attachments=attachments)
            if self.by_hand:
                self.by_hand = False
            elif not self.turn:
                self.loop.call_soon(self.run, prompt, "idle")
            elif kind == "codex-steer" and mode == "immediate":
                # Into its turn at once, shown before its send returns (Codex's turn/steer).
                self.shown.append(prompt)
                self.session.emit("user.message", content=prompt,
                                  delivery=SimpleNamespace(value="steering"))  # fmt: skip
                for _ in range(5):
                    await asyncio.sleep(0)
            else:
                self.waiting.append(prompt)
            return result

        self.session.send = send
        self.session.get_events = self.events
        if kind == "copilot":
            self.session.rpc.queue.pending_items = self.pending
        else:
            self.session.queue_holds = self.holds

    async def events(self):
        said = SimpleNamespace(value="user.message")
        return [SimpleNamespace(type=said, data=SimpleNamespace(content=t)) for t in self.shown]

    async def pending(self):
        items = [SimpleNamespace(id=str(at), display_text=t) for at, t in enumerate(self.waiting)]
        return SimpleNamespace(items=items, steering_messages=[], in_flight_steering_count=0,
                               withdrawable_turn_message_id=None)  # fmt: skip

    async def holds(self):
        return bool(self.waiting)

    def run(self, text: str, delivery: str, auto: bool = True):
        self.turn = True
        self.shown.append(text)
        self.session.emit("user.message", content=text, delivery=SimpleNamespace(value=delivery))
        self.session.emit("assistant.turn_start")
        if auto:
            fails = next((w for w, n in self.unanswered.items() if n and w in text), None)
            if fails:
                self.unanswered[fails] -= 1
            self.loop.call_later(0.02, self.end, not fails)

    def end(self, answered: bool):
        self.session.emit("assistant.message", content="Done." if answered else "")
        self.session.emit("assistant.turn_end")
        if not answered:
            self.session.emit("session.error", error_type="query", message=NO_ANSWER)
            if self.kind != "copilot":
                self.waiting.clear()  # Given back.
                self.turn = False
                return
        if self.waiting:
            self.run(self.waiting.pop(0), "queued" if self.kind == "copilot" else "")
            return
        self.turn = False
        self.session.emit("session.idle")


async def quiet(runtime, router):
    """Until nothing more is sent to it for a while."""
    count, since = len(router.sent), time.monotonic()
    while time.monotonic() - since < 0.6:
        await wait(runtime, 0.1)
        if len(router.sent) != count:
            count, since = len(router.sent), time.monotonic()


@pytest.mark.parametrize("kind", ["copilot", "adapter", "codex-steer"])
@pytest.mark.parametrize(
    "case", ["owner", "report", "both-retry-fails"], ids=["a-owner", "b-report", "c-both"]
)
async def test_a_router_turn_given_no_answer_is_tried_again_and_each_message_goes_once(
    harness, monkeypatch, kind, case
):
    """A Router turn its model gave no answer (live, RC4: "No response was returned"): a second
    owner message, a worker's report, or both arrived during it, and the retry may fail once
    more. Its retry was its last send again: what the failed turn itself was given never went
    again (lost), and a message sent during it went twice (Copilot ran it right after the failed
    turn, then the retry sent it). Now that turn's own messages go again, once a failure, with
    what was never sent; a message it never took up is its agent's (Copilot runs it; an adapter
    gives it back and the echo check sends it again, once)."""
    from conftest import call_tool

    monkeypatch.setattr(events, "RETRY_DELAY", 0.05)
    runtime = await echoing(harness)
    router_id = harness.router_id
    if case != "owner":
        made = await call_tool(runtime, "spawn_worker", router_id, title="Count",
                               instructions="Count", why_new="test")  # fmt: skip
        worker = json.loads(made.text_result_for_llm)["session_id"]
    agent = RouterAgent(harness, kind)
    router = agent.session
    agent.by_hand = True
    await runtime.owner_send(router_id, FIRST)
    agent.run(router.raw_sent[-1], "idle", auto=False)
    await settle(runtime)
    if case != "report":
        await runtime.owner_send(router_id, SECOND)
    if case != "owner":
        await call_tool(runtime, "report", worker, status="done", summary=REPORT)
        await settle(runtime)
    if case == "both-retry-fails":
        agent.unanswered[FIRST] = 1
    agent.end(answered=False)
    await quiet(runtime, router)

    def times(words: str) -> int:
        return sum(words in prompt for prompt in router.sent)

    tries = 3 if case == "both-retry-fails" else 2  # (A failed turn's messages go again.)
    assert times(FIRST) == tries, router.sent
    if case != "report":
        # Copilot ran it after the failed turn; an adapter gave it back; steered into the failed
        # turn (Codex), it was that turn's.
        assert times(SECOND) == {"copilot": 1, "adapter": 2, "codex-steer": tries}[kind]
    if case != "owner":
        assert times(REPORT) == tries - 1, "never sent before the first retry"
        task = runtime.tasks.current(worker)
        [home] = [t for t in runtime.snapshot()["tasks"] if t["id"] == task["id"]]
        assert home["result"] == REPORT
    kinds = harness.kinds(router_id)
    assert [text for kind, text in kinds if kind == "owner"] == (
        [FIRST] if case == "report" else [FIRST, SECOND]
    ), "each once in the Router's chat"
    assert kinds.count(("inbound", REPORT)) == (0 if case == "owner" else 1)
    assert "error" not in [kind for kind, _ in kinds]
    assert set(states(runtime, harness, router_id).values()) == {"processed"}
    assert harness.store.session(router_id)["status"] == "idle"
