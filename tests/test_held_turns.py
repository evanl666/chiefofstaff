"""Bug E13: a worker that left a command running attached in the background (a dev server)
ended its turn, but Copilot defers session.idle until that command ends. Chief of Staff took it
to be working for ever ("Thinking…"), and what was sent to it then was lost."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import call_tool, settle
from test_progress import busy_worker, spawn

from chiefofstaff import delivery, events


async def docs(runtime, harness, worker):
    """The Router gives it a second task."""
    await call_tool(runtime, "message_session", harness.router_id, session_id=worker, task="new",
                    why_new="test", earlier="keep", title="Docs",
                    text="Then write the docs.")  # fmt: skip


@pytest.fixture(autouse=True)
def promptly(monkeypatch):
    monkeypatch.setattr(events, "HELD_AFTER_IDLE", 0)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)


async def held_worker(runtime, harness, title):
    """A worker whose turn ended (it asked a question) with a dev server left running."""
    worker, session, task = await busy_worker(runtime, harness, title)
    session.background = {"devsrv9": "running"}
    await call_tool(runtime, "report", worker, status="question", summary="Push it?")
    # Copilot's loop is idle (after its last step's end, see the next tests); no session.idle:
    # the server holds it.
    session.emit("assistant.idle")
    await settle(runtime)
    return worker, session, task


async def test_a_turn_held_by_a_command_left_running_ends_and_the_owner_reaches_it(
    harness, monkeypatch
):
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    state = runtime.states[worker]
    assert harness.store.session(worker)["status"] != "working", "not Thinking… for ever"
    assert not state.busy and state.held
    assert harness.store.get(f"idle:{worker}"), "its turn's end was taken"
    assert runtime.view(harness.store.session(worker))["background"]

    await runtime.owner_send(worker, "lgtm, push")
    assert "lgtm, push" in session.sent[-1]
    assert session.modes[-1] == "immediate", "queued, it would wait for the server to end"
    await docs(runtime, harness, worker)
    assert session.modes[-1] == "immediate", "the Router's too"
    session.emit("user.message", content=session.sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    assert not state.held and state.busy, "at work again"
    assert harness.store.session(worker)["status"] == "working"


async def test_the_session_idle_held_back_is_no_second_end_of_its_turn(harness, monkeypatch):
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    marked = harness.store.get(f"idle:{worker}")
    runtime.add_message(worker, "notice", "later")
    session.background = {"devsrv9": "completed"}  # The server ends.
    session.emit("session.idle")
    await settle(runtime)
    assert harness.store.get(f"idle:{worker}") == marked
    assert not runtime.states[worker].held


async def test_a_new_turn_or_a_session_idle_is_no_held_turn(harness, monkeypatch):
    runtime = await harness.connect()
    worker, session, _ = await busy_worker(runtime, harness, "Build")
    session.background = {"0": "running"}
    # One step ends and the next starts at once: its turn goes on.
    session.emit("assistant.turn_end")
    session.emit("assistant.turn_start")
    await settle(runtime)
    assert runtime.states[worker].busy and not runtime.states[worker].held
    assert harness.store.session(worker)["status"] == "working"


async def test_what_copilot_queued_behind_a_command_left_running_is_sent_again(
    harness, monkeypatch
):
    """Sent queued while it worked, a message waits in Copilot's queue for the command it left
    running, and Copilot says no assistant.idle then: its last step's end is the turn's end."""
    runtime = await harness.connect()
    harness.client.capabilities = replace(harness.client.capabilities, echoes=True)
    worker, session, _ = await busy_worker(runtime, harness, "Preview")
    await docs(runtime, harness, worker)
    assert session.modes[-1] == "enqueue", "a separate task waits for the turn to end"
    session.queued = {"1": session.raw_sent[-1]}
    session.background = {"devsrv9": "running"}
    session.emit("assistant.turn_end")
    await settle(runtime)
    assert session.queued == {}, "taken back from Copilot's queue"
    assert sum("Then write the docs." in sent for sent in session.sent) == 2
    assert session.modes[-1] == "immediate"
    assert session.background == {"devsrv9": "running"}, "its server goes on"
    # Its turn goes on with it, as it would have but for the server: no end of a turn, so
    # nothing it said is filed as the Docs task's report, and it is not asked for one.
    assert harness.store.session(worker)["status"] == "working"
    assert runtime.states[worker].busy and runtime.states[worker].held
    given = runtime.tasks.current(worker)
    assert given["title"] == "Docs" and given["status"] == "running" and not given["result"]
    assert not [m for m in harness.store.messages(worker) if m["meta"].get("report_nudge")]


async def test_a_copilot_that_cannot_say_what_it_queued_has_the_command_stopped(
    harness, monkeypatch
):
    runtime = await harness.connect()
    harness.client.capabilities = replace(harness.client.capabilities, echoes=True)
    worker, session, _ = await busy_worker(runtime, harness, "Preview")
    del session.rpc.queue
    await docs(runtime, harness, worker)
    session.background = {"devsrv9": "running"}
    session.emit("assistant.turn_end")
    await settle(runtime)
    assert session.background == {"devsrv9": "cancelled"}, "Copilot then starts on its queue"
    assert ("notice", delivery.HELD_STOPPED) in harness.kinds(worker)


async def test_a_message_held_by_a_command_left_running_stops_it_instead_of_failing(
    harness, monkeypatch
):
    """A message that never started a turn while a command runs in the background (a session
    resumed so, say): no "check its MCP settings" failure; the command is stopped."""
    monkeypatch.setattr(delivery, "START_CHECK", 3600)
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Preview")
    session = harness.session(worker)

    async def nothing():
        return []

    session.get_events = nothing
    session.background = {"devsrv9": "running"}
    runtime.states[worker].awaiting = ("sent", 0)
    await runtime.delivery.check_started(worker, session, "sent")
    assert session.background == {"devsrv9": "cancelled"}
    assert harness.store.session(worker)["status"] != "failed"
    assert runtime.states[worker].awaiting == ("sent", 0), "checked on again later"


async def test_cancelling_the_task_of_a_held_worker_stops_its_command(harness, monkeypatch):
    """Else the command ends later (killed for its port) and wakes it on a cancelled task."""
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    await docs(runtime, harness, worker)
    session.emit("user.message", content=session.sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    await call_tool(runtime, "report", worker, status="question", summary="Which docs?",
                    task_id=runtime.tasks.current(worker)["id"])  # fmt: skip
    session.emit("assistant.turn_end")
    session.emit("assistant.idle")
    await settle(runtime)
    assert runtime.states[worker].held
    assert harness.store.session(worker)["status"] != "working"
    await runtime.task_actions.cancel(runtime.tasks.current(worker)["id"], "not now")
    assert session.background == {"devsrv9": "cancelled"}


async def test_closing_a_held_worker_stops_its_command(harness):
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    await runtime.workers.close(worker)
    assert session.background == {"devsrv9": "cancelled"}


async def test_a_new_copilot_connection_holds_nothing(harness):
    """Its commands ended with the Copilot CLI it was connected to: messages queue again."""
    runtime = await harness.connect()
    worker, _, _ = await held_worker(runtime, harness, "Preview")
    await runtime.reconnect()
    assert not runtime.states[worker].held


async def test_a_send_under_way_as_its_turn_ends_is_taken_back_too(harness):
    """What was being sent as its turn ended reaches Copilot's queue after: taken back all
    the same, not left there behind the server."""
    import asyncio

    runtime = await harness.connect()
    harness.client.capabilities = replace(harness.client.capabilities, echoes=True)
    worker, session, _ = await busy_worker(runtime, harness, "Preview")
    gate = asyncio.Event()
    sent = session.send

    async def slow(prompt, mode=None, attachments=None):
        if mode == "enqueue":
            await gate.wait()
            session.queued["7"] = prompt
        return await sent(prompt, mode, attachments)

    session.send = slow
    session.background = {"devsrv9": "running"}
    sending = asyncio.ensure_future(docs(runtime, harness, worker))
    await settle(runtime)
    session.emit("assistant.turn_end")
    await asyncio.sleep(0.05)
    gate.set()
    await sending
    await settle(runtime)
    assert session.queued == {}
    assert session.modes[-2:] == ["enqueue", "immediate"]
    assert runtime.states[worker].busy and runtime.states[worker].held


async def test_a_sub_agents_last_step_is_not_the_end_of_its_turn(harness):
    runtime = await harness.connect()
    worker, session, _ = await busy_worker(runtime, harness, "Explore")
    session.background = {"agent1": "running"}
    session.emit("assistant.turn_end", parent_tool_call_id="sub1")
    session.emit("assistant.idle", parent_tool_call_id="sub1")
    await settle(runtime)
    assert runtime.states[worker].busy and not runtime.states[worker].held
    assert harness.store.session(worker)["status"] == "working"


async def test_only_what_holds_the_session_counts_as_running_in_the_background():
    from chiefofstaff.backend import running_background

    def task(status, execution_mode=None, attachment_mode=None):
        return SimpleNamespace(status=status, execution_mode=execution_mode,
                               attachment_mode=attachment_mode)  # fmt: skip

    async def listed():
        return SimpleNamespace(tasks=[
            task("running", "sync", "attached"),  # A call its turn waits for.
            task("running", "background", "detached"),  # Started detached: holds nothing.
            task("completed", "background", "attached"),
            task("running", "background", "attached"),  # A dev server left attached.
            task("running"),  # A sub-agent (a Copilot that says no more).
        ])  # fmt: skip

    session = SimpleNamespace(rpc=SimpleNamespace(tasks=SimpleNamespace(list=listed)))
    assert await running_background(session) == 2


async def woken(runtime, session):
    """Copilot says a command it left running ended, and it starts a turn on its own."""
    session.aborted = False
    ended = SimpleNamespace(type="shell_completed", shell_id="s1", exit_code=0)
    event = SimpleNamespace(
        type=SimpleNamespace(value="system.notification"), data=SimpleNamespace(kind=ended)
    )
    for handler in session.handlers:
        handler(event)
    session.emit("assistant.turn_start")
    await settle(runtime)


async def test_a_stopped_worker_does_not_go_on_by_itself_when_its_command_ends(harness):
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    task = runtime.tasks.current(worker)
    await runtime.task_actions.follow_up(task["id"], "Yes, push it.")
    session.emit("user.message", content=session.sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    await runtime.workers.interrupt(worker)
    assert runtime.tasks.get(task["id"])["status"] == "waiting", "stopped"
    session.emit("session.idle")
    await settle(runtime)
    await woken(runtime, session)
    assert session.aborted, "nothing to go on with: stopped again"
    assert harness.kinds(worker)[-1][1].startswith("It started again on its own")
    session.emit("session.idle")
    await settle(runtime)
    assert not [m for m in harness.store.messages(worker) if m["meta"].get("report_nudge")]
    assert harness.store.session(worker)["status"] != "working"


async def test_a_cancelled_worker_does_not_go_on_by_itself(harness):
    runtime = await harness.connect()
    _, session, task = await busy_worker(runtime, harness, "Preview")
    await runtime.task_actions.cancel(task["id"], "not now")
    session.emit("session.idle")
    await settle(runtime)
    await woken(runtime, session)
    assert session.aborted


async def test_a_worker_at_work_woken_by_its_command_goes_on(harness):
    """Its task is open: a command it waited on ended, and it goes on with it."""
    runtime = await harness.connect()
    worker, session, _ = await busy_worker(runtime, harness, "Build")
    session.emit("session.idle")
    await settle(runtime)
    await woken(runtime, session)
    assert not session.aborted
    assert harness.store.session(worker)["status"] == "working"


async def test_stopping_a_held_worker_says_so_and_stops_its_command(harness):
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    assert harness.store.session(worker)["status"] != "working"
    await runtime.workers.interrupt(worker)
    assert session.background == {"devsrv9": "cancelled"}
    assert ("notice", "Stopped by you.") in harness.kinds(worker)


async def test_a_turn_the_owner_starts_in_a_terminal_after_a_stop_goes_on(harness):
    """A message started it (typed in their terminal): not a turn it started on its own."""
    runtime = await harness.connect()
    _, session, task = await busy_worker(runtime, harness, "Preview")
    await runtime.task_actions.cancel(task["id"], "not now")
    session.emit("session.idle")
    await settle(runtime)
    ended = SimpleNamespace(type="shell_completed", shell_id="s1", exit_code=0)
    event = SimpleNamespace(
        type=SimpleNamespace(value="system.notification"), data=SimpleNamespace(kind=ended)
    )
    for handler in session.handlers:
        handler(event)
    session.aborted = False
    session.emit("user.message", content="Try the other port.")
    session.emit("assistant.turn_start")
    await settle(runtime)
    assert not session.aborted


async def test_a_held_session_is_not_let_go_of_until_its_command_ends(harness):
    """Live (round 10): its instructions changed while a command it left running went on; it
    was reconnected at once, and that command's end never woke it (8 minutes, until the
    Watchdog). Nor may a quiet worker's session be freed meanwhile."""
    import time

    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    await runtime.refresh_session(harness.store.session(worker))
    assert runtime.states.handle(worker) is session, "its session kept"
    assert runtime.states[worker].stale, "reconnected once it is free"
    assert await runtime.workers.release_idle(time.time() + 86400) == []
    session.background = {"devsrv9": "completed"}
    session.emit("session.idle")
    await settle(runtime)
    assert runtime.states.handle(worker) is not session, "free now: reconnected"


