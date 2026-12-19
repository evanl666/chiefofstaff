import contextlib
import json
import sqlite3

import pytest
from conftest import Harness, call_tool, settle, task_of

from chiefofstaff.store import Store
from chiefofstaff.tasks import TaskBook, settle_adopted, settle_decision_changes


async def spawn(runtime, router_id, title, **extra):
    result = await call_tool(
        runtime, "spawn_worker", router_id, title=title, instructions=title, **extra
    )
    return json.loads(result.text_result_for_llm)


def task(harness, task_id):
    return harness.store.one("SELECT * FROM tasks WHERE id=?", (task_id,))


async def test_a_dependency_waits_for_the_new_work_of_a_reused_worker(harness):
    runtime = await harness.connect()
    login = await spawn(runtime, harness.router_id, "Fix login")
    worker = login["session_id"]
    await call_tool(runtime, "report", worker, status="done", summary="Login fixed")
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    assert task(harness, login["task_id"])["status"] == "review"

    reply = await call_tool(
        runtime,
        "message_session",
        harness.router_id,
        session_id=worker,
        text="Add a captcha to the login form",
        task="new",
        why_new="test",
        title="Add captcha",
    )
    captcha = task_of(harness, worker)
    assert captcha != login["task_id"] and captcha in reply.text_result_for_llm
    assert f'type="task" title="Add captcha" task="{captcha}"' in harness.session(worker).sent[-1]

    docs = await spawn(runtime, harness.router_id, "Document captcha", after=[worker])
    await runtime.workers.pump()
    assert docs["status"] == "queued", "it waits for the captcha, not yesterday's login fix"
    assert harness.store.session(docs["session_id"])["activity"] == "waiting for “Add captcha”"

    await call_tool(
        runtime, "report", worker, status="done", summary="Captcha added", task_id=captcha
    )
    await settle(runtime)
    assert task(harness, captcha)["status"] == "review"
    assert task(harness, login["task_id"])["result"] == "Login fixed", "each task keeps its result"
    started = harness.session(docs["session_id"]).sent[0]
    assert f"- Task {captcha} “Add captcha” (review): Captcha added" in started


async def test_a_queued_worker_given_more_work_still_waits_for_its_first_tasks_deps(harness):
    runtime = await harness.connect()
    schema = await spawn(runtime, harness.router_id, "Schema")
    later = await spawn(runtime, harness.router_id, "Backfill", after=[schema["task_id"]])
    worker = later["session_id"]
    await call_tool(
        runtime,
        "message_session",
        harness.router_id,
        session_id=worker,
        text="Also add a metric",
        task="new",
        why_new="test",
        title="Metric",
    )
    metric = task_of(harness, worker)
    await runtime.workers.pump()
    row = harness.store.session(worker)
    assert row["status"] == "queued" and row["activity"] == "waiting for “Schema”"
    assert worker not in harness.client.sessions, "its backfill does not start before the schema"

    await call_tool(runtime, "report", schema["session_id"], status="done", summary="Schema in")
    await settle(runtime)
    [started] = harness.session(worker).sent
    assert "Backfill" in started and "Also add a metric" in started
    assert f"- Task {schema['task_id']} “Schema” (review): Schema in" in started
    assert task(harness, later["task_id"])["status"] == "running"
    assert task_of(harness, worker) == metric, "it is on the newest task"


async def test_reports_runs_and_usage_belong_to_the_task(harness):
    runtime = await harness.connect()
    first = await spawn(runtime, harness.router_id, "A")
    other = await spawn(runtime, harness.router_id, "B")
    worker = first["session_id"]
    refused = await call_tool(
        runtime, "report", worker, status="done", summary="x", task_id=other["task_id"]
    )
    assert refused.result_type == "failure", "a worker reports only on its own tasks"

    harness.session(worker).emit("assistant.usage", model="m", input_tokens=10, copilot_usage=None)
    await settle(runtime)
    await call_tool(runtime, "report", worker, status="question", summary="Which DB?")
    assert task(harness, first["task_id"])["status"] == "waiting"
    assert 'task="' + first["task_id"] + '"' in harness.session(harness.router_id).sent[-1]
    await call_tool(runtime, "report", worker, status="done", summary="Done with Postgres")
    runs = runtime.tasks.runs(first["task_id"])
    assert [run["status"] for run in runs] == ["succeeded"]
    usage = harness.store.all("SELECT run_id FROM usage WHERE session_id=?", (worker,))
    assert [row["run_id"] for row in usage] == [runs[0]["id"]]

    vague = await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker, text="Also add an index"
    )
    assert vague.result_type == "failure" and "task_id=" in vague.text_result_for_llm
    assert task(harness, first["task_id"])["status"] == "review", "nothing reopened by it"
    await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker, text="Also add an index",
        task_id=first["task_id"],
    )  # fmt: skip
    reopened = task(harness, first["task_id"])
    assert reopened["status"] == "running", "a follow-up reopens the finished task"
    assert [run["reason"] for run in runtime.tasks.runs(first["task_id"])] == ["start", "follow-up"]


