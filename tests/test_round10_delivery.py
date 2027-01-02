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
from conftest import call_tool, settle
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


class Agent:
    """A session's agent (the Router's, `session_id` a worker's) as it runs its turns, each
    message sent while it is idle a turn of its own. Copilot (its 1.0.118 CLI on a local
    stand-in model, no account): one sent while a turn runs waits (queued, or a steer held for
    its next step); a turn whose model call returns nothing ends with session.error, then what
    waited runs as a turn of its own (user.message "queued"), with no session.idle between.
    Codex's and Claude's adapters ("adapter", their end_turn): a failed turn drops what they
    queued, for Chief of Staff to send again, and ends with session.error alone; Codex takes a
    steer into its turn at once ("codex-steer")."""

    def __init__(self, harness, kind: str, session_id: str = ""):
        self.session = harness.session(session_id or harness.router_id)
        self.kind = kind
        self.turn = False
        self.by_hand = False  # The next message sent: its turn run by the test.
        self.waiting: list[str] = []
        self.shown: list[str] = []
        self.unanswered: dict[str, int] = {}  # Words -> how many turns with them get no answer.
        self.lost: set[str] = set()  # Words of sends that never reach it (nor its queue).
        self.loop = asyncio.get_running_loop()
        given = self.session.send

        async def send(prompt, mode=None, attachments=None):
            result = await given(prompt, mode=mode, attachments=attachments)
            if self.by_hand:
                self.by_hand = False
            elif any(words in prompt for words in self.lost):
                pass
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
            self.session.rpc.queue.remove_at = self.remove_at
        else:
            self.session.queue_holds = self.holds

    async def events(self):
        said = SimpleNamespace(value="user.message")
        return [SimpleNamespace(type=said, data=SimpleNamespace(content=t)) for t in self.shown]

    async def pending(self):
        self.listed = list(self.waiting)
        items = [SimpleNamespace(id=str(at), display_text=t) for at, t in enumerate(self.waiting)]
        return SimpleNamespace(items=items, steering_messages=[], in_flight_steering_count=0,
                               withdrawable_turn_message_id=None)  # fmt: skip

    async def remove_at(self, request):
        """One of what it listed as waiting, taken back (Delivery.take_back)."""
        prompt = self.listed[int(request.id)]
        removed = prompt in self.waiting
        if removed:
            self.waiting.remove(prompt)
        return SimpleNamespace(removed=removed)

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

    def end(self, answered: bool, auto: bool = True):
        """`auto`: the turn it takes up next (what waited) runs by itself, else by the test."""
        self.session.emit("assistant.message", content="Done." if answered else "")
        self.session.emit("assistant.turn_end")
        if not answered:
            self.session.emit("session.error", error_type="query", message=NO_ANSWER)
            if self.kind != "copilot":
                self.waiting.clear()  # Given back.
                self.turn = False
                return
        if self.waiting:
            self.run(self.waiting.pop(0), "queued" if self.kind == "copilot" else "", auto)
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
    agent = Agent(harness, kind)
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


INSTRUCTION, MESSAGE, ALSO = "INSTR-A: lint the parser", "MSG-A: and the tokenizer", "ALSO-B: lexer"


