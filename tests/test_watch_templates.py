"""Ready-made watches (watchtemplates.py): one click adds one, each runs as its template says,
and what they find reaches the owner only, never sent in their name."""

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from conftest import Harness, call_tool, settle
from fastapi.testclient import TestClient

from chiefofstaff import watchtemplates
from chiefofstaff.models import DraftDecision, Settings, Watch
from chiefofstaff.store import Store
from chiefofstaff.web import create_app

TOKEN = "launch-token"
ORIGIN = {"origin": "http://127.0.0.1:8765"}


def ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def notes(harness, template: str) -> list[str]:
    return [
        m["text"]
        for m in harness.store.messages(harness.router_id)
        if m["kind"] == "update" and (m["meta"] or {}).get("watch") == template
    ]


async def spawn(harness, title: str) -> str:
    reply = await call_tool(
        harness.runtime, "spawn_worker", harness.router_id, title=title,
        instructions=title, why_new="test",
    )  # fmt: skip
    return json.loads(reply.text_result_for_llm)["session_id"]


def test_ready_made_watches_are_saved_so_an_earlier_version_keeps_every_watch(tmp_path):
    """0.1.63 refuses a watch with fields it does not know, and so would drop all of them: a
    ready-made watch's own fields are kept beside the watches, which it leaves out alone."""
    store = Store(tmp_path / "data")
    mine = Watch(what="Mail from Acme legal", how="the mail MCP")
    standup = Watch(what="My standup", template="standup", at="09:30")
    store.save_settings(Settings(watches=[mine, standup]))
    saved = json.loads(store.one("SELECT value FROM settings WHERE id=1")["value"])
    assert [sorted(watch) for watch in saved["watches"]] == [["enabled", "how", "what"]] * 2
    assert saved["watch_kinds"] == {"1": {"template": "standup", "waited": 0, "at": "09:30"}}
    store.cached = None
    assert store.settings().watches == [mine, standup]
    # The page reads one the owner wrote as before.
    assert store.settings().model_dump()["watches"][0] == {
        "what": "Mail from Acme legal", "how": "the mail MCP", "enabled": True,
    }  # fmt: skip
    with pytest.raises(ValueError, match="write the repository"):
        Watch(what="Release readiness of owner/name", template="release")


async def test_replies_you_owe_counts_a_message_once_it_waited_and_tells_what_it_brought_already(
    tmp_path,
):
    owed = Watch(what="Slack asks I have not answered", template="replies", waited=4)
    settings = Settings(watches=[owed], watch_after_hours_minutes=0, slack_enabled=True)
    harness = Harness(tmp_path / "data", settings)  # Slack connected (its stand-in token).
    runtime = await harness.connect()
    connector = runtime.connector
    await connector.scan()
    await settle(runtime)
    row = connector.session()
    sent = harness.session(row["id"]).sent[-1]
    window = re.search(r"written between (\S+) and (\S+) \(so waiting 4 hours", sent)
    assert window, sent
    end = datetime.fromisoformat(window.group(2))
    assert abs((datetime.now(UTC) - end).total_seconds() - 4 * 3600) < 120, "4 hours behind"
    assert "How: In Slack" in sent, "the template's way to look"

    def item(key: str, hours: float, text: str) -> dict:
        link = f"https://acme.slack.com/archives/D0ANA/p{key}"
        return {"key": link, "source": "slack", "sender": "Ana", "text": text, "link": link,
                "when": ago(hours), "watch": 1}  # fmt: skip

    young = item("1712345600000100", 1, "lunch?")
    waited = item("1712345700000100", 5, "can you review my PR today?")
    harness.store.add_trigger("slack", "slack:1712345800.000100", "the Slack source had it")
    brought = item("1712345800000100", 6, "is the release out?")
    found = await call_tool(runtime, "report_found", row["id"], items=[young, waited, brought])
    assert found.text_result_for_llm.startswith("1 new item")
    await settle(runtime)
    router = harness.session(harness.router_id).sent[-1]
    assert "can you review my PR today?" in router and "Waiting on the owner for 5 hours" in router
    assert "lunch?" not in router, "not owed yet: a later window has it"
    [note] = notes(harness, "replies")
    assert note.startswith("1 reply you owe, unanswered for 4 hours or more:")
    assert "Ana: “is the release out?” (6 hours)" in note
    assert "is the release out?" not in router, "told to the owner, never to the Router"
    assert not runtime.connector.router_asks(harness.store.messages(harness.router_id)), (
        "a note asks nothing: not told again when the owner is away"
    )
    again = await call_tool(runtime, "report_found", row["id"], items=[waited, brought])
    assert again.text_result_for_llm.startswith("0 new item")
    assert len(notes(harness, "replies")) == 1, "each told once"