async def test_cancelling_a_task_stops_its_worker_and_blocks_what_depends_on_it(harness):
    runtime = await harness.connect()
    first = await spawn(runtime, harness.router_id, "Migrate")
    later = await spawn(runtime, harness.router_id, "Backfill", after=[first["task_id"]])
    worker = first["session_id"]

    result = await call_tool(
        runtime, "cancel_task", harness.router_id, task_id=first["task_id"], reason="Not needed"
    )
    assert result.result_type == "success"
    await settle(runtime)
    assert harness.session(worker).aborted
    row = harness.store.session(worker)
    assert row["status"] == "idle" and not row["closed_at"], "the worker stays for other tasks"
    assert task(harness, first["task_id"])["status"] == "cancelled"
    assert runtime.tasks.runs(first["task_id"])[-1]["status"] == "cancelled"
    told = [p for p in harness.session(harness.router_id).sent if "ended without finishing" in p]
    assert len(told) == 1 and later["task_id"] in told[0]

    refused = await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker, text="Go on"
    )
    assert "task='new'" in refused.text_result_for_llm, "a cancelled task is not reopened"
    await call_tool(
        runtime,
        "message_session",
        harness.router_id,
        session_id=worker,
        text="Next",
        task="new",
        why_new="test",
        title="Next",
    )
    sent = harness.session(worker).sent[-1]
    assert 'type="cancelled"' in sent and sent.endswith("Next\n</message>")
    again = await call_tool(runtime, "cancel_task", harness.router_id, task_id=first["task_id"])
    assert again.result_type == "failure"


async def test_a_new_worker_can_build_on_earlier_results(harness):
    runtime = await harness.connect()
    research = await spawn(runtime, harness.router_id, "Research caching")
    await call_tool(
        runtime,
        "report",
        research["session_id"],
        status="done",
        summary="Use Redis; notes in /tmp/notes.md",
    )
    built = await spawn(
        runtime,
        harness.router_id,
        "Implement caching",
        context_from=[research["task_id"]],
        why_new="An independent code change",
    )
    first = harness.session(built["session_id"]).sent[0]
    assert 'from="system" type="context"' in first
    assert f"Task {research['task_id']} “Research caching” (review)" in first
    assert "Result: Use Redis; notes in /tmp/notes.md" in first


async def test_the_owner_accepts_and_retries_tasks(harness):
    runtime = await harness.connect()
    first = await spawn(runtime, harness.router_id, "A")
    worker = first["session_id"]
    await call_tool(runtime, "report", worker, status="done", summary="ok")
    assert runtime.task_actions.accept(first["task_id"])["status"] == "done"

    second = await spawn(runtime, harness.router_id, "B", why_new="separate")
    harness.session(second["session_id"]).emit(
        "session.error", message="Execution failed: invalid tool schema"
    )
    await settle(runtime)
    assert task(harness, second["task_id"])["status"] == "failed"
    retried = await runtime.task_actions.retry(second["task_id"], "Use the smaller model")
    assert retried["status"] == "running"
    assert "Use the smaller model" in harness.session(second["session_id"]).sent[-1]
    assert [r["reason"] for r in runtime.tasks.runs(second["task_id"])] == ["start", "retry"]


async def test_a_blocked_task_shows_at_once_and_can_still_be_retried(harness):
    runtime = await harness.connect()
    published = []
    publish = runtime.bus.publish

    def spy(kind, data=None):
        if kind == "task":
            published.append((data["id"], data["blocked"]))
        publish(kind, data)

    runtime.bus.publish = spy
    first = await spawn(runtime, harness.router_id, "Migrate")
    later = await spawn(runtime, harness.router_id, "Backfill", after=[first["task_id"]])
    harness.session(first["session_id"]).emit(
        "session.error", message="Execution failed: invalid tool schema"
    )
    await settle(runtime)
    assert (later["task_id"], True) in published, "the inbox learns that it is blocked"

    # Cancelled before its worker ever started; retrying starts that worker.
    await runtime.task_actions.cancel(later["task_id"])
    assert later["session_id"] not in harness.client.sessions
    retried = await runtime.task_actions.retry(later["task_id"])
    assert retried["status"] == "running"
    sent = harness.session(later["session_id"]).sent[-1]
    assert "Backfill" in sent and "try task" in sent


async def test_a_retry_that_cannot_reach_its_worker_leaves_the_task_as_it_was(harness):
    runtime = await harness.connect()
    first = await spawn(runtime, harness.router_id, "A")
    worker = harness.session(first["session_id"])
    worker.emit("session.error", message="Execution failed: invalid tool schema")
    await settle(runtime)

    async def broken(prompt, mode=None):
        raise RuntimeError("socket closed")

    worker.send = broken
    with contextlib.suppress(RuntimeError):
        await runtime.task_actions.retry(first["task_id"])
    assert task(harness, first["task_id"])["status"] == "failed"
    assert [r["status"] for r in runtime.tasks.runs(first["task_id"])] == ["failed", "failed"]