@pytest.mark.parametrize("kind", ["copilot", "adapter", "codex-steer"])
@pytest.mark.parametrize("case", ["instruction", "message", "retry-fails"])
async def test_a_worker_turn_given_no_answer_is_tried_again_and_each_message_goes_once(
    harness, monkeypatch, kind, case
):
    """The same for a worker: its turn on its task's instruction (or on the owner's message)
    got no answer while the owner wrote to it. Its retry sent the owner's message again (twice
    in all: Copilot had run it) and never the instruction or message that turn was on."""
    from conftest import call_tool

    monkeypatch.setattr(events, "RETRY_DELAY", 0.05)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    runtime = await echoing(harness)
    made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Lint",
                           instructions=INSTRUCTION, why_new="test")  # fmt: skip
    worker_id = json.loads(made.text_result_for_llm)["session_id"]
    agent = Agent(harness, kind, worker_id)
    worker = agent.session
    failing = INSTRUCTION
    if case == "message":
        agent.run(worker.raw_sent[-1], "idle")  # Its task's turn, answered.
        await quiet(runtime, worker)
        agent.by_hand = True
        await runtime.owner_send(worker_id, MESSAGE)
        failing = MESSAGE
    agent.run(worker.raw_sent[-1], "idle", auto=False)
    await settle(runtime)
    await runtime.owner_send(worker_id, ALSO)
    if case == "retry-fails":
        agent.unanswered[INSTRUCTION] = 1
    agent.end(answered=False)
    await quiet(runtime, worker)

    def times(words: str) -> int:
        return sum(words in prompt for prompt in worker.sent)

    tries = 3 if case == "retry-fails" else 2
    also = {"copilot": 1, "adapter": 2, "codex-steer": tries}[kind]
    assert (times(failing), times(ALSO)) == (tries, also), worker.sent
    owners = [text for kind, text in harness.kinds(worker_id) if kind == "owner"]
    assert owners == ([MESSAGE, ALSO] if case == "message" else [ALSO]), "each once in its chat"
    assert "error" not in [kind for kind, _ in harness.kinds(worker_id)]
    assert set(states(runtime, harness, worker_id).values()) == {"processed"}


@pytest.mark.parametrize("role", ["router", "worker"])
async def test_a_turn_that_ran_a_tool_before_a_steer_is_not_given_again(harness, monkeypatch, role):
    """A turn that ran a tool, then had a message steered into it, got no answer: what it was
    given is never sent again (its tool would run twice), a note asks it to finish what is left.
    The steer had counted it as a turn that ran nothing."""
    from conftest import call_tool

    monkeypatch.setattr(events, "RETRY_DELAY", 0.05)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    runtime = await echoing(harness)
    if role == "router":
        session_id, first = harness.router_id, FIRST
        agent = Agent(harness, "copilot")
        agent.by_hand = True
        await runtime.owner_send(session_id, FIRST)
    else:
        made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Lint",
                               instructions=INSTRUCTION, why_new="test")  # fmt: skip
        session_id, first = json.loads(made.text_result_for_llm)["session_id"], INSTRUCTION
        agent = Agent(harness, "copilot", session_id)
    session = agent.session
    agent.run(session.raw_sent[-1], "idle", auto=False)
    session.emit("tool.execution_start", tool_name="bash", tool_call_id="c1",
                 arguments={"command": "make migrate"})  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id="c1", success=True,
                 result=SimpleNamespace(content="migrated"))  # fmt: skip
    await settle(runtime)
    await runtime.owner_send(session_id, ALSO)
    assert session.modes[-1] == "immediate"
    agent.waiting.remove(session.raw_sent[-1])  # Taken into its turn at its next step.
    agent.shown.append(session.raw_sent[-1])
    session.emit("user.message", content=session.raw_sent[-1],
                 delivery=SimpleNamespace(value="steering"))  # fmt: skip
    await settle(runtime)
    agent.end(answered=False)
    await quiet(runtime, session)
    assert sum(first in prompt for prompt in session.sent) == 1, session.sent
    assert sum(ALSO in prompt for prompt in session.sent) == 1, session.sent
    assert any("finish what is left of it" in prompt for prompt in session.sent), session.sent


@pytest.mark.parametrize("reported", [False, True], ids=["goes-again", "reported-since"])
async def test_a_worker_turn_given_no_answer_goes_again_once_the_turn_after_it_is_over(
    harness, monkeypatch, reported
):
    """Copilot ran the owner's message that came during the failed turn (that turn in view) for
    longer than the retry waits: the retry found it at work and never went. Now the failed
    turn's instruction goes once that turn is over, with a note that it took up others since;
    not if that turn reported its task (it would do that work twice)."""
    from conftest import call_tool

    monkeypatch.setattr(events, "RETRY_DELAY", 0.05)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    runtime = await echoing(harness)
    made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Lint",
                           instructions=INSTRUCTION, why_new="test")  # fmt: skip
    worker_id = json.loads(made.text_result_for_llm)["session_id"]
    agent = Agent(harness, "copilot", worker_id)
    worker = agent.session
    agent.run(worker.raw_sent[-1], "idle", auto=False)
    await settle(runtime)
    await runtime.owner_send(worker_id, ALSO)
    agent.end(answered=False, auto=False)
    await wait(runtime, 0.3)  # Longer than the retry waits.
    if reported:
        await call_tool(runtime, "report", worker_id, status="done", summary="Linted: no issues.")
        await settle(runtime)
    agent.end(answered=True)
    await quiet(runtime, worker)
    given = [prompt for prompt in worker.sent if INSTRUCTION in prompt]
    assert len(given) == (1 if reported else 2), worker.sent
    if not reported:
        assert "you have taken up other messages since" in given[-1]
    assert sum(ALSO in prompt for prompt in worker.sent) == 1, worker.sent
    assert "error" not in [kind for kind, _ in harness.kinds(worker_id)]


