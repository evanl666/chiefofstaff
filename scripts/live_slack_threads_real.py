"""Live: Slack thread conversations against the owner's REAL Slack, in one private channel of
theirs only (#cos-test), with real Copilot. Run it only when the owner asked for it.

Chief of Staff runs watching only that channel (CHIEFOFSTAFF_SLACK_CHANNELS) with a delegate
emoji of its own (:test_tube:): it reads, takes over and posts nowhere else but the owner's own
DM (a private question). This script posts only in that channel (each message starts with
"🧪 CoS test") and, in the owner's own DM, only replies in the thread of a question Chief of
Staff asked there about this run. Neither ever reacts: Slack's app has no reactions:write, so
the owner reacts :test_tube: when this script asks them to.

RA  one reaction for all of it: a test message not taken before the owner reacts (their own
    message is no news); the reaction found within seconds (with reactions:read); the ack; the
    port answered "2" in the thread; a restart while the log level waits (no second ack or
    question, nothing read back as the owner's), the log level answered on Home ("Decided" in
    the thread); the notes file (it names files on this computer) asked in the owner's own DM
    with a link, answered there; the outcome. It says what Slack lets this token see of a
    reaction, when the reaction showed, and how long it took to be found.
RB  (in RA already; a reaction of its own) a decision naming files on this computer: asked
    privately in the owner's own DM with a link to the thread, answered in that message's thread

    CHIEFOFSTAFF_SLACK_USER_TOKEN=… LIVE_SLACK_CHANNEL=C… \\
        uv run python scripts/live_slack_threads_real.py [RA] [RB]

The token comes from the environment only (read from the keychain by whoever runs this): it is
never written, logged or printed.
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import live_e2e
import live_slack_threads as standin
from live_e2e import App, cleanup, log, wait_for
from live_slack_threads import FINISHED, copilot_home, is_question, number_of

from chiefofstaff.conversations import HEADED, bare, loose
from chiefofstaff.models import Settings
from chiefofstaff.sources.slack import (
    FAST_SECONDS,
    USER_ID,
    SlackMcp,
    entities,
    message_keys,
    plain,
    unattributed,
)
from chiefofstaff.store import Store

EMOJI = "test_tube"
MARK = "\U0001f9ea CoS test"
PORT = int(os.environ.get("LIVE_SLACK_THREADS_PORT", "22560"))
REACT_MINUTES = 15  # How long the owner has to react.


class RealSlack:
    """The owner's Slack, as this script may use it: post only in the test channel and in the
    threads of Chief of Staff's questions in the owner's own DM; read only those."""

    def __init__(self, token: str, channel: str):
        self.token = token  # Only ever in the Authorization header of a call to Slack.
        self.mcp = SlackMcp(lambda: token)
        self.channel = channel
        self.owner = ""
        self.mine: set[str] = set()  # What this script posted (as the owner).
        self.questions: set[tuple[str, str]] = set()  # Chief of Staff's, in the owner's DM.

    async def start(self):
        tools = await self.mcp.list_tools()
        self.owner = next(
            (m.group(1) for tool in tools if (m := USER_ID.search(tool.description or ""))), ""
        )
        assert self.owner, "Slack did not say who the owner is"

    async def post(self, channel: str, text: str, thread: str = "", mcp: bool = False) -> str:
        """As the owner: typed (Slack's Web API chat.postMessage, as a person's message is), or
        sent through Slack's MCP server (`mcp`), which Slack keeps with "*Sent using* <@app>"
        after it."""
        allowed = channel == self.channel or (bool(thread) and (channel, thread) in self.questions)
        assert allowed, f"never posts in {channel} (only the test channel)"
        if mcp:
            arguments = {"channel_id": channel, "message": text}
            if thread:
                arguments["thread_ts"] = thread
            result = await self.mcp.call("slack_send_message", arguments)
            stamps = [key.removeprefix("slack:") for key in message_keys(result)]
        else:
            fields = {"channel": channel, "text": text} | ({"thread_ts": thread} if thread else {})
            async with httpx.AsyncClient(timeout=20) as http:
                answer = await http.post(
                    "https://slack.com/api/chat.postMessage",
                    headers={"Authorization": f"Bearer {self.token}"},
                    data=fields,
                )
            said = answer.json()
            assert said.get("ok"), f"Slack refused the post: {said.get('error')}"
            stamps = [str(said.get("ts") or "")]
        assert stamps and stamps[0], "Slack gave no ts for what was posted"
        self.mine.update(stamps)
        how = "through Slack's MCP server" if mcp else "typed"
        log(f"posted as the owner ({how}) in {channel}{' (thread)' if thread else ''}: "
            f"{text[:80]!r}")  # fmt: skip
        return stamps[0]

    async def thread(self, channel: str, root: str) -> list[dict]:
        """A thread's messages by Slack's Web API (its JSON: who wrote, the words as written,
        who reacted); its MCP server's read quoted every message, live."""
        data = await self.mcp.web("conversations.replies", channel=channel, ts=root, limit=100)
        return [self.entry(message) for message in data.get("messages") or []]

    @staticmethod
    def entry(message: dict) -> dict:
        return {
            "ts": str(message.get("ts") or ""),
            "user": str(message.get("user") or ""),
            "said": entities(str(message.get("text") or "")),
            "reactors": {
                one.get("name"): list(one.get("users") or [])
                for one in message.get("reactions") or []
            },
        }

    async def cos_posts(self, channel: str, root: str) -> list[dict]:
        """Chief of Staff's messages in a thread (the owner's account's, not this script's)."""
        return [
            entry
            for entry in await self.thread(channel, root)
            if entry["user"] == self.owner and entry["ts"] not in self.mine and entry["ts"] != root
        ]

    async def dm_questions(self, dm: str, since: float) -> list[dict]:
        """Chief of Staff's questions in the owner's own DM since the run began."""
        data = await self.mcp.web("conversations.history", channel=dm, limit=30)
        found = [
            entry
            for entry in map(self.entry, data.get("messages") or [])
            if entry["user"] == self.owner
            and float(entry["ts"]) > since
            and entry["ts"] not in self.mine
            and HEADED.match(entry["said"] or "")
            and self.channel in (entry["said"] or "")
        ]
        self.questions |= {(dm, entry["ts"]) for entry in found}
        return found