async def test_a_turn_held_while_its_instructions_changed_reconnects_only_once_free(harness):
    runtime = await harness.connect()
    worker, session, _ = await busy_worker(runtime, harness, "Preview")
    runtime.states[worker].stale = True  # Changed during its turn.
    session.background = {"devsrv9": "running"}
    await call_tool(runtime, "report", worker, status="question", summary="Push it?")
    session.emit("assistant.idle")
    await settle(runtime)
    assert runtime.states[worker].held and runtime.states.handle(worker) is session
    session.background = {"devsrv9": "completed"}
    session.emit("session.idle")
    await settle(runtime)
    assert runtime.states.handle(worker) is not session


async def test_saving_slack_settings_does_not_let_go_of_a_held_worker(harness):
    runtime = await harness.connect()
    worker, session, _ = await held_worker(runtime, harness, "Preview")
    harness.store.execute("UPDATE sessions SET slack=1 WHERE id=?", (worker,))
    await runtime.refresh_slack()
    assert runtime.states.handle(worker) is session and runtime.states[worker].stale


async def test_a_detached_session_holds_nothing(harness):
    runtime = await harness.connect()
    worker, _, _ = await held_worker(runtime, harness, "Preview")
    await runtime.detach(worker)
    assert not runtime.states[worker].held