async def test_workers_from_before_tasks_get_one_each(tmp_path):
    data = tmp_path / "data"
    store = Store(data)
    stamp = "2026-01-01T00:00:00+00:00"
    for session_id, status, closed in (("a" * 36, "done", None), ("b" * 36, "queued", None)):
        store.execute(
            """INSERT INTO sessions(id, role, title, status, task, report, closed_at, created_at,
            updated_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                session_id,
                "worker",
                status.title(),
                status,
                "do it",
                "it is done",
                closed,
                stamp,
                stamp,
            ),
        )
    store.set("after:" + "b" * 36, json.dumps(["a" * 36]))
    store.close()
    with contextlib.closing(sqlite3.connect(data / "chiefofstaff.db")) as db:
        db.execute("DELETE FROM tasks")
        db.commit()

    harness = Harness(data)
    runtime = await harness.connect()
    first, second = runtime.tasks.current("a" * 36), runtime.tasks.current("b" * 36)
    assert (first["status"], first["result"]) == ("review", "it is done")
    assert second["status"] == "running", "it had no unmet dependency, so it started"
    assert [dep["id"] for dep in runtime.tasks.deps(second["id"])] == [first["id"]]


async def test_a_session_adopted_before_tasks_is_not_shown_as_running(harness):
    await harness.connect()
    store = harness.store
    for identifier in ("adopted", "busy"):
        store.create_session(identifier, "worker", identifier.title(), "idle", cwd="/tmp")
        created = harness.runtime.tasks.create(identifier, identifier.title(), "")
        harness.runtime.tasks.move(created["id"], "running")
    harness.runtime.add_message("busy", "router", "Fix it", {"prompt": "Fix it"})
    settle_adopted(store)
    assert harness.runtime.tasks.current("adopted")["status"] == "done"
    assert harness.runtime.tasks.current("busy")["status"] == "running", "a real task stays"


async def test_a_task_left_running_by_an_old_decision_change_goes_back_once(harness):
    runtime = await harness.connect()
    kept = await spawn(runtime, harness.router_id, "Away notices")
    other = await spawn(runtime, harness.router_id, "Unanswered")
    for made in (kept, other):
        await call_tool(runtime, "report", made["session_id"], status="done", summary="Not now.")
        harness.session(made["session_id"]).emit("session.idle")
    await settle(runtime)
    for made in (kept, other):
        runtime.tasks.move(made["task_id"], "running", reason="decision changed")
    harness.store.create_draft(
        harness.router_id,
        "change",
        {
            "decision": {"id": "dec1", "text": "Skip it"},
            "before": [],
            "tasks": [
                {"task_id": kept["task_id"], "was": "review", "ack": "Nothing to change."},
                {"task_id": other["task_id"], "was": "review", "ack": ""},
            ],
        },
        "Decision changed: Skip it",
    )
    harness.store.delete("settled_decision_changes")
    settle_decision_changes(harness.store)
    restored = task(harness, kept["task_id"])
    assert restored["status"] == "review" and restored["result"] == "Not now."
    assert "Nothing to change." in restored["progress"]
    assert runtime.tasks.runs(kept["task_id"])[-1]["ended_at"]
    assert task(harness, other["task_id"])["status"] == "running", "not answered: left alone"
    runtime.tasks.move(kept["task_id"], "running", reason="decision changed")
    settle_decision_changes(harness.store)
    assert task(harness, kept["task_id"])["status"] == "running", "only once"


async def test_a_task_is_renamed_and_keeps_its_earlier_names(harness):
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Handle the new Slack message")
    result = await call_tool(
        runtime, "rename_task", harness.router_id, task_id=made["task_id"],
        title="Answer Jingtao: why two parallel gets are slow",
    )  # fmt: skip
    assert result.result_type == "success"
    view = runtime.task_actions.view(runtime.tasks.get(made["task_id"]))
    assert view["title"] == "Answer Jingtao: why two parallel gets are slow"
    assert [item["title"] for item in view["earlier_titles"]] == ["Handle the new Slack message"]
    refused = await call_tool(
        runtime, "rename_task", harness.router_id, task_id=made["task_id"], title="  "
    )
    assert refused.result_type == "failure"
    # The owner's title as they wrote it: quotes, joined emoji and Persian words kept; a long
    # one cut at a word and marked (bug bash 5, A9).
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    title = f'Ask "Bob" about {family} and \u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645'
    await call_tool(runtime, "rename_task", harness.router_id, task_id=made["task_id"],
                    title=title + "\u202e")  # fmt: skip
    assert runtime.tasks.get(made["task_id"])["title"] == title
    await call_tool(runtime, "rename_task", harness.router_id, task_id=made["task_id"],
                    title="Compare the parallel get latency " * 4)  # fmt: skip
    long = runtime.tasks.get(made["task_id"])["title"]
    assert len(long) <= 80 and long.endswith(" the\u2026"), long


async def test_a_worker_with_quotes_in_its_title_starts(harness):
    """Live (bug bash 5): titles keep the owner's quotes now; Copilot refuses a session name
    with a double quote, and the worker never started."""
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, 'Write "outside" to note.txt')
    row = harness.store.session(made["session_id"])
    assert row["title"] == 'Write "outside" to note.txt'
    assert harness.client.names[made["session_id"]].endswith("Write 'outside' to note.txt")
    assert row["status"] != "failed"


async def test_a_task_that_drifted_is_split_with_each_result_its_own(harness):
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Schedule BG features weekly")
    worker = made["session_id"]
    await call_tool(runtime, "report", worker, status="done", summary="Scheduled for Mondays.")
    await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker,
        text="Does Qwen need a weekly rerun?", task_id=made["task_id"],
    )  # fmt: skip
    await call_tool(runtime, "report", worker, status="done", summary="No: vectors are built in.")
    bad = await call_tool(
        runtime, "split_task", harness.router_id, task_id=made["task_id"], title="111"
    )
    assert bad.result_type == "failure" and "what it delivers" in bad.text_result_for_llm
    preview = runtime.task_actions.split_preview(made["task_id"])
    assert preview["keeps"]["result"] == "Scheduled for Mondays."
    assert preview["moves"]["result"] == "No: vectors are built in."
    assert [m["kind"] for m in preview["moves"]["messages"]] == ["router", "report"], (
        "the question that asked for it and its answer: not the earlier work"
    )
    early = await call_tool(
        runtime, "split_task", harness.router_id, task_id=made["task_id"], title="Qwen rerun answer"
    )
    assert early.result_type == "success"
    [split] = [t for t in runtime.tasks.for_session(worker) if t["id"] != made["task_id"]]
    assert split["title"] == "Qwen rerun answer" and split["result"] == "No: vectors are built in."
    assert runtime.display_title(harness.store.session(worker)) == "Schedule BG features weekly", (
        "a split does not rename the worker"
    )
    undone = runtime.task_actions.merge_back(split["id"])
    assert undone["result"] == "No: vectors are built in." and not runtime.tasks.find(split["id"])
    assert len(runtime.tasks.for_session(worker)) == 1
    await call_tool(runtime, "split_task", harness.router_id, task_id=made["task_id"],
                    title="Qwen rerun answer")  # fmt: skip
    [split] = [t for t in runtime.tasks.for_session(worker) if t["id"] != made["task_id"]]
    kept = runtime.tasks.get(made["task_id"])
    assert kept["result"] == "Scheduled for Mondays." and kept["status"] == "review"
    moved = [
        m for m in harness.store.messages(worker)
        if m["kind"] == "report" and m["text"].startswith("No:")
    ]  # fmt: skip
    assert moved[0]["meta"]["task_id"] == split["id"], "its report is the new task's"
    assert len(runtime.tasks.runs(split["id"])) == 1
    # Split while its worker is on other work: that stays its current task.
    await call_tool(runtime, "report", worker, status="done", summary="Also: Qwen is fine.",
                    task_id=split["id"])  # fmt: skip
    other = await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker, task="new",
        why_new="test", title="Backfill the BG table", text="Backfill it",
    )  # fmt: skip
    assert other.result_type == "success", other.text_result_for_llm
    busy = runtime.tasks.current(worker)
    assert busy["title"] == "Backfill the BG table"
    await call_tool(runtime, "split_task", harness.router_id, task_id=split["id"],
                    title="Qwen is fine note")  # fmt: skip
    assert runtime.tasks.current(worker)["id"] == busy["id"]
    single = await spawn(runtime, harness.router_id, "One result", why_new="separate")
    await call_tool(runtime, "report", single["session_id"], status="done", summary="Done.")
    refused = await call_tool(
        runtime, "split_task", harness.router_id, task_id=single["task_id"], title="Another result"
    )
    assert refused.result_type == "failure" and "rename" in refused.text_result_for_llm


async def test_a_split_off_task_worked_on_since_cannot_be_undone(harness):
    """Code review: Undo split deleted a split-off task followed up on since (the follow-up's
    reports pointed at a deleted task)."""
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Schedule BG features weekly")
    worker = made["session_id"]
    await call_tool(runtime, "report", worker, status="done", summary="Scheduled for Mondays.")
    await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker,
        text="Does Qwen need a weekly rerun?", task_id=made["task_id"],
    )  # fmt: skip
    await call_tool(runtime, "report", worker, status="done", summary="No: vectors are built in.")
    split = runtime.task_actions.split(made["task_id"], "Qwen rerun answer")
    assert split["split_from"]["until"], "undo offered at first"
    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    text="And the 8B model?", task_id=split["id"])  # fmt: skip
    shown = runtime.task_actions.view(runtime.tasks.get(split["id"]))
    assert shown["split_from"]["until"] == "", "no Undo once it is worked on"
    with pytest.raises(ValueError, match="worked on since the split"):
        runtime.task_actions.merge_back(split["id"])
    assert runtime.tasks.find(split["id"]), "the task and its follow-up stay"


async def test_a_split_moves_only_what_asked_for_the_latest_result(harness):
    """Bug bash 3: the preview moved the owner's earlier word on the first result too."""
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Schedule BG features weekly")
    worker = made["session_id"]
    await call_tool(runtime, "report", worker, status="done", summary="Scheduled for Mondays.")
    await runtime.owner_send(worker, "Keep Mondays.")
    harness.session(worker).emit("assistant.message", content="Noted: Mondays it stays.")
    await settle(runtime)
    await call_tool(
        runtime, "message_session", harness.router_id, session_id=worker,
        text="Does Qwen need a weekly rerun?", task_id=made["task_id"],
    )  # fmt: skip
    await call_tool(runtime, "report", worker, status="done", summary="No: vectors are built in.")
    moves = runtime.task_actions.split_preview(made["task_id"])["moves"]["messages"]
    assert [m["text"] for m in moves] == ["Does Qwen need a weekly rerun?",
                                          "No: vectors are built in."]  # fmt: skip


def test_a_short_title_in_chinese_says_what_it_delivers():
    from chiefofstaff.task_actions import deliverable_title

    # Bug bash 4 (R-s2): three-character Chinese titles were refused.
    for good in ("修复登录日期", "改日期", "登录页"):
        assert deliverable_title(good) == good
    for bad in ("111", "修", "哈哈", "Fix it"):
        with pytest.raises(ValueError, match=r"what it delivers|what it is about"):
            deliverable_title(bad)


async def test_files_in_a_workers_own_folder_are_artifacts_and_a_name_said_again_replaces(
    tmp_path, git_repo
):
    """Bug bash: mockups a worker made in its workspace (beside its checkout) and declared were
    dropped; an artifact declared again under another link stayed twice."""
    from chiefofstaff.models import Settings

    harness = Harness(tmp_path / "data", Settings(projects=[str(git_repo)]))
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Mockups", project=str(git_repo), isolate=True)
    row = harness.store.session(made["session_id"])
    scratch = runtime.workspaces.workspace(row) / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "mock-a.html").write_text("<p>a</p>")
    (scratch / "job.sh").write_text("run")
    (scratch / "done.txt").write_text("done")
    runtime.task_actions.declare_artifacts(made["task_id"], [
        {"url": str(scratch / "mock-a.html"), "name": "Mockup A", "status": "draft"},
        {"url": str(scratch / "job.sh"), "name": "Nightly export job", "status": "running"},
    ])  # fmt: skip
    runtime.task_actions.declare_artifacts(made["task_id"], [
        {"url": str(scratch / "done.txt"), "name": "Nightly export job", "status": "done"},
    ])  # fmt: skip
    found = runtime.task_actions.view(runtime.tasks.get(made["task_id"]))["artifacts"]
    assert [(item["name"], item["status"]) for item in found] == [
        ("Mockup A", "draft"), ("Nightly export job", "done"),
    ]  # fmt: skip
    assert found[0]["url"].startswith("file://") and found[0]["path"].endswith("mock-a.html")


