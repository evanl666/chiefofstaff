"""Usage as Copilot counts it (E131-E136): premium requests only for a call a user message
started, compactions' calls, the prompt cache's tokens apart, what the spend went to, by task."""

import asyncio
import json
import re
import sqlite3
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import Harness, call_tool, settle

from chiefofstaff import events
from chiefofstaff import runtime as runtime_module
from chiefofstaff.scripted import CallTool, Say, ScriptedBackend
from chiefofstaff.store import Store, now

# A real Copilot session (CLI 1.0.112, claude-haiku-5.5): a message whose turn called a tool
# twice, then another message; then a compaction. Its calls as the CLI sent them, and its last
# checkpoint's totals (session.usage_checkpoint).
CALLS = [  # initiator, input, output, cache read, cache write, nano-AIU
    ("user", 22611, 47, 16027, 6580, 100_667_000),
    ("agent", 22668, 46, 22607, 59, 25_664_500),
    ("agent", 22723, 3, 22666, 55, 23_523_500),
    ("user", 22771, 4, 22721, 46, 23_536_000),
]
COMPACTION = (24446, 462, 22767, 1675, 66_844_500)
CHECKPOINT = SimpleNamespace(total_nano_aiu=240_235_500, _total_premium_requests=2.0)


def compacted(model="claude-haiku-5.5"):
    tokens_in, tokens_out, read, written, nano = COMPACTION
    used = SimpleNamespace(
        model=model, input_tokens=tokens_in, output_tokens=tokens_out, cache_read_tokens=read,
        cache_write_tokens=written, request_count=1,
        _copilot_usage=SimpleNamespace(total_nano_aiu=nano),
    )  # fmt: skip
    return {"success": True, "model": model, "compaction_tokens_used": used}


async def spawn(runtime, router, title):
    result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title)
    return json.loads(result.text_result_for_llm)


async def test_premium_requests_and_credits_add_up_as_copilots_checkpoint_says(harness):
    """Every call was counted a premium request at its model's multiplier, the agent's own next
    calls too (56,255 a day against Copilot's 8,460); a compaction's calls were not counted at
    all. As Copilot counts them: its checkpoint's premium requests and credits."""
    runtime = await harness.connect()
    session = harness.session(harness.router_id)
    for initiator, tokens_in, tokens_out, read, written, nano in CALLS:
        session.emit(
            "assistant.usage", model="claude-haiku-5.5", initiator=initiator, cost=1.0,
            input_tokens=tokens_in, output_tokens=tokens_out, cache_read_tokens=read,
            cache_write_tokens=written, copilot_usage=SimpleNamespace(total_nano_aiu=nano),
        )  # fmt: skip
    session.emit("session.compaction_complete", **compacted())
    session.emit("session.usage_checkpoint", **vars(CHECKPOINT))
    await settle(runtime)
    total = harness.store.usage(0, time.time() + 1)["total"]
    assert total["premium"] == CHECKPOINT._total_premium_requests
    assert round(total["credits"] * 1e9) == CHECKPOINT.total_nano_aiu
    assert (total["calls"], total["compactions"], total["premium_unread"]) == (5, 1, 0)
    # The tokens: Copilot's input count holds the cache's part.
    rows = [call[1:5] for call in CALLS] + [COMPACTION[:4]]
    assert total["cache_read_tokens"] == sum(row[2] for row in rows)
    assert total["cache_write_tokens"] == sum(row[3] for row in rows)
    # 16, as Copilot's own count at the session's end (its accountingSnapshot's input).
    assert total["fresh_input_tokens"] == sum(row[0] - row[2] - row[3] for row in rows) == 16
    assert total["output_tokens"] == sum(row[1] for row in rows)
    assert total["context_per_call"] == round(sum(call[1] for call in CALLS) / 4)