async def test_a_report_runs_on_weekdays_at_its_time_and_reaches_the_owner_only(tmp_path):
    standup = Watch(what="My standup", template="standup", at="09:30")
    monday = datetime(2026, 11, 30, 9, 45).astimezone()
    assert watchtemplates.report_due(standup, "", monday)
    assert not watchtemplates.report_due(standup, monday.date().isoformat(), monday), "once a day"
    assert not watchtemplates.report_due(standup, "", monday.replace(hour=9, minute=0))
    assert not watchtemplates.report_due(standup, "", monday - timedelta(days=1)), "a Sunday"
    assert watchtemplates.report_since(0, monday) == monday.timestamp() - 3 * 86400, "Friday's"

    harness = Harness(tmp_path / "data", Settings(watches=[standup]))
    runtime = await harness.connect()
    worker = json.loads(
        (await call_tool(runtime, "spawn_worker", harness.router_id, title="Ship the notes",
                         instructions="Ship the notes", why_new="test")).text_result_for_llm
    )["session_id"]  # fmt: skip
    await call_tool(runtime, "report", worker, status="done", summary="Shipped.")
    connector = runtime.connector
    assert connector.interval() == 0, "a report is not scanned for"
    with pytest.raises(ValueError, match="No watch here scans"):
        await connector.scan()
    await connector.report(standup, by_owner=True)
    await settle(runtime)
    row = connector.session()
    sent = harness.session(row["id"]).sent[-1]
    assert "Report now: the owner's watch “Standup”: My standup" in sent
    assert "- Finished: “Ship the notes”" in sent, "the record's facts"
    assert "done and next_steps" in sent and "report_watch" in sent
    assert connector.view()["reports"]["My standup"]["running"]
    with pytest.raises(ValueError, match="at work"):
        await connector.report(standup)
    mine = Watch(what="DMs to me")
    harness.store.save_settings(Settings(watches=[standup, mine]))
    with pytest.raises(ValueError, match="writing a report"):
        await connector.scan()  # Not "a scan is running".
    harness.store.save_settings(Settings(watches=[standup]))

    before = list(harness.session(harness.router_id).sent)
    told = await call_tool(runtime, "report_watch", row["id"], done=["Shipped the notes"])
    assert told.text_result_for_llm == "Shown to the owner."
    await settle(runtime)
    assert notes(harness, "standup") == ["Done:\n- Shipped the notes"]
    assert harness.session(harness.router_id).sent == before, "the Router is told nothing"
    assert ("Standup", "Standup is ready") in harness.notifications
    shown = connector.view()["reports"]["My standup"]
    assert shown["posted"] and not shown["running"]
    again = await call_tool(runtime, "report_watch", row["id"], text="again")
    assert again.result_type == "failure", "one report for each Report now"

    harness.session(row["id"]).emit("session.idle")
    await settle(runtime)
    await connector.report(standup)
    await settle(runtime)
    runtime.worker_failed(harness.store.session(row["id"]), "The model is unavailable")
    assert connector.view()["reports"]["My standup"]["failed"] == "The model is unavailable"
    assert not connector.view()["failed"], "not a scan's failure"