async def test_a_worker_says_what_its_task_made_and_where_each_stands(harness):
    runtime = await harness.connect()
    worker = (await spawn(runtime, harness.router_id, "Run the ICP flow"))["session_id"]
    task = runtime.tasks.current(worker)
    flow = "https://flyte.example.com/console/projects/p/domains/d/executions/abc123"
    doc = "https://docs.google.com/document/d/abc/edit"
    await call_tool(runtime, "report", worker, status="progress", summary="Started the run.",
                    artifacts=[{"url": flow, "name": "ICP flow, full run", "status": "running"},
                               {"url": "https://github.com/acme/app/pull/7", "name": "PR",
                                "status": "open"},
                               {"url": "not a link", "name": "x", "status": "y"}])  # fmt: skip
    await call_tool(runtime, "report", worker, status="done", summary="Ran it; results in the doc.",
                    artifacts=[{"url": doc, "name": "ICP results", "status": "final"},
                               {"url": flow, "name": "ICP flow, full run",
                                "status": "succeeded"}])  # fmt: skip
    found = runtime.task_actions.view(runtime.tasks.get(task["id"]))["artifacts"]
    assert [(item["url"], item["name"], item["status"]) for item in found] == [
        (doc, "ICP results", "final"),
        (flow, "ICP flow, full run", "succeeded"),
    ], "kept by link, the latest word on each; PRs come from GitHub; not a link: dropped"


