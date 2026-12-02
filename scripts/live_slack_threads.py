"""Live: Slack thread conversations (0.1.62) against the stand-in Slack and real Copilot.

A message the owner reacts to is acknowledged in its thread, asked in, answered there with no
emoji, and its outcome posted there; others' words are never the owner's; what Chief of Staff
posts (as the owner) never comes back as theirs, across a restart too.

S1  the owner's note in their own DM: ack → the worker's decision → the owner replies "2" in the
    thread → Decided, the task done with that choice, the outcome in the thread
S2  a free-text answer on a first decision card is the decision
S3  the owner's message in #cos-test: Alice's "1" in the thread is not an answer; the owner's is
S4  Bob's DM: the ack (no header) waits on a card for the owner's OK (0.1.65: nothing goes to
    someone else in their name before it), and their Send posts it; the question goes to the
    owner's own DM with a link to Bob's thread, answered in that message's thread; the outcome
    to Bob waits on its card too, and Send posts it
S5  answered on Home first: "Decided: …" is posted where it was asked
S6  a restart mid-conversation: no duplicate ack or question, no loop; the answer after it works
S7  the owner's own message in #cos-test is no news (no Router turn, no task) until they react;
    then their reaction is found within seconds (Slack's search has it only minutes later)
S8  a request the owner gave on Home, at work with its card open: the owner hands over a note
    about it in their own DM; the thread becomes that task's conversation (no second task):
    the ack, its open card asked there, answered there
S9  watching only #cos-test-2, whose messages Slack's search has not indexed yet (no listing
    names it): the owner's own thread there is theirs all the same (live r64), the ack and the
    question with Chief of Staff's name, in the thread, nothing in their own DM
S0  (first) #cos-test holds days of earlier runs: seven of the owner's messages with their
    reaction, which Slack's search does not list (real #cos-test, 0.1.64). The owner's own new
    message there is no news, and nothing of days before is handed over: no Router turn, no
    task, until they react
S10 a colleague named "Dana Lee (Contractor)" DMs the owner, and reacts to her own message:
    her DM is never the owner's own (RS-1), nothing is handed over or posted there; a question
    about Bob's message in #deploys goes to the owner's real own DM
S11 Bob asks in his DM for a change to a repo, done by a worker without Slack access: the ack
    (and its question, if it asks one) as S4; its reply to Bob waits on a card with Send (never
    sent at once to someone else), and Send posts it in Bob's thread, as the owner (SET-02). The
    Router may give it to a worker with Slack access instead: its reply waits on its card all
    the same (LIVE_S11_NO_SLACK=1: the owner asks it first for one without).

The stand-in answers as live RA found real Slack does: its search lists the owner's own messages
(`<@me>`, and `to:me` in their own DM) and has a reaction only REACTION_LAG seconds after it is
made. The token reads who reacted (reactions:read, in the app's manifest since 0.1.62) and
#cos-test has the owner's other account in it too, as live; LIVE_SLACK_REACTIONS_READ=0 runs it
as an app installed before 0.1.62 (no reactions:read: #cos-test then has only the owner, until
Alice joins in S3, and a reaction in a DM with someone waits for Slack's search).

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
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import fake_slack_mcp
import live_e2e
from fake_slack_mcp import OWNER, SELF_DM, Workspace, serve_in_thread
from live_e2e import SLACK_TOKEN, App, cleanup, log, wait_for

from chiefofstaff.models import Settings
from chiefofstaff.sources.slack import FAST_SECONDS, unattributed
from chiefofstaff.store import Store

PORT = int(os.environ.get("LIVE_SLACK_THREADS_PORT", "22550"))
SLACK_PORT = PORT + 1
MODEL = os.environ.get("LIVE_COPILOT_MODEL", "claude-sonnet-5.5")
EMOJI = "robot_face"
HEADER = "\U0001f916 Chief of Staff: "
CHANNEL = "C0COSTEST"
UNINDEXED = "C0COSTES2"  # #cos-test-2: Slack's search lists none of its messages (S9).
REACTION_LAG = float(os.environ.get("LIVE_SLACK_REACTION_LAG", "390"))  # Live RA: 6.5 minutes.
REACTIONS_READ = os.environ.get("LIVE_SLACK_REACTIONS_READ", "1") != "0"
OTHER_ACCOUNT = "U0OWNER2"  # The owner's other account, in #cos-test (never writes).
POLL_SECONDS = 60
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
        self.react(message)
        return message

    def react(self, message: dict):
        self.workspace.react(message, OWNER, EMOJI)
        message["reacted"] = time.time()
        log(f"the owner reacted :{EMOJI}: to {message['user']}'s message in "
            f"{message['channel']} ({message['ts']})")  # fmt: skip

    def store_value(self, query: str, *args) -> str:
        store = Store(live_e2e.data_dir(self.root))
        try:
            row = store.one(query, args)
        finally:
            store.close()
        return next(iter(row.values()), "") if row else ""

    def handed_after(self, message: dict) -> float:
        """Seconds from the owner's reaction to Chief of Staff taking it (its trigger)."""
        from datetime import datetime

        at = self.store_value(
            "SELECT created_at FROM triggers WHERE key=?", f"slack-delegated:{message['ts']}"
        )
        assert at, "not handed over"
        return datetime.fromisoformat(at).timestamp() - message["reacted"]

    def said(self, channel: str, thread: str) -> list[dict]:
        """What Chief of Staff posted in a thread, oldest first."""
        return [
            m for m in self.workspace.sent if m["channel"] == channel and m["thread_ts"] == thread
        ]

    async def posted(self, what: str, channel: str, thread: str, check, timeout: float = 600):
        async def found():
            return next((m for m in self.said(channel, thread) if check(m["text"])), None)

        return await wait_for(what, found, timeout, self.app)

    async def card(self, what: str, channel: str, thread: str, check, timeout: float = 600):
        """What would go to someone else as the owner, waiting on its card for their OK: a
        pending Slack draft in that thread whose words pass `check` (0.1.65)."""

        async def found():
            return next((d for d in (await self.state())["drafts"]
                         if d["status"] == "pending" and d["kind"] == "slack"
                         and d["target"].get("channel_id") == channel
                         and d["target"].get("thread_ts") == thread
                         and check(d["text"])), None)  # fmt: skip

        draft = await wait_for(what, found, timeout, self.app)
        log(f"on a card ({draft['id']}): {draft['text'][:200]!r}")
        return draft

    async def send(self, draft: dict) -> dict:
        """The owner's Send on a card: posted in its thread, as them."""
        target = draft["target"]
        await self.app.post(f"/api/drafts/{draft['id']}", {"action": "send"})
        log(f"the owner sends {draft['id']}")
        words = draft["text"].strip()[:60]
        sent = await self.posted("it, posted as the owner", target["channel_id"],
                                 target["thread_ts"], lambda text: words in text, 60)  # fmt: skip
        assert sent["user"] == OWNER
        return sent

    def reply(self, channel: str, thread: str, text: str, user: str = OWNER) -> dict:
        log(f"{user} replies in the thread: {text!r}")
        if user == OWNER:
            self.replies.append(text)
        return self.workspace.post(channel, user, text, thread)

    async def no_loop(self):
        """Nothing Chief of Staff posted came back as the owner's words: every message recorded
        as theirs is one they wrote in Slack, or the option a number they wrote picked (an
        answer to a worker's question), never one of its own posts."""
        words, answers = await self.owner_words()
        assert all(word in self.replies for word in words), (words, self.replies)
        posts = {m["text"].strip() for m in self.workspace.sent}
        numbered = any(reply.strip().isdigit() for reply in self.replies)
        for answer in answers:
            assert answer.strip() not in posts and not answer.startswith(HEADER), answer
            assert answer in self.replies or numbered, (answer, self.replies)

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

    async def owner_words(self) -> tuple[list[str], list[str]]:
        """Every message recorded as the owner's anywhere (nobody types in the page here): what
        they wrote in Slack and Chief of Staff passed on; and apart, the answers to a worker's
        question their replies settled ("2" is recorded as the option it picks; not its copy
        in the Router's chat)."""
        words, answers = [], []
        for session in (await self.state())["sessions"]:
            messages = await self.app.get(f"/api/sessions/{session['id']}/messages")
            for m in messages:
                meta = m.get("meta") or {}
                if m["kind"] != "owner" or "sent_as" in meta:
                    continue
                (answers if "answers" in meta else words).append(m["text"])
        return words, answers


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