async def test_a_worker_stopped_before_its_failed_turn_goes_again_has_it_with_its_next_message(
    harness, monkeypatch
):
    """Stopped while its failed turn waits to be tried again: no turn by itself, and not lost;
    it goes with the owner's next message, as what a stopped worker never received does."""
    from conftest import call_tool

    monkeypatch.setattr(events, "RETRY_DELAY", 0.2)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    runtime = await echoing(harness)
    made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Lint",
                           instructions=INSTRUCTION, why_new="test")  # fmt: skip
    worker_id = json.loads(made.text_result_for_llm)["session_id"]
    agent = Agent(harness, "adapter", worker_id)
    worker = agent.session
    agent.run(worker.raw_sent[-1], "idle", auto=False)
    await settle(runtime)
    agent.end(answered=False)
    for _ in range(20):  # (Not settle: that waits for the retry too.)
        await asyncio.sleep(0.005)
    assert runtime.states[worker_id].retrying, "its retry waits"
    await runtime.workers.interrupt(worker_id)
    await wait(runtime, 0.5)  # Past the retry's wait.
    assert sum(INSTRUCTION in prompt for prompt in worker.sent) == 1, worker.sent
    [instruction] = [m for m in harness.store.messages(worker_id) if INSTRUCTION in m["text"]]
    marks = runtime.delivery.delivery_marks(worker_id)
    assert runtime.delivery.delivery_of(instruction, marks) == "held"
    await runtime.owner_send(worker_id, ALSO)
    await quiet(runtime, worker)
    assert sum(INSTRUCTION in prompt for prompt in worker.sent) == 2, worker.sent
    [next_message] = [prompt for prompt in worker.sent if ALSO in prompt]
    assert INSTRUCTION in next_message


STEER, GO = "STEER-C: and the docs", "GO-D: go on"


async def steered_with_a_retry(harness, monkeypatch, kind: str = "copilot", lost: bool = False):
    """A worker whose turn on its task's instruction got no answer: what the owner sent during
    it (ALSO) is the next turn (Copilot runs it; an adapter gives it back and the echo check
    sends it again), and the owner's next message (STEER), steered into that turn, carries the
    instruction again (one send, not shown yet)."""
    from conftest import call_tool

    monkeypatch.setattr(events, "RETRY_DELAY", 0.05 if kind == "copilot" else 0.5)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    runtime = await echoing(harness)
    made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Lint",
                           instructions=INSTRUCTION, why_new="test")  # fmt: skip
    worker_id = json.loads(made.text_result_for_llm)["session_id"]
    agent = Agent(harness, kind, worker_id)
    if lost:
        agent.lost.add(STEER)
    agent.run(agent.session.raw_sent[-1], "idle", auto=False)
    await settle(runtime)
    await runtime.owner_send(worker_id, ALSO)
    if kind == "copilot":
        agent.end(answered=False, auto=False)  # Copilot runs ALSO next; its turn goes on.
        await settle(runtime)  # (The retry finds it at work.)
    else:
        also = agent.session.raw_sent[-1]
        agent.by_hand = True  # Its turn on ALSO, sent again, goes on until the test ends it.
        agent.end(answered=False)
        for _ in range(200):  # (Not settle: that waits for the retry too.)
            await asyncio.sleep(0.005)
            if agent.session.raw_sent.count(also) == 2:
                break
        agent.run(also, "", auto=False)
        for _ in range(20):
            await asyncio.sleep(0.005)
    await runtime.owner_send(worker_id, STEER)
    sent = agent.session.sent[-1]
    assert INSTRUCTION in sent and STEER in sent and ALSO not in sent
    return runtime, agent, worker_id


