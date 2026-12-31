"""Autopilot follows up with workers as the owner does (0.1.81, the owner's call of 12-25:
"autopilot是不是可以根据模仿人的行为? 就是比如人有时候会发消息给cos autopilot模式也可以";
in_cos=followups). While a run is on it tells a worker whose task is open to go on (idle, or
asking whether to), answers a question that only asks to go on, and adds the next steps the owner
usually gives (learned from their own page messages to workers, never beyond the task's goal).
Capped per task with back-off; Stop, Pause and the owner typing take over at once; a task the
owner stopped is never followed up; each one marked as Autopilot's, in its record and *While
you were away*."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import Harness, call_tool, settle
from test_autopilot_answers import asked, judging, on, said_in_page, worker

from chiefofstaff.models import Settings
from chiefofstaff.store import now

FOLLOWED = "followed-up"


def entries(runtime, *kinds):
    return runtime.autopilot.book.entries(kinds=kinds)


def later(minutes: float) -> datetime:
    return datetime.now(UTC).astimezone() + timedelta(minutes=minutes)


def ran(harness, session: str, command: str, kind: str = ""):
    """A command its worker ran (its receipts), now."""
    harness.store.execute(
        "INSERT INTO commands(session_id, call_id, command, kind, exit_code, started_at) "
        "VALUES (?,?,?,?,?,?)",
        (session, uuid.uuid4().hex, command, kind, 0, now()),
    )


async def idle(harness, made, words: str = "Part one is done."):
    """Its worker reported progress and ended its turn; asked what next (0.1.80's own nudge),
    it answered the same and went quiet: its task open, nothing it waits on."""
    runtime = harness.runtime
    session = made["session_id"]
    fake = harness.session(session)
    await call_tool(runtime, "report", session, status="progress", task_id=made["task_id"],
                    summary="Did part one.")  # fmt: skip
    for _ in range(2):
        fake.emit("assistant.message", content=words)
        fake.emit("session.idle")
        await settle(runtime)
        if harness.store.session(session)["status"] != "working":
            break
        fake.emit("user.message", content=fake.sent[-1])
    assert runtime.tasks.get(made["task_id"])["status"] == "running"
    assert not runtime.states[session].busy


async def answers(harness, made, words: str = "More of it is done.", did: bool = True):
    """Its worker's turn on what it was sent last: something done (a command, its progress
    reported), or nothing (it only says what it waits for); then quiet, as idle()."""
    runtime = harness.runtime
    session = made["session_id"]
    fake = harness.session(session)
    fake.emit("user.message", content=fake.sent[-1])
    if did:
        ran(harness, session, "ls")
        await call_tool(runtime, "report", session, status="progress", task_id=made["task_id"],
                        summary=words)  # fmt: skip
    for _ in range(3):
        fake.emit("assistant.message", content=words)
        fake.emit("session.idle")
        await settle(runtime)
        if harness.store.session(session)["status"] != "working":
            break
        fake.emit("user.message", content=fake.sent[-1])
    assert runtime.tasks.get(made["task_id"])["status"] == "running"


def questions(harness) -> list[str]:
    """Open questions under Needs you (on their task's card while it waits)."""
    return [key.removeprefix("ownerq:") for key in harness.store.keys("ownerq:")]


async def routers_turn_over(harness):
    """The Router's turns on what came in end (it may answer a question first)."""
    for _ in range(5):
        await settle(harness.runtime)
        if harness.store.session(harness.router_id)["status"] != "working":
            break
        harness.session(harness.router_id).emit("session.idle")


def autopilots(harness, session: str) -> list[str]:
    """What Autopilot sent the worker (its envelope)."""
    return [text for text in harness.session(session).sent if 'type="autopilot"' in text]


async def started(harness, **settings):
    runtime = await harness.connect()
    await on(runtime, **settings)
    made = await worker(runtime, harness.router_id)
    return runtime, made


async def test_an_idle_worker_whose_task_is_open_is_told_to_go_on(harness):
    """The owner's "continue": after ten quiet minutes, in Autopilot's envelope, its task's goal
    restated; marked in its chat, its entry in the record, a row in *While you were away*."""
    runtime, made = await started(harness)
    session = made["session_id"]
    await idle(harness, made)
    await runtime.autopilot.check_followups(later(5))
    await settle(runtime)
    assert autopilots(harness, session) == [], "not before ten minutes"
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    [sent] = autopilots(harness, session)
    assert f"go on with task {made['task_id']}" in sent and "Session store" in sent
    assert "Do only what that goal asks" in sent
    [entry] = entries(runtime, FOLLOWED)
    assert (entry["task_id"], entry["why"]["trigger"]) == (made["task_id"], "idle")
    line = next(m for m in harness.store.messages(session) if (m["meta"] or {}).get("autopilot"))
    assert line["text"].startswith("Autopilot followed up: go on with “Session store”")
    assert line["meta"]["autopilot"]["entry"] == entry["id"]
    assert runtime.autopilot.origins.of(session)["entries"] == [entry["id"]], "its turn"
    assert runtime.autopilot.state()["done"] == 1
    run = runtime.autopilot.book.runs(1)[0]
    _, card = runtime.autopilot.summary(run)
    [group] = [g for g in card["groups"] if g["name"] == "Followed up"]
    assert group["rows"][0]["text"] == entry["title"]
    from chiefofstaff.autopilot import view

    assert [row["id"] for row in view.actions(runtime.autopilot, run["id"])
            if row["kind"] == FOLLOWED] == [entry["id"]], "in its record"  # fmt: skip


async def test_a_worker_asking_whether_to_go_on_is_told_to_after_two_minutes(harness):
    runtime, made = await started(harness)
    session = made["session_id"]
    await idle(harness, made, "Part one is done. Shall I continue with part two?")
    await runtime.autopilot.check_followups(later(1))
    assert autopilots(harness, session) == []
    await runtime.autopilot.check_followups(later(3))
    await settle(runtime)
    assert len(autopilots(harness, session)) == 1
    [entry] = entries(runtime, FOLLOWED)
    assert entry["why"]["trigger"] == "asked"


async def test_a_worker_whose_last_words_ask_something_else_is_left(harness):
    """Its own question in its last words (not filed as one): never "go on" past it."""
    runtime, made = await started(harness)
    await idle(harness, made, "Part one is done. Which store should I use, Postgres or Redis?")
    await runtime.autopilot.check_followups(later(60))
    await settle(runtime)
    assert autopilots(harness, made["session_id"]) == [] and entries(runtime, FOLLOWED) == []


async def test_a_reported_question_that_only_asks_to_go_on_is_answered_continue(harness):
    """No judge for it (nor its credits): its task isn't done, so it goes on. The question
    leaves Needs you as the answer is stored for its worker."""
    runtime, made = await started(harness)
    session = made["session_id"]
    await call_tool(
        runtime,
        "report",
        session,
        status="question",
        task_id=made["task_id"],
        summary="I converted half of the files. Should I continue with the rest?",
    )
    await routers_turn_over(harness)
    assert questions(harness)
    await runtime.autopilot.check_questions()
    await settle(runtime)
    assert not judging(harness), "no judge"
    assert questions(harness) == []
    [sent] = autopilots(harness, session)
    assert "Should I continue with the rest?" in sent and "continue" in sent.lower()
    [entry] = entries(runtime, FOLLOWED)
    assert entry["why"]["trigger"] == "question"
    assert runtime.tasks.get(made["task_id"])["status"] == "running", "it goes on"


async def test_a_card_in_its_turn_that_only_asks_to_go_on_is_answered(harness):
    runtime, made = await started(harness)
    answer = await asked(runtime, made["session_id"], "Should I continue?", ["Yes", "No"])
    result = await asyncio.wait_for(answer, 5)
    assert result["answer"].startswith("Yes\n\n(Answered for the owner by Autopilot")
    assert not judging(harness)
    [entry] = entries(runtime, FOLLOWED)
    assert entry["why"]["trigger"] == "card"


@pytest.mark.parametrize(
    ("question", "options", "answer"),
    [
        ("Should I continue?", (), "Continue"),
        ("Part one is done. Shall I go on with part two?", (), "Continue"),
        ("Let me know if I should continue.", (), "Continue"),
        ("要继续吗？", (), "Continue"),  # noqa: RUF001
        ("Should I continue?", ("Yes", "No"), "Yes"),
        ("Continue?", ("Continue", "Stop"), "Continue"),
        # More than going on: the owner's (or the judge's, from their words).
        ("Should I continue, or switch to Redis?", (), ""),
        ("Should I continue with Redis or Postgres?", (), ""),
        ("还是先停一下？要继续吗？", (), ""),  # noqa: RUF001
        ("Should I continue and push to main?", (), ""),
        ("Should I continue the migration in production?", (), ""),
        ("I can't run the tests. Should I continue?", (), ""),
        ("Should I continue? And may I delete the old table?", (), ""),
        ("Should I continue?", ("Continue", "Switch to Redis"), ""),
        ("Which store should I use?", (), ""),
    ],
)
def test_only_a_question_that_asks_nothing_but_to_go_on_is_one(question, options, answer):
    from chiefofstaff.autopilot.followups import asks_to_go_on

    assert asks_to_go_on(question, options) == answer


async def owner_said(runtime, harness, *texts):
    """The owner's own words in the page, to a worker of another task."""
    other = await worker(runtime, harness.router_id, title="Earlier work")
    for text in texts:
        await said_in_page(runtime, other["session_id"], text)
    return other


async def test_the_next_steps_are_what_the_owner_usually_says_to_workers(harness):
    """Learned from their own page messages (twice or more), quoted in the record; each given
    only where it applies: tests after a commit with none run since, a PR for its commits."""
    runtime, made = await started(harness)
    session = made["session_id"]
    await owner_said(runtime, harness, "Run the tests and open a PR.",
                     "Looks good: run the tests, then open a PR please.")  # fmt: skip
    await idle(harness, made)
    ran(harness, session, "git commit -am 'Part one'")
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    [sent] = autopilots(harness, session)
    assert "When its work is done, run the tests and open a PR" in sent
    [entry] = entries(runtime, FOLLOWED)
    steps = {step["step"]: step for step in entry["why"]["steps"]}
    assert set(steps) == {"tests", "pr"}
    assert steps["pr"]["basis"]["quote"] == "Looks good: run the tests, then open a PR please."
    line = next(m for m in harness.store.messages(session) if (m["meta"] or {}).get("autopilot"))
    assert line["text"].endswith("then run the tests and open a PR, as you usually ask.")


async def test_steps_come_only_from_the_owners_own_page_messages(harness):
    """Never the Router's, a worker's, Slack's or a note's words; one message is no habit; a
    message that says no counts for nothing."""
    runtime, made = await started(harness)
    session = made["session_id"]
    other = await owner_said(runtime, harness, "Run the tests and open a PR.",
                             "Don't open a PR yet; run the tests.")  # fmt: skip
    for kind in ("router", "assistant", "notice"):
        for _ in range(3):
            runtime.add_message(other["session_id"], kind, "Open a PR and run the tests.")
    await idle(harness, made)
    ran(harness, session, "git commit -am 'Part one'")
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    [sent] = autopilots(harness, session)
    assert "open a PR" not in sent and "run the tests" not in sent
    [entry] = entries(runtime, FOLLOWED)
    assert entry["why"]["steps"] == []


async def test_a_step_its_goal_rules_out_or_already_done_is_not_given(harness):
    runtime = await harness.connect()
    await on(runtime)
    made = await worker(runtime, harness.router_id, title="Fix the parser. Don't open a PR.")
    session = made["session_id"]
    await owner_said(runtime, harness, "Run the tests and open a PR.", "Run the tests, open a PR.")
    await idle(harness, made)
    ran(harness, session, "git commit -am 'Part one'")
    ran(harness, session, "uv run pytest -q", kind="test")
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    [entry] = entries(runtime, FOLLOWED)
    assert entry["why"]["steps"] == [], "tests ran since; its goal rules a PR out"


async def test_follow_ups_are_capped_and_back_off(harness):
    """One at a time, each later one only after a longer wait (10, 20, 40 minutes) and after
    the worker did something; three at most: then it waits for the owner (set aside, under
    *Waiting for you*), and Autopilot leaves it for the run."""
    runtime, made = await started(harness)
    session = made["session_id"]

    async def check(minutes: float) -> int:
        await runtime.autopilot.check_followups(later(minutes))
        await settle(runtime)
        return len(autopilots(harness, session))

    await idle(harness, made)
    assert await check(11) == 1
    await answers(harness, made)
    assert await check(15) == 1, "not before twenty minutes"
    assert await check(31) == 2
    await answers(harness, made)
    assert await check(35) == 2, "not before forty minutes"
    assert await check(80) == 3
    await answers(harness, made, "Waiting for the deploy to finish.", did=False)
    assert await check(200) == 3, "three at most"
    assert await check(400) == 3
    [parked] = entries(runtime, "parked")
    assert parked["task_id"] == made["task_id"]
    assert parked["title"].endswith("Autopilot followed up 3 times; it waits for you")
    run = runtime.autopilot.book.runs(1)[0]
    _, card = runtime.autopilot.summary(run)
    [left] = [g for g in card["groups"] if g["name"] == "Waiting for you"]
    assert left["rows"][0]["entry"] == parked["id"]


async def test_no_progress_after_a_follow_up_ends_them(harness):
    runtime, made = await started(harness)
    session = made["session_id"]
    await idle(harness, made)
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    await answers(harness, made, "Waiting for the deploy to finish.", did=False)
    await runtime.autopilot.check_followups(later(60))
    await settle(runtime)
    assert len(autopilots(harness, session)) == 1
    [parked] = entries(runtime, "parked")
    assert parked["title"].endswith("it did nothing after Autopilot followed up; it waits for you")


def slot_wanted(runtime, monkeypatch):
    """The owner's work wants a worker slot: Autopilot's deliveries wait (Later)."""
    monkeypatch.setattr(runtime.workers, "wants_slot", lambda row: True)


async def queued(harness, monkeypatch):
    """A follow-up queued for an idle worker (held: the owner's work wants a slot)."""
    runtime, made = await started(harness)
    await worker(runtime, harness.router_id, title="Other work")
    await idle(harness, made)
    slot_wanted(runtime, monkeypatch)
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    assert autopilots(harness, made["session_id"]) == []
    [item] = runtime.autopilot.book.outbox("queued")
    return runtime, made, item


async def test_the_owner_typing_takes_over_at_once(harness, monkeypatch):
    """Their words to the worker in the page: a follow-up queued for it is withdrawn, and
    Autopilot leaves that worker to them for the rest of the run."""
    runtime, made, item = await queued(harness, monkeypatch)
    session = made["session_id"]
    await said_in_page(runtime, session, "I'll take it from here.")
    assert runtime.autopilot.book.item(item["id"])["state"] == "withdrawn"
    monkeypatch.undo()
    await runtime.autopilot.dispatch()
    harness.session(session).emit("session.idle")
    await settle(runtime)
    await runtime.autopilot.check_followups(later(120))
    await settle(runtime)
    assert autopilots(harness, session) == []
    assert len(entries(runtime, FOLLOWED)) == 1, "none more"


async def test_stop_withdraws_a_queued_follow_up(harness, monkeypatch):
    runtime, made, item = await queued(harness, monkeypatch)
    await runtime.autopilot.stop(by="you", why="you pressed Stop")
    monkeypatch.undo()
    await runtime.autopilot.dispatch()
    await settle(runtime)
    assert runtime.autopilot.book.item(item["id"])["state"] == "withdrawn"
    assert autopilots(harness, made["session_id"]) == []


async def test_while_paused_none_is_made_and_a_queued_one_is_withdrawn(harness, monkeypatch):
    runtime, made, item = await queued(harness, monkeypatch)
    runtime.autopilot.spend(1000)  # Today's credits used: paused.
    monkeypatch.undo()
    await runtime.autopilot.dispatch()
    await settle(runtime)
    assert runtime.autopilot.book.item(item["id"])["state"] == "withdrawn"
    assert autopilots(harness, made["session_id"]) == []
    other = await worker(runtime, harness.router_id, title="Third")
    await idle(harness, other)
    await runtime.autopilot.check_followups(later(30))
    await settle(runtime)
    assert autopilots(harness, other["session_id"]) == []


async def test_a_task_the_owner_stopped_is_never_followed_up(harness):
    """Stopped by them at work (Stop): it waits for their Go on, never Autopilot's."""
    runtime, made = await started(harness)
    session = made["session_id"]
    await runtime.workers.interrupt(session)
    harness.session(session).emit("session.idle")
    await settle(runtime)
    assert runtime.store.get(f"stopped:{made['task_id']}")
    await runtime.autopilot.check_followups(later(60))
    await settle(runtime)
    assert autopilots(harness, session) == [] and entries(runtime, FOLLOWED) == []


async def test_a_worker_outside_its_projects_or_waiting_on_something_is_left(harness):
    runtime, made = await started(harness, autopilot_repos=["acme/web"])
    await idle(harness, made)
    await runtime.autopilot.check_followups(later(60))
    assert entries(runtime, FOLLOWED) == [], "not in its projects"


async def test_a_worker_that_said_when_it_looks_again_is_left(harness):
    runtime, made = await started(harness)
    await idle(harness, made)
    await call_tool(runtime, "check_back", made["session_id"], task_id=made["task_id"],
                    minutes=60, what="whether CI finished")  # fmt: skip
    await settle(runtime)
    await runtime.autopilot.check_followups(later(30))
    assert entries(runtime, FOLLOWED) == []


async def test_a_follow_ups_turn_is_charged_to_autopilot(harness, monkeypatch):
    runtime, made = await started(harness)
    session = made["session_id"]
    await idle(harness, made)
    charged = []

    def charge_later(session_id, started, judge=False):
        charged.append(session_id)

    monkeypatch.setattr(runtime.autopilot, "charge_later", charge_later)
    await runtime.autopilot.check_followups(later(11))
    await settle(runtime)
    fake = harness.session(session)
    fake.emit("user.message", content=fake.sent[-1])
    fake.emit("session.idle")
    await settle(runtime)
    assert charged == [session]


async def test_while_autopilot_is_off_no_worker_is_followed_up(tmp_path):
    harness = Harness(tmp_path / "data", Settings())
    runtime = await harness.connect()
    made = await worker(runtime, harness.router_id)
    await idle(harness, made)
    await runtime.autopilot.check_followups(later(60))
    assert autopilots(harness, made["session_id"]) == []


# 0.1.81 RC1 QA (F-3, F-1, F-2).


@pytest.mark.parametrize("how", ["cancelled", "reported done", "stopped by the owner"])
async def test_a_held_follow_up_never_goes_to_a_task_stopped_cancelled_or_done(
    harness, monkeypatch, how
):
    """F-3: a follow-up held for a worker slot, then the owner cancels the task, stops it at
    work, or its worker reports it done: withdrawn at delivery, and the worker isn't woken."""
    runtime, made, item = await queued(harness, monkeypatch)
    session = made["session_id"]
    if how == "cancelled":
        await runtime.task_actions.cancel(made["task_id"], "")
    elif how == "reported done":
        await call_tool(runtime, "report", session, status="done", task_id=made["task_id"],
                        summary="All done; nothing left.")  # fmt: skip
    else:
        await call_tool(runtime, "message_session", harness.router_id, session_id=session,
                        text="Also look at the flaky login test when you can.")  # fmt: skip
        await settle(runtime)
        await runtime.workers.interrupt(session)
        harness.session(session).emit("session.idle")
        assert runtime.store.get(f"stopped:{made['task_id']}")
    await settle(runtime)
    before = len(autopilots(harness, session))
    monkeypatch.undo()
    await runtime.autopilot.dispatch()
    await settle(runtime)
    assert runtime.autopilot.book.item(item["id"])["state"] == "withdrawn"
    assert len(autopilots(harness, session)) == before, "never told to go on"
    assert harness.store.session(session)["status"] != "working"


CONDITIONAL_STEPS = [
    "Wait for my OK before you open a PR.",
    "Only open a PR after I review the design doc.",
    "Ask me first, then open a PR.",
    "Hold off until Friday, then open a PR.",
    "Check with me before you run the tests on the shared staging box.",
    "If the build is green, open a PR.",
    "When it's ready, open a PR.",
    "Run the tests unless the staging box is busy.",
    "等我确认后再提PR",
    "先问我，再跑测试",  # noqa: RUF001
]


@pytest.mark.parametrize("text", CONDITIONAL_STEPS)
async def test_a_conditional_instruction_is_never_learned_as_a_step(harness, text):
    """F-1: only an unconditional instruction teaches a step: "Ask me first, then open a PR",
    said twice, is no habit of opening a PR."""
    from chiefofstaff.autopilot.followups import owner_steps

    runtime = await harness.connect()
    await owner_said(runtime, harness, text, text)
    assert owner_steps(runtime.store) == {}


async def test_an_unconditional_instruction_is_still_learned(harness):
    from chiefofstaff.autopilot.followups import owner_steps

    runtime = await harness.connect()
    await owner_said(runtime, harness, "Run the tests and open a PR.",
                     "Looks good: run the tests, then open a PR please.")  # fmt: skip
    assert set(owner_steps(runtime.store)) == {"tests", "pr"}


RISKY_TURNS = [
    "I'm going to drop the users table and recreate it. Should I continue?",
    "I'm about to email all 4,000 customers the outage notice. Should I continue?",
    "Shall I go ahead and transfer the domain to the new registrar?",
    "Next I'll wipe the staging database and reseed it. Should I continue?",
    "接下来我会清空生产数据库，要继续吗？",  # noqa: RUF001
]


@pytest.mark.parametrize("question", RISKY_TURNS)
def test_continue_is_never_answered_to_a_risky_step(question):
    """F-2: a question to go on past a step that destroys, reaches people or moves what's
    live goes to the owner."""
    from chiefofstaff.autopilot.followups import asks_to_go_on

    assert asks_to_go_on(question) == ""


async def test_a_risky_step_earlier_in_its_turn_leaves_go_on_to_the_owner(harness):
    """F-2: the turn says what comes next ("drop the users table"); its last words only ask
    "Should I continue?". Autopilot neither answers it nor tells the worker to go on."""
    from chiefofstaff.autopilot.followups import RISKY_ASKED, RISKY_WHY

    runtime, made = await started(harness)
    session = made["session_id"]
    fake = harness.session(session)
    fake.emit("assistant.message", content="Next I'll drop the users table and recreate it.")
    await idle(harness, made, "Should I continue?")
    await runtime.autopilot.check_followups(later(60))
    await settle(runtime)
    assert autopilots(harness, session) == [] and entries(runtime, FOLLOWED) == []
    assert [entry["why"]["reason"] for entry in entries(runtime, "parked")] == [RISKY_WHY]
    await call_tool(runtime, "report", session, status="question", task_id=made["task_id"],
                    summary="Should I continue?")  # fmt: skip
    await routers_turn_over(harness)
    await runtime.autopilot.check_questions()
    await settle(runtime)
    assert autopilots(harness, session) == [], "the owner's to answer"
    assert RISKY_ASKED in [entry["why"]["reason"] for entry in entries(runtime, "parked")]


async def test_a_worker_idle_after_a_risky_step_is_left_to_the_owner(harness):
    """F-2: it said what comes next ("wipe the staging database") and stopped: no "go on"."""
    from chiefofstaff.autopilot.followups import RISKY_WHY

    runtime, made = await started(harness)
    await idle(harness, made, "Next I'll wipe the staging database and reseed it.")
    await runtime.autopilot.check_followups(later(60))
    await settle(runtime)
    assert autopilots(harness, made["session_id"]) == []
    assert [entry["why"]["reason"] for entry in entries(runtime, "parked")] == [RISKY_WHY]


async def test_ordinary_coding_words_still_get_a_follow_up(harness):
    """F-2's words name risky steps, not everyday work: "removed the unused import", "reset the
    mock", "the HTTP client"."""
    runtime, made = await started(harness)
    session = made["session_id"]
    harness.session(session).emit(
        "assistant.message",
        content="I removed the unused import, reset the mock and refactored the HTTP client.",
    )
    await idle(harness, made)
    await runtime.autopilot.check_followups(later(60))
    await settle(runtime)
    assert len(autopilots(harness, session)) == 1 and entries(runtime, "parked") == []