async def test_a_cancelled_task_takes_its_waiting_drafts_with_it(harness):
    """Bug bash 4 (D6): its reply stayed under Needs you after its task was cancelled."""
    runtime = await harness.connect()
    bob = await spawn(runtime, harness.router_id, "Reply to Bob about currencies")
    other = await spawn(runtime, harness.router_id, "Reply to Carol", why_new="separate")

    def reply(made, to):
        target = {"to": to, "where": "email", "link": "", "task_id": made["task_id"]}
        return harness.store.create_draft(made["session_id"], "reply", target, f"Hi {to}")

    gone, kept = reply(bob, "Bob"), reply(other, "Carol")
    await runtime.task_actions.cancel(bob["task_id"], "Answered him myself")
    withdrawn = harness.store.draft(gone["id"])
    assert withdrawn["status"] == "rejected" and withdrawn["outcome"].startswith("Withdrawn")
    assert harness.store.draft(kept["id"])["status"] == "pending", "another task's stays"


async def test_cancelling_work_that_had_finished_keeps_its_result_and_says_so(harness):
    """Bug bash 4 (D-s3): the Router cancelled a research task after its report: Home said
    "Cancelled: <the whole report>", and the Router never said it had been done."""
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Compare Python CLI frameworks")
    report = "## Comparison\n\n| Framework | Stars |\n|---|---|\n| click | 16k |"
    await call_tool(runtime, "report", made["session_id"], status="done", summary=report)
    result = await call_tool(runtime, "cancel_task", harness.router_id, task_id=made["task_id"],
                             reason="Not needed any more")  # fmt: skip
    assert "had finished already" in result.text_result_for_llm
    # One word for it everywhere (bug bash 6, N9): set aside, not accepted.
    assert "set aside, not accepted" in result.text_result_for_llm
    assert task(harness, made["task_id"])["progress"].endswith("set aside, not accepted.")
    found = task(harness, made["task_id"])
    assert found["status"] == "done" and found["result"] == report
    assert found["progress"].startswith("Cancelled by the Router: Not needed any more. It had")
    assert runtime.task_actions.view(found)["set_aside"], "done, but never accepted"


