"""QA round 6, from the owner's report: what they wrote a worker that stayed "Waiting to be
sent", a result and its reply as one decision, the task a direct message is filed under, an old
update shown as new, and one piece of work shown twice."""

import asyncio
import json
import shlex
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import call_tool, settle
from test_progress import busy_worker, spawn

from chiefofstaff.updates import Launch


async def nothing():
    return []


async def echoing(harness):
    runtime = await harness.connect()
    harness.client.capabilities = replace(harness.client.capabilities, echoes=True)
    return runtime


def shown(runtime, session_id: str) -> list[dict]:
    """A session's messages as its chat shows them (the messages API)."""
    rows = runtime.store.messages(session_id)
    found = runtime.delivery.delivery_for(session_id, rows)
    return [{**row, "delivery": delivery} for row, delivery in zip(rows, found, strict=True)]


def home_copy(runtime, harness, worker: str, text: str) -> dict:
    return next(
        m
        for m in shown(runtime, harness.router_id)
        if m["kind"] == "owner" and m["meta"].get("to") == worker and m["text"] == text
    )


async def test_the_home_copy_of_a_message_to_a_worker_stands_where_the_worker_has_it(harness):
    """#1: the Router's copy of what the owner wrote a worker (Home shows it, "→ worker") goes
    to the Router only with its next message: it said "Waiting to be sent" until then, hours
    after the worker had it and answered."""
    runtime = await echoing(harness)
    worker = await spawn(runtime, harness.router_id, "Fix the login timeout")
    session = harness.session(worker)
    session.emit("session.idle")
    await settle(runtime)
    published = []
    publish = runtime.bus.publish
    runtime.bus.publish = lambda kind, data: (published.append((kind, data)), publish(kind, data))
    await runtime.owner_send(worker, "Also check the session cookie")
    await settle(runtime)
    copy = home_copy(runtime, harness, worker, "Also check the session cookie")
    assert copy["delivery"] == "sent", "the worker has it: not waiting for the Router's turn"
    told = [d.get("delivery") for _, d in published if d.get("id") == copy["id"]]
    assert told[-1] == "sent", "said as soon as Home has the copy"
    session.emit("user.message", content=session.raw_sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    assert home_copy(runtime, harness, worker, "Also check the session cookie")["delivery"] == (
        "received"
    )
    session.emit("session.idle")
    await settle(runtime)
    assert home_copy(runtime, harness, worker, "Also check the session cookie")["delivery"] == (
        "processed"
    )
    # Home hears of it as it changes, not only when the Router's next turn starts.
    told = [d.get("delivery") for _, d in published if d.get("id") == copy["id"]]
    assert told[-1] == "processed", told
    # The Router's own turn later does not set it back.
    await runtime.delivery.deliver(harness.router_id, "news", kind="inbound", display="news")
    await settle(runtime)
    assert home_copy(runtime, harness, worker, "Also check the session cookie")["delivery"] == (
        "processed"
    )
    told = [d.get("delivery") for _, d in published if d.get("id") == copy["id"]]
    assert told[-1] == "processed", told


async def test_a_message_held_by_a_stop_says_so_and_goes_when_asked(harness):
    """#1: sent while it worked, then Stop: what it never saw waits for its next message. The
    chat said "Waiting to be sent" for ever; it says it is held, and Send now sends it."""
    runtime = await echoing(harness)
    worker, session, _ = await busy_worker(runtime, harness, "Fix the login timeout")
    session.get_events = nothing
    await runtime.owner_send(worker, "Use the staging config")
    sent = session.raw_sent[-1]
    published = []
    publish = runtime.bus.publish
    runtime.bus.publish = lambda kind, data: (published.append((kind, data)), publish(kind, data))
    await runtime.workers.interrupt(worker)
    await settle(runtime)
    copy = home_copy(runtime, harness, worker, "Use the staging config")
    mine = next(m for m in shown(runtime, worker) if m["text"] == "Use the staging config")
    assert mine["delivery"] == copy["delivery"] == "held"
    # Said as it changes, in its chat and on Home (not only once the chat is opened again).
    for message in (mine, copy):
        told = [d.get("delivery") for _, d in published if d.get("id") == message["id"]]
        assert told and told[-1] == "held", told
    await runtime.send_now(worker)
    await settle(runtime)
    assert session.raw_sent[-1].startswith(sent), "the held message goes now"
    assert session.modes[-1] == "immediate", "after a stop, steered in at once"
    mine = next(m for m in shown(runtime, worker) if m["text"] == "Use the staging config")
    assert mine["delivery"] == "sent"


async def test_a_message_waiting_for_a_slot_goes_now_when_asked(harness):
    """#1: every worker slot taken, a message to an idle worker waits for one; Send now takes
    one over the limit, once (not while memory is short: said, and it waits on)."""
    harness.store.save_settings(harness.store.settings().model_copy(update={"max_workers": 1}))
    runtime = await echoing(harness)
    other = await spawn(runtime, harness.router_id, "Update the docs")
    await call_tool(runtime, "report", other, status="done", summary="Updated the docs.")
    harness.session(other).emit("session.idle")
    await settle(runtime)
    await busy_worker(runtime, harness, "Fix the login timeout")
    before = len(harness.session(other).raw_sent)
    await runtime.owner_send(other, "Add the FAQ too")
    await settle(runtime)
    assert harness.store.session(other)["status"] == "queued"
    assert next(m for m in shown(runtime, other) if m["text"] == "Add the FAQ too")["delivery"] == (
        "queued"
    )
    view = await runtime.send_now(other)
    await settle(runtime)
    assert view["status"] in {"starting", "working"}
    assert len(harness.session(other).raw_sent) == before + 1
    assert next(m for m in shown(runtime, other) if m["text"] == "Add the FAQ too")["delivery"] == (
        "sent"
    )
    assert not runtime.states[other].now, "once"


async def reported_with_reply(runtime, harness, title="Answer Ann about the release date"):
    """A worker's result to accept, and the reply it drafted for the owner to send themself."""
    worker = await spawn(runtime, harness.router_id, title)
    task = runtime.tasks.current(worker)
    await call_tool(runtime, "report", worker, status="done", summary="Ann gets Friday.")
    await settle(runtime)
    draft = harness.store.create_draft(
        worker, "reply", {"to": "Ann", "where": "email", "task_id": task["id"]}, "Friday works."
    )
    return worker, runtime.tasks.get(task["id"]), draft


def draft_notes(harness) -> list[str]:
    """What the Router hears of the owner's drafts (with its next message)."""
    return [m["text"] for m in harness.store.messages(harness.router_id)
            if m["meta"].get("draft_id")]  # fmt: skip


async def test_copying_a_reply_from_its_results_card_accepts_that_result(harness):
    """#2: a card holding a result (Awaiting acceptance, Accept) and a reply drafted for it
    (Copy & mark sent) was two decisions: one click left the other half of the card behind
    (another reply of it still waiting kept the result unaccepted, say). Sent from that card,
    the reply settles the result too; the Router hears of it once."""
    from chiefofstaff.models import DraftDecision

    runtime = await harness.connect()
    worker, task, draft = await reported_with_reply(runtime, harness)
    other = harness.store.create_draft(
        worker, "reply", {"to": "Bo", "where": "email", "task_id": task["id"]}, "Friday."
    )
    assert task["status"] == "review"
    await runtime.drafts.resolve(
        draft["id"], DraftDecision(action="send", text="Friday works.", accept=task["id"])
    )
    await settle(runtime)
    assert harness.store.draft(draft["id"])["status"] == "sent"
    assert runtime.tasks.get(task["id"])["status"] == "done", "one decision: accepted with it"
    assert harness.store.draft(other["id"])["status"] == "pending", "its own card, still to send"
    assert len(draft_notes(harness)) == 1, draft_notes(harness)
    # Accepted first (elsewhere), its reply still goes: nothing half-done, nothing refused.
    await runtime.drafts.resolve(
        other["id"], DraftDecision(action="send", text="Friday.", accept=task["id"])
    )
    assert harness.store.draft(other["id"])["status"] == "sent"
    assert runtime.tasks.get(task["id"])["status"] == "done"
    assert len(draft_notes(harness)) == 2, "one note per reply, none for the accept"


async def test_a_reply_sent_from_a_card_with_news_on_its_result_settles_the_news(harness):
    """#2: news on an accepted result shows on the card of the reply drafted for it (Got it);
    the reply sent from there has seen it."""
    from chiefofstaff.models import DraftDecision

    runtime = await harness.connect()
    _, task, draft = await reported_with_reply(runtime, harness)
    runtime.task_actions.accept(task["id"])
    runtime.task_actions.news(task["id"], "Ann asked for Thursday instead.")
    await runtime.drafts.resolve(
        draft["id"], DraftDecision(action="send", text="Thursday works.", accept=task["id"])
    )
    assert not harness.store.get(f"news:{task['id']}")
    assert runtime.tasks.get(task["id"])["status"] == "done"


async def worker_with_two_tasks(runtime, harness):
    """A worker that did task A (accepted), then task B the Router gave it, since reported."""
    router = harness.router_id
    worker = await spawn(runtime, router, "Benchmark the two cache backends")
    first = runtime.tasks.current(worker)
    await call_tool(runtime, "report", worker, status="done", summary="Backend B is 20% faster.")
    runtime.task_actions.accept(first["id"])
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    await call_tool(runtime, "message_session", router, session_id=worker, task="new",
                    why_new="another question", title="Answer whether the API docs cover paging",
                    text="Do the API docs cover paging?")  # fmt: skip
    await settle(runtime)
    second = runtime.tasks.current(worker)
    await call_tool(
        runtime, "report", worker, status="done", summary="Yes, under the list endpoints."
    )
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    assert harness.store.session(worker)["status"] != "working"
    return worker, first, runtime.tasks.get(second["id"])


def last_owner_message(harness, worker) -> dict:
    return [m for m in harness.store.messages(worker) if m["kind"] == "owner"][-1]


async def test_a_message_written_at_a_task_in_its_chat_is_filed_under_that_task(harness):
    """#3/#4: the owner opened the worker's chat at task A (its row's Worker link) and wrote
    more for A; it was filed under B, the task the Router gave it last: Home showed a row
    named B doing A's work, beside A's own row. Filed under A, the worker is named for A."""
    runtime = await harness.connect()
    worker, first, second = await worker_with_two_tasks(runtime, harness)
    published = []
    publish = runtime.bus.publish
    runtime.bus.publish = lambda kind, data: (published.append((kind, data)), publish(kind, data))
    await runtime.owner_send(worker, "Also time the cold start", task_id=first["id"])
    await settle(runtime)
    assert last_owner_message(harness, worker)["meta"]["task_id"] == first["id"]
    # Home hears A is followed up now (its row under Running), not only the worker's state.
    told = [d for kind, d in published if kind == "task" and d["id"] == first["id"]]
    assert told and told[-1]["follow_up"], "A's row moves to Running at once"
    view = runtime.view(harness.store.session(worker))
    assert view["display_title"] == first["title"], "named for what it does now"
    assert view["turn_task"] == first["id"]
    assert len(runtime.tasks.for_session(worker)) == 2, "no other task"
    assert runtime.tasks.get(second["id"])["status"] == "review", "B is left as it was"


async def test_a_message_about_none_of_its_tasks_in_particular_is_a_task_of_its_own(harness):
    """#3: several finished tasks, the latest given by the Router, and nothing says which one
    the owner means: not the latest blindly, a task of its own named from the message."""
    runtime = await harness.connect()
    worker, first, second = await worker_with_two_tasks(runtime, harness)
    view = runtime.view(harness.store.session(worker))
    assert view["chat_task"]["id"] == "", "the chat says it starts a task of its own"
    assert view["chat_task"]["titles"] == {first["id"]: first["title"],
                                           second["id"]: second["title"]}  # fmt: skip
    await runtime.owner_send(worker, "Also time the cold start\nRun it five times.")
    await settle(runtime)
    made = runtime.tasks.for_session(worker)[-1]
    assert made["id"] not in {first["id"], second["id"]}
    assert made["title"] == "Also time the cold start"
    assert made["status"] == "running"
    assert last_owner_message(harness, worker)["meta"]["task_id"] == made["id"]
    assert f"starts task {made['id']}" in harness.session(worker).sent[-1]
    view = runtime.view(harness.store.session(worker))
    assert view["display_title"] == made["title"] and view["turn_task"] == made["id"]


async def test_the_task_the_owner_looks_at_wins_over_one_that_waits(harness):
    """#3 (review): with another task stopped (waiting for Go on), a message written at task A
    in its chat went to the stopped one, and set it going again."""
    runtime = await harness.connect()
    worker, first, _second = await worker_with_two_tasks(runtime, harness)
    await call_tool(runtime, "message_session", harness.router_id, session_id=worker, task="new",
                    why_new="third", title="Export the weekly numbers",
                    text="Export them.")  # fmt: skip
    third = runtime.tasks.current(worker)
    await runtime.workers.interrupt(worker)
    assert runtime.tasks.get(third["id"])["status"] == "waiting"
    await runtime.owner_send(worker, "Also time the cold start", task_id=first["id"])
    assert last_owner_message(harness, worker)["meta"]["task_id"] == first["id"]
    assert not harness.store.get(f"goingon:{third['id']}"), "the stopped task stays stopped"
    assert runtime.tasks.get(third["id"])["status"] == "waiting"


async def test_the_owners_own_conversation_with_a_worker_goes_on_about_its_task(harness):
    """#3: what the owner wrote about A last, the next message goes on with (not a new task),
    unless they look at another task in its chat."""
    runtime = await harness.connect()
    worker, first, second = await worker_with_two_tasks(runtime, harness)
    await runtime.owner_send(worker, "Also time the cold start", task_id=first["id"])
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    assert runtime.view(harness.store.session(worker))["chat_task"]["id"] == first["id"]
    await runtime.owner_send(worker, "And keep the older snapshots too")
    assert last_owner_message(harness, worker)["meta"]["task_id"] == first["id"]
    await runtime.owner_send(worker, "Cite the doc's section", task_id=second["id"])
    assert last_owner_message(harness, worker)["meta"]["task_id"] == second["id"]
    assert len(runtime.tasks.for_session(worker)) == 2


async def test_a_check_back_that_finds_its_runs_still_going_is_no_update(harness):
    """#5: an Update card came under Needs you an hour after the last one, saying the run was
    still going: each check-back on finished work asks its worker to report where its runs
    stand (status progress), and each such report was news. Its runs all still going, as
    before, Monitoring says so; one ended is news."""
    from test_round12_checkbacks import checking, woken
    from test_round12_runs import FLYTE, NIGHTLY

    runtime, worker, a, _b, session = await checking(harness, with_b=False)
    await woken(runtime, session)
    await call_tool(runtime, "report", worker, status="progress", task_id=a["id"],
                    summary="Still running; 2 of 5 shards written.",
                    artifacts=[NIGHTLY])  # fmt: skip
    assert not harness.store.get(f"news:{a['id']}"), "no Update for no change"
    shown = runtime.task_actions.view(runtime.tasks.get(a["id"]))
    assert shown["progress"].startswith("Still running") and shown["monitoring"]
    await call_tool(runtime, "check_back", worker, task_id=a["id"], minutes=60,
                    what="whether the nightly export finished", url=FLYTE)  # fmt: skip
    await woken(runtime, session)
    await call_tool(runtime, "report", worker, status="progress", task_id=a["id"],
                    summary="The export finished: 5 shards, 12M rows.",
                    artifacts=[{**NIGHTLY, "status": "succeeded"}])  # fmt: skip
    news = harness.store.get(f"news:{a['id']}")
    assert news and "12M rows" in news, "a run that ended is news"
    # Not woken by its check-back (the owner's chat, a PR's news): what it says is news, runs
    # or no runs.
    runtime.task_actions.news_seen(a["id"])
    await runtime.owner_send(worker, "Did Bob answer on the PR?")
    await call_tool(runtime, "report", worker, status="progress", task_id=a["id"],
                    summary="Bob approved the PR; the export runs again.",
                    artifacts=[NIGHTLY])  # fmt: skip
    news = harness.store.get(f"news:{a['id']}")
    assert news and "Bob approved" in news


def test_one_piece_of_work_is_one_row_on_the_board():
    """#6: accepted work its worker goes on with as a task of its own (the Router gives more of
    an accepted task as a new one, under the same name), the same runs on both: a row under
    Running for the new task, waiting for its background process, and one under Monitoring for
    the accepted one, with the same two runs. Watched by the open task, the accepted one is
    that task's: one row, where the open one stands."""
    from test_ui_text import board, task

    def run(name):
        return {"key": f"https://flyte.acme.dev/console/executions/{name}", "kind": "flow",
                "label": name, "url": f"https://flyte.acme.dev/console/executions/{name}",
                "waiting_for": "the run", "status": "running", "unknown": False}  # fmt: skip

    runs = [run("nightly-a"), run("nightly-b")]
    title = "Tune the retry policy, option 1"
    workers = [{"id": "w1", "status": "idle", "background": True, "turn_task": "x"},
               {"id": "w2", "status": "idle", "turn_task": "z"}]  # fmt: skip
    tasks = [
        task("y", "w1", "done", title=title, monitoring=runs, result="Both runs started."),
        task("x", "w1", "running", title=title, monitoring=runs, started=True),
        # Another worker's accepted task on the same runs is its own work: still monitored.
        task("z", "w2", "done", title="Report on the retry runs", monitoring=runs[:1]),
        # Its own accepted task with a run the open one does not watch: still monitored.
        task("v", "w1", "done", title="Export the shards", monitoring=[run("q1")]),
    ]
    found = board(tasks, workers)
    assert found["phases"]["x"] == "running/background"
    assert found["phases"]["y"] == "finished/still-following", found["phases"]
    assert found["whys"]["y"] == "Still following, in a newer task of the same name"
    assert sorted(found["sections"]["monitoring"]) == ["v", "z"]


async def test_the_routers_word_on_an_earlier_task_is_about_that_task(harness):
    """Review M1: after a check-back on A (or the Router's note on it, a changed decision), the
    owner's next message became a task of its own: a second row for A's work. Only a task the
    Router started (its first instruction) leaves it open."""
    from chiefofstaff.envelope import wrap

    runtime = await harness.connect()
    worker, first, _second = await worker_with_two_tasks(runtime, harness)
    await runtime.delivery.deliver(
        worker,
        wrap("system", "check-back", "Time to check the load test.", task=first["id"]),
        kind="router",
        display="Check back: the load test",
        meta={"task_id": first["id"], "check_back": True},
    )
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    assert runtime.view(harness.store.session(worker))["chat_task"]["id"] == first["id"]
    await runtime.owner_send(worker, "Also time the cold start")
    assert last_owner_message(harness, worker)["meta"]["task_id"] == first["id"]
    assert len(runtime.tasks.for_session(worker)) == 2, "no task of its own"


async def test_a_routers_note_on_an_earlier_task_is_about_that_task(harness):
    runtime = await harness.connect()
    worker, first, _second = await worker_with_two_tasks(runtime, harness)
    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task="note", task_id=first["id"],
                    text="Backend B is the one we keep.")  # fmt: skip
    await runtime.owner_send(worker, "Also time the cold start")
    assert last_owner_message(harness, worker)["meta"]["task_id"] == first["id"]
    assert len(runtime.tasks.for_session(worker)) == 2