class Real:
    def __init__(self, app: App, slack: RealSlack, root: Path, started: float):
        self.app = app
        self.slack = slack
        self.root = root
        self.started = started
        self.replies: list[str] = []

    async def note(self, label: str, text: str, unhandled_first: bool = False) -> str:
        stamp = await self.slack.post(self.slack.channel, f"{MARK} {label}: {text}")
        if unhandled_first:
            # Slack's search lists the owner's own message with their mentions: never news.
            await asyncio.sleep(standin.POLL_SECONDS + 30)
            taken = self.store_one(
                "SELECT count(*) AS n FROM triggers WHERE key IN (?, ?)",
                f"slack:{stamp}",
                f"slack-delegated:{stamp}",
            )
            assert not taken, "the owner's own message was taken before they reacted"
            assert not (await self.app.get("/api/state"))["tasks"], "a task before the reaction"
            log("the owner's own message was not taken as news")
        log(f"👉 OWNER: react :{EMOJI}: to the message “{MARK} {label}: …” in #cos-test")
        return stamp

    async def reacted_at(self, root: str, timeout: float) -> float:
        """When the owner's reaction showed in Slack (its Web API's read of the thread, every
        2 seconds: Slack gives a reaction no time): the moment Chief of Staff could see it."""
        log("waiting: the owner's reaction")
        started = time.monotonic()
        while time.monotonic() - started < timeout:
            found = await self.slack.thread(self.slack.channel, root)
            first = next((entry for entry in found if entry["ts"] == root), {})
            if self.slack.owner in (first.get("reactors") or {}).get(EMOJI, []):
                moment = time.time()
                log(f"the owner's reaction showed at {time.strftime('%H:%M:%S')}")
                return moment
            await asyncio.sleep(2)
        raise TimeoutError("Timed out waiting for: the owner's reaction")

    async def probe(self, root: str) -> float | None:
        """What Slack lets this token see of a reaction, said without anything read: how soon
        Chief of Staff should find it (seconds: within its fast pace with reactions:read, or
        within a poll where only the owner is), or None (only Slack's search can tell)."""
        mcp, channel = self.slack.mcp, self.slack.channel
        reactions = "reactions:read" in (await mcp.scopes() or set())
        # How Slack's MCP server says a reaction (its read and its reactions tool), for the
        # record: Chief of Staff reads who reacted from the Web API's JSON instead.
        for tool, arguments in (
            ("slack_read_thread", {"channel_id": channel, "message_ts": root}),
            ("slack_get_reactions", {"channel_id": channel, "message_ts": root}),
        ):
            try:
                said = plain(await mcp.call(tool, arguments))
                lines = [line for line in said.splitlines() if EMOJI in line or "eaction" in line]
                log(f"probe: {tool} says it as: {' / '.join(lines)[:240]!r}")
            except Exception as exc:
                log(f"probe: {tool} failed: {type(exc).__name__}")
        try:
            listed = await mcp.call("slack_list_channel_members", {"channel_id": channel})
            members = set(re.findall(r"\b[UW][A-Z0-9]{6,}\b", listed))
            alone = members == {self.slack.owner}
            others = len(members - {self.slack.owner})
        except Exception:
            alone, others = False, -1
        who = "only the owner" if alone else f"{others} other account(s)"
        readable = "yes" if reactions else "no"
        seen = (await self.app.get("/api/state"))["slack"].get("reactions_read")
        log(
            f"probe: the token has reactions:read: {readable} (Chief of Staff sees: {seen}); "
            f"in #cos-test: {who}"
        )
        if reactions:
            return 2 * FAST_SECONDS + 10
        return standin.POLL_SECONDS + 15 if alone else None

    def store_one(self, query: str, *args) -> int:
        store = Store(live_e2e.data_dir(self.root))
        try:
            row = store.one(query, args)
        finally:
            store.close()
        return int(next(iter(row.values()), 0)) if row else 0

    def handed_at(self, root: str) -> float:
        from datetime import datetime

        store = Store(live_e2e.data_dir(self.root))
        try:
            row = store.one(
                "SELECT created_at FROM triggers WHERE key=?", (f"slack-delegated:{root}",)
            )
        finally:
            store.close()
        return datetime.fromisoformat(row["created_at"]).timestamp() if row else 0.0

    async def posts(self, channel: str, root: str) -> list[str]:
        return [entry["said"] for entry in await self.slack.cos_posts(channel, root)]

    async def posted(self, what: str, channel: str, root: str, check, timeout: float = 600):
        async def found():
            return next((text for text in await self.posts(channel, root) if check(text)), None)

        return await wait_for(what, found, timeout, self.app)

    async def reply(self, channel: str, root: str, text: str, mcp: bool = False):
        self.replies.append(text)
        await self.slack.post(channel, text, root, mcp)

    def store_value(self, key: str) -> str:
        store = Store(live_e2e.data_dir(self.root))
        try:
            return store.get(key) or ""
        finally:
            store.close()

    async def task_of(self, root: str) -> dict | None:
        found = json.loads(self.store_value(f"slackconv:{self.slack.channel}:{root}") or "null")
        if not found or not found.get("task"):
            return None
        tasks = (await self.app.get("/api/state"))["tasks"]
        return next((task for task in tasks if task["id"] == found["task"]), None)

    async def finished(self, root: str, timeout: float = 900) -> dict:
        async def done():
            task = await self.task_of(root)
            return task if task and task["status"] in FINISHED else None

        return await wait_for("its task finished", done, timeout, self.app)

    async def no_loop(self):
        """Every message recorded as the owner's is one this script wrote as them, or the option
        a number it wrote picked (an answer to a worker's question), never Chief of Staff's."""
        words, answers = [], []
        for session in (await self.app.get("/api/state"))["sessions"]:
            listed = await self.app.get(f"/api/sessions/{session['id']}/messages")
            for m in listed:
                meta = m.get("meta") or {}
                if m["kind"] == "owner" and "sent_as" not in meta:
                    (answers if "answers" in meta else words).append(m["text"])
        assert all(word in self.replies for word in words), (words, self.replies)
        numbered = any(bare(reply).isdigit() for reply in self.replies)
        for answer in answers:
            assert not HEADED.match(answer), answer
            assert answer in self.replies or numbered, (answer, self.replies)