async def test_a_call_copilot_leaves_unmarked_is_a_users_and_a_failed_compaction_is_none(
    harness,
):
    runtime = await harness.connect()
    session = harness.session(harness.router_id)
    session.emit("assistant.usage", model="m", cost=0.33, input_tokens=10, output_tokens=1)
    session.emit("assistant.usage", model="m", cost=0.33, initiator="sub-agent")
    session.emit("session.compaction_complete", success=False, compaction_tokens_used=None)
    await settle(runtime)
    total = harness.store.usage(0, time.time() + 1)["total"]
    assert (total["premium"], total["calls"]) == (pytest.approx(0.33), 2)


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


def logged_call(initiator, tokens_in, tokens_out, read, written, nano, when):
    usage = {"model": "m", "inputTokens": tokens_in, "outputTokens": tokens_out, "cost": 1.0,
             "cacheReadTokens": read, "cacheWriteTokens": written, "initiator": initiator,
             "copilotUsage": {"totalNanoAiu": nano}}  # fmt: skip
    return {"type": "session.usage_record", "data": {"usage": usage}, "timestamp": iso(when)}


def logged_compaction(when):
    tokens_in, tokens_out, read, written, nano = COMPACTION
    used = {"model": "m", "inputTokens": tokens_in, "outputTokens": tokens_out,
            "cacheReadTokens": read, "cacheWriteTokens": written, "requestCount": 1,
            "copilotUsage": {"totalNanoAiu": nano}}  # fmt: skip
    data = {"success": True, "compactionTokensUsed": used}
    return {"type": "session.compaction_complete", "data": data, "timestamp": iso(when)}


async def test_calls_kept_before_are_read_back_from_their_logs_once(harness):
    """What an earlier version kept: what started each call and its cache tokens, read back
    from the session's logs (a Router's earlier conversation too), and the compactions it never
    counted, with the run they were in. Calls whose log is gone stay apart, said."""
    runtime = await harness.connect()
    store, router = harness.store, harness.router_id
    worker = (await spawn(runtime, router, "Fix login"))["session_id"]
    await settle(runtime)
    run = runtime.tasks.run(worker)
    started = time.time()
    for _, tokens_in, tokens_out, _, _, nano in CALLS:
        store.record_usage(worker, "worker", "m", nano / 1e9, 1.0, tokens_in, tokens_out,
                           run_id=run["id"])  # fmt: skip
    store.record_usage(router, "router", "m", 0.5, 1.0, 900, 9)
    store.record_usage("gone", "worker", "m", 0.5, 1.0, 800, 8)
    store.execute("UPDATE usage SET initiator=''")  # As an earlier version kept them.
    harness.client.logs[worker] = [logged_call(*call, started) for call in CALLS] + [
        logged_compaction(started + 1)
    ]
    store.set("alias:old-router", router)  # The Router's conversation before it rotated.
    harness.client.logs["old-router"] = [logged_call("agent", 900, 9, 800, 90, 5e8, started)]
    store.create_session("gone", "worker", "Old work", "idle", cwd="/tmp")
    assert store.usage(0, time.time() + 1)["total"]["premium"] == 0, "none read yet"

    await runtime.workers.read_back()
    await runtime.workers.read_back()  # Once: nothing new the second time.
    total = store.usage(0, time.time() + 1)["total"]
    assert (total["premium"], total["premium_unread"], total["compactions"]) == (2, 1, 1)
    assert total["cache_read_tokens"] == sum(call[3] for call in CALLS) + 800 + COMPACTION[2]
    compaction = store.one("SELECT * FROM usage WHERE kind='compaction'")
    assert compaction["run_id"] == run["id"] and compaction["session_id"] == worker
    assert compaction["credits"] == pytest.approx(COMPACTION[4] / 1e9)


async def test_a_terminal_turns_calls_and_compactions_count_as_copilot_counts_them(harness):
    runtime = await harness.connect()
    harness.store.create_session("term-9", "worker", "Research", "idle", cwd="/tmp")
    harness.store.execute(
        "UPDATE sessions SET created_at=? WHERE id='term-9'",
        (datetime.fromtimestamp(time.time() - 3600, UTC).isoformat(),),
    )
    harness.client.logs["term-9"] = [logged_call(*call, time.time()) for call in CALLS] + [
        logged_compaction(time.time())
    ]
    await runtime.workers.sync_all_usage()
    await runtime.workers.sync_all_usage()
    total = harness.store.usage(0, time.time() + 1)["total"]
    assert (total["premium"], total["calls"], total["compactions"]) == (2, 5, 1)
    assert round(total["credits"] * 1e9) == CHECKPOINT.total_nano_aiu