async def test_a_failure_said_on_a_check_back_is_an_update(harness):
    """Review M2: on a check-back, a report whose runs all still went was no Update, also one
    that said a failure in words only (no runs declared), or declared a new failed run beside
    the one still going. Only a report that says every run again as it stood, still going, is
    left to Monitoring."""
    from test_round12_checkbacks import checking, woken
    from test_round12_runs import FLYTE, NIGHTLY

    runtime, worker, a, _b, session = await checking(harness, with_b=False)
    await woken(runtime, session)
    await call_tool(runtime, "report", worker, status="progress", task_id=a["id"],
                    summary="The export failed: out of disk on shard 3.")  # fmt: skip
    news = harness.store.get(f"news:{a['id']}")
    assert news and "out of disk" in news, "said in words only: an Update"
    runtime.task_actions.news_seen(a["id"])
    await call_tool(runtime, "check_back", worker, task_id=a["id"], minutes=60,
                    what="whether the nightly export finished", url=FLYTE)  # fmt: skip
    await woken(runtime, session)
    await call_tool(runtime, "report", worker, status="progress", task_id=a["id"],
                    summary="Still running; the backfill run failed.",
                    artifacts=[NIGHTLY, {"url": FLYTE + "b2", "name": "Backfill",
                                         "status": "failed"}])  # fmt: skip
    news = harness.store.get(f"news:{a['id']}")
    assert news and "backfill" in news.lower(), "a new failed run: an Update"