async def test_a_worker_waiting_on_its_command_is_not_asked_for_a_report_meanwhile(harness):
    """Live (round 10): "Waiting for `sleep 75` to finish", its turn over and that command
    still running: asked for a report then, it reported work in the middle of it (and its
    other task again at the end). It is asked only if it does not go on once it ends."""
    runtime = await harness.connect()
    worker, session, _ = await busy_worker(runtime, harness, "Build")
    session.background = {"0": "running"}
    session.emit("assistant.message", content="Waiting for `sleep 75` to finish.")
    session.emit("assistant.idle")
    await settle(runtime)
    assert runtime.states[worker].held

    def nudged():
        return [m for m in harness.store.messages(worker) if m["meta"].get("report_nudge")]

    assert not nudged()
    session.background = {"0": "completed"}
    session.emit("session.idle")  # It did not go on.
    await settle(runtime)
    assert nudged(), "its turn is over now: asked"


# 0.1.66 RC4 live QA B3 (C20 run 2): a worker's `sleep 100`, as Copilot ran it, and its own words
# when the owner's message steered into that step moved the command to the background (CLI
# 1.0.118, the run's events).
SLEEP = "toolu_01YN9934gac7nusUEaVDigm3"
MOVED = (
    "<command with shellId: 0 moved to background by the user. You will be automatically "
    "notified when it completes. The user has already seen a UI confirmation — do NOT respond to "
    "them about this and do NOT call any more tools for this command. Wait for the user's next "
    "instruction.>"
)
FIB = "1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144"
ALSO = "Please also include the 13th Fibonacci number in your report."
ENDED = "\n<shellId: 0 completed with exit code 0>"