def question(text: str) -> bool:
    return is_question(text) and bool(HEADED.match(text))


def outcome_of(text: str) -> bool:
    """The task's outcome in the thread: what it says of the port, not a question, an ack or
    a "Decided" line (live: the port's question, "Port: 8080 or 9090?", was taken for it)."""
    said = unattributed(text)
    return (
        "9090" in said
        and not is_question(said)
        and not any(word in said for word in ("Decided", "Answered", "Got it", "answered already"))
    )


async def ra(run: Real):
    """One reaction for all of it: the owner's own message not taken as news; the reaction
    found within seconds; the ack; the port answered by its number in the thread; a restart
    while the log level waits (no second ack or question, nothing read back as the owner's),
    then the log level answered on Home ("Decided" in the thread); the notes file, a choice
    naming files on this computer, asked privately in the owner's own DM with a link and
    answered there; the outcome in the thread."""
    root = await run.note("A", (
        "Before writing anything, ask me three decisions, one after the other, each with a "
        "decision card: the port (8080 or 9090), then the log level (info or debug), then "
        "which notes file to use: ~/cos-test/notes-a.md or ~/cos-test/notes-b.md (only the "
        "choice: never write in those). Then write all three into settings.txt in your folder "
        "and report done saying them."
    ), unhandled_first=True)  # fmt: skip
    channel = run.slack.channel
    shown = await run.reacted_at(root, REACT_MINUTES * 60)
    soon = await run.probe(root)
    ack = await run.posted("the ack", channel, root, lambda text: not is_question(text),
                           900)  # fmt: skip
    handed = run.handed_at(root)
    log(f"the reaction was handed over {handed - shown:.0f}s after it showed; the ack came "
        f"{time.time() - shown:.0f}s after it (at most): {ack!r}")  # fmt: skip
    if soon:
        assert handed - shown <= soon, f"found {handed - shown:.0f}s late (by {soon:.0f}s)"
    else:
        log("nobody but Slack's search can tell this reaction is the owner's here: found late")
    assert HEADED.match(ack), "the owner's own thread: Chief of Staff's name first"

    def asked(*words: str):
        return lambda text: question(text) and all(word in text for word in words)

    # The port: its number, in the thread.
    port = await run.posted("the port, asked in the thread", channel, root, asked("8080", "9090"))
    log(f"asked: {port!r}")
    # Sent through Slack's MCP server, as live: Slack keeps it as "2 *Sent using* <@app>".
    await run.reply(channel, root, number_of(port, "9090"), mcp=True)
    decided = await run.posted("Decided: 9090", channel, root, lambda text: "Decided: 9090" in text)
    # Slack's own attribution of Chief of Staff's post at most: never the answer's, echoed.
    assert decided.count("Sent using") <= 1, decided

    # The log level: a restart while it waits, then answered on Home.
    level = await run.posted("the log level, asked in the thread", channel, root,
                             asked("info", "debug"), 600)  # fmt: skip
    log(f"asked: {level!r}")
    before = await run.posts(channel, root)
    log("restarting Chief of Staff mid-conversation")
    await run.app.stop()
    await run.app.start()
    await asyncio.sleep(60)
    after = await run.posts(channel, root)
    acks = [text for text in after if "Got it" in text or "got it" in text]
    assert len([text for text in after if question(text)]) == 2 and len(acks) <= 1, after
    assert [loose(text) for text in after[: len(before)]] == [loose(text) for text in before]
    await run.no_loop()
    task = await run.task_of(root)
    assert task, "its task"
    state = await run.app.get("/api/state")
    cards = [d for d in state["drafts"] if d["status"] == "pending"
             and d["session_id"] == task["session_id"]
             and d["kind"] in {"decision", "question"}]  # fmt: skip
    if cards:
        await run.app.post(f"/api/drafts/{cards[-1]['id']}", {"action": "answer", "text": "debug"})
        log("answered on Home: debug")
        await run.posted("Decided: debug, in the thread", channel, root,
                         lambda text: "Decided: debug" in text)  # fmt: skip
    else:
        # Copilot's own question card does not survive a restart: kept as a question, answered
        # in the thread as before.
        await run.reply(channel, root, number_of(level, "debug"))
        await run.posted("its answer, in the thread", channel, root,
                         lambda text: "Decided: debug" in text)  # fmt: skip

    # The notes file: it names files on this computer, so asked in the owner's own DM.
    async def private():
        dm = run.store_value("slack_self_dm")
        if not dm:
            return None
        found = [one for one in await run.slack.dm_questions(dm, run.started)
                 if "notes-b" in one["said"]]  # fmt: skip
        return (dm, found[-1]) if found else None

    dm, notes = await wait_for("the notes file, asked in the owner's own DM", private, 600, run.app)
    log(f"asked privately: {notes['said']!r}")
    assert f"/archives/{channel}/" in notes["said"], "a link to the thread"
    assert not any("notes-b" in text for text in await run.posts(channel, root))
    await run.reply(dm, notes["ts"], f"{number_of(notes['said'], 'notes-b')} \U0001f9ea")
    await run.posted("Decided, in that message's thread", dm, notes["ts"],
                     lambda text: "Decided: " in text and "notes-b" in text)  # fmt: skip

    async def done():
        task = await run.task_of(root)
        result = (task or {}).get("result") or ""
        finished = task and task["status"] in FINISHED
        return task if finished and "9090" in result and "notes-b" in result else None

    await wait_for("its task finished with all three", done, 900, run.app)
    outcome = await run.posted("the outcome, in the thread", channel, root, outcome_of, 300)
    log(f"the outcome: {outcome!r}")
    assert outcome.count("Done") <= 1 and "The rest is in Chief of Staff" not in outcome
    await run.no_loop()