async def test_send_now_with_nothing_due_takes_no_slot_later(harness):
    """Review L1: Send now with nothing waiting (or on a busy worker) left its "now" set, and the
    Router's next message to it went over the parallel-worker limit."""
    harness.store.save_settings(harness.store.settings().model_copy(update={"max_workers": 1}))
    runtime = await echoing(harness)
    other = await spawn(runtime, harness.router_id, "Update the docs")
    await call_tool(runtime, "report", other, status="done", summary="Updated the docs.")
    harness.session(other).emit("session.idle")
    await settle(runtime)
    await busy_worker(runtime, harness, "Fix the login timeout")
    await runtime.send_now(other)
    assert not runtime.states[other].now, "nothing was due"
    await call_tool(runtime, "message_session", harness.router_id, session_id=other,
                    task="note", text="FYI: the docs site moved.")  # fmt: skip
    await settle(runtime)
    assert harness.store.session(other)["status"] == "queued", "it waits for a slot"


async def test_a_new_task_whose_message_never_went_is_rolled_back(harness, monkeypatch):
    """Review L2: the task made of the owner's message (about none of its tasks) stayed running,
    and named the worker, when the message could not be delivered."""
    runtime = await harness.connect()
    worker, _first, second = await worker_with_two_tasks(runtime, harness)

    async def refused(*args, **kwargs):
        raise RuntimeError("Could not deliver the message: connection lost.")

    monkeypatch.setattr(runtime.delivery, "deliver", refused)
    try:
        await runtime.owner_send(worker, "Also time the cold start")
    except RuntimeError:
        pass
    else:
        raise AssertionError("the delivery error is the caller's")
    assert [t["id"] for t in runtime.tasks.for_session(worker)] == [_first["id"], second["id"]]
    assert runtime.tasks.current(worker)["id"] == second["id"]
    assert runtime.view(harness.store.session(worker))["display_title"] == second["title"]