def test_an_earlier_versions_usage_gains_what_started_each_call(tmp_path):
    with sqlite3.connect(tmp_path / "chiefofstaff.db") as old:
        old.execute(
            """CREATE TABLE usage (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
            role TEXT NOT NULL, model TEXT NOT NULL, credits REAL NOT NULL,
            premium REAL NOT NULL, input_tokens INTEGER NOT NULL,
            output_tokens INTEGER NOT NULL, at REAL NOT NULL)"""
        )
        old.execute("INSERT INTO usage VALUES (1, 's', 'router', 'm', 2.0, 1.0, 10, 1, 5)")
    store = Store(tmp_path)
    row = store.one("SELECT * FROM usage")
    assert (row["initiator"], row["kind"], row["calls"], row["cache_read_tokens"]) == (
        "",
        "call",
        1,
        0,
    )
    total = store.usage(0, 10)["total"]
    assert (total["premium"], total["premium_unread"], total["credits"]) == (0, 1.0, 2.0)


def add_task(store, task, session, status, title=""):
    store.execute(
        "INSERT INTO tasks(id, session_id, title, status, created_at, updated_at) "
        "VALUES (?,?,?,?,'now','now')",
        (task, session, title or task, status),
    )
    store.execute(
        "INSERT INTO runs(id, task_id, session_id, status, started_at) VALUES (?,?,?,'done','now')",
        ("r" + task, task, session),
    )


async def test_the_spend_by_what_it_went_to(harness):
    """Per accepted result divided running tasks' spend by finished tasks and left out what
    no task spent (40%). Now: accepted (each), in progress (so far), failed or cancelled, and
    what went to no task, by whom; each task with spend in the range, once."""
    await harness.connect()
    store = harness.store
    for task, session, status, credits_used in [
        ("t1", "w1", "done", 4.0),
        ("t2", "w2", "done", 2.0),
        ("t3", "w1", "running", 3.0),
        ("t4", "w3", "review", 1.0),
        ("t5", "w3", "failed", 0.5),
        ("t6", "watch", "done", 9.0),  # The Watch's scan: no task of the owner's.
    ]:
        add_task(store, task, session, status)
        store.record_usage(session, "worker", "m", credits_used, 0, 1, 1, run_id="r" + task)
    store.record_usage("w1", "worker", "m", 1.0, 0, 1, 1, run_id="rt1")
    store.record_usage(harness.router_id, "router", "m", 12.0, 0, 1, 1)
    store.record_usage("w2", "worker", "m", 0.25, 0, 1, 1)  # Between tasks.
    store.create_session("watch", "worker", "Watch for you", "idle", cwd="/tmp")
    store.set("connector:watch", "1")
    spend = store.usage(0, time.time() + 1)["spend"]
    assert spend["accepted"] == {"tasks": 2, "credits": 7.0, "each": 3.5}
    assert spend["in_progress"] == {"tasks": 2, "credits": 4.0}
    assert spend["stopped"] == {"tasks": 1, "credits": 0.5}
    assert spend["untasked"]["credits"] == 21.25
    assert [part["who"] for part in spend["untasked"]["by"]] == [
        "Router",
        "Watch for you",
        "Workers between tasks",
    ]