async def test_cancelling_a_finished_reply_task_stops_following_its_thread(harness):
    """Bug bash 5 (L8, W8): cancelled after it finished, its reply withdrawn, it still showed
    as "Delivered; still following a Slack thread", and as Done like an accepted result."""
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Answer Alice in her thread")
    worker, thread = made["session_id"], "slack:C0DEPLOYS:1712345600.000100"
    harness.store.execute("UPDATE sessions SET slack=1 WHERE id=?", (worker,))  # Reads Slack.
    other = runtime.tasks.create(worker, "Watch the deploy thread", "x", status="running")
    runtime.follow(worker, [thread], task_id=made["task_id"])
    runtime.follow(worker, ["slack:C0OTHER01:1712345600.000200"], task_id=made["task_id"])
    runtime.follow(worker, ["slack:C0OTHER01:1712345600.000200"], task_id=other["id"])
    await call_tool(runtime, "report", worker, status="done", task_id=made["task_id"],
                    summary="Drafted the answer to Alice.")  # fmt: skip
    # Its result landed as the owner cancelled (bug bash 5, A2): kept for review, said once.
    with pytest.raises(ValueError, match="finished just now"):
        await runtime.task_actions.cancel(made["task_id"], "Alice no longer needs it")
    assert task(harness, made["task_id"])["status"] == "review"
    await runtime.task_actions.cancel(made["task_id"], "Alice no longer needs it")
    found = task(harness, made["task_id"])
    assert found["status"] == "done"
    assert found["progress"].startswith("Cancelled by you: Alice no longer needs it. It had")
    assert runtime.task_actions.view(found)["set_aside"]
    assert thread not in harness.store.follows(worker), "followed for it only: no longer"
    assert harness.store.follow_tasks(worker, "slack:C0OTHER01:1712345600.000200") == [
        other["id"]
    ], "another task still follows that one"
    # Asked more about it after all: no longer set aside.
    await runtime.task_actions.follow_up(found["id"], "Actually, send it after all.")
    assert not harness.store.get(f"setaside:{made['task_id']}")