UVX = Launch("uvx", "uvx chiefofstaff@latest", ("uvx", "chiefofstaff@latest", "--no-browser"))


async def test_a_newer_release_is_one_quiet_line_read_from_pypi_once_a_day(harness, monkeypatch):
    """Owner's ask (a stale uvx cache kept a user on 0.1.45): when a newer Chief of Staff is
    out, the page says so in one line with the command that updates it; PyPI is read at most
    once a day, never while Settings turns the line off."""
    from chiefofstaff import runtime as runtime_module
    from chiefofstaff import updates

    reads = []

    async def latest() -> str:
        reads.append(1)
        return "9.0.0"

    monkeypatch.setattr(updates, "fetch_latest", latest)
    monkeypatch.setattr(updates, "installed", lambda: "0.1.47")
    monkeypatch.setattr(updates, "launch_now", lambda: UVX)
    monkeypatch.setattr(runtime_module, "UPDATE_DELAY", 0)
    runtime = await harness.connect()
    assert "update" not in runtime.snapshot()
    watching = asyncio.create_task(runtime.watch_updates())
    await settle(runtime)
    assert runtime.snapshot()["update"] == {
        "version": "9.0.0",
        "command": "uvx chiefofstaff@latest",
        "automatic": True,
    }
    watching.cancel()
    at = time.time()
    assert await updates.check(harness.store, now=at + 3600) == "9.0.0" and len(reads) == 1
    assert await updates.check(harness.store, now=at + 86400) == "9.0.0" and len(reads) == 2
    harness.store.save_settings(
        harness.store.settings().model_copy(update={"update_notice": False})
    )
    assert "update" not in runtime.snapshot()
    assert await updates.check(harness.store, now=at + 3 * 86400) == "" and len(reads) == 2
    monkeypatch.setattr(updates, "installed", lambda: "9.0.0")
    harness.store.save_settings(harness.store.settings().model_copy(update={"update_notice": True}))
    assert "update" not in runtime.snapshot(), "not newer than this one"