def earlier_runs(workspace: Workspace):
    """#cos-test as days of earlier live runs left it (S0): the owner's requests there, each
    with their reaction then, which Slack's search no longer lists."""
    for day in range(7):
        old = workspace.post_old(CHANNEL, OWNER, f"CoS test A: write port and log level "
                                 f"({day})", 4 - day / 2)  # fmt: skip
        workspace.react(old, OWNER, EMOJI)
        old["unindexed_reactions"] = True


async def s0_days_of_earlier_runs(run: Run):
    """Real #cos-test (0.1.64, 3 runs of 3): a fresh start's first look kept five of the owner's
    days-old reactions there as history (MAX_CONFIRMS), the next look handed the sixth over as
    new: the Router started "Write port and log level into settings.txt" before the owner
    reacted to anything. The owner's own new message is never news either."""
    note = run.workspace.post(CHANNEL, OWNER, "Write a size file. " + DECIDE.format(
        a="small", b="large", file="size.txt"))  # fmt: skip
    log("the owner wrote in #cos-test (with days of earlier runs); no reaction yet")
    await asyncio.sleep(2 * POLL_SECONDS + 20)  # Its polls list it, and read #cos-test.
    state = await run.state()
    assert not state["tasks"], [task["title"] for task in state["tasks"]]
    told = run.store_value(
        "SELECT count(*) AS n FROM messages WHERE session_id=? AND kind='inbound'",
        state["router_id"],
    )
    assert not told, "the Router was told of Slack messages (news, or a reaction of days before)"
    run.react(note)
    await run.posted("the ack in the thread", CHANNEL, note["ts"],
                     lambda text: not is_question(text), 300)  # fmt: skip
    question = await run.posted("the decision, asked in the thread", CHANNEL, note["ts"],
                                is_question)  # fmt: skip
    run.reply(CHANNEL, note["ts"], number_of(question["text"], "large"))
    task = await run.finished(CHANNEL, note["ts"])
    assert "large" in (task["result"] or "").lower(), task["result"]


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

    def questions() -> int:
        return len([m for m in run.said(SELF_DM, note["ts"]) if is_question(m["text"])])

    asked = questions()  # (Counted before the reply: a check back may follow it at once.)
    run.reply(SELF_DM, note["ts"], "howdy partner")
    # A decision card's: "Decided"; Copilot's own question card's: "Answered".
    said = re.compile(r"(Decided|Answered): howdy partner")
    await run.posted("its answer, said in the thread", SELF_DM, note["ts"],
                     lambda text: said.search(text))  # fmt: skip
    assert "Reply with a number" in question["text"]
    # A worker may check back once on words that are no option ("write that as it is?"): the
    # owner says so again, in the thread, with no emoji.
    for _ in range(2):

        async def settled(asked=asked):
            task = await run.task_of(SELF_DM, note["ts"])
            if task and task["status"] in FINISHED:
                return task
            return "again" if questions() > asked else None

        found = await wait_for("its task finished (or asked back)", settled, 600, run.app)
        if found != "again":
            break
        asked = questions()
        run.reply(SELF_DM, note["ts"], "write howdy partner, as I said")
    task = await run.finished(SELF_DM, note["ts"])
    assert "howdy" in (task["result"] or "").lower(), task["result"]