async def test_standup_does_not_mistake_a_task_title_for_its_open_question(tmp_path):
    standup = Watch(what="My standup", template="standup")
    harness = Harness(tmp_path / "data", Settings(watches=[standup], mac_notifications=False))
    runtime = await harness.connect()
    title = "Choose login button color"
    worker = await spawn(harness, title)
    color = "Which color should the login button be?"
    asking = asyncio.create_task(
        runtime.asks.on_user_input({"question": color, "choices": ["Blue", "Red"]},
                                   {"sessionId": worker})
    )  # fmt: skip
    await asyncio.sleep(0)
    [card] = harness.store.drafts()
    answered = await runtime.drafts.resolve(card["id"], DraftDecision(action="answer", text="Blue"))
    assert (await asking)["answer"] == "Blue" and answered["status"] == "answered"
    runtime.connector.clock = lambda: (
        datetime.fromisoformat(answered["resolved_at"]) + timedelta(minutes=30)
    )
    contrast = "Which contrast target should the login button meet?"
    await call_tool(runtime, "report", worker, status="question", summary=contrast)
    await runtime.connector.report(standup, by_owner=True)
    await settle(runtime)
    connector = runtime.connector.session()["id"]
    sent = harness.session(connector).sent[-1]
    assert f"“{title}” asked a question" not in sent, sent
    # A connector using the old text argument, guessing the question from that misleading title.
    await call_tool(runtime, "report_watch", connector, text=f"**Blocked**\n- {color}")
    [note] = notes(harness, "standup")
    assert contrast in note and color not in note


async def test_standup_rechecks_blockers_when_the_report_is_handed_in(tmp_path):
    standup = Watch(what="My standup", template="standup")
    harness = Harness(tmp_path / "data", Settings(watches=[standup], mac_notifications=False))
    runtime = await harness.connect()
    worker = await spawn(harness, "Design login")
    color = "Which login color for the button?"
    outline = "Which login color for the outline?"
    new_blocker = "I need the viewport dimensions before I can export the icon."
    export = await spawn(harness, "Export assets")
    await call_tool(runtime, "ask_decision", worker, question=color)
    [decision] = harness.store.drafts()
    # Two distinct saved asks with overlapping words. Answering one cannot clear the other.
    runtime.asks.record_question(worker, outline)
    await runtime.connector.report(standup, by_owner=True)
    await settle(runtime)
    connector = runtime.connector.session()["id"]
    await runtime.drafts.resolve(decision["id"], DraftDecision(action="answer", text="Blue"))
    await call_tool(runtime, "report", export, status="blocked", summary=new_blocker)
    turns = list(harness.session(connector).sent)
    said = await call_tool(
        runtime,
        "report_watch",
        connector,
        text=f"**Blocked**\n- {color}",
        done=["I finished the icon."],
    )
    assert said.text_result_for_llm == "Shown to the owner."
    [note] = notes(harness, "standup")
    assert outline in note and new_blocker in note and color not in note, note
    assert "I finished the icon." in note
    await settle(runtime)
    assert harness.session(connector).sent == turns, "no model asked to verify the report"


async def test_standup_uses_the_remaining_part_of_a_shared_decision(harness):
    runtime = await harness.connect()
    one, two = await spawn(harness, "Design login"), await spawn(harness, "Test login")
    whole, remaining = "Which color and icon?", "Which icon?"
    await call_tool(runtime, "ask_decision", one, question=whole)
    [card] = harness.store.drafts()
    await call_tool(runtime, "ask_decision", two, question=whole, same_as=card["id"])
    standup = Watch(what="My standup", template="standup")
    await runtime.connector.report(standup, by_owner=True)
    await settle(runtime)
    # The worker now knows the color: the saved card asks only about the icon. The joined
    # worker's copy of its earlier ask still has both.
    await call_tool(runtime, "ask_decision", one, question=remaining, same_as=card["id"])
    assert harness.store.draft(card["id"])["target"]["question"] == remaining
    connector = runtime.connector.session()["id"]
    await call_tool(runtime, "report_watch", connector, text=f"Blocked: {whole}")
    [note] = notes(harness, "standup")
    assert note == f"Blocked:\n- {remaining}"

    await runtime.drafts.resolve(card["id"], DraftDecision(action="answer", text="Use a circle"))
    harness.session(connector).emit("session.idle")
    await settle(runtime)
    await runtime.connector.report(standup, by_owner=True)
    await settle(runtime)
    await call_tool(runtime, "report_watch", connector, done=["I picked the icon."],
                    text=f"Blocked: {remaining}")  # fmt: skip
    assert notes(harness, "standup")[-1] == "Done:\n- I picked the icon."