def test_how_it_updates_is_how_it_was_launched(monkeypatch):
    """uvx starts the newest again in its place (`@latest`: plain uvx runs what it cached
    first); a `uv tool` install is upgraded, then started again; others say their command."""
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "editable", lambda: False)
    monkeypatch.setattr(updates.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    args = ("--port", "8800")
    uvx = updates.launched("/Users/acme/.cache/uv/archive-v0/x1y2", args)
    assert (uvx.how, uvx.command) == ("uvx", "uvx chiefofstaff@latest")
    assert uvx.restart == ("/bin/uvx", "chiefofstaff@latest", "--port", "8800", "--no-browser")
    tool = updates.launched("/Users/acme/.local/share/uv/tools/chiefofstaff", ("--no-browser",))
    assert (tool.command, tool.restart) == (
        "uv tool upgrade chiefofstaff",
        ("/Users/acme/.local/share/uv/tools/chiefofstaff/bin/chiefofstaff", "--no-browser"),
    )
    pipx = updates.launched("/Users/acme/.local/pipx/venvs/chiefofstaff", args)
    assert (pipx.command, pipx.restart) == (
        "pipx upgrade chiefofstaff",
        ("/Users/acme/.local/pipx/venvs/chiefofstaff/bin/chiefofstaff", *args, "--no-browser"),
    )
    venv = updates.launched("/Users/acme/tools/.venv", args)
    assert (venv.command, venv.restart) == (
        "/Users/acme/tools/.venv/bin/python -m pip install --upgrade chiefofstaff",
        (),
    ), "its own Python's pip, never a bare `pip` (another Python's, or none)"
    monkeypatch.setattr(updates.sys, "platform", "win32")
    assert updates.launched("/Users/acme/.cache/uv/archive-v0/x1y2", args).restart == ()
    monkeypatch.setattr(updates, "editable", lambda: True)
    assert updates.launched("/Users/acme/tools/.venv", args).how == "source"
    assert updates.newer("0.1.10", "0.1.9") and not updates.newer("0.1.47", "0.1.47")
    assert not updates.newer("0.2.0rc1", "0.1.47"), "never a pre-release"


def test_pipx_and_a_pip_install_of_its_own_update_themselves_too(monkeypatch, tmp_path):
    """Update and restart for pipx (`pipx upgrade`), and for pip into a virtual environment of
    its own (uv's pip, else that environment's): never a system's Python, nor without an
    installer to update it with; its new version started in its place, as for `uv tool`."""
    import sys

    from chiefofstaff import __main__ as main_module
    from chiefofstaff import claude_setup, updates

    monkeypatch.setattr(updates, "editable", lambda: False)
    monkeypatch.setattr(updates.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "")
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    for name in ("chiefofstaff", "pip"):
        (venv / "bin" / name).write_text("#!/bin/sh\n")
    pip = updates.launched(str(venv), ("--port", "8800"))
    python = str(venv / "bin" / "python")
    assert (pip.how, pip.command) == (
        "pip",
        shlex.join([python, "-m", "pip", "install", "--upgrade", "chiefofstaff"]),
    )
    assert pip.restart == (str(venv / "bin" / "chiefofstaff"), "--port", "8800", "--no-browser")
    (venv / "bin" / "pip").unlink()
    assert updates.launched(str(venv), ()).restart == (), "nothing to update it with"
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "/u/uv")
    # An environment uv made has no pip: the command is uv's pip for it, as its update runs it.
    assert updates.launched(str(venv), ()).restart, "uv's pip"
    assert updates.launched(str(venv), ()).command == shlex.join(
        ["/u/uv", "pip", "install", "--python", python, "--upgrade", "chiefofstaff"]
    )
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "/bin/uv")
    assert updates.launched(str(venv), ()).command == shlex.join(
        ["uv", "pip", "install", "--python", python, "--upgrade", "chiefofstaff"]
    ), "uv by name where the PATH finds it"
    (tmp_path / "system" / "bin").mkdir(parents=True)
    system = updates.launched(str(tmp_path / "system"), ())
    assert system.restart == (), "a system's Python"
    assert system.command == shlex.join(
        [str(tmp_path / "system" / "bin" / "python"), "-m", "pip", "install", "--upgrade",
         "chiefofstaff"]
    ), "its own pip there (uv's would need --system)"  # fmt: skip
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "/u/uv")
    ran = []
    monkeypatch.setattr(main_module.subprocess, "run", lambda command, **options: (
        ran.append(command) or SimpleNamespace(returncode=0, stderr="", stdout="")))  # fmt: skip
    monkeypatch.setattr(main_module.os, "execve", lambda *arguments: None)
    monkeypatch.setattr(main_module.shutil, "which", lambda name: f"/owner/bin/{name}")
    pipx = Launch("pipx", "pipx upgrade chiefofstaff", ("/p/bin/chiefofstaff", "--no-browser"))
    in_venv = Launch("pip", pip.command, ("/v/bin/chiefofstaff", "--no-browser"))
    main_module.restart_into(pipx, "k" * 43, tmp_path)
    main_module.restart_into(in_venv, "k" * 43, tmp_path)
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "")
    main_module.restart_into(in_venv, "k" * 43, tmp_path)
    assert ran == [
        ["/owner/bin/pipx", "upgrade", "chiefofstaff"],
        ["/u/uv", "pip", "install", "--python", sys.executable, "--upgrade", "chiefofstaff"],
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
         "--upgrade", "chiefofstaff"],
    ]  # fmt: skip


def test_claudes_sdk_by_hand_is_installed_as_chief_of_staffs_own_set_up_does(monkeypatch):
    """Details' last-resort command for Claude's Agent SDK, for Chief of Staff installed with pip
    into a virtual environment: uv's pip for its Python where uv is, as the set-up itself runs
    it (an environment uv made has no pip); that Python's pip only without uv."""
    import sys

    from chiefofstaff import claude_setup

    monkeypatch.setattr(claude_setup.sys, "prefix", "/v")
    monkeypatch.setattr(claude_setup.sys, "base_prefix", "/usr")
    monkeypatch.setattr(claude_setup.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "/bin/uv")
    assert claude_setup.manual_command("pip") == shlex.join(
        ["uv", "pip", "install", "--python", sys.executable, "chiefofstaff[claude]"]
    )
    monkeypatch.setattr(claude_setup, "find_uv", lambda: "")
    assert claude_setup.manual_command("pip") == (
        f"{shlex.quote(sys.executable)} -m pip install 'chiefofstaff[claude]'"
    )
    assert claude_setup.manual_command("tool") == "uv tool install 'chiefofstaff[claude]'"


def test_a_uv_tool_install_is_known_through_a_link(monkeypatch, tmp_path):
    """UV_TOOL_DIR named through a symbolic link (macOS's /var is /private/var): still a `uv
    tool` install, so Update and restart upgrades it as one, and Details names its command."""
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "editable", lambda: False)
    monkeypatch.setattr(updates.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    (tmp_path / "real" / "tools" / "chiefofstaff").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "link" / "tools"))
    assert updates.launched(str(tmp_path / "link" / "tools" / "chiefofstaff"), ()).how == "tool"
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "real" / "tools"))
    assert updates.launched(str(tmp_path / "link" / "tools" / "chiefofstaff"), ()).how == "tool"


def test_uv_tool_retargets_only_its_own_exact_pin(tmp_path):
    from chiefofstaff import uv_tool

    prefix = tmp_path / "chiefofstaff"
    prefix.mkdir()
    receipt = prefix / "uv-receipt.toml"
    original = """[tool]
requirements = [
    {name="chiefofstaff", extras=["claude"], specifier="==0.1.63"}, {name="other", specifier="<2"}
]
constraints = [{name="dep", specifier="==1"}]
entrypoints = [{name="chiefofstaff", install-path="/my/bin/chiefofstaff"}]
python = "3.12"
[tool.options]
find-links = ["file:///my/wheels"]
"""
    receipt.write_text(original)
    plan = uv_tool.upgrade("uv", prefix, "0.1.63", "0.1.65")
    assert plan.argv == [
        "uv",
        "tool",
        "install",
        "chiefofstaff[claude]==0.1.65",
        "--with=other<2",
        "--constraints",
        "-",
        "--python=3.12",
        "--find-links=file:///my/wheels",
    ]
    assert (plan.constraints, plan.bin_dir) == ("dep==1", "/my/bin")
    # Don't replace a deliberate range just because the advertised release is outside it.
    receipt.write_text(original.replace("==0.1.63", "<0.1.65"))
    assert uv_tool.upgrade("uv", prefix, "0.1.63", "0.1.65").argv == [
        "uv",
        "tool",
        "upgrade",
        "chiefofstaff==0.1.65",
    ]
    # A custom index the reinstall cannot reproduce is never silently lost.
    receipt.write_text(original + 'default-index = "https://example.invalid/simple"\n')
    with pytest.raises(ValueError, match="original uv tool install command"):
        uv_tool.upgrade("uv", prefix, "0.1.63", "0.1.65")