async def s3_colleague_is_not_the_owner(run: Run):
    message = run.hand_over(CHANNEL, OWNER, "Make a notes file. " + DECIDE.format(
        a="notes.txt", b="log.txt", file="the file you chose"))  # fmt: skip
    question = await run.posted("the decision, asked in the owner's channel thread", CHANNEL,
                                message["ts"], is_question)  # fmt: skip
    assert question["text"].startswith(HEADER), "only the owner wrote there yet: its name first"
    fake_slack_mcp.MEMBERS[CHANNEL].add("U0ALICE1")  # She joins, and writes there.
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
    fake_slack_mcp.MEMBERS[CHANNEL].discard("U0ALICE1")  # (She leaves.)


async def s4_someone_elses_thread(run: Run):
    message = run.hand_over("D0BOB0001", "U0BOB001", (
        "Hi! Which region should the new billing report run in: us-east or eu-west? Please "
        "have the owner decide (with a decision card), then tell me here which one."
    ))  # fmt: skip
    # Bob's DM: a reaction there could be his. Without reactions:read only Slack's search says
    # it is the owner's, REACTION_LAG later.
    within = 300 if REACTIONS_READ else REACTION_LAG + 600
    ack = await run.card("the ack for Bob, on a card", "D0BOB0001", message["ts"],
                         lambda text: True, within)  # fmt: skip
    assert not ack["text"].startswith(HEADER), "a reply to Bob reads as the owner's own words"
    assert run.said("D0BOB0001", message["ts"]) == [], "nothing to Bob before the owner's OK"
    acked = await run.send(ack)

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
    outcome = await run.card("the outcome for Bob, on a card", "D0BOB0001", message["ts"],
                             lambda text: "eu-west" in text.lower())  # fmt: skip
    early = [m for m in run.said("D0BOB0001", message["ts"]) if m["ts"] != acked["ts"]]
    assert not early, f"nothing more to Bob before the owner's OK: {early}"
    await run.send(outcome)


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
                     lambda text: unattributed(text) == f"{HEADER}Decided: debug")  # fmt: skip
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


