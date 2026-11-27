"""Live: Slack thread conversations (0.1.62) against the stand-in Slack and real Copilot.

A message the owner reacts to is acknowledged in its thread, asked in, answered there with no
emoji, and its outcome posted there; others' words are never the owner's; what Chief of Staff
posts (as the owner) never comes back as theirs, across a restart too.

S1  the owner's note in their own DM: ack → the worker's decision → the owner replies "2" in the
    thread → Decided, the task done with that choice, the outcome in the thread
S2  a free-text answer on a first decision card is the decision
S3  the owner's message in #cos-test: Alice's "1" in the thread is not an answer; the owner's is
S4  Bob's DM: the ack has no header; the question goes to the owner's own DM with a link to
    Bob's thread, answered in that message's thread; the outcome goes to Bob at once
S5  answered on Home first: "Decided: …" is posted where it was asked
S6  a restart mid-conversation: no duplicate ack or question, no loop; the answer after it works

Uses your signed-in Copilot CLI (its own COPILOT_HOME, a copy of your config) and consumes
premium requests; every Copilot session it makes is deleted at the end. Its folders are made by
`tempfile` (LIVE_SLACK_THREADS_ROOT keeps them elsewhere, outside any git repository).

    uv run python scripts/live_slack_threads.py [S1 S3 …]

LIVE_SLACK_THREADS_PORT (22550) is Chief of Staff's port; the stand-in Slack's is the next one.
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

sys.path.insert(0, str(Path(__file__).parent))
import live_e2e
from fake_slack_mcp import OWNER, SELF_DM, Workspace, serve_in_thread
from live_e2e import SLACK_TOKEN, App, cleanup, log, wait_for

from chiefofstaff.models import Settings
from chiefofstaff.store import Store

PORT = int(os.environ.get("LIVE_SLACK_THREADS_PORT", "22550"))
SLACK_PORT = PORT + 1
MODEL = os.environ.get("LIVE_COPILOT_MODEL", "claude-sonnet-5.5")
EMOJI = "robot_face"
HEADER = "\U0001f916 Chief of Staff: "
CHANNEL = "C0COSTEST"
OPTION = re.compile(r"^(?:[A-H]\) )?(\d)\. (.+?)(?: \(recommended\))?$", re.MULTILINE)
FINISHED = {"review", "done"}


class Run:
    def __init__(self, app: App, workspace: Workspace, root: Path):
        self.app = app
        self.workspace = workspace
        self.root = root
        self.replies: list[str] = []  # What the owner wrote in Slack.

    async def state(self) -> dict:
        return await self.app.get("/api/state")

    def hand_over(self, channel: str, user: str, text: str) -> dict:
        message = self.workspace.post(channel, user, text)
        self.workspace.react(message, OWNER, EMOJI)
        log(f"the owner reacted :{EMOJI}: to {user}'s message in {channel} ({message['ts']})")
        return message

    def said(self, channel: str, thread: str) -> list[dict]:
        """What Chief of Staff posted in a thread, oldest first."""
        return [
            m for m in self.workspace.sent if m["channel"] == channel and m["thread_ts"] == thread
        ]

    async def posted(self, what: str, channel: str, thread: str, check, timeout: float = 600):
        async def found():
            return next((m for m in self.said(channel, thread) if check(m["text"])), None)

        return await wait_for(what, found, timeout, self.app)

    def reply(self, channel: str, thread: str, text: str, user: str = OWNER) -> dict:
        log(f"{user} replies in the thread: {text!r}")
        if user == OWNER:
            self.replies.append(text)
        return self.workspace.post(channel, user, text, thread)

    async def no_loop(self):
        """Nothing Chief of Staff posted came back as the owner's words: every message recorded
        as theirs is one they wrote in Slack."""
        words = await self.owner_words()
        assert all(word in self.replies for word in words), (words, self.replies)

    async def task_of(self, channel: str, thread: str) -> dict | None:
        """The task its conversation is bound to (Chief of Staff's own record of it)."""
        data = live_e2e.data_dir(self.root)
        store = Store(data)
        try:
            found = json.loads(store.get(f"slackconv:{channel}:{thread}") or "null")
        finally:
            store.close()
        if not found or not found.get("task"):
            return None
        return next((t for t in (await self.state())["tasks"] if t["id"] == found["task"]), None)

    async def finished(self, channel: str, thread: str, timeout: float = 900) -> dict:
        async def done():
            task = await self.task_of(channel, thread)
            return task if task and task["status"] in FINISHED else None

        return await wait_for("its task finished", done, timeout, self.app)

    async def owner_words(self) -> list[str]:
        """Every message recorded as the owner's anywhere: what they wrote in Slack and Chief
        of Staff passed on (nobody types in the page here)."""
        found = []
        for session in (await self.state())["sessions"]:
            messages = await self.app.get(f"/api/sessions/{session['id']}/messages")
            found += [m["text"] for m in messages if m["kind"] == "owner"]
        return found


def numbered(text: str) -> dict[str, str]:
    """A question's options as posted: their words -> their number."""
    return {words.strip().strip("'\"`").lower(): number for number, words in OPTION.findall(text)}


def number_of(question: str, *words: str) -> str:
    options = numbered(question)
    for option, number in options.items():
        if any(word in option for word in words):
            return number
    raise AssertionError(f"none of {words} in the options: {question!r}")


def is_question(text: str) -> bool:
    return bool(OPTION.search(text)) and ("Reply" in text)


DECIDE = (
    "Before you write anything, ask me to decide with a decision card (ask_decision) between "
    "two options: {a} or {b}. Then write the chosen one into {file} in your folder, and report "
    "done saying which."
)


async def s1_number_answer(run: Run):
    note = run.hand_over(SELF_DM, OWNER, "Name the new export job. " + DECIDE.format(
        a="nightly-export", b="daily-export", file="name.txt"))  # fmt: skip
    ack = await run.posted("the ack in the note's thread", SELF_DM, note["ts"],
                           lambda text: not is_question(text))  # fmt: skip
    assert ack["text"].startswith(HEADER), ack["text"]
    question = await run.posted("the decision, asked in the thread", SELF_DM, note["ts"],
                                is_question)  # fmt: skip
    assert question["text"].startswith(HEADER) and "or in your own words" in question["text"]
    run.reply(SELF_DM, note["ts"], number_of(question["text"], "daily"))
    decided = f"{HEADER}Decided: "
    await run.posted("Decided: daily-export", SELF_DM, note["ts"],
                     lambda text: text.startswith(decided) and "daily" in text)  # fmt: skip
    task = await run.finished(SELF_DM, note["ts"])
    assert "daily-export" in (task["result"] or ""), task["result"]
    await run.posted("the outcome in the thread", SELF_DM, note["ts"],
                     lambda text: "daily-export" in text and "Decided" not in text,
                     300)  # fmt: skip
    await run.no_loop()


async def s2_free_text(run: Run):
    note = run.hand_over(SELF_DM, OWNER, "Write a greeting file. " + DECIDE.format(
        a="hi", b="hello", file="hello.txt"))  # fmt: skip
    question = await run.posted("the decision, asked in the thread", SELF_DM, note["ts"],
                                is_question)  # fmt: skip
    run.reply(SELF_DM, note["ts"], "howdy partner")
    # A decision card's: "Decided"; Copilot's own question card's: "Answered".
    said = re.compile(r"(Decided|Answered): howdy partner")
    await run.posted("its answer, said in the thread", SELF_DM, note["ts"],
                     lambda text: said.search(text))  # fmt: skip
    assert "Reply with a number" in question["text"]
    # A worker may check back once on words that are no option ("write that as it is?"): the
    # owner says so again, in the thread, with no emoji.
    for _ in range(2):
        asked = len([m for m in run.said(SELF_DM, note["ts"]) if is_question(m["text"])])

        async def settled(asked=asked):
            task = await run.task_of(SELF_DM, note["ts"])
            if task and task["status"] in FINISHED:
                return task
            questions = [m for m in run.said(SELF_DM, note["ts"]) if is_question(m["text"])]
            return "again" if len(questions) > asked else None

        found = await wait_for("its task finished (or asked back)", settled, 600, run.app)
        if found != "again":
            break
        run.reply(SELF_DM, note["ts"], "write howdy partner, as I said")
    task = await run.finished(SELF_DM, note["ts"])
    assert "howdy" in (task["result"] or "").lower(), task["result"]


async def s3_colleague_is_not_the_owner(run: Run):
    message = run.hand_over(CHANNEL, OWNER, "Make a notes file. " + DECIDE.format(
        a="notes.txt", b="log.txt", file="the file you chose"))  # fmt: skip
    question = await run.posted("the decision, asked in the owner's channel thread", CHANNEL,
                                message["ts"], is_question)  # fmt: skip
    run.reply(CHANNEL, message["ts"], "1", user="U0ALICE1")
    await asyncio.sleep(45)  # Several of its rounds (every 12 s).
    task = await run.task_of(CHANNEL, message["ts"])
    assert task, "its conversation's task"
    cards = [d for d in (await run.state())["drafts"] if d["status"] == "pending"
             and d["session_id"] == task["session_id"]
             and d["kind"] in {"decision", "question"}]  # fmt: skip
    # Still asked: its card waits (a question card keeps its task running), or its question.
    assert cards or task["status"] == "waiting", task["status"]
    assert not any("Decided" in m["text"] for m in run.said(CHANNEL, message["ts"]))
    log("Alice's '1' was not taken as the owner's answer")
    run.reply(CHANNEL, message["ts"], number_of(question["text"], "log"))
    await run.posted("Decided: log.txt", CHANNEL, message["ts"],
                     lambda text: "Decided: " in text and "log" in text)  # fmt: skip
    task = await run.finished(CHANNEL, message["ts"])
    assert "log.txt" in (task["result"] or ""), task["result"]


async def s4_someone_elses_thread(run: Run):
    message = run.hand_over("D0BOB0001", "U0BOB001", (
        "Hi! Which region should the new billing report run in: us-east or eu-west? Please "
        "have the owner decide (with a decision card), then tell me here which one."
    ))  # fmt: skip
    ack = await run.posted("the ack in Bob's thread", "D0BOB0001", message["ts"],
                           lambda text: True)  # fmt: skip
    assert not ack["text"].startswith(HEADER), "a reply to Bob reads as the owner's own words"

    async def private():
        return next((m for m in run.workspace.sent if m["channel"] == SELF_DM
                     and not m["thread_ts"] and is_question(m["text"])), None)  # fmt: skip

    question = await wait_for("the question, in the owner's own DM", private, 600, run.app)
    assert (
        question["text"].startswith(f"{HEADER}About https://") and "D0BOB0001" in question["text"]
    )
    assert not any(is_question(m["text"]) for m in run.said("D0BOB0001", message["ts"]))
    run.reply(SELF_DM, question["ts"], number_of(question["text"], "eu-west", "eu"))
    await run.posted("Decided, in that message's thread", SELF_DM, question["ts"],
                     lambda text: "Decided: " in text)  # fmt: skip
    await run.posted("the outcome to Bob, at once", "D0BOB0001", message["ts"],
                     lambda text: "eu-west" in text.lower())  # fmt: skip


async def s5_answered_on_home_first(run: Run):
    note = run.hand_over(SELF_DM, OWNER, "Pick a log level. " + DECIDE.format(
        a="info", b="debug", file="level.txt"))  # fmt: skip
    await run.posted("the decision, asked in the thread", SELF_DM, note["ts"], is_question)
    task = await run.task_of(SELF_DM, note["ts"])
    assert task
    state = await run.state()
    [card] = [d for d in state["drafts"] if d["status"] == "pending"
              and d["session_id"] == task["session_id"]
              and d["kind"] in {"decision", "question"}]  # fmt: skip
    await run.app.post(f"/api/drafts/{card['id']}", {"action": "answer", "text": "debug"})
    log("answered on Home: debug")
    await run.posted("Decided: debug, in the thread", SELF_DM, note["ts"],
                     lambda text: text == f"{HEADER}Decided: debug")  # fmt: skip
    await run.finished(SELF_DM, note["ts"])


async def s6_restart(run: Run):
    """A restart while its question waits: the new run posts no second ack or question, and
    reads nothing it posted as the owner's. (A question card of Copilot's own does not survive
    a restart: its worker goes on, and says so in the thread; the question stays the owner's.)
    The owner's answer after it still reaches the task."""
    note = run.hand_over(SELF_DM, OWNER, "Pick a port. " + DECIDE.format(
        a="8080", b="9090", file="port.txt"))  # fmt: skip
    question = await run.posted("the decision, asked in the thread", SELF_DM, note["ts"],
                                is_question)  # fmt: skip

    def ours() -> list[str]:
        """Its acks and questions there."""
        return [m["text"] for m in run.said(SELF_DM, note["ts"])
                if is_question(m["text"]) or "Got it" in m["text"]]  # fmt: skip

    before = ours()
    log("restarting Chief of Staff mid-conversation")
    await run.app.stop()
    await run.app.start()
    await asyncio.sleep(60)  # Several rounds of the new run.
    assert ours() == before, ours()
    await run.no_loop()
    run.reply(SELF_DM, note["ts"], number_of(question["text"], "9090"))
    await run.posted("its answer, said after the restart", SELF_DM, note["ts"],
                     lambda text: "Decided: 9090" in text or "Answered: 9090" in text)  # fmt: skip

    async def done():
        task = await run.task_of(SELF_DM, note["ts"])
        return (
            task
            if task and task["status"] in FINISHED and "9090" in (task["result"] or "")
            else None
        )

    await wait_for("its task finished with 9090", done, 900, run.app)
    assert ours() == before, ours()
    await run.no_loop()


SCENARIOS = {
    "S1": s1_number_answer,
    "S2": s2_free_text,
    "S3": s3_colleague_is_not_the_owner,
    "S4": s4_someone_elses_thread,
    "S5": s5_answered_on_home_first,
    "S6": s6_restart,
}


def copilot_home(root: Path) -> Path:
    """Copilot's home for the run: a copy of the owner's config (who is signed in), trusting the
    run's folder; nothing of the owner's is written."""
    home = root / "copilot-home"
    home.mkdir()
    text = (Path.home() / ".copilot" / "config.json").read_text()
    config = json.loads("\n".join(l for l in text.splitlines() if not l.lstrip().startswith("//")))  # noqa: E741
    config["trustedFolders"] = [str(root)]
    (home / "config.json").write_text(json.dumps(config))
    return home


def seed(data: Path):
    """Settings before the first start: no macOS notifications (they would reach the owner's
    screen), Slack on at the stand-in's pace, nothing else running on its own."""
    data.mkdir(parents=True, exist_ok=True)
    store = Store(data)
    try:
        store.save_settings(Settings(
            mac_notifications=False, slack_enabled=True, slack_poll_seconds=20, digest_time="",
            model=MODEL, max_workers=3, update_notice=False, other_sessions=False,
            learn_from_work=False, watchdog_enabled=False,
        ))  # fmt: skip
    finally:
        store.close()


async def main() -> int:
    wanted = [name.upper() for name in sys.argv[1:]] or list(SCENARIOS)
    live_e2e.PORT, live_e2e.SLACK_PORT = PORT, SLACK_PORT
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    workspace = Workspace()
    serve_in_thread(workspace, SLACK_TOKEN, SLACK_PORT)
    parent = os.environ.get("LIVE_SLACK_THREADS_ROOT") or None
    root = Path(tempfile.mkdtemp(prefix="cos-slackthreads-", dir=parent)).resolve()
    home = copilot_home(root)
    os.environ["COPILOT_HOME"] = str(home)  # (Its sessions, deleted at the end from there.)
    data = live_e2e.data_dir(root)
    seed(data)
    env = {
        "COPILOT_HOME": str(home),
        "CHIEFOFSTAFF_MIN_FREE_MEMORY": "0",
        "CHIEFOFSTAFF_UPDATE_CHECK": "0",
        "CHIEFOFSTAFF_ROUTER_CONTEXT": "150000",
        "CHIEFOFSTAFF_WATCHDOG_INTERVAL": "60",
    }
    app = App(data, root / "log", env)
    results: list[tuple[str, bool, float, str]] = []
    await app.start()
    try:
        settings = (await app.get("/api/state"))["settings"]
        assert settings["mac_notifications"] is False, "seeded before the start"
        await asyncio.sleep(25)  # The watcher's first look starts from now.
        run = Run(app, workspace, root)
        for name in wanted:
            log(f"=== {name} {SCENARIOS[name].__name__}")
            started = time.monotonic()
            try:
                await SCENARIOS[name](run)
                results.append((name, True, time.monotonic() - started, ""))
            except Exception as exc:
                log(f"{name} FAILED: {exc!r}")
                results.append((name, False, time.monotonic() - started, repr(exc)[:300]))
                if not (app.process and app.process.poll() is None):
                    await app.start()
        log("everything posted, in order:")
        for message in workspace.sent:
            log(f"  {message['channel']} {message['thread_ts'] or '-'}: {message['text'][:140]!r}")
    finally:
        await app.stop()
        with contextlib.suppress(Exception):
            await cleanup(data)
        if results and all(ok for _, ok, _, _ in results):
            shutil.rmtree(root, ignore_errors=True)
        else:
            log(f"kept for a look: {root}")
    print("\n================ LIVE SLACK THREADS ================")
    for name, ok, seconds, error in results:
        print(f"{name:3} {'pass' if ok else 'FAIL'} {seconds:5.0f}s {error}")
    fine = sum(ok for _, ok, _, _ in results)
    print(f"{fine}/{len(results)} scenarios passed")
    return 0 if results and fine == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