# QA 0.1.67's upgrade-uv receipt: `chiefofstaff[claude]==0.1.66` installed by `uv tool install`
# with UV_DEFAULT_INDEX and UV_LINK_MODE=clone, in folders of its own (BIN: its commands').
PINNED_WITH_SETTINGS = """[tool]
requirements = [{ name = "chiefofstaff", extras = ["claude"], specifier = "==0.1.66" }]
python = "/uv/python/cpython-3.12.12/bin/python3.12"
entrypoints = [
    { name = "chiefofstaff", install-path = "BIN/chiefofstaff", from = "chiefofstaff" },
]

[tool.options]
index = [{ url = "https://pypi.org/simple", explicit = false, default = true, format = "simple", authenticate = "auto" }]
link-mode = "clone"
"""  # noqa: E501


async def test_a_uv_tool_update_cant_replay_says_its_command_and_restarts_nothing(
    harness, monkeypatch, tmp_path
):
    """QA 0.1.67 (upgrade-uv): a uv tool installed with an exact pin and settings Update can't
    replay (its index, its link mode) was offered Update and restart, whose plan refused it:
    Chief of Staff restarted on the same version. The page asks that very plan: no automatic
    update then, but the command to run, with those settings, Chief of Staff stopped; Update
    asked anyway says it and restarts nothing. What the plan can replay, or leaves to uv, stays
    automatic."""
    from chiefofstaff import updates

    tools, bin_dir = tmp_path / "tools", tmp_path / "tools-bin"
    prefix = tools / "chiefofstaff"
    prefix.mkdir(parents=True)
    receipt = prefix / "uv-receipt.toml"
    receipt.write_text(PINNED_WITH_SETTINGS.replace("BIN", str(bin_dir)))
    monkeypatch.setattr("sys.prefix", str(prefix))
    monkeypatch.setattr(updates, "installed", lambda: "0.1.66")
    entry = str(prefix / "bin" / "chiefofstaff")
    tool = Launch("tool", "uv tool upgrade chiefofstaff", (entry, "--no-browser"))
    monkeypatch.setattr(updates, "launch_now", lambda: tool)
    runtime = await harness.connect()
    harness.store.set(updates.LAST, json.dumps({"at": time.time(), "latest": "0.1.67"}))
    command = shlex.join([
        "uv", "tool", "install", "chiefofstaff[claude]==0.1.67", "--python",
        "/uv/python/cpython-3.12.12/bin/python3.12", "--default-index", "https://pypi.org/simple",
        "--link-mode", "clone",
    ])  # fmt: skip
    folders = f"UV_TOOL_DIR={shlex.quote(str(tools))} UV_TOOL_BIN_DIR={shlex.quote(str(bin_dir))}"
    by_hand = f"stop Chief of Staff, then run {folders} {command}"
    assert runtime.snapshot()["update"] == {
        "version": "0.1.67",
        "command": by_hand,
        "automatic": False,
    }
    assert updates.start_hint(harness.store) == (
        f"Chief of Staff 0.1.67 is out and may fix this: {by_hand}"
    )
    restarted = []
    runtime.restarter = restarted.append
    with pytest.raises(ValueError, match=r"^Update it with: stop Chief of Staff, then run "):
        await runtime.update_now()
    await asyncio.sleep(0.1)
    assert restarted == [] and not runtime.updating, "never a restart for nothing"
    # A setting not said as an argument: the owner's own command, which only they know.
    receipt.write_text(receipt.read_text() + 'exclude-newer = "2026-12-01T00:00:00Z"\n')
    assert runtime.snapshot()["update"]["command"] == (
        "stop Chief of Staff, then run your uv tool install command again with only its version "
        "changed to 0.1.67"
    )
    # Replayed (an exact pin, nothing more), or left to uv (not pinned): automatic, as before.
    plain = PINNED_WITH_SETTINGS.split("[tool.options]")[0].replace("BIN", str(bin_dir))
    for kept in (plain, plain.replace('"==0.1.66"', '">=0.1.60"')):
        receipt.write_text(kept)
        assert runtime.snapshot()["update"] == {
            "version": "0.1.67",
            "command": "uv tool upgrade chiefofstaff",
            "automatic": True,
        }


def test_a_uv_tool_by_hand_is_said_in_full_only_where_its_receipt_says_all_of_it(
    tmp_path, monkeypatch
):
    """The command for a uv tool install Update can't replay: the owner's install again with
    only its version changed, its settings as arguments, its folders as uv's variables only
    where they are not uv's own; "" where its receipt holds what can't be said that way (an
    index's credentials, a constraints file, a setting unknown here)."""
    from chiefofstaff import uv_tool

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_BIN_HOME", raising=False)
    prefix = home / ".local" / "share" / "uv" / "tools" / "chiefofstaff"
    prefix.mkdir(parents=True)
    receipt = prefix / "uv-receipt.toml"
    original = PINNED_WITH_SETTINGS.replace("BIN", str(home / ".local" / "bin"))
    receipt.write_text(original)
    assert uv_tool.manual(prefix, "0.1.67") == (
        "uv tool install 'chiefofstaff[claude]==0.1.67' --python "
        "/uv/python/cpython-3.12.12/bin/python3.12 --default-index https://pypi.org/simple "
        "--link-mode clone"
    ), "uv's own folders: no variables"
    for unsaid in (
        original.replace("https://pypi.org/simple", "https://me:token@pypi.example/simple"),
        original.replace("explicit = false", "explicit = true"),
        original.replace("[tool.options]", 'constraints = [{ name = "dep", specifier = "==1" }]'
                         "\n[tool.options]"),
        original + 'exclude-newer = "2026-12-01T00:00:00Z"\n',
    ):  # fmt: skip
        receipt.write_text(unsaid)
        assert uv_tool.manual(prefix, "0.1.67") == "", unsaid


@pytest.mark.parametrize(
    "bad", [1.65, "", "latest", "0.1.65rc1", "0.1.65 --with other", "0.1.\uff16"]
)
def test_malformed_update_targets_never_resolve_to_latest(tmp_path, harness, monkeypatch, bad):
    from chiefofstaff import updates, uv_tool

    monkeypatch.setattr(updates, "installed", lambda: "0.1.63")
    monkeypatch.setattr(updates, "launch_now", lambda: UVX)
    harness.store.set(updates.LAST, json.dumps({"latest": bad}))
    assert updates.notice(harness.store) is None
    for launch in (UVX, Launch("tool", "", ("/bin/chiefofstaff",))):
        with pytest.raises(ValueError, match="Invalid Chief of Staff release"):
            launch.to(bad)
    with pytest.raises(ValueError, match="Invalid Chief of Staff release"):
        uv_tool.upgrade("uv", tmp_path, "0.1.63", bad)