async def test_unreviewed_agent_work_reminds_once_for_each_result(tmp_path):
    watch = Watch(what="Results waiting", template="unreviewed", waited=24)
    harness = Harness(tmp_path / "data", Settings(watches=[watch]))
    runtime = await harness.connect()
    titles = ("Fix the login test", "Bump the SDK")
    for title in titles:
        worker = json.loads(
            (await call_tool(runtime, "spawn_worker", harness.router_id, title=title,
                             instructions=title, why_new="test")).text_result_for_llm
        )["session_id"]  # fmt: skip
        await call_tool(runtime, "report", worker, status="done", summary="Done.")
    connector = runtime.connector
    assert connector.remind_unreviewed(force=True) == "", "not a day yet"
    harness.store.execute(
        "UPDATE runs SET ended_at=? WHERE task_id IN (SELECT id FROM tasks WHERE title=?)",
        (ago(30), titles[0]),
    )
    told = connector.remind_unreviewed(force=True)
    assert told == (
        "1 result waited over 24 hours for your review: “Fix the login test” (30 hours). It is "
        "under Needs you."
    )
    assert notes(harness, "unreviewed") == [told]
    assert connector.remind_unreviewed(force=True) == "", "told once"
    assert connector.view()["reports"]["Results waiting"]["told"] == 1


def test_one_click_adds_a_ready_made_watch_with_the_owners_repository(tmp_path):
    def factory(store, bus):
        from conftest import FakeClient, FakeSlackMcp, FakeTokens

        from chiefofstaff.runtime import Runtime
        from chiefofstaff.sources.slack import SlackSource

        async def notifier(title, text):
            pass

        runtime = Runtime(store, bus, backend_factory=lambda s: FakeClient(), notifier=notifier)
        runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
        return runtime

    Store(tmp_path / "data").add_trigger(
        "github", "github:ci:acme/api#7@abc:passed", "CI on acme/api#7 passed"
    )
    app = create_app(tmp_path / "data", TOKEN, 8765, runtime_factory=factory)
    with TestClient(app, base_url="http://127.0.0.1:8765") as http:
        assert http.post("/api/auth", json={"token": TOKEN}, headers=ORIGIN).status_code == 200
        http.headers.update({"X-Chief-Key": TOKEN, **ORIGIN})
        release = http.get("/api/watches/templates/release").json()
        assert release["what"].startswith("Release readiness of acme/api:")
        assert (release["template"], release["at"]) == ("release", "16:00")
        added = http.post("/api/watches/templates/standup").json()
        [watch] = added["settings"]["watches"]
        assert (watch["template"], watch["at"]) == ("standup", "09:30")
        again = http.post("/api/watches/templates/standup")
        assert again.status_code == 400 and "already" in again.json()["detail"]
        assert http.get("/api/watches/templates/nope").status_code == 404
        ran = http.post("/api/watches/run", json={"what": "Mail from nobody"})
        assert ran.status_code == 400, "only a saved watch runs"


async def jobs_of(harness, connector, rounds: int) -> list[str]:
    """What Watch for you was given at each round, each scan as long as the watches' pace (one
    is due again at the next round), its turn over before the next."""
    runtime = connector.runtime
    jobs = []
    for _ in range(rounds):
        harness.store.set("watch_scanned_at", "0")
        await connector.tick()
        await settle(runtime)
        row = connector.session()
        session = harness.session(row["id"])
        sent = session.sent[-1] if session.sent else ""
        jobs.append(
            "report" if "Report now" in sent else "scan" if "Scan now" in sent else "nothing"
        )
        session.sent.clear()
        session.emit("session.idle")
        await settle(runtime)
    return jobs


