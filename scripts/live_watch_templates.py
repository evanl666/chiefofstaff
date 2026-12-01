"""Live: ready-made watches (watchtemplates.py) on real Copilot.

Chief of Staff runs as the owner runs it, on a copy of the owner's Copilot config (who is signed
in; nothing of theirs is written), with a stand-in Slack that nothing may post to and a stand-in
company search (fake_glean_mcp.py) for Slack messages:

WT1 Standup: added with one click, Run now: Watch for you writes the owner's standup from the
    record (a result finished this morning) and, with gh, their own PRs; it reaches Home only,
    as a Standup note; nothing is posted, the Router is told nothing.
WT2 Release readiness of evanl666/chiefofstaff (public): Run now, with gh's read commands only:
    a report that starts "Ready to release" or "Not yet", on Home only; where gh cannot reach
    GitHub from the sandbox (this run's Copilot home's certificate is never trusted), the owner
    is told so on Home (in the report, or as one that couldn't be made), and nothing is claimed.
WT3 Replies you owe: without Slack connected it waits, unscanned (no turn, Scan now refused);
    connected, through the company search: Bob's question of 6 hours ago is handed to the
    Router as waiting on the owner; Ann's of an hour ago is not owed yet; Carol's, which the
    owner answered, is left out; Dan's, which Slack brought already, is a note of what is owed.

    uv run python scripts/live_watch_templates.py [WT1] [WT2] [WT3]

Uses your signed-in Copilot CLI and consumes premium requests. All Copilot sessions it creates
are deleted at the end.
"""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import live_e2e
from fake_slack_mcp import Workspace, serve_in_thread
from live_e2e import App, cleanup, log, wait_for
from live_slack_threads import copilot_home

from chiefofstaff.models import Settings
from chiefofstaff.store import Store, now
from chiefofstaff.tasks import TaskBook

PORT = int(os.environ.get("LIVE_WATCH_TEMPLATES_PORT", "23820"))
SLACK_PORT = PORT + 1
MODEL = os.environ.get("LIVE_COPILOT_MODEL", "claude-sonnet-5.5")
SCRIPTS = Path(__file__).resolve().parent
SLACK = "https://acme.slack.com/archives"
FINISHED_TITLE = "Fix the flaky login test"
REPO = "evanl666/chiefofstaff"