async def test_copilot_that_cannot_start_says_how_to_update_chief_of_staff(harness, monkeypatch):
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "upgrade_command", lambda: "uvx chiefofstaff@latest")

    async def refused():
        raise RuntimeError("SDK protocol version mismatch: SDK supports versions 3-3, but server "
                           "reports version 4.")  # fmt: skip

    harness.client.start = refused
    runtime = harness.runtime
    runtime.loop = asyncio.get_running_loop()
    await runtime.connect()
    assert runtime.status["state"] == "error"
    assert runtime.status["error"].endswith(
        " A newer Chief of Staff may fix this: uvx chiefofstaff@latest"
    )


async def test_update_and_restart_waits_for_running_work_then_starts_again(harness, monkeypatch):
    """Owner's ask (binding): updating takes one click. Chief of Staff waits until no turn
    runs (never stopping one; Cancel stops waiting), gets the new version first (uvx), then
    stops to start again in its own place, updated; its next start says so on Home."""
    from chiefofstaff import runtime as runtime_module
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "launch_now", lambda: UVX)
    monkeypatch.setattr(updates, "installed", lambda: "0.1.47")
    monkeypatch.setattr(runtime_module, "UPDATE_POLL", 0.01)
    fetched = []

    async def fetch(launch):
        fetched.append(launch)
        return True, ""

    monkeypatch.setattr(updates, "fetch", fetch)
    runtime = await harness.connect()
    harness.store.set(updates.LAST, json.dumps({"at": time.time(), "latest": "9.0.0"}))
    restarts = []
    runtime.restarter = restarts.append
    worker, _, _ = await busy_worker(runtime, harness, "Long build")
    assert (await runtime.update_now())["state"] == "waiting"
    await asyncio.sleep(0.1)
    assert not restarts and not fetched, "a turn runs: it waits"
    assert runtime.snapshot()["update"]["state"] == "waiting"
    await runtime.update_now(cancel=True)
    assert "state" not in runtime.snapshot()["update"]
    await runtime.update_now()
    runtime.states[worker].busy = False
    runtime.update_session(worker, status="idle")
    await runtime.updater
    pinned = Launch("uvx", "uvx chiefofstaff@latest", ("uvx", "chiefofstaff@9.0.0", "--no-browser"))
    assert restarts == [pinned] and fetched == [pinned], "the version the owner was told of"
    assert runtime.snapshot()["update"]["state"] == "restarting"
    assert json.loads(harness.store.get(updates.UPDATING)) == {"from": "0.1.47", "to": "9.0.0"}
    # Started again, updated: Home says so once.
    monkeypatch.setattr(updates, "installed", lambda: "9.0.0")
    runtime.after_update()
    runtime.after_update()
    notices = [
        m["text"] for m in harness.store.messages(harness.router_id) if m["kind"] == "notice"
    ]
    assert notices[-1] == "Chief of Staff updated to 9.0.0." and len(notices) == len(set(notices))


async def test_update_and_restart_waits_a_little_for_the_routers_turn_and_says_so(
    harness, monkeypatch
):
    """0.1.61: it waited for every turn to end, however long. Now two minutes at most (a turn
    still running then goes on after the restart, with what it was given), and it says for
    what: Restarting after the Router's turn ends…"""
    from chiefofstaff import runtime as runtime_module
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "launch_now", lambda: updates.Launch(
        "uvx", "uvx chiefofstaff@latest", ("uvx", "chiefofstaff@latest")))  # fmt: skip
    monkeypatch.setattr(updates, "installed", lambda: "0.1.60")
    monkeypatch.setattr(runtime_module, "UPDATE_POLL", 0.01)
    monkeypatch.setattr(runtime_module, "UPDATE_WAIT", 0.5)

    async def fetch(launch):
        return True, ""

    monkeypatch.setattr(updates, "fetch", fetch)
    runtime = await harness.connect()
    harness.store.set(updates.LAST, json.dumps({"at": time.time(), "latest": "9.0.0"}))
    restarts: list = []
    runtime.restarter = restarts.append
    router = harness.router_id
    await runtime.owner_send(router, "Summarise the week.")
    update = await runtime.update_now()
    assert (update["state"], update["after"]) == ("waiting", "the Router's turn ends")
    await asyncio.sleep(0.2)
    assert not restarts, "it waits for the Router's turn"
    await runtime.updater
    assert restarts, "not for ever: a turn still running goes on after the restart"
    assert runtime.snapshot()["update"]["state"] == "restarting"


def test_what_an_update_waits_for_is_said_in_a_few_words(harness):
    runtime = harness.runtime
    rows = []

    def session(role: str, status: str = "working") -> dict:
        row = harness.store.create_session(f"s{len(rows)}", role, "x", status)
        rows.append(row)
        return row

    assert runtime.turns_running() == ""
    session("worker")
    assert runtime.turns_running() == "a worker's turn ends"
    session("worker")
    assert runtime.turns_running() == "2 workers' turns end"
    router = session("router")
    assert runtime.turns_running() == "the Router's and 2 workers' turns end"
    runtime.reconnecting[router["id"]] = "codex"  # Nothing of it runs.
    assert runtime.turns_running() == "2 workers' turns end"
    session("watchdog", "idle")
    assert runtime.turns_running() == "2 workers' turns end"
    # QA (R5): one blocked on the owner's answer runs nothing (its question is kept across the
    # restart); one that asked on a card and kept at it does.
    asked = session("worker", "waiting")
    runtime.states[asked["id"]].busy = True
    runtime.states[asked["id"]].asking["d1"] = "Which name?"
    assert runtime.turns_running() == "2 workers' turns end"
    runtime.states[asked["id"]].asking.clear()
    assert runtime.turns_running() == "3 workers' turns end"