async def test_reports_due_take_turns_with_long_scans(tmp_path, monkeypatch):
    """Review (high): `tick` ran a due scan before a due report, and a scan as long as the
    watches' pace (one minute here) left one due at every round: a Standup due at 09:30 came at
    the end of the workday. A due report and a due scan now take turns, so neither waits for the
    other to run out."""
    mine = Watch(what="DMs to me")
    standup = Watch(what="My standup", template="standup", at="09:30")
    release = Watch(what="Release readiness of acme/api", template="release", at="09:30")
    settings = Settings(
        watches=[mine, standup, release], watch_minutes=1, watch_after_hours_minutes=1,
        watch_hours="00:00-23:59",
    )  # fmt: skip
    harness = Harness(tmp_path / "data", settings)
    runtime = await harness.connect()
    connector = runtime.connector
    monkeypatch.setattr(connector, "clock", lambda: datetime(2026, 11, 30, 10, 0).astimezone())
    assert await jobs_of(harness, connector, 5) == ["report", "scan", "report", "scan", "scan"]


async def test_run_now_keeps_the_days_scheduled_report_and_new_words_do_not_run_it_again(
    tmp_path, monkeypatch
):
    """Review (medium): Run now marked the day's report as run (no 9:30 Standup after a Run now
    at 9:00), and the mark was the words' (edited, it ran again that day). The scheduled slot is
    marked by scheduled runs only, by the watch's template, not its words."""
    from chiefofstaff.connector import watch_key

    standup = Watch(what="My standup", template="standup", at="09:30")
    harness = Harness(tmp_path / "data", Settings(watches=[standup]))
    runtime = await harness.connect()
    connector = runtime.connector
    now = {"at": datetime(2026, 11, 30, 9, 0).astimezone()}
    monkeypatch.setattr(connector, "clock", lambda: now["at"])

    async def idle():
        await settle(runtime)
        harness.session(connector.session()["id"]).emit("session.idle")
        await settle(runtime)

    await connector.report(standup, by_owner=True)  # Run now, at 9:00.
    await idle()
    assert connector.report_due() is None, "not 9:30 yet"
    now["at"] = datetime(2026, 11, 30, 9, 45).astimezone()
    assert connector.report_due() == standup, "Run now did not take 9:30's"
    await connector.tick()
    await idle()
    assert connector.report_due() is None, "9:30's ran"
    edited = standup.model_copy(update={"what": "My standup, in three lines"})
    harness.store.save_settings(Settings(watches=[edited]))
    assert connector.report_due() is None, "the same watch, its words edited: run already"
    # A day an earlier build marked by the words: taken as this day's, once.
    now["at"] = datetime(2026, 12, 1, 9, 45).astimezone()
    harness.store.set(f"watchreportday:{watch_key(edited.what)}", "2026-12-01")
    assert connector.report_due() is None


def test_a_kind_from_a_newer_version_is_kept_and_its_watch_waits(tmp_path):
    """Review (medium): the ready-made watches' kinds were read all or nothing: one a newer
    version wrote (a sixth template, a field this version lacks) dropped every kind, so the
    Standup's words were scanned for, and the next save lost them. Each is read on its own; one
    this version can't run is kept as it is, its watch waiting (not scanned), and saved back."""
    store = Store(tmp_path / "data")
    kinds = {
        "0": {"template": "standup", "waited": 0, "at": "09:30"},
        "1": {"template": "unreviewed", "waited": 24, "at": "", "tone": "brief"},
        "2": {"template": "meetings", "waited": 0, "at": "08:00", "agenda": True},
    }
    words = ["My standup", "Results waiting", "Prepare my meetings", "DMs to me"]
    raw = {"watches": [{"what": what, "how": "", "enabled": True} for what in words],
           "watch_kinds": kinds}  # fmt: skip
    store.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(raw),))
    store.cached = None
    standup, unreviewed, newer, mine = store.settings().watches
    assert (standup.template, standup.at) == ("standup", "09:30")
    assert (unreviewed.template, unreviewed.waited) == ("unreviewed", 24)
    assert watchtemplates.kind(newer) == "newer" and not watchtemplates.scans(newer), (
        "never scanned for its words"
    )
    assert watchtemplates.scans(mine)
    assert newer.model_dump()["kept"] == kinds["2"], "the page says so"
    store.save_settings(store.settings())
    assert (
        json.loads(store.one("SELECT value FROM settings WHERE id=1")["value"])["watch_kinds"]
        == kinds
    ), "saved back as it was"