async def test_more_on_a_reported_result_is_reported_whole_not_as_an_addendum(harness):
    """Bug bash 4 (D-s1): asked to add how RapidFuzz handles Chinese "and keep the comparison",
    the worker reported only the addendum, which became the task's whole result."""
    runtime = await harness.connect()
    made = await spawn(runtime, harness.router_id, "Compare fuzzy matching libraries")
    worker = made["session_id"]
    first = (
        "**Use RapidFuzz 3.14.6.** MIT licence, C++ speed; thefuzz 0.22.1 is GPL. Same API: "
        "`process.extract`, `fuzz.ratio`, `token_set_ratio`, `WRatio`; needs Python 3.10."
    )
    await call_tool(runtime, "report", worker, status="done", summary=first)
    await call_tool(runtime, "message_session", harness.router_id, session_id=worker,
                    task_id=made["task_id"],
                    text="Add how RapidFuzz handles Chinese; keep the comparison.")  # fmt: skip
    assert "replaces its result" in harness.session(worker).sent[-1]
    addendum = "## Chinese text\nSegment with `jieba` first: without spaces ratio is 80."
    refused = await call_tool(runtime, "report", worker, status="done", summary=addendum)
    assert refused.result_type == "failure"
    assert "leaves out most of the earlier one" in refused.text_result_for_llm
    whole = f"{first}\n\n{addendum}"
    await call_tool(runtime, "report", worker, status="done", summary=whole)
    assert task(harness, made["task_id"])["result"] == whole


def test_an_unknown_status_or_need_is_refused(tmp_path):
    tasks = TaskBook(Store(tmp_path / "data"))
    with pytest.raises(ValueError, match="Invalid task status"):
        tasks.create("w1", "Fix it", "", status="paused")
    with pytest.raises(ValueError, match="Invalid dependency need"):
        tasks.create("w1", "Fix it", "", needs="anything")
    made = tasks.create("w1", "Fix it", "")
    with pytest.raises(ValueError, match="Invalid task status"):
        tasks.move(made["id"], "paused")
    assert tasks.get(made["id"])["status"] == "queued"


# The list of tasks every view reads (TaskBook.listed), as v0.1.76 found it: by a pass over every
# task (an OR of what to show) and over every key of the store (LIKE 'news:%'…), its answers the
# reference for what the list shows now.
V0176_SHOWN = """SELECT * FROM tasks WHERE (status IN ('queued','running','waiting','review')
    OR (ended_at IS NOT NULL AND ended_at>=?)
    OR (status='failed' AND ended_at>=?)
    OR 'news:' || id IN (SELECT key FROM kv WHERE key LIKE 'news:%')
    OR 'keptover:' || id IN (SELECT key FROM kv WHERE key LIKE 'keptover:%' AND value>=?))
    AND NOT (status='done' AND result=?) AND session_id NOT IN ({helpers})
    ORDER BY created_at"""
V0176_FOLLOWED = """SELECT * FROM tasks WHERE status='done' AND (ended_at IS NULL OR ended_at<?)
    AND result!=? AND session_id NOT IN ({helpers})
    AND session_id IN (SELECT id FROM sessions WHERE closed_at IS NULL)
    AND (session_id IN (SELECT session_id FROM subscriptions)
        OR 'artifacts:' || id IN (SELECT key FROM kv WHERE key LIKE 'artifacts:%'))
    ORDER BY created_at"""


def listed_as_in_0176(book: TaskBook, include_ended_since: str = "") -> list[dict]:
    from chiefofstaff.store import HELPERS, hours_ago, now
    from chiefofstaff.tasks import ADOPTED, FAILED_KEPT_HOURS

    since = include_ended_since or now()
    failed = min(since, hours_ago(FAILED_KEPT_HOURS)) if include_ended_since else since
    found = book.store.all(V0176_SHOWN.format(helpers=HELPERS), (since, failed, since, ADOPTED))
    older = book.store.all(V0176_FOLLOWED.format(helpers=HELPERS), (since, ADOPTED))
    known = {task["id"] for task in found}
    kept = [task for task in older if task["id"] not in known and book.monitored(task)]
    return sorted([*found, *kept], key=lambda task: task["created_at"]) if kept else found


def stamp(days_ago: float) -> str:
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()