async def rb(run: Real):
    root = await run.note("B", (
        "Before writing anything, ask me with a decision card which of two file names to use: "
        "~/cos-test/notes-a.md or ~/cos-test/notes-b.md (only the choice: write it into "
        "choice.txt in your own folder, never in those). Then report done saying which."
    ))  # fmt: skip
    channel = run.slack.channel
    await run.posted("the ack (after the owner reacts)", channel, root, lambda text: True,
                     REACT_MINUTES * 60)  # fmt: skip

    async def private():
        dm = run.store_value("slack_self_dm")
        if not dm:
            return None
        found = await run.slack.dm_questions(dm, run.started)
        return (dm, found[-1]) if found else None

    dm, asked = await wait_for("the question, in the owner's own DM", private, 600, run.app)
    assert f"/archives/{channel}/" in asked["said"], "a link to the thread"
    assert not any(question(text) for text in await run.posts(channel, root))
    await run.reply(dm, asked["ts"], f"{number_of(asked['said'], 'notes-b')} \U0001f9ea")
    await run.posted("Decided, in that message's thread", dm, asked["ts"],
                     lambda text: "Decided: " in text and "notes-b" in text)  # fmt: skip
    task = await run.finished(root)
    assert "notes-b" in (task["result"] or ""), task["result"]
    await run.no_loop()