async def test_a_report_added_or_retimed_after_its_time_starts_at_the_next_one(
    tmp_path, monkeypatch
):
    """0.1.64's final gate: a Standup added (or set to 10:15) at 17:11 on a weekday ran at once,
    as one Chief of Staff missed while it was not running would: Run now then waited ("It is
    running now."). The owner gets no report for a time that passed before they set it: it
    starts at its next one. One Chief of Staff wasn't running for still catches up that day."""
    standup = Watch(what="My standup", template="standup", at="09:30")
    harness = Harness(tmp_path / "data", Settings())
    runtime = await harness.connect()
    connector = runtime.connector
    now = {"at": datetime(2026, 11, 30, 17, 11).astimezone()}
    monkeypatch.setattr(connector, "clock", lambda: now["at"])

    async def save(*watches: Watch):
        old = harness.store.settings()
        new = old.model_copy(update={"watches": list(watches)})
        harness.store.save_settings(new)
        await runtime.settings_changed(old, new)

    await save(standup)
    assert connector.report_due() is None, "added after 9:30: tomorrow's"
    later = standup.model_copy(update={"at": "10:15"})
    await save(later)
    assert connector.report_due() is None, "its time set after 10:15: tomorrow's"
    now["at"] = datetime(2026, 12, 1, 10, 20).astimezone()
    assert connector.report_due() == later, "the next weekday, at its time"
    # Set before its time, Chief of Staff not running then: caught up later that day.
    now["at"] = datetime(2026, 12, 2, 8, 0).astimezone()
    await save(later.model_copy(update={"at": "09:00"}))
    now["at"] = datetime(2026, 12, 2, 13, 0).astimezone()
    assert connector.report_due() is not None


async def test_a_report_turned_on_or_resumed_after_its_time_starts_at_the_next_one(
    tmp_path, monkeypatch
):
    """Review of 199cb486 (medium): a Standup added off at 8:00 and turned on at 17:11 ran at
    once, as one missed (the save changed only `enabled`); removed and added on at 17:11, it did
    not. Turning it on is giving it its time now, and so is Resume after Pause watching: neither
    runs a time that had passed. One that was on and not paused still catches up."""
    standup = Watch(what="My standup", template="standup", at="09:30")
    harness = Harness(tmp_path / "data", Settings())
    runtime = await harness.connect()
    connector = runtime.connector
    now = {"at": datetime(2026, 11, 30, 8, 0).astimezone()}
    monkeypatch.setattr(connector, "clock", lambda: now["at"])

    async def save(**changes):
        old = harness.store.settings()
        new = old.model_copy(update=changes)
        harness.store.save_settings(new)
        await runtime.settings_changed(old, new)

    await save(watches=[standup.model_copy(update={"enabled": False})])
    now["at"] = datetime(2026, 11, 30, 17, 11).astimezone()
    await save(watches=[standup])
    assert connector.report_due() is None, "turned on after 9:30: tomorrow's"
    now["at"] = datetime(2026, 12, 1, 8, 0).astimezone()
    await save(paused=True)
    now["at"] = datetime(2026, 12, 1, 17, 11).astimezone()
    await save(paused=False)
    assert connector.report_due() is None, "resumed after 9:30: tomorrow's"
    now["at"] = datetime(2026, 12, 2, 9, 40).astimezone()
    assert connector.report_due() == standup, "on, not paused: at its time"