async def s7_own_message_then_reaction(run: Run):
    note = run.workspace.post(CHANNEL, OWNER, "Write a colour file. " + DECIDE.format(
        a="green", b="blue", file="colour.txt"))  # fmt: skip
    log("the owner wrote in #cos-test; no reaction yet")
    await asyncio.sleep(POLL_SECONDS + 20)  # Its next poll lists it with the owner's mentions.
    handed = run.store_value(
        "SELECT count(*) AS n FROM triggers WHERE key IN (?, ?)",
        f"slack:{note['ts']}",
        f"slack-delegated:{note['ts']}",
    )
    assert not handed, "the owner's own message was taken before they reacted"
    state = await run.state()
    assert not any("colour" in (t["title"] + t.get("goal", "")).lower()
                   for t in state["tasks"]), "a task from the owner's own message"  # fmt: skip
    run.react(note)
    ack = await run.posted("the ack in the thread", CHANNEL, note["ts"],
                           lambda text: not is_question(text), 300)  # fmt: skip
    took = run.handed_after(note)
    log(f"handed over {took:.0f}s after the reaction; acknowledged "
        f"{float(ack['ts']) - note['reacted']:.0f}s after it")  # fmt: skip
    assert took <= 2 * FAST_SECONDS + 6, f"found {took:.0f}s after the reaction"
    assert ack["text"].startswith(HEADER), "the owner's own thread: Chief of Staff's name first"
    question = await run.posted("the decision, asked in the thread", CHANNEL, note["ts"],
                                is_question)  # fmt: skip
    assert question["text"].startswith(HEADER), question["text"]
    run.reply(CHANNEL, note["ts"], number_of(question["text"], "blue"))
    task = await run.finished(CHANNEL, note["ts"])
    assert "blue" in (task["result"] or "").lower(), task["result"]