def at(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def search_items() -> list[dict]:
    """What the company search finds: asks of the owner (Alex Rivera), one answered."""
    return [
        {"source": "slack", "where": "DM with Bob Stone", "author": "Bob Stone", "time": at(6),
         "url": f"{SLACK}/D01BOB/p1793900000000100",
         "text": "Hey Evan, can you review my export PR before Friday? It blocks the release."},
        {"source": "slack", "where": "DM with Ann Park", "author": "Ann Park", "time": at(1),
         "url": f"{SLACK}/D01ANN/p1793900000000200",
         "text": "Evan, do you have ten minutes for the roadmap today?"},
        {"source": "slack", "where": "DM with Carol Diaz", "author": "Carol Diaz", "time": at(7),
         "url": f"{SLACK}/D01CAR/p1793900000000300",
         "text": "Evan, is the launch still on the 20th?"},
        {"source": "slack", "where": "DM with Carol Diaz", "author": "Alex Rivera (you)",
         "time": at(6.5), "url": f"{SLACK}/D01CAR/p1793900000000400",
         "text": "Yes, still the 20th."},
        {"source": "slack", "where": "DM with Dan Wu", "author": "Dan Wu", "time": at(8),
         "url": f"{SLACK}/D01DAN/p1793900000000500",
         "text": "Evan, can you send me the on-call schedule for December?"},
    ]  # fmt: skip


def seed(data: Path, root: Path):
    """Settings before the first start (no macOS notifications: they would reach the owner's
    screen), the company search for workers, a result finished this morning (the standup's),
    and Dan's message as Slack handed it over already."""
    data.mkdir(parents=True, exist_ok=True)
    (root / "search.json").write_text(json.dumps(search_items()))
    store = Store(data)
    try:
        search = {
            "type": "local", "command": sys.executable,
            "args": [str(SCRIPTS / "fake_glean_mcp.py")],
            "env": {"GLEAN_DATA": str(root / "search.json")}, "tools": ["*"],
        }  # fmt: skip
        store.save_settings(Settings(
            mac_notifications=False, digest_time="", model=MODEL, max_workers=3,
            update_notice=False, other_sessions=False, learn_from_work=False,
            watchdog_enabled=False, watch_hours="00:00-23:59", watch_minutes=240,
            watch_after_hours_minutes=0, mcp_servers={"glean": search},
        ))  # fmt: skip
        worker = "11111111-2222-4333-8444-555555555555"
        store.create_session(worker, "worker", FINISHED_TITLE, "idle")
        store.execute("UPDATE sessions SET closed_at=? WHERE id=?", (now(), worker))
        book = TaskBook(store)
        task = book.create(worker, FINISHED_TITLE, "The login tests fail now and then.")
        book.move(task["id"], "running")
        book.move(task["id"], "review", result="Fixed: the token clock is injected; 3 runs green.")
        store.add_trigger("slack", "slack:1793900000.000500", "Dan Wu: the on-call schedule")
    finally:
        store.close()


class Run:
    def __init__(self, app: App, slack: Workspace):
        self.app = app
        self.slack = slack

    async def add(self, name: str, **changes) -> dict:
        watch = {**(await self.app.get(f"/api/watches/templates/{name}")), **changes}
        watches = [*(await self.app.get("/api/state"))["settings"]["watches"], watch]
        await self.app.post("/api/settings", {"watches": watches})
        return watch

    async def router_messages(self, prompts: bool = False) -> list[dict]:
        state = await self.app.get("/api/state")
        sent = "&prompts=true" if prompts else ""
        return await self.app.get(f"/api/sessions/{state['router_id']}/messages?limit=200{sent}")

    async def notes(self, template: str) -> list[str]:
        return [
            m["text"]
            for m in await self.router_messages()
            if m["kind"] == "update" and (m.get("meta") or {}).get("watch") == template
        ]

    async def free(self):
        """Watch for you done with its last job (its turn ends a moment after it reported)."""

        async def idle():
            return not (await self.app.get("/api/state"))["connector"]["scanning"]

        await wait_for("Watch for you free", idle, 300, self.app)

    async def report(self, watch: dict, template: str) -> str:
        """Run now, and the report it hands in (or why it failed)."""
        await self.free()
        before = len(await self.notes(template))
        await self.app.post("/api/watches/run", {"what": watch["what"]})

        async def done():
            state = await self.app.get("/api/state")
            last = (state["connector"].get("reports") or {}).get(watch["what"]) or {}
            return last if last.get("at") and not last.get("running") else None

        last = await wait_for(f"the {template} report", done, 900, self.app)
        assert not last.get("failed"), last
        assert last["posted"], last
        notes = await self.notes(template)
        assert len(notes) == before + 1, notes
        return notes[-1]

    async def nothing_sent(self, words: str):
        """Nothing posted to Slack, and the Router never told it as a prompt."""
        assert not self.slack.sent, self.slack.sent
        for message in await self.router_messages():
            if message["kind"] in {"router", "inbound", "owner"}:
                assert words not in message["text"], message


async def wt1(run: Run):
    watch = await run.add("standup")
    assert (watch["template"], watch["at"]) == ("standup", "09:30"), watch
    text = await run.report(watch, "standup")
    log(f"WT1 standup:\n{text}")
    assert re.search(r"(?i)done", text) and re.search(r"(?i)flaky login|login test", text), text
    await run.nothing_sent(text[:60])


async def wt2(run: Run):
    template = await run.app.get("/api/watches/templates/release")
    words = re.sub(r"of [\w.-]+/[\w.-]+:", f"of {REPO}:", template["what"])
    if "owner/name" in words:
        words = words.replace("owner/name", REPO)
    watch = await run.add("release", what=words, at="")
    text = await run.report(watch, "release")
    log(f"WT2 release readiness:\n{text}")
    first = text.strip().splitlines()[0]
    trusted = (await run.app.get("/api/state"))["sandbox"]["gh_trusted"]
    if trusted is False:
        # This run's Copilot home has its own sandbox certificate, never trusted: gh cannot reach
        # GitHub from Watch for you's sandbox. Said so (in its report, or as a report that
        # couldn't be made), nothing claimed: no line that says it is ready ("I can't say
        # whether it is ready to release" claims nothing).
        assert re.search(r"(?i)\bgh\b|certificate|sandbox", text), text
        assert not re.search(r"(?im)^[\s*#>_-]*ready\b", text), text
    else:
        assert re.search(r"(?i)ready to release|not yet", first), first
    await run.nothing_sent(first[:60])


async def wt3(run: Run):
    watch = await run.add("replies", how="the glean_search tool of the glean MCP server")
    await run.free()
    # Slack not connected yet: it waits, unscanned, spending nothing (bug bash SET-01).
    state = await run.app.get("/api/state")
    assert state["connector"].get("waiting") == {watch["what"]: "Slack"}, state["connector"]
    assert state["connector"]["every"] == 0
    refused = await run.app.http.post("/api/watch/scan")
    assert refused.status_code == 400 and "waits for Slack" in refused.text, refused.text
    assert not (await run.app.get("/api/state"))["connector"]["scanning"], "no turn started"
    # Slack connected (the stand-in's token is in the environment): it runs.
    await run.app.post("/api/settings", {"slack_enabled": True})
    state = await run.app.get("/api/state")
    assert "waiting" not in state["connector"], state["connector"]
    before = state["connector"]["last"].get("at", "")
    await run.app.post("/api/watch/scan")

    async def scanned():
        snap = await run.app.get("/api/state")
        last = snap["connector"]["last"]
        return last if last.get("at", "") != before and not snap["connector"]["scanning"] else None

    last = await wait_for("the Replies you owe scan", scanned, 900, run.app)
    # What the Router was sent of each (the chat shows a line of it).
    inbound = [
        (m.get("meta") or {}).get("prompt") or m["text"]
        for m in await run.router_messages(prompts=True)
        if m["kind"] == "inbound" and (m.get("meta") or {}).get("source") == "watch"
    ]
    log(f"WT3: {last}; handed over: {[text[:120] for text in inbound]}")
    joined = "\n".join(inbound)
    assert "export PR" in joined and "Waiting on the owner for" in joined, "Bob's, as owed"
    assert "roadmap" not in joined, "Ann's is not owed yet"
    assert "launch still on" not in joined, "Carol's was answered"
    notes = await run.notes("replies")
    log(f"WT3 notes: {notes}")
    assert any("on-call schedule" in note for note in notes), "Dan's, brought already: owed"
    assert not run.slack.sent, run.slack.sent


SCENARIOS = {"WT1": wt1, "WT2": wt2, "WT3": wt3}


async def main() -> int:
    wanted = [name.upper() for name in sys.argv[1:]] or list(SCENARIOS)
    live_e2e.PORT, live_e2e.SLACK_PORT = PORT, SLACK_PORT
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    slack = Workspace()
    serve_in_thread(slack, live_e2e.SLACK_TOKEN, SLACK_PORT)
    parent = os.environ.get("LIVE_WATCH_TEMPLATES_ROOT") or None
    root = Path(tempfile.mkdtemp(prefix="cos-watchtpl-", dir=parent)).resolve()
    home = copilot_home(root)
    os.environ["COPILOT_HOME"] = str(home)  # (Its sessions, deleted at the end from there.)
    data = live_e2e.data_dir(root)
    seed(data, root)
    env = {
        "COPILOT_HOME": str(home),
        "CHIEFOFSTAFF_MIN_FREE_MEMORY": "0",
        "CHIEFOFSTAFF_UPDATE_CHECK": "0",
        "CHIEFOFSTAFF_CONNECTOR_TICK": "20",
    }
    app = App(data, root / "log", env)
    results: list[tuple[str, bool, float, str]] = []
    await app.start()
    try:
        state = await app.get("/api/state")
        assert state["settings"]["mac_notifications"] is False
        run = Run(app, slack)
        for name in wanted:
            log(f"=== {name}")
            begun = time.monotonic()
            try:
                await SCENARIOS[name](run)
                results.append((name, True, time.monotonic() - begun, ""))
            except Exception as exc:
                log(f"{name} FAILED: {exc!r}")
                results.append((name, False, time.monotonic() - begun, repr(exc)[:300]))
                if not (app.process and app.process.poll() is None):
                    await app.start()
    finally:
        await app.stop()
        try:
            await cleanup(data)
        except Exception as exc:
            log(f"cleanup: {exc!r}")
        kept = os.environ.get("LIVE_WATCH_TEMPLATES_KEEP")
        if kept and (root / "log").exists():
            shutil.copy2(root / "log", Path(kept) / "app.log")
        shutil.rmtree(root, ignore_errors=True)
    print("\n================ LIVE WATCH TEMPLATES ================")
    for name, ok, seconds, error in results:
        print(f"{name:4} {'pass' if ok else 'FAIL'} {seconds:5.0f}s {error}")
    fine = sum(ok for _, ok, _, _ in results)
    print(f"{fine}/{len(results)} scenarios passed")
    return 0 if results and fine == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