async def test_a_report_that_could_not_be_made_tells_the_owner_why(tmp_path):
    """0.1.64's final live run (WT2): Release readiness on Run now, gh unable to reach GitHub,
    the connector handed in no text and the reason in problems: nothing reached the owner, and
    its row said "Nothing to report". A report that couldn't be made says so, with why: on Run
    now always, on its schedule once for the same reason. One with nothing to report stays
    quiet."""
    release = Watch(what="Release readiness of acme/api", template="release", at="16:00")
    harness = Harness(tmp_path / "data", Settings(watches=[release]))
    runtime = await harness.connect()
    connector = runtime.connector
    why = "gh cannot read acme/api: the sandbox's certificate isn't trusted"

    async def run(by_owner: bool, **said) -> str:
        await connector.report(release, by_owner=by_owner)
        await settle(runtime)
        row = connector.session()
        told = await call_tool(runtime, "report_watch", row["id"], **said)
        harness.session(row["id"]).emit("session.idle")
        await settle(runtime)
        return told.text_result_for_llm

    told = await run(True, text="", problems=why)
    assert notes(harness, "release") == [f"Release readiness couldn't be made: {why}"]
    assert told == "Told the owner it couldn't be made, and why."
    shown = connector.view()["reports"][release.what]
    assert (shown["posted"], shown["made"], shown["problems"]) == (True, False, why)
    await run(False, text="", problems=why)
    assert len(notes(harness, "release")) == 1, "on schedule, the same reason told once"
    await run(True, text="", problems=why)
    assert len(notes(harness, "release")) == 2, "Run now: always"
    assert await run(False, text="") == "Nothing shown: nothing to report."
    assert len(notes(harness, "release")) == 2


async def scan_round(harness, connector, **said) -> str:
    """One scan, as due, answered with `said` (report_found's arguments): its prompt ("" when
    none was started)."""
    runtime = connector.runtime
    harness.store.set("watch_scanned_at", "0")
    if not connector.due():
        return ""
    await connector.scan()
    await settle(runtime)
    row = connector.session()
    session = harness.session(row["id"])
    sent = session.sent[-1]
    await call_tool(runtime, "report_found", row["id"], **said)
    session.emit("session.idle")
    await settle(runtime)
    return sent


async def test_replies_you_owe_waits_for_slack_and_spends_nothing(tmp_path):
    """Bug bash SET-01 (P1): Replies you owe, added from a first run's Home with no Slack, was
    scanned every few minutes (a premium request each) by a Watch for you with no Slack tool,
    then the owner was told 24 hours of Slack may have been missed. Without Slack connected it
    waits, unscanned, saying what it needs; once Slack is connected it runs."""
    owed = Watch(what="Slack asks I have not answered", template="replies", waited=4)
    settings = Settings(watches=[owed], watch_after_hours_minutes=1, watch_minutes=1)
    harness = Harness(tmp_path / "data", settings)
    harness.tokens.token = ""  # No Slack token.
    runtime = await harness.connect()
    connector = runtime.connector
    assert connector.interval() == 0 and not connector.due(), "nothing to scan"
    with pytest.raises(ValueError, match="Slack"):
        await connector.scan(by_owner=True)
    assert connector.view()["waiting"] == {owed.what: "Slack"}
    assert connector.session() is None, "no turn of Watch for you's: nothing spent"
    harness.tokens.token = "xoxp-test"
    old = harness.store.settings()
    new = old.model_copy(update={"slack_enabled": True})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    assert "waiting" not in connector.view()
    assert owed.what in await scan_round(harness, connector, items=[])
    # New issues on your repos, while gh can't reach GitHub from Watch for you's sandbox (on
    # Copilot, its certificate not trusted): it waits too, as its row says.
    issues = Watch(what="New issues by others on acme/api", template="issues")
    old, runtime.sandbox_gh = harness.store.settings(), False
    new = old.model_copy(update={"watches": [issues]})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    assert connector.view()["waiting"] == {issues.what: "gh"} and connector.interval() == 0
    # Scan now says where to trust it: on that row (0.1.65: General → Workers offers it only
    # while the workers' own sandbox is on, which Watch for you's doesn't depend on).
    with pytest.raises(ValueError, match="trust Copilot's certificate from its row in "):
        await connector.scan(by_owner=True)
    runtime.sandbox_gh = True
    assert connector.interval() == 1