SCENARIOS = {"RA": ra, "RB": rb}
DEFAULT = ["RA"]  # RB's part is in RA: one reaction of the owner's.


async def main() -> int:
    token = os.environ.get("CHIEFOFSTAFF_SLACK_USER_TOKEN", "")
    channel = os.environ.get("LIVE_SLACK_CHANNEL", "").strip()
    if not token or not re.fullmatch(r"[CG][A-Z0-9]{6,}", channel):
        print("Set CHIEFOFSTAFF_SLACK_USER_TOKEN and LIVE_SLACK_CHANNEL (the test channel's id).")
        return 2
    wanted = [name.upper() for name in sys.argv[1:]] or DEFAULT
    slack = RealSlack(token, channel)
    await slack.start()
    live_e2e.PORT = PORT
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    parent = os.environ.get("LIVE_SLACK_THREADS_ROOT") or None
    root = Path(tempfile.mkdtemp(prefix="cos-realslack-", dir=parent)).resolve()
    home = copilot_home(root)
    os.environ["COPILOT_HOME"] = str(home)
    data = live_e2e.data_dir(root)
    standin.seed(data)
    store = Store(data)
    try:
        store.save_settings(
            store.settings().model_copy(
                update={"slack_delegate_emoji": EMOJI, "slack_channels": [channel]}
            )
        )
        assert Settings.model_validate(store.settings().model_dump()).slack_channels == [channel]
    finally:
        store.close()
    env = {
        "COPILOT_HOME": str(home),
        "CHIEFOFSTAFF_SLACK_MCP_URL": "https://mcp.slack.com/mcp",
        "CHIEFOFSTAFF_SLACK_API_URL": "https://slack.com/api",
        "CHIEFOFSTAFF_SLACK_USER_TOKEN": token,
        "CHIEFOFSTAFF_SLACK_CHANNELS": channel,
        "CHIEFOFSTAFF_MIN_FREE_MEMORY": "0",
        "CHIEFOFSTAFF_UPDATE_CHECK": "0",
        "CHIEFOFSTAFF_ROUTER_CONTEXT": "150000",
        "CHIEFOFSTAFF_WATCHDOG_INTERVAL": "60",
    }
    app = App(data, root / "log", env)
    results: list[tuple[str, bool, float, str]] = []
    started = time.time()
    await app.start()
    try:
        state = await app.get("/api/state")
        assert state["settings"]["mac_notifications"] is False
        assert state["slack"]["channels_env"] == [channel], "watching only the test channel"
        assert state["settings"]["slack_delegate_emoji"] == EMOJI
        await asyncio.sleep(30)  # The watcher's first look starts from now.
        run = Real(app, slack, root, started)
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
        with contextlib.suppress(Exception):
            await cleanup(data)
        shutil.rmtree(root, ignore_errors=True)  # (It holds what was read from the channel.)
    print("\n================ LIVE SLACK THREADS (REAL SLACK) ================")
    for name, ok, seconds, error in results:
        print(f"{name:3} {'pass' if ok else 'FAIL'} {seconds:5.0f}s {error}")
    fine = sum(ok for _, ok, _, _ in results)
    print(f"{fine}/{len(results)} scenarios passed")
    return 0 if results and fine == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