async def test_what_workers_spent_between_tasks_is_said_by_worker(harness):
    """The owner (0.1.73): No task said 17,015.3 credits, 16,926 of them one worker's, working
    in its chat after its task reported; the row said only "Workers between tasks". That part is
    also said by worker: its id, its name as the page shows it, its credits and whether it is
    closed, the most first. A task run's spend is its task's; a helper's and the Router's are
    theirs, by name as before; the range's first moment is in it, its end is not."""
    runtime = await harness.connect()
    store = harness.store
    since, until = time.time() - 3600, time.time() + 1
    store.create_session("wgame", "worker", "Design a game", "idle", cwd="/tmp")
    add_task(store, "tgame", "wgame", "done", "Design Silicon Valley Game")
    store.create_session("wlogin", "worker", "Fix the login timeout", "idle", cwd="/tmp")
    store.execute("UPDATE sessions SET closed_at=? WHERE id='wlogin'", (now(),))
    store.create_session("wcalc", "worker", "Tidy the calc module", "idle", cwd="/tmp")
    store.create_session("learn", "worker", "Learn how you work", "idle", cwd="/tmp")
    store.set("learner:learn", "1")

    def spent(session, credits_used, at, run="", role="worker"):
        store.record_usage(session, role, "m", credits_used, 0, 1, 1, at=at, run_id=run)

    spent("wgame", 16000.0, since)
    spent("wgame", 926.0, since + 60)
    spent("wgame", 40.0, since + 60, run="rtgame")  # Its task's.
    spent("wgame", 700.0, since - 0.5)  # Before the range,
    spent("wgame", 500.0, until)  # and at its end.
    spent("wlogin", 3.5, since + 120)
    spent("wcalc", 0.25, since + 180)
    spent("learn", 2.0, since + 60)
    spent(harness.router_id, 12.0, since + 60, role="router")
    untasked = runtime.usage(since, until)["spend"]["untasked"]
    assert untasked["workers"] == [
        {"session_id": "wgame", "title": "Design Silicon Valley Game", "credits": 16926.0,
         "closed": False},
        {"session_id": "wlogin", "title": "Fix the login timeout", "credits": 3.5,
         "closed": True},
        {"session_id": "wcalc", "title": "Tidy the calc module", "credits": 0.25,
         "closed": False},
    ]  # fmt: skip
    assert untasked["by"] == [
        {"who": "Workers between tasks", "credits": 16929.75},
        {"who": "Router", "credits": 12.0},
        {"who": "Learn how you work", "credits": 2.0},
    ]
    assert untasked["credits"] == 16943.75
    # The store's own names a worker by its title; Usage by its name everywhere (its work).
    assert store.usage(since, until)["spend"]["untasked"]["workers"][0]["title"] == "Design a game"


async def test_spend_by_task_and_each_workers_tasks(harness):
    """By session named a worker's whole spend after its current task. Now each worker has its
    tasks under it, and By task has each task with its worker, and what no task spent."""
    runtime = await harness.connect()
    router = harness.router_id

    def spent(session_id, nano):
        harness.session(session_id).emit(
            "assistant.usage", model="m", cost=1.0, input_tokens=1, output_tokens=1,
            copilot_usage=SimpleNamespace(total_nano_aiu=nano),
        )  # fmt: skip

    worker = (await spawn(runtime, router, "Fix login"))["session_id"]
    await settle(runtime)
    first = runtime.tasks.current(worker)
    spent(worker, 3e9)
    await settle(runtime)
    await call_tool(runtime, "report", worker, status="done", summary="Fixed.")
    await call_tool(runtime, "message_session", router, session_id=worker, task="new",
                    title="Write the docs", text="Write them", why_new="test")  # fmt: skip
    await settle(runtime)
    spent(worker, 1e9)
    spent(router, 2e9)
    await settle(runtime)
    usage = runtime.usage(0, time.time() + 1)
    tasks = [(row["title"], row.get("worker"), row["credits"]) for row in usage["by_task"]]
    assert tasks == [
        ("Fix login", "Write the docs", 3.0),
        ("Write the docs", "Write the docs", 1.0),
        ("", None, 2.0),
    ], "each task with its worker's name; last, what no task spent"
    assert usage["by_task"][0]["task_id"] == first["id"]
    rows = {row["session_id"]: row for row in usage["by_session"]}
    assert rows[worker]["worker"] and rows[worker]["credits"] == 4.0
    assert [(t["title"], t["credits"]) for t in rows[worker]["tasks"]] == [
        ("Fix login", 3.0),
        ("Write the docs", 1.0),
    ]
    assert "tasks" not in rows[router]