async def s8_already_at_work(run: Run):
    state = await run.state()
    router = state["router_id"]
    await run.app.post(f"/api/sessions/{router}/messages", {"text": (
        "Start a worker to write the new service's port into port.txt in its folder. The "
        "worker asks me first with a decision card (ask_decision): 8080 or 9090; then it "
        "writes the chosen one and reports done saying which."
    )})  # fmt: skip
    log("asked on Home: the port file")

    async def carded():
        state = await run.state()
        return next((d for d in state["drafts"] if d["status"] == "pending"
                     and d["kind"] in {"decision", "question"}
                     and "8080" in json.dumps(d)), None)  # fmt: skip

    card = await wait_for("its card on Home", carded, 600, run.app)
    tasks_before = {t["id"] for t in (await run.state())["tasks"]}
    note = run.hand_over(SELF_DM, OWNER, (
        "The port file I asked for on Home (8080 or 9090): let's decide it here."))  # fmt: skip
    ack = await run.posted("the ack in the note's thread", SELF_DM, note["ts"],
                           lambda text: not is_question(text), 600)  # fmt: skip
    question = await run.posted("its open card, asked in the thread", SELF_DM, note["ts"],
                                is_question)  # fmt: skip
    task = await run.task_of(SELF_DM, note["ts"])
    assert task and task["session_id"] == card["session_id"], ("not the task at work", task)
    added = {t["id"] for t in (await run.state())["tasks"]} - tasks_before
    assert not added, f"another task for it: {added}"
    log(f"the ack: {ack['text']!r}")
    run.reply(SELF_DM, note["ts"], number_of(question["text"], "9090"))
    task = await run.finished(SELF_DM, note["ts"])
    assert "9090" in (task["result"] or ""), task["result"]


async def s9_watched_channel_search_has_not_indexed(run: Run):
    """Live r64 (real #cos-test, watched alone): a fresh start, and Slack's search had not
    indexed the owner's message, so no listing had named the channel when their reaction was
    read. Their own thread was taken for a group DM's: the ack had no header (and questions
    would have gone to their own DM). Slack's own word on the channel says it is one."""
    state = await run.state()
    await run.app.post("/api/settings", {**state["settings"], "slack_channels": [UNINDEXED]})
    run.workspace.unindexed.add(UNINDEXED)
    fake_slack_mcp.MEMBERS[UNINDEXED] = {OWNER, OTHER_ACCOUNT}  # As live #cos-test.
    try:
        # (A choice of its own: one decided before is answered with no card, E152.)
        note = run.hand_over(UNINDEXED, OWNER, "Pick an editor theme. " + DECIDE.format(
            a="solarized", b="nord", file="theme.txt"))  # fmt: skip
        ack = await run.posted("the ack in the thread", UNINDEXED, note["ts"],
                               lambda text: not is_question(text), 300)  # fmt: skip
        assert ack["text"].startswith(HEADER), "the owner's own thread: Chief of Staff's name first"
        question = await run.posted("the decision, asked in the thread", UNINDEXED, note["ts"],
                                    is_question)  # fmt: skip
        assert question["text"].startswith(HEADER), question["text"]
        run.reply(UNINDEXED, note["ts"], number_of(question["text"], "nord"))
        await run.posted("Decided: nord, in the thread", UNINDEXED, note["ts"],
                         lambda text: unattributed(text) == f"{HEADER}Decided: nord")  # fmt: skip
        task = await run.finished(UNINDEXED, note["ts"])
        assert "nord" in (task["result"] or "").lower(), task["result"]
        assert not any(UNINDEXED in m["text"] for m in run.workspace.sent
                       if m["channel"] == SELF_DM), "asked privately"  # fmt: skip
    finally:
        state = await run.state()
        await run.app.post("/api/settings", {**state["settings"], "slack_channels": []})
        run.workspace.unindexed.discard(UNINDEXED)