@pytest.mark.parametrize(
    ("how", "kind"),
    [("stop", "copilot"), ("stop", "adapter"), ("paused", "copilot"), ("paused", "adapter"),
     ("take-back", "copilot")],
)  # fmt: skip
async def test_a_retry_steered_with_a_new_message_then_stopped_sends_again_only_those(
    harness, monkeypatch, how, kind
):
    """Review of the 0.1.66 retry: a send that gives a failed turn's message again (INSTR) with
    a new one (STEER) is not a run of consecutive messages: ALSO, between them, was the turn's
    that it was steered into. Stopped or paused before it showed, or taken back from Copilot's
    queue (its turn ended with a command left running), the send's first message was where
    what it had not seen began, so ALSO went again, answered twice. Only what that send carried
    goes again now."""
    runtime, agent, worker_id = await steered_with_a_retry(harness, monkeypatch, kind)
    worker = agent.session
    if how == "take-back":
        # Its turn over with a command left running (Events.held_idle): what Copilot queued
        # for it is taken back and sent again at once.
        assert await runtime.delivery.take_back(worker_id, worker)
        going = worker.sent[-1]
    else:
        if how == "stop":
            await runtime.workers.interrupt(worker_id)
        else:
            runtime.workers.paused(worker_id, "its plan's limit", "Paused: its plan's limit.")
        agent.waiting.clear()  # Its agent dropped what its stopped turn had not taken up.
        agent.turn = False
        worker.emit("assistant.turn_end")
        worker.emit("session.idle")
        await settle(runtime)
        await runtime.owner_send(worker_id, GO)
        await quiet(runtime, worker)
        [going] = [prompt for prompt in worker.sent if GO in prompt]
    # (An adapter's ALSO went twice: given back, then taken.)
    assert sum(ALSO in prompt for prompt in worker.sent) == (1 if kind == "copilot" else 2)
    assert INSTRUCTION in going and STEER in going, going


async def test_a_retry_that_never_shows_says_only_what_it_carried_did_not_get_through(
    harness, monkeypatch
):
    """The same send, never shown nor queued, sent again twice: what it carried is said not to
    have got through, not ALSO between them (the turn on it had it): it was marked so and an
    alert asked the owner to send it again."""
    runtime, _agent, worker_id = await steered_with_a_retry(harness, monkeypatch, lost=True)
    for _ in range(200):
        await wait(runtime, 0.02)
        if "error" in [kind for kind, _ in harness.kinds(worker_id)]:
            break
    marks = runtime.delivery.delivery_marks(worker_id)
    shown = {
        text: runtime.delivery.delivery_of(m, marks)
        for m in harness.store.messages(worker_id)
        for text in (INSTRUCTION, ALSO, STEER)
        if text in m["text"] and m["kind"] in {"owner", "router"}
    }
    assert shown[INSTRUCTION] == shown[STEER] == "undelivered", shown
    assert shown[ALSO] != "undelivered", shown


@pytest.mark.parametrize("role", ["router", "worker"])
async def test_what_an_adapter_gave_back_from_a_failed_turn_goes_at_once(
    harness, monkeypatch, role
):
    """Another agent's adapter (Claude's, Codex's) keeps what is sent during a turn for after it;
    the turn failed (no answer, tried again) and it gave that back. Only the echo check sent it
    again: half a minute later (ECHO_CHECK, then as long again), the failed turn tried again
    long before. Copilot runs it right after the failed turn, and so does Chief of Staff now."""
    from conftest import call_tool

    monkeypatch.setattr(delivery, "ECHO_CHECK", 20.0)  # As it is (this file's is short).
    monkeypatch.setattr(events, "RETRY_DELAY", 1.0)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    runtime = await echoing(harness)
    if role == "router":
        session_id, first, second = harness.router_id, FIRST, SECOND
        agent = Agent(harness, "adapter")
        agent.by_hand = True
        await runtime.owner_send(session_id, FIRST)
    else:
        made = await call_tool(runtime, "spawn_worker", harness.router_id, title="Lint",
                               instructions=INSTRUCTION, why_new="test")  # fmt: skip
        session_id, first, second = (
            json.loads(made.text_result_for_llm)["session_id"],
            INSTRUCTION,
            ALSO,
        )
        agent = Agent(harness, "adapter", session_id)
    session = agent.session
    agent.run(session.raw_sent[-1], "idle", auto=False)
    await settle(runtime)
    await runtime.owner_send(session_id, second)
    assert agent.waiting, "kept for after its turn"
    agent.end(answered=False)  # Given back.
    for _ in range(100):  # (Not settle: that waits for the retry too.)
        await asyncio.sleep(0.005)
        if sum(second in prompt for prompt in session.sent) == 2:
            break
    assert sum(second in prompt for prompt in session.sent) == 2, "at once"
    assert sum(first in prompt for prompt in session.sent) == 1, "the retry comes after it"
    await quiet(runtime, session)
    assert sum(first in prompt for prompt in session.sent) == 2, session.sent
    assert sum(second in prompt for prompt in session.sent) == 2, session.sent