def notify_ended(session, shell: str):
    """Copilot's notice that a command it left running ended (system.notification)."""
    kind = SimpleNamespace(type="shell_completed", shell_id=shell, exit_code=0)
    event = SimpleNamespace(
        type=SimpleNamespace(value="system.notification"),
        data=SimpleNamespace(content="Shell command completed", kind=kind),
    )
    for handler in session.handlers:
        handler(event)


async def in_sleep(runtime, harness):
    """The live QA's worker, in its first step: `sleep 100`."""
    worker = await spawn(
        runtime, harness.router_id, "Write first 12 Fibonacci numbers to fib.txt",
        instructions="Run `sleep 100`, then write the first 12 Fibonacci numbers (starting 1, 1) "
        "to fib.txt and report them.",
    )  # fmt: skip
    session = harness.session(worker)
    session.emit("user.message", content=session.sent[0])
    session.emit("assistant.turn_start", turn_id="0")
    await settle(runtime)
    runtime.update_session(worker, status="working")
    arguments = {"command": "sleep 100", "description": "Sleep 100 seconds as asked",
                 "initial_wait": 120}  # fmt: skip
    session.emit("tool.execution_start", tool_name="bash", arguments=arguments,
                 tool_call_id=SLEEP)  # fmt: skip
    await settle(runtime)
    return worker, session