async def test_an_update_that_failed_says_why_and_runs_as_before(harness, monkeypatch):
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "installed", lambda: "0.1.47")
    monkeypatch.setattr(updates, "launch_now", lambda: UVX)
    runtime = await harness.connect()
    harness.store.set(updates.LAST, json.dumps({"at": time.time(), "latest": "9.0.0"}))
    harness.store.set(updates.UPDATING, json.dumps({"from": "0.1.47", "to": "9.0.0"}))
    (harness.store.directory / updates.UPDATE_NOTE).write_text("error: no network")
    runtime.after_update()
    notices = [
        m["text"] for m in harness.store.messages(harness.router_id) if m["kind"] == "notice"
    ]
    assert notices[-1] == (
        "Chief of Staff could not update to 9.0.0 (error: no network); it runs 0.1.47 as before."
    )
    assert not (harness.store.directory / updates.UPDATE_NOTE).exists()
    assert runtime.snapshot()["update"]["error"] == "error: no network"
    harness.store.set(updates.LAST, json.dumps({"at": time.time(), "latest": "9.1.0"}))
    assert "error" not in runtime.snapshot()["update"], "a different release has not failed"
    monkeypatch.setattr(updates, "launch_now", lambda: SimpleNamespace(
        how="pip", command="pip install --upgrade chiefofstaff", restart=()))  # fmt: skip
    harness.store.set(updates.LAST, json.dumps({"at": time.time(), "latest": "9.0.0"}))
    runtime.restarter = print
    with pytest.raises(ValueError, match=r"^Update it with: pip install --upgrade chiefofstaff$"):
        await runtime.update_now()


def test_a_restart_to_update_keeps_claudes_sdk_that_uv_tool_upgrade_removes(tmp_path, monkeypatch):
    """`uv tool upgrade` keeps only what its tool's record names: Claude's Agent SDK, which Chief
    of Staff installed into its own environment, is put back before the new version starts."""
    from chiefofstaff import __main__ as main_module
    from chiefofstaff import claude_setup
    from chiefofstaff.updates import Launch

    ran = []
    monkeypatch.setattr(main_module.subprocess, "run", lambda command, **options: (
        ran.append(command) or SimpleNamespace(returncode=0, stderr="", stdout="")))  # fmt: skip
    monkeypatch.setattr(main_module.os, "execve", lambda *arguments: None)
    monkeypatch.setattr(main_module.shutil, "which", lambda name: f"/owner/bin/{name}")
    wanted = "claude-agent-sdk<0.3,>=0.2.182"
    monkeypatch.setattr(main_module.sys, "prefix", str(tmp_path / "chiefofstaff"))
    monkeypatch.setattr(main_module, "version", lambda: "0.1.63")
    remaining = iter([wanted, ""])
    monkeypatch.setattr(claude_setup, "kept_through_upgrade", lambda: next(remaining))
    monkeypatch.setattr(claude_setup, "requirement", lambda: wanted)
    tool = Launch("tool", "uv tool upgrade chiefofstaff", ("/t/bin/chiefofstaff", "--no-browser"))
    main_module.restart_into(tool.to("0.1.65"), "k" * 43, tmp_path)
    assert ran == [
        ["/owner/bin/uv", "tool", "upgrade", "chiefofstaff==0.1.65"],
        ["/owner/bin/uv", "pip", "install", "--python", main_module.sys.executable, wanted],
    ]
    for existing in ("", wanted):  # Not there before, or retained by the owner's --with pin.
        ran.clear()
        monkeypatch.setattr(claude_setup, "kept_through_upgrade", lambda kept=existing: kept)
        main_module.restart_into(tool.to("0.1.65"), "k" * 43, tmp_path)
        assert ran == [["/owner/bin/uv", "tool", "upgrade", "chiefofstaff==0.1.65"]]


def test_a_restart_to_update_runs_the_new_version_in_its_place(tmp_path, monkeypatch):
    """`uv tool upgrade` first (a tool install), then the new version in this process's place,
    with the private link's token (the page it had goes on); when that can't start, this one
    again, its next start saying why."""
    from chiefofstaff import __main__ as main_module
    from chiefofstaff.updates import UPDATE_NOTE, Launch

    ran, execs = [], []

    def run(command, **options):
        ran.append(command)
        return SimpleNamespace(returncode=1, stderr="error: offline", stdout="")

    def execve(path, argv, environment):
        execs.append((path, argv, environment[main_module.RESTART_TOKEN]))
        if len(execs) == 1:
            raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(main_module.subprocess, "run", run)
    monkeypatch.setattr(main_module.os, "execve", execve)
    monkeypatch.setattr(main_module.sys, "argv", ["chiefofstaff", "--port", "8800"])
    monkeypatch.setattr(main_module.sys, "prefix", str(tmp_path / "chiefofstaff"))
    monkeypatch.setattr(main_module, "version", lambda: "0.1.63")
    tool = Launch("tool", "uv tool upgrade chiefofstaff", ("/t/bin/chiefofstaff", "--no-browser"))
    main_module.restart_into(tool.to("0.1.65"), "k" * 43, tmp_path)
    assert ran[0][1:] == ["tool", "upgrade", "chiefofstaff==0.1.65"]
    assert execs[0] == ("/t/bin/chiefofstaff", ["/t/bin/chiefofstaff", "--no-browser"], "k" * 43)
    assert execs[1][1][1:] == ["-m", "chiefofstaff", "--port", "8800", "--no-browser"]
    assert "could not be started" in (tmp_path / UPDATE_NOTE).read_text()
    monkeypatch.setenv(main_module.RESTART_TOKEN, "k" * 43)
    assert main_module.launch_token() == ("k" * 43, True)
    assert main_module.RESTART_TOKEN not in main_module.os.environ
    monkeypatch.setenv(main_module.RESTART_TOKEN, "not one")
    assert main_module.launch_token()[1] is False


async def test_a_stop_on_the_router_sticks_its_next_turn_hears_of_it(harness):
    """Bug bash D4 (also v0.1.63): Stop on the Router while it answered ("Stopped by you."), then
    anything that woke it (Focus, a worker closed, a report): its next turn answered what the
    owner had stopped all the same, an unanswered question in its history, and cost a premium
    request. Its next message, whatever it is, says the owner stopped that turn; nothing is sent
    for that alone."""
    from test_progress import spawn

    runtime = await harness.connect()
    await runtime.owner_send(harness.router_id, "Explain git worktrees in 600 words, yourself.")
    router = harness.session(harness.router_id)
    router.emit("user.message", content=router.raw_sent[-1])
    router.emit("assistant.turn_start")
    await settle(runtime)
    sent = len(router.raw_sent)
    await runtime.workers.interrupt(harness.router_id)
    router.emit("session.idle")
    await settle(runtime)
    assert harness.kinds(harness.router_id)[-1] == ("notice", "Stopped by you.")
    assert len(router.raw_sent) == sent, "no turn for the Stop alone"
    worker = await spawn(runtime, harness.router_id, "Count the files")
    await call_tool(runtime, "report", worker, status="done", summary="3 files.")
    await settle(runtime)
    told = router.raw_sent[-1]
    assert 'type="stopped"' in told and "3 files." in told, told
    assert told.index('type="stopped"') < told.index("3 files."), "said before what is new"
    await runtime.owner_send(harness.router_id, "Thanks")
    assert 'type="stopped"' not in router.raw_sent[-1], "said once"