async def test_a_turns_closing_call_after_its_report_counts_for_its_task(harness):
    """0.1.70 live U-1: a worker's turn ends with a call after it filed its report (its closing
    words, "2^10 = 1024 … I've reported this"). The report had ended its task's run, so that
    call counted for no task: Most used understated every task (0.49 to 0.59 credits each), and
    "Workers between tasks" showed spend no worker had between tasks. It counts for that task;
    a new task the turn takes up then counts its own calls, and a later turn on no task spends
    between tasks."""
    runtime = await harness.connect()
    router = harness.router_id
    worker = (await spawn(runtime, router, "Compute 2^10"))["session_id"]
    await settle(runtime)
    session = harness.session(worker)
    first = runtime.tasks.current(worker)

    def call(spent: float):
        session.emit(
            "assistant.usage", model="m", cost=1.0, input_tokens=1, output_tokens=1,
            initiator="agent", copilot_usage=SimpleNamespace(total_nano_aiu=spent * 1e9),
        )  # fmt: skip

    def took_up(steered: bool = False):
        how = SimpleNamespace(value="steering") if steered else None
        session.emit("user.message", content=session.sent[-1], delivery=how)

    async def spent() -> dict[str, float]:
        await settle(runtime)
        return {row["task_id"]: row["credits"] for row in runtime.usage(0, 9e9)["by_task"]}

    async def give(title: str) -> dict:
        await call_tool(runtime, "message_session", router, session_id=worker, task="new",
                        title=title, text=title, why_new="test")  # fmt: skip
        await settle(runtime)
        return runtime.tasks.current(worker)

    took_up()
    session.emit("assistant.turn_start")
    call(10.0)  # Its work, the call that files its report.
    await settle(runtime)
    await call_tool(runtime, "report", worker, status="done", summary="2^10 = 1024")
    call(0.5)  # Its closing words.
    session.emit("session.idle")
    assert await spent() == {first["id"]: 10.5}
    # A turn of its own later (a command it left running ended): on no task.
    session.emit("assistant.turn_start")
    call(0.25)
    session.emit("session.idle")
    assert await spent() == {first["id"]: 10.5, "": 0.25}
    # A new task given on its report: its turn, which then takes up one more.
    second = await give("Sum the boxes")
    took_up()
    session.emit("assistant.turn_start")
    call(2.0)
    await settle(runtime)
    await call_tool(runtime, "report", worker, status="done", summary="122")
    call(0.5)  # Its closing words on the second.
    await settle(runtime)
    third = await give("Relay the tally")
    took_up(steered=True)
    call(1.0)
    session.emit("session.idle")
    assert await spent() == {first["id"]: 10.5, second["id"]: 2.5, third["id"]: 1.0, "": 0.25}
    assert runtime.tasks.credits(second["id"]) == 2.5
    spend = runtime.usage(0, 9e9)["spend"]
    assert spend["in_progress"] == {"tasks": 3, "credits": 14.0}
    assert spend["untasked"]["by"] == [{"who": "Workers between tasks", "credits": 0.25}]


def promptly(monkeypatch):
    """A worker's turn's end taken at once (as test_backends has it)."""
    monkeypatch.setattr(events, "HELD_AFTER_IDLE", 0)
    monkeypatch.setattr(events, "HELD_AFTER_TURN", 0)
    monkeypatch.setattr(runtime_module, "PROCESS_CHECK", 0.02)


async def until(check):
    for _ in range(1000):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


def calls_of(harness, worker: str) -> list[str]:
    """A worker's calls, each by the task it counts for ("" for none)."""
    found = harness.store.all(
        "SELECT r.task_id FROM usage u LEFT JOIN runs r ON r.id=u.run_id "
        "WHERE u.session_id=? ORDER BY u.id",
        (worker,),
    )
    return [row["task_id"] or "" for row in found]