async def test_a_message_steered_into_a_command_tells_the_worker_to_wait_for_it(harness):
    """0.1.66 RC4 live QA B3: the owner's message to a worker in a long command steers in at
    once, and Copilot moves that command to the background; the worker heard nothing of it from
    Chief of Staff, answered, and reported its task without the command's result. What it is
    sent says its step goes on in the background, and to wait for its result and read it before
    it reports anything that depends on it."""
    runtime = await harness.connect()
    worker, session = await in_sleep(runtime, harness)
    await runtime.owner_send_to(harness.router_id, worker, ALSO)
    assert session.modes[-1] == "immediate", "steered in at once"
    told = session.sent[-1]
    assert ALSO in told
    assert "`sleep 100`" in told and "still running in the background" in told, told
    assert "wait for it to end and read its result" in told
    assert "before you report anything that depends on it" in told
    # Claude may move such a command (2.1.335: one that sleeps); Codex reads it after the step.
    harness.store.set(f"agent:{worker}", "claude")
    assert runtime.steer_note(worker).startswith("If the step you were in, `sleep 100`, was moved")
    harness.store.set(f"agent:{worker}", "codex")
    assert runtime.steer_note(worker) == ""
    harness.store.delete(f"agent:{worker}")
    # Between steps, nothing goes on in the background: nothing said of it.
    session.emit("tool.execution_complete", tool_call_id=SLEEP, success=True,
                 result=SimpleNamespace(content=ENDED))  # fmt: skip
    await settle(runtime)
    await runtime.owner_send_to(harness.router_id, worker, "And the 14th.")
    assert "still running in the background" not in session.sent[-1]