async def s10_colleague_named_in_parentheses(run: Run):
    """RS-1 (launch bug bash, P0): Slack lists her DM's people as "Owner (ID: U0OWNER1), Dana
    Lee (Contractor) (ID: U0ALICE1)". Read wrong, only the owner was left: her DM became theirs,
    the owner's private questions went there as the owner, and her own reaction handed work
    over (an app without reactions:read)."""
    named = fake_slack_mcp.NAMES["U0ALICE1"]
    fake_slack_mcp.NAMES["U0ALICE1"] = "Dana Lee (Contractor)"
    before = len(run.workspace.sent)
    try:
        dana = run.workspace.post("D0ALICE01", "U0ALICE1", "Hi! Lunch on Friday?")
        run.workspace.react(dana, "U0ALICE1", EMOJI)  # Her own reaction, to her own message.
        log("Dana Lee (Contractor) DMs the owner, and reacts to it herself")
        await asyncio.sleep(POLL_SECONDS + 20)  # Its next poll lists her DM.
        kept = run.store_value("SELECT value FROM kv WHERE key='slack_self_dm'")
        assert kept != "D0ALICE01", "her DM taken for the owner's own"
        handed = run.store_value(
            "SELECT key FROM triggers WHERE key=?", f"slack-delegated:{dana['ts']}"
        )
        assert not handed, "her own reaction handed her message over"
        # (To the owner: #deploys is then a place their reaction is read in, within seconds.)
        run.hand_over("C0DEPLOYS", "U0BOB001", (
            f"<@{OWNER}> which region should the hotfix deploy to: us-east or eu-west? Please "
            "have the owner decide (with a decision card), then tell me here which one."
        ))  # fmt: skip

        async def private():
            return next((m for m in run.workspace.sent[before:] if m["channel"] == SELF_DM
                         and not m["thread_ts"] and is_question(m["text"])), None)  # fmt: skip

        question = await wait_for("the question, in the owner's own DM", private, 600, run.app)
        assert question["text"].startswith(f"{HEADER}About https://"), question["text"]
        assert "C0DEPLOYS" in question["text"]
        run.reply(SELF_DM, question["ts"], number_of(question["text"], "eu-west", "eu"))
        await run.posted("Decided, in that message's thread", SELF_DM, question["ts"],
                         lambda text: "Decided: " in text)  # fmt: skip
        assert not [m for m in run.workspace.sent[before:] if m["channel"] == "D0ALICE01"], (
            "nothing of the owner's in Dana's DM"
        )
    finally:
        fake_slack_mcp.NAMES["U0ALICE1"] = named