def a_history(store: Store, seed: int, tasks: int = 300) -> list[str]:
    """Tasks of every status, ended or not, over 40 days (each made at a time of its own), on
    workers open, closed and Chief of Staff's own; marks of news, of work kept over, of
    artifacts, some for no task; follows. Its sessions' ids."""
    import random

    from chiefofstaff.tasks import ADOPTED, STATUSES

    rnd = random.Random(seed)  # noqa: S311  (a fixed sample, not a secret)
    sessions = [f"s{seed}-{n}" for n in range(12)]
    for number, session in enumerate(sessions):
        store.create_session(session, "worker", f"Worker {number}", "idle")
        if number % 4 == 1:
            store.execute("UPDATE sessions SET closed_at=? WHERE id=?", (stamp(1), session))
    store.set(f"learner:{sessions[0]}", "1")
    store.set(f"checker:{sessions[1]}", "1")
    made = sorted(rnd.sample(range(40 * 24 * 3600), tasks), reverse=True)
    rows = []
    for number, seconds in enumerate(made):
        status = rnd.choice(STATUSES)
        ended = None if rnd.random() < 0.3 else stamp(rnd.uniform(0, 40))
        result = ADOPTED if status == "done" and rnd.random() < 0.1 else f"Result {number}"
        rows.append((f"t{seed:03x}{number:04x}", rnd.choice(sessions), f"Task {number}", status,
                     result, stamp(seconds / 86400), stamp(seconds / 86400), ended))  # fmt: skip
    with store.db:
        store.db.executemany(
            "INSERT INTO tasks(id, session_id, title, status, result, created_at, updated_at, "
            "ended_at) VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
    ids = [row[0] for row in rows] + ["t9999999"]
    for task_id in rnd.sample(ids, 40):
        store.set(f"news:{task_id}", "{}")
    for task_id in rnd.sample(ids, 40):
        store.set(f"keptover:{task_id}", stamp(rnd.uniform(0, 20)))
    for task_id in rnd.sample(ids, 40):
        store.set(f"artifacts:{task_id}", "[]")
    for session in rnd.sample(sessions, 5):
        store.follow(f"slack:C0{seed}:1700000000.0001", session)
    return sessions


@pytest.mark.parametrize("seed", range(12))
def test_the_list_of_tasks_shows_what_it_did(tmp_path, seed):
    """Whatever finds them, the list of tasks every view reads shows what v0.1.76's did, in the
    same order: those open or to review, those ended since a view's time (failed ones for a
    week), those with news, those kept over, and accepted ones still followed up; never Chief of
    Staff's own, nor the placeholder of a session adopted."""
    book = TaskBook(Store(tmp_path / "data"))
    a_history(book.store, seed)
    book.monitored = lambda task: int(task["id"][-1], 16) % 3 != 0
    for since in ("", stamp(1 / 24), stamp(3), stamp(10), stamp(50)):
        now = book.listed(include_ended_since=since)
        assert now == listed_as_in_0176(book, since), since
        assert now or since == "", since


def test_the_list_of_tasks_reads_what_it_shows_however_long_the_history(tmp_path):
    """0.1.76's finding: the list of tasks every view reads (Home's state, the Router's handover,
    Teams, the daily summary...) read every task and every key of the store, so each of those
    reads grew with the history: 10 ms at 20,000 tasks, 40 ms at 80,000, on this machine. It
    reads what it shows (and, for what an open worker still follows up, that worker's tasks):
    with twenty times the history (closed workers, Chief of Staff's own helpers among them, their
    tasks and those of open workers that follow nothing, their PRs kept over long ago, the keys
    of the store), the same steps of SQLite, give or take an index a level deeper, and the same
    tasks. (A task's artifacts, once declared, stay: each is one key's read.)"""
    from test_teams_perf import steps

    from chiefofstaff.tasks import ADOPTED, HELPER_KINDS

    book = TaskBook(Store(tmp_path / "data"))
    store = book.store
    sessions = a_history(store, 1, tasks=400)
    book.monitored = lambda task: True
    followed = {row["session_id"] for row in store.all("SELECT session_id FROM subscriptions")}
    closed = {row["id"] for row in store.all("SELECT id FROM sessions WHERE closed_at IS NOT NULL")}
    quiet = [session for session in sessions if session not in closed | followed]
    views = ("", stamp(3), stamp(10))

    def read() -> tuple[list[list[str]], list[int]]:
        shown = [[task["id"] for task in book.listed(include_ended_since=v)] for v in views]
        return shown, [steps(store, lambda v=v: book.listed(include_ended_since=v)) for v in views]

    shown, before = read()
    old = stamp(60)
    gone = [f"zs{n:06x}" for n in range(4000)]
    homes = gone + quiet * 400
    with store.db:
        store.db.executemany(
            "INSERT INTO sessions(id, role, title, status, created_at, updated_at, closed_at) "
            "VALUES (?,?,?,?,?,?,?)",
            [(session, "worker", "Old", "idle", old, old, old) for session in gone],
        )
        store.db.executemany(
            "INSERT INTO tasks(id, session_id, title, status, result, created_at, updated_at, "
            "ended_at) VALUES (?,?,?,?,?,?,?,?)",
            [(f"tz{n:07x}", homes[n % len(homes)], "Old", ("done", "cancelled", "failed")[n % 3],
              ADOPTED if n % 9 == 0 else "Done", old, old, old) for n in range(8000)],
        )  # fmt: skip
        store.db.executemany(
            "INSERT INTO kv(key, value) VALUES (?,?)",
            [(f"{kind}:tz{n:07x}", old)
             for n in range(8000) for kind in ("keptover", "read", "req")]
            + [(f"{HELPER_KINDS[n % len(HELPER_KINDS)]}:{session}", "1")
               for n, session in enumerate(gone[::2])],
        )  # fmt: skip
    after_shown, after = read()
    assert after_shown == shown
    for view, was, now in zip(views, before, after, strict=True):
        assert now <= 2 * was + 2_000, (view or "now", was, now)