async def test_a_turns_calls_count_for_its_task_whatever_is_read_first(tmp_path, monkeypatch):
    """0.1.70 RC2-5 (QA, with the product's ScriptedBackend): a call's usage is read on the loop
    after its tools ran, so the call that filed a report was read once the report had ended the
    task's run; and a task given after the report, before the closing words, opened a run the
    worker had not taken up yet. Its calls counted for no task, then for the new task. A turn's
    calls count for the task its message reached it about, until it takes up the next: also
    while a task given before them waits."""
    promptly(monkeypatch)
    begin, close, then = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def brain(session, prompt):
        given = re.search(
            r'<message from="router" type="task" title="([^"]+)" task="(\w+)"', prompt
        )
        title, task = given.groups() if given else ("", "")
        if title == "Count the quartz":
            await begin.wait()
            yield Say("Counting the quartz.")
            yield CallTool("report", {"status": "done", "summary": "Four.", "task_id": task})
            await close.wait()  # Its think time after its report.
            yield Say("Quartz is four. This closes it.")
        elif title:
            await then.wait()  # Its first call once the first task's are checked.
            yield CallTool("report", {"status": "done", "summary": "Counted.", "task_id": task})
            yield Say(f"{title}: done. This closes it.")
        else:
            yield Say("Noted.")

    harness = Harness(tmp_path / "data", client=ScriptedBackend(brain))
    runtime = await harness.connect()
    try:
        router = harness.router_id
        made = await spawn(runtime, router, "Count the quartz")
        worker, first = made["session_id"], made["task_id"]

        async def give(title: str) -> str:
            await call_tool(runtime, "message_session", router, session_id=worker, task="new",
                            title=title, text=title, why_new="test", earlier="keep")  # fmt: skip
            return runtime.tasks.current(worker)["id"]

        def rows() -> list[str]:
            return calls_of(harness, worker)

        await until(lambda: runtime.states[worker].echoes)  # Its turn on the first began.
        second = await give("Count the linden")  # Before its first call is read.
        begin.set()
        await until(lambda: runtime.tasks.get(first)["status"] == "review")
        third = await give("Count the cedar")  # After its report, before its closing words.
        close.set()
        await until(lambda: len(rows()) == 3)
        assert rows() == [first] * 3, "its call, its report's (read after it), its last words"
        then.set()
        await until(lambda: len(rows()) == 7 and runtime.tasks.get(third)["status"] == "review")
        await settle(runtime)
        assert rows() == [first] * 3 + [second] * 2 + [third] * 2
        assert runtime.tasks.credits(first) == pytest.approx(0.12)
    finally:
        await runtime.stop()


async def test_a_report_in_a_turn_on_no_task_counts_for_the_task_it_reports(tmp_path, monkeypatch):
    """The owner's answer in a worker's chat names none of its tasks: its turn is on no task
    until it reports one. Reported at once (RC2-5: the call that filed it read after the report
    ended the run), that call and its closing words count for the task it reported."""
    promptly(monkeypatch)
    given: dict[str, str] = {}

    async def brain(session, prompt):
        if found := re.search(r'type="task" title="Count the oak" task="(\w+)"', prompt):
            given["task"] = found[1]
            yield CallTool("report", {"status": "question", "summary": "Park or yard?",
                                      "task_id": found[1]})  # fmt: skip
        elif 'from="owner"' in prompt and given:
            yield CallTool("report", {"status": "done", "summary": "Six oaks.",
                                      "task_id": given["task"]})  # fmt: skip
            yield Say("Six oaks. This closes it.")
        else:
            yield Say("Noted.")

    harness = Harness(tmp_path / "data", client=ScriptedBackend(brain))
    runtime = await harness.connect()
    try:
        made = await spawn(runtime, harness.router_id, "Count the oak")
        worker, task = made["session_id"], made["task_id"]
        await until(lambda: len(calls_of(harness, worker)) == 1 and not runtime.states[worker].busy)
        await runtime.owner_send(worker, "The park.")
        await until(lambda: len(calls_of(harness, worker)) == 3)
        await settle(runtime)
        assert runtime.tasks.get(task)["status"] == "review"
        assert calls_of(harness, worker) == [task] * 3
    finally:
        await runtime.stop()