async def test_a_worker_reports_its_task_once_the_command_moved_to_the_background_ended(harness):
    """0.1.66 RC4 live QA B3, Copilot's events as they came (C20 run 2): `sleep 100`; the owner's
    message steered in; Copilot moved the command to the background; the worker wrote fib.txt
    and reported done 1.5 min before the command ended ("I wrote the file without separately
    confirming it finished"). Its result is not taken while the command it ran for this task
    runs on: it is told which, and to wait for it (or say what is pending); once the command
    ended (Copilot's notice, then read_bash), its report is."""
    runtime = await harness.connect()
    worker, session = await in_sleep(runtime, harness)
    task = runtime.tasks.current(worker)
    await runtime.owner_send_to(harness.router_id, worker, ALSO)
    session.background = {"0": "running"}  # Copilot's task for its shell, as it lists it.
    session.emit("tool.execution_complete", tool_call_id=SLEEP, success=True,
                 result=SimpleNamespace(content=MOVED))  # fmt: skip
    session.emit("assistant.turn_end", turn_id="0")
    session.emit("assistant.turn_start", turn_id="1")
    session.emit("user.message", content=session.sent[-1])
    made = {"path": "fib.txt", "file_text": "\n".join(FIB.split(", ")) + "\n"}
    session.emit("tool.execution_start", tool_name="create", arguments=made,
                 tool_call_id="toolu_create")  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id="toolu_create", success=True,
                 result=SimpleNamespace(content="Created file fib.txt"))  # fmt: skip
    session.emit("assistant.turn_end", turn_id="1")
    session.emit("assistant.turn_start", turn_id="2")
    await settle(runtime)
    early = await call_tool(
        runtime, "report", worker, status="done", changed_code=True,
        summary=f"Wrote fib.txt (one number per line): {FIB}. The 13th Fibonacci number is "
        "**233** (not written to the file, as asked). Note: the `sleep 100` was moved to the "
        "background by the UI; I wrote the file without separately confirming it finished.",
    )  # fmt: skip
    assert early.result_type == "failure", "taken while the command it ran runs on"
    assert "`sleep 100`" in early.error and "still running in the background" in early.error
    assert "read_bash" in early.error and 'status="progress"' in early.error
    assert runtime.tasks.get(task["id"])["status"] == "running"
    assert not runtime.tasks.get(task["id"])["result"]
    failed = await call_tool(runtime, "report", worker, status="failed", summary="Gave up.")
    assert failed.result_type == "failure", "a result too"
    pending = await call_tool(
        runtime, "report", worker, status="progress", summary="fib.txt is written; still waiting."
    )
    assert pending.result_type == "success", pending.error
    session.background = {"0": "completed"}
    notify_ended(session, "0")
    session.emit("assistant.turn_start", turn_id="0")
    session.emit("tool.execution_start", tool_name="read_bash",
                 arguments={"shellId": "0", "delay": 0}, tool_call_id="r1")  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id="r1", success=True,
                 result=SimpleNamespace(content=ENDED))  # fmt: skip
    await settle(runtime)
    ran = harness.store.one("SELECT * FROM commands WHERE call_id=?", (SLEEP,))
    assert ran["ended_at"] and ran["exit_code"] == 0
    # One it started in the background itself (a server to try fib.txt with) holds nothing.
    session.emit("tool.execution_start", tool_name="bash", tool_call_id="toolu_serve",
                 arguments={"command": "python3 -m http.server 8000", "mode": "async"})  # fmt: skip
    serving = SimpleNamespace(content="<command started in background with shellId: 1>")
    session.emit("tool.execution_complete", tool_call_id="toolu_serve", success=True,
                 result=serving)  # fmt: skip
    await settle(runtime)
    done = await call_tool(
        runtime, "report", worker, status="done", changed_code=True,
        summary=f"`sleep 100` finished (exit 0). Then I wrote fib.txt (one number per line): "
        f"{FIB}. The 13th Fibonacci number is **233** (not written to the file, as asked).",
    )  # fmt: skip
    assert done.result_type == "success", done.error
    assert runtime.tasks.get(task["id"])["status"] == "review"


async def test_a_moved_command_copilot_says_runs_no_more_holds_no_report(harness):
    """B3: its receipt left open (Copilot's notice of its end lost: a stop cancelled it, say), a
    command Copilot lists as running no more holds the worker's report back no longer."""
    runtime = await harness.connect()
    worker, session = await in_sleep(runtime, harness)
    await runtime.owner_send_to(harness.router_id, worker, ALSO)
    session.emit("tool.execution_complete", tool_call_id=SLEEP, success=True,
                 result=SimpleNamespace(content=MOVED))  # fmt: skip
    session.emit("user.message", content=session.sent[-1])
    await settle(runtime)
    session.background = {"0": "cancelled"}
    said = f"Wrote fib.txt: {FIB}. The 13th Fibonacci number is 233."
    done = await call_tool(runtime, "report", worker, status="done", summary=said)
    assert done.result_type == "success", done.error