async def test_a_watch_that_cannot_be_searched_here_pauses_and_tells_no_false_gap(tmp_path):
    """SET-01, a watch in words (as in v0.1.63): one Watch for you can't search at all here (no
    Slack tool) was scanned again and again, a request each, and after four scans the owner was
    told a day of it may have been missed, for a watch added minutes before. Not searched twice
    in a row, it pauses, saying why: no more scans of it, no gap told. Scan now tries it once
    again; so does a change of what it can use (Slack connected, MCP servers)."""
    mine = Watch(what="Slack DMs and mentions of me")
    settings = Settings(watches=[mine], watch_after_hours_minutes=1, watch_minutes=1)
    harness = Harness(tmp_path / "data", settings)
    runtime = await harness.connect()
    connector = runtime.connector
    why = "No Slack access in this session (no MCP server or CLI); nothing was searched."
    for _ in range(2):
        assert mine.what in await scan_round(harness, connector, items=[], problems=why)
    for _ in range(4):
        assert await scan_round(harness, connector, items=[], problems=why) == "", "paused"
    assert not json.loads(harness.store.get("watch_gaps") or "[]"), "no gap told"
    assert not [
        m for m in harness.store.messages(harness.router_id) if "may have been missed" in m["text"]
    ]
    assert connector.view()["stuck"] == {mine.what: why}
    # Scan now: one more try; still not searched, paused again at once.
    await connector.scan(by_owner=True)
    await settle(runtime)
    row = connector.session()
    await call_tool(runtime, "report_found", row["id"], items=[], problems=why)
    harness.session(row["id"]).emit("session.idle")
    await settle(runtime)
    assert await scan_round(harness, connector, items=[], problems=why) == ""
    # What it can use changed: tried again, and searched, it goes on as before.
    old = harness.store.settings()
    new = old.model_copy(
        update={
            "mcp_servers": {
                "search": {"type": "http", "url": "https://s.example/mcp", "tools": ["*"]}
            }
        }
    )
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    assert "stuck" not in connector.view()
    assert mine.what in await scan_round(harness, connector, items=[])
    assert mine.what in await scan_round(harness, connector, items=[]), "searched: not paused"


async def test_a_find_that_names_no_watch_is_the_only_watchs(tmp_path):
    """Live WT3 (0.1.64 bug bash fix run): the scan's only watch was Replies you owe, and the
    connector handed in Bob's question of 6 hours ago without its watch's number: it went to the
    Router as a plain find, not as owed (and one of an hour ago would have gone too, not owed
    yet). A find that names no watch, in a scan of one, is that watch's."""
    owed = Watch(what="Slack asks I have not answered", template="replies", waited=4)
    settings = Settings(watches=[owed], watch_after_hours_minutes=0, slack_enabled=True)
    harness = Harness(tmp_path / "data", settings)
    runtime = await harness.connect()
    connector = runtime.connector
    await connector.scan()
    await settle(runtime)
    row = connector.session()

    def item(stamp: str, hours: float, text: str) -> dict:
        link = f"https://acme.slack.com/archives/D0BOB/p{stamp}"
        return {"key": link, "source": "slack", "sender": "Bob", "text": text, "link": link,
                "when": ago(hours)}  # fmt: skip

    young = item("1712345900000100", 1, "lunch?")
    waited = item("1712346000000100", 6, "can you review my export PR?")
    found = await call_tool(runtime, "report_found", row["id"], items=[young, waited])
    assert found.text_result_for_llm.startswith("1 new item")
    await settle(runtime)
    router = harness.session(harness.router_id).sent[-1]
    assert "Waiting on the owner for 6 hours" in router and "lunch?" not in router