async def s11_someone_elses_request_for_code(run: Run):
    """SET-02 (launch bug bash): Bob asks in his DM for a change to a repo. Done by a worker
    without Slack access, the ack and the question worked; its reply to Bob only came as a "Copy
    & accept" card, and never reached him. Its reply waits on a card with Send (never sent at
    once to someone else), and Send posts it in Bob's thread, as the owner. (Done by a worker
    with Slack access, the Router's other choice, its reply waits on its card the same way.)"""
    shop = run.root / "shop"
    shop.mkdir()
    (shop / "README.md").write_text("# shop\n\nThe shop's storefront.\n")
    (shop / "test_shop.py").write_text("def test_shop():\n    assert 'shop'\n")
    for command in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=Owner", "-c", "user.email=owner@example.com", "commit",
                     "-q", "-m", "Start"]):  # fmt: skip
        subprocess.run(["git", *command], cwd=shop, check=True)
    settings = (await run.state())["settings"]
    await run.app.post("/api/settings", {**settings, "projects": [str(shop)]})
    before = len(run.workspace.sent)
    try:
        if os.environ.get("LIVE_S11_NO_SLACK") == "1":
            # The Router's choice made for it (it picks either): a worker without Slack access.
            router = (await run.state())["router_id"]
            await run.app.post(f"/api/sessions/{router}/messages", {"text": (
                "Heads-up: when I hand over Bob's request about a CONTRIBUTORS.md in a moment, "
                "give it to a worker without Slack access (slack=false): it's a code change."
            )})  # fmt: skip
            await asyncio.sleep(30)
        message = run.hand_over("D0BOB0001", "U0BOB001", (
            "Hey, could you add a CONTRIBUTORS.md to the shop repo listing me (Bob Li)? Not sure "
            "whether it goes at the root or in docs/, so check with whoever owns it."
        ))  # fmt: skip
        held = await run.card("the ack for Bob, on a card", "D0BOB0001", message["ts"],
                              lambda text: True, 300)  # fmt: skip
        assert run.said("D0BOB0001", message["ts"]) == [], "nothing to Bob before the owner's OK"
        ack = await run.send(held)

        link = f"/archives/D0BOB0001/p{message['ts'].replace('.', '')}"

        async def asked_or_done():
            """Its question in the owner's own DM (it may decide without one), or its end. (Not
            one about S4's message: Bob's new message is context in that DM conversation too.)"""
            asked = [m for m in run.workspace.sent[before:] if m["channel"] == SELF_DM
                     and not m["thread_ts"] and is_question(m["text"])
                     and link in m["text"]]  # fmt: skip
            if asked:
                return asked[0]
            task = await run.task_of("D0BOB0001", message["ts"])
            return task if task and task["status"] in FINISHED else None

        found = await wait_for("its question, or its end", asked_or_done, 900, run.app)
        if "ts" in found:
            run.reply(SELF_DM, found["ts"], number_of(found["text"], "root"))
        task = await run.finished("D0BOB0001", message["ts"])
        log(f"S11: {task['title']!r}: {(task['result'] or '')[:200]!r}")
        worker = next(s for s in (await run.state())["sessions"] if s["id"] == task["session_id"])
        log(f"S11: a worker {'with' if worker['slack'] else 'without'} Slack access did it")

        async def card():
            return next((d for d in (await run.state())["drafts"]
                         if d["status"] == "pending" and d["kind"] in {"slack", "reply"}
                         and task["id"] in {d.get("task_id"), d["target"].get("task_id")}),
                        None)  # fmt: skip

        found = await wait_for("its reply to Bob, on a card", card, 300, run.app)
        log(f"S11: card {found['kind']} {found['target']} {found['text'][:200]!r}")
        assert found["kind"] == "slack", "a card with Send, not Copy"
        assert found["target"]["channel_id"] == "D0BOB0001"
        assert found["target"]["thread_ts"] == message["ts"], "in Bob's thread"
        await asyncio.sleep(30)  # (Nor the Router, nor its Slack session, answers him meanwhile.)
        said = [m for m in run.said("D0BOB0001", message["ts"]) if m["ts"] != ack["ts"]]
        assert not said, f"nothing goes to Bob before the owner's OK: {said}"
        await run.app.post(f"/api/drafts/{found['id']}",
                           {"action": "send", "accept": task["id"]})  # fmt: skip
        words = found["text"].strip()[:60]
        sent = await run.posted("the reply in Bob's thread, as the owner", "D0BOB0001",
                                message["ts"], lambda text: words in text, 60)  # fmt: skip
        assert not sent["text"].startswith(HEADER), "to Bob: the owner's own words"
        assert sent["user"] == OWNER
    finally:
        await run.app.post("/api/settings", {**settings, "projects": []})


SCENARIOS = {
    "S0": s0_days_of_earlier_runs,
    "S1": s1_number_answer,
    "S2": s2_free_text,
    "S3": s3_colleague_is_not_the_owner,
    "S4": s4_someone_elses_thread,
    "S5": s5_answered_on_home_first,
    "S6": s6_restart,
    "S7": s7_own_message_then_reaction,
    "S8": s8_already_at_work,
    "S9": s9_watched_channel_search_has_not_indexed,
    "S10": s10_colleague_named_in_parentheses,
    "S11": s11_someone_elses_request_for_code,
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
            mac_notifications=False, slack_enabled=True, slack_poll_seconds=POLL_SECONDS,
            digest_time="",
            model=MODEL, max_workers=3, update_notice=False, other_sessions=False,
            learn_from_work=False, watchdog_enabled=False,
        ))  # fmt: skip
    finally:
        store.close()


async def main() -> int:
    wanted = [name.upper() for name in sys.argv[1:]] or list(SCENARIOS)
    live_e2e.PORT, live_e2e.SLACK_PORT = PORT, SLACK_PORT
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    # As Slack keeps what an app sends: "*Sent using* <@app>" after it (Chief of Staff's posts).
    workspace = Workspace(
        reaction_lag=REACTION_LAG, reactions_read=REACTIONS_READ, attribution=True
    )
    if REACTIONS_READ:
        fake_slack_mcp.MEMBERS[CHANNEL].add(OTHER_ACCOUNT)  # As live #cos-test.
    earlier_runs(workspace)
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