async def test_two_messages_while_a_background_step_gives_up_its_slot_keep_the_workers(
    harness, monkeypatch
):
    """0.1.83 N7: both of the owner's messages wait for a background step to give up its slot,
    both find the worker at rest, and the first sends both. The second has nothing left to send;
    its turn runs on all the same, and its slot stays taken."""
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Lint")
    session = harness.session(worker)
    task = runtime.tasks.current(worker)
    await call_tool(runtime, "report", worker, status="done", task_id=task["id"],
                    summary="Linted.")  # fmt: skip
    session.emit("session.idle")
    await settle(runtime)
    assert not runtime.states[worker].busy
    given_up, waiting = asyncio.Event(), asyncio.Barrier(3)

    async def yield_steps(row):
        await waiting.wait()
        await given_up.wait()

    monkeypatch.setattr(runtime.workers, "yield_steps", yield_steps)
    monkeypatch.setitem(runtime.shepherd.stepping, "another", "step")
    before = len(session.sent)
    both = [asyncio.create_task(runtime.owner_send(worker, text)) for text in ("First.", "Second.")]
    await asyncio.wait_for(waiting.wait(), 10)
    given_up.set()
    await asyncio.gather(*both)
    [sent] = session.sent[before:]
    assert "First." in sent and "Second." in sent
    assert harness.store.session(worker)["status"] == "working"
    assert runtime.states[worker].busy, "its turn runs: its slot is taken"


@pytest.mark.parametrize("how", ["sent at once", "sent once it has a slot", "to the Router"])
async def test_a_worker_the_owner_stops_as_their_message_leaves_is_not_left_working(
    harness, monkeypatch, how
):
    """0.1.83 RC1 QA, M5: Stop while a message is on its way to its agent, which starts no turn on
    it: the send's end said "working", and no turn's end came to take that back."""
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Lint")
    if how == "to the Router":
        worker = harness.router_id
    fake = harness.session(worker)
    fake.emit("session.idle")
    await settle(runtime)
    send, begun, admitted = fake.send, asyncio.Event(), asyncio.Event()

    async def waits(*args, **kwargs):
        begun.set()
        await admitted.wait()
        return await send(*args, **kwargs)

    fake.send = waits
    if how != "sent once it has a slot":
        sending = asyncio.create_task(runtime.owner_send(worker, "Look at the tests too"))
    else:
        wants, full = runtime.workers.claim_slot, {"is": True}

        async def claim(session_id):
            return False if full["is"] else await wants(session_id)

        monkeypatch.setattr(runtime.workers, "claim_slot", claim)
        await runtime.owner_send(worker, "Look at the tests too")
        runtime.update_session(worker, status="idle")
        full["is"] = False
        sending = asyncio.create_task(runtime.delivery.resume(worker))
    await asyncio.wait_for(begun.wait(), 10)
    await runtime.workers.interrupt(worker)
    admitted.set()
    await asyncio.wait_for(sending, 10)
    await settle(runtime)
    assert harness.store.session(worker)["status"] == "idle"
    await runtime.owner_send(worker, "Now go on")
    assert harness.store.session(worker)["status"] == "working", "the next one as usual"