async def test_the_end_of_a_moved_command_told_before_the_result_that_moved_it_settles_it(harness):
    """B3, in the other order: the end of a command moved to the background, told before the
    result that said it was moved (as Claude may tell it; Copilot 1.0.118-1.0.120 tell it after,
    in every race tried), was of no command running there yet and was dropped. Its receipt said
    it ran on for good, and the report of its task waited for it while a server the worker
    started ran on. Kept, that end settles it once the result comes."""
    runtime = await harness.connect()
    worker, session = await in_sleep(runtime, harness)
    await runtime.owner_send_to(harness.router_id, worker, ALSO)
    session.background = {"0": "completed", "1": "running"}
    notify_ended(session, "0")
    session.emit("tool.execution_complete", tool_call_id=SLEEP, success=True,
                 result=SimpleNamespace(content=MOVED))  # fmt: skip
    session.emit("user.message", content=session.sent[-1])
    await settle(runtime)
    ran = harness.store.one("SELECT * FROM commands WHERE call_id=?", (SLEEP,))
    assert ran["ended_at"] and ran["exit_code"] == 0, "its end, kept, settles it"
    said = f"Wrote fib.txt: {FIB}. The 13th Fibonacci number is 233."
    done = await call_tool(runtime, "report", worker, status="done", summary=said)
    assert done.result_type == "success", done.error


@pytest.mark.parametrize(
    ("listed", "commands", "holds"),
    [
        ({"0": "completed", "1": "running"}, {}, False),  # Ended: its notice lost.
        ({"1": "running"}, {}, False),  # No such shell: gone with its process.
        ({"0": "running", "1": "running"}, {}, True),
        ({"7": "running"}, {"7": "sleep 100"}, True),  # Its command, under another id.
    ],
)
async def test_a_moved_command_copilot_lists_as_ended_or_gone_never_holds_a_report(
    harness, listed, commands, holds
):
    """B3: a command moved to the background whose end Copilot's notice never told (lost),
    while another shell of its runs on (a server it started): one running shell kept the record
    standing, so the worker's report waited for it for good. Copilot lists it as ended, or lists
    no such shell (gone with its process): it is settled, its end not known, and holds no
    report. Listed as running (also under another id, by its command), it holds it."""
    runtime = await harness.connect()
    worker, session = await in_sleep(runtime, harness)
    await runtime.owner_send_to(harness.router_id, worker, ALSO)
    session.emit("tool.execution_complete", tool_call_id=SLEEP, success=True,
                 result=SimpleNamespace(content=MOVED))  # fmt: skip
    session.emit("user.message", content=session.sent[-1])
    await settle(runtime)
    session.background, session.task_commands = listed, commands
    said = f"Wrote fib.txt: {FIB}. The 13th Fibonacci number is 233."
    report = await call_tool(runtime, "report", worker, status="done", summary=said)
    ran = harness.store.one("SELECT * FROM commands WHERE call_id=?", (SLEEP,))
    if holds:
        assert report.result_type == "failure" and "still running" in report.error
        assert ran["ended_at"] is None
    else:
        assert report.result_type == "success", report.error
        assert ran["ended_at"] and ran["exit_code"] is None, "settled, its end not known"


async def test_a_claude_workers_moved_command_its_adapter_holds_no_more_holds_no_report(harness):
    """B3 on Claude: its adapter tells of the end of each command its turns left running. One it
    holds no more (its notice lost, or its Claude process gone) held the worker's report back
    for good, as nothing else said whether it ran on. It is settled now, its end not known; one
    the adapter holds as running holds the report."""
    runtime = await harness.connect()
    worker, session = await in_sleep(runtime, harness)
    harness.store.set(f"agent:{worker}", "claude")
    session.rpc.tasks = None  # Not Copilot: its adapter's own list.
    holding = [SimpleNamespace(id="b1d2e3f40", command="", running=True)]
    session.shell_tasks = lambda: list(holding)
    await runtime.owner_send_to(harness.router_id, worker, ALSO)
    moved = SimpleNamespace(content="<command with shellId: b1d2e3f40 moved to background>")
    session.emit("tool.execution_complete", tool_call_id=SLEEP, success=True, result=moved)
    session.emit("user.message", content=session.sent[-1])
    await settle(runtime)
    said = f"Wrote fib.txt: {FIB}. The 13th Fibonacci number is 233."
    held = await call_tool(runtime, "report", worker, status="done", summary=said)
    assert held.result_type == "failure" and "still running" in held.error
    holding.clear()
    done = await call_tool(runtime, "report", worker, status="done", summary=said)
    assert done.result_type == "success", done.error
    ran = harness.store.one("SELECT * FROM commands WHERE call_id=?", (SLEEP,))
    assert ran["ended_at"] and ran["exit_code"] is None, "settled, its end not known"
