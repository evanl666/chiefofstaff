"""0.1.72 RC1 QA, HX-1: what the owner writes may hold 200,000 characters (MAX_OWNER_TEXT), and
Chief of Staff scans it (regexes, splits) on its event loop. A scan that is super-linear on some
shape of text froze the whole app: envelope.language() took 80 s on one unbroken run of letters
(a hex or base64url blob, a token, a line of dots), every request waited, and the owner's next
message took as long again. RC2 QA, R2-1: so did a loop (threads.links: a link before 200,000
")" took two minutes, again for each state of the page, after a restart too).

On each adversarial shape here, each scan of their words, and each step of a message's life
through the app (sent each way, passed on by its ref, read back, published, the page's state, a
restart), grows with the text, not faster: ten times the characters take at most RATIO times
the CPU time (about 10 when it grows with the text, 100 with its square), whatever the machine
(RC2's CI: a runner several times slower than the machine these were written on). And none takes
more than a ceiling a slow machine meets with room to spare, which a super-linear one passes by
far at this size."""

import gc
import json
import math
import random
import time
from contextlib import ExitStack, contextmanager

import pytest
from conftest import FakeClient, FakeSession, FakeSlackMcp, FakeTokens, call_tool, settle
from copilot.tools import ToolInvocation
from fastapi.testclient import TestClient
from test_web import ORIGIN, TOKEN, sign_in

from chiefofstaff import asks, catalog, envelope, models, peers, sharing, team_names, threads, tools
from chiefofstaff.limits import MAX_OWNER_TEXT
from chiefofstaff.runtime import REF_SAID, Runtime
from chiefofstaff.sources import slack
from chiefofstaff.sources.slack import SlackSource
from chiefofstaff.web import create_app

SIZE = MAX_OWNER_TEXT
# Each shape again at a tenth of that: how much longer the whole takes is what is read.
SMALL = SIZE // 10
RATIO = 25
# CPU seconds at SIZE below which growth is not read (timer and scheduler noise, and nothing
# that fast hurts), and that none may pass at SIZE on any machine: a scan of the owner's words
# (a few milliseconds here, 80 at most), and a step of a message's life (tens of milliseconds
# here, a restart a few hundred).
SCAN_FLOOR, SCAN_CEILING = 0.02, 2.0
STEP_FLOOR, STEP_CEILING = 0.1, 3.0


def repeated(unit: str, n: int) -> str:
    return (unit * (n // len(unit) + 1))[:n]


def drawn(alphabet: str, n: int) -> str:
    """Characters drawn at random, SMALL of them, again and again: what SMALL of them hold (a
    word a scan looks for), each tenth of SIZE holds too, so both read it the same way."""
    rnd = random.Random(7)  # noqa: S311  (a fixed sample, not a secret)
    return repeated("".join(rnd.choice(alphabet) for _ in range(SMALL)), n)


SHAPES = {
    "one long word": lambda n: "a" * n,
    "a hex blob": lambda n: drawn("0123456789abcdef", n),
    "base64url": lambda n: drawn(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", n
    ),
    "a.a.a.": lambda n: repeated("a.", n),
    "a line of dots": lambda n: "." * n,
    "a line of dashes": lambda n: "-" * n,
    "digits": lambda n: "7" * n,
    "spaces between two words": lambda n: "x" + " " * (n - 2) + "x",
    "tabs": lambda n: "x" + "\t" * (n - 2) + "x",
    "blank lines": lambda n: "x" + "\n" * (n - 2) + "x",
    "Windows line ends": lambda n: "x" + repeated("\r\n", n - 2) + "x",
    "many short lines": lambda n: repeated("a\n", n),
    "short lines after a copy": lambda n: "Don't make a copy.\n" + repeated("a\n", n - 19),
    "one line of words": lambda n: repeated("word ", n),
    "punctuation": lambda n: repeated("?!.,;:-_*#@[](){}|/\\'\"`~=+<>", n),
    "a tag before spaces": lambda n: "<" + " " * (n - 1),
    "a question mark before spaces": lambda n: "Why?" + " " * (n - 5) + "x",
    "a colon before spaces": lambda n: "Note:" + " " * (n - 6) + "x",
    "a bracket before spaces": lambda n: "(see" + " " * (n - 5) + "x",
    "backticks": lambda n: "`" * n,
    "a code fence never closed": lambda n: "```" + repeated("x ", n - 3),
    "Chinese": lambda n: repeated("帮我看看这个日志", n),
    "Chinese with spaces": lambda n: repeated("中 ", n),
    "CJK punctuation": lambda n: repeated("\uff0c\u3002\uff01\uff1f\uff1b\uff1a", n),
    "emoji": lambda n: repeated("😀", n),
    "a long link": lambda n: "https://example.com/" + "a" * (n - 20),
    "headings": lambda n: repeated("# a\n", n),
    "refs": lambda n: repeated("{owner:o1a2b3c} ", n),
    "envelopes": lambda n: repeated('<message from="owner" type="message">', n),
    "tags": lambda n: repeated("<tag", n),
    "a CSV row of a link": lambda n: "https://x.io/a" + "," * (n - 14),
    "many links": lambda n: repeated("https://x.io/a/b?c=d ", n),
    "many different links": lambda n: repeated(
        " ".join(f"https://x.io/{k}" for k in range(n // 10)), n
    ),
    "links it made, a line each": lambda n: repeated(
        "".join(f"Created https://x.io/{k}\n" for k in range(n // 20)), n
    ),
    "words that may not end a name": lambda n: "Update " + repeated("of the ", n - 7),
    "named links after a ticket": lambda n: (
        "https://x.atlassian.net/browse/AB-1\n" + repeated("[a](https://", n - 36)
    ),
    "open links": lambda n: repeated("[a](https://", n),
    "marks alone on lines": lambda n: repeated("## \n\n", n),
    "empty items": lambda n: repeated("- \n", n),
    "empty quotes": lambda n: repeated("> \n", n),
    "table rules": lambda n: repeated("|---", n),
    "bold marks": lambda n: repeated("**a", n),
    "old Mac line ends": lambda n: repeated("a\r", n),
    "line separators": lambda n: repeated("a\u2028", n),
}
# A link, then a long run of what its end drops (threads.links, the page's trimUrl): each mark,
# each entity (RC2 QA, R2-1).
for mark in (")", ",", "?", ";", ":", "!", ".", "&quot;", "&#39;", "&amp;"):
    SHAPES[f"a link before {mark}"] = lambda n, mark=mark: (
        "https://x.io/" + mark * ((n - 13) // len(mark))
    )

# Workers the owner's words are ranked against (catalog.rank).
DOCS = {
    f"w{n}": {"title": f"Fix the build {n}", "task": "Fix the failing build step",
              "messages": "Read the log"}
    for n in range(50)
}  # fmt: skip
# The scans that read the owner's words whole on their way, one by one: their language, their
# envelope, a title from them, whether they ask back, ask for work in place or for something
# risky, name pull requests to act on or a share link alone, the workers they are related to, a
# worker's id in them, a team's name, and the links and tickets they give. And those of what
# agents and Slack write (RC2 QA, R2-3): a tool call's markup leaked into its arguments, the
# Router's refs to the owner's messages, Slack's attribution and lines made to look like its own.
SCANS = {
    "language": envelope.language,
    "wrap": lambda text: envelope.wrap("owner", "message", text, ref="o1a2b3c"),
    "inert": envelope.inert,
    "owner_text": lambda text: envelope.owner_text(envelope.wrap("owner", "message", text)),
    "a title": envelope.clean_title,
    "a question back": asks.asks_back,
    "in place": tools.in_place_words,
    "risky": tools.risky,
    "pull requests to act on": lambda text: tools.acted_pulls(text, "Read the paste"),
    "a share link alone": sharing.link_alone,
    "related workers": lambda text: catalog.rank(text, DOCS),
    "a worker's id": lambda text: peers.RAW_ID.sub("", text),
    "a team's name": lambda text: team_names.goal_name(text, ["Read the log", "Fix the build"]),
    "a team's name from it alone": lambda text: team_names.goal_name(text, []),
    "links": threads.links,
    "named links": threads.named_links,
    "links it made": threads.made_links,
    "tickets": lambda text: threads.assigned_tickets(
        f"https://x.atlassian.net/browse/AB-1\n{text}"
    ),
    "leaked markup": lambda text: models.repair_leaked({"summary": text}, {"summary", "status"}),
    "the Router's refs": lambda text: REF_SAID.sub("", text),
    "Slack's attribution": slack.unattributed,
    "Slack's lines": lambda text: [found.search(text) for found in slack.LOOKALIKES],
}


def cpu_time(run) -> float:
    """The CPU seconds of one run (this process's threads: unlike its wall time, not slowed by
    what else this machine runs), the garbage collector held off meanwhile."""
    gc.collect(0)
    gc.disable()
    try:
        began = time.process_time()
        run()
        return time.process_time() - began
    finally:
        gc.enable()


@pytest.mark.parametrize("shape", list(SHAPES))
def test_each_scan_of_the_owners_words_stays_linear(shape):
    """Each scan of the owner's words, ten times on SMALL characters of this shape against once
    on SIZE (as much text each: a busy machine, or one that moves the work to a slower core,
    slows both alike), the best of three CPU times, alternately: ten times the text in at most
    RATIO times the time past SCAN_FLOOR, and never over SCAN_CEILING. Already over a tenth of
    that once at SMALL, it would pass it at SIZE: said at once (a super-linear scan takes
    minutes there)."""
    small, large = SHAPES[shape](SMALL), SHAPES[shape](SIZE)
    times = SIZE // SMALL
    grew = {}
    for name, scan in SCANS.items():
        once = cpu_time(lambda scan=scan: scan(small))
        assert once * times <= SCAN_CEILING, (shape, name, SMALL, round(once, 3))
        many = most = math.inf
        for _ in range(3):
            took = cpu_time(lambda scan=scan: scan(large))
            assert took <= SCAN_CEILING, (shape, name, SIZE, round(took, 3))
            most = min(most, took)
            if most <= SCAN_FLOOR:
                break  # (Too fast for its growth to be read: nothing to judge, nor time again.)
            many = min(many, cpu_time(lambda scan=scan: [scan(small) for _ in range(times)]))
        if most > SCAN_FLOOR and most * times > RATIO * many:
            grew[name] = (round(many / times, 4), round(most, 4))
    assert not grew, (shape, grew)


@contextmanager
def served(directory, client: FakeClient):
    """Chief of Staff on this data folder (as the page's tests have it: test_web.app_client),
    signed in; started again on the same folder, it is a restart."""

    def factory(store, bus):
        async def notifier(title, text):
            pass

        runtime = Runtime(store, bus, backend_factory=lambda settings: client, notifier=notifier)
        runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
        return runtime

    app = create_app(directory, TOKEN, 8765, runtime_factory=factory)
    with TestClient(app, base_url="http://127.0.0.1:8765") as http:
        http.fake = client
        sign_in(http)
        yield http


def life(directory, text: str) -> dict[str, float]:
    """The owner's message of `text` through the whole app, each step's CPU seconds (with what it
    set going, settled): sent on Home, in a worker's chat, to @worker, as a follow-up, changes
    asked, an answer (on its card and in the chat), a decision in the chat, Tell the team, a
    cancel's and a retry's words, a rename, a label, a session continued here; the Router handing
    it on by its ref; the turns that read it; each chat read back, the page's state and each task
    published (the best of three past STEP_FLOOR); Chief of Staff stopped, and started again on
    the same data (its state rebuilt). A step over STEP_CEILING fails at once, by name and
    size."""
    client = FakeClient()
    steps: dict[str, float] = {}
    stack = ExitStack()
    http = stack.enter_context(served(directory, client))
    runtime = http.app.state.runtime
    router = runtime.router_id()

    def settled():
        http.portal.call(lambda: settle(runtime))

    def step(name, run, again=False):
        result = None

        def once():
            nonlocal result
            result = run()
            settled()

        took = cpu_time(once)
        for _ in range(2 if again else 0):
            if took <= STEP_FLOOR or took > STEP_CEILING:
                break  # (Too fast for its growth to be read, or too slow: not timed again.)
            took = min(took, cpu_time(once))
        assert took <= STEP_CEILING, (name, len(text), round(took, 3))
        steps[name] = took
        return result

    def post(path, refused=False, **body):
        """`refused`: a title it may refuse (one that says nothing it delivers), its answer as
        fast."""
        answer = http.post(path, json=body, headers=ORIGIN)
        assert answer.status_code == 200 or (refused and answer.status_code < 500), (
            path, answer.status_code, answer.text[:300]
        )  # fmt: skip
        return answer.json()

    def read(path):
        answer = http.get(path)
        assert answer.status_code == 200, (path, answer.status_code, answer.text[:300])
        return answer.json()

    def tool(name, caller, **arguments):
        found = next(t for t in runtime.options(runtime.store.session(caller))["tools"]
                     if t.name == name)  # fmt: skip
        invocation = ToolInvocation(session_id=caller, tool_call_id="t1", tool_name=name,
                                    arguments=arguments)  # fmt: skip
        result = http.portal.call(lambda: found.handler(invocation))
        assert result.result_type != "failure", (name, result.error)
        return result

    def turn(session_id):
        """Its agent's turn on what it was sent: its start, a reply, its end."""
        session = client.sessions[runtime.store.get(f"copilot:{session_id}") or session_id]

        async def run():
            session.emit("user.message", content=session.raw_sent[-1])
            session.emit("assistant.message", content="On it.")
            session.emit("session.idle")
            await settle(runtime)

        http.portal.call(run)

    def report(worker, task, **said):
        http.portal.call(lambda: call_tool(runtime, "report", worker, task_id=task, **said))

    ref = step("Home", lambda: post(f"/api/sessions/{router}/messages", text=text))["meta"]["ref"]
    step("the Router's turn", lambda: turn(router))
    made = step("handed to a worker by ref", lambda: tool(
        "spawn_worker", router, title="Read the paste", why_new="t",
        instructions=f"Read it and say what fails: {{owner:{ref}}}"))  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    task = runtime.tasks.for_session(worker)[-1]["id"]
    step("the worker's turn", lambda: turn(worker))
    step("message_session by ref", lambda: tool(
        "message_session", router, session_id=worker[:8], text=f"Also: {{owner:{ref}}}",
        task="note"))  # fmt: skip
    turn(worker)
    step("a worker's chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    step("its turn on the chat", lambda: turn(worker))
    step("its chat read back", lambda: read(f"/api/sessions/{worker}/messages?limit=400"), True)
    step("the state", lambda: read("/api/state"), True)
    step("@worker on Home", lambda: post(f"/api/sessions/{router}/messages", text=text, to=worker))
    turn(worker)
    report(worker, task, status="done", summary="Done.")
    step("a follow-up", lambda: post(f"/api/tasks/{task}/follow-up", text=text))
    turn(worker)
    report(worker, task, status="done", summary="Done again.")
    step("changes asked", lambda: post(f"/api/tasks/{task}/request-changes", text=text))
    turn(worker)
    report(worker, task, status="question", summary="8080 or 9090?")
    [question] = [key.removeprefix("ownerq:") for key in runtime.store.keys("ownerq:")]
    step("an answer", lambda: post(f"/api/questions/{question}/answer", text=text))
    turn(worker)
    report(worker, task, status="question", summary="Which port, then?")
    step("an answer in its chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    turn(worker)
    http.portal.call(lambda: call_tool(runtime, "ask_decision", worker,
                                       question="Symbol before or after?"))  # fmt: skip
    step("a decision in its chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    turn(worker)
    made = tool("spawn_worker", router, title="Use the token", why_new="t",
                instructions="Use the token", works_with=[task])  # fmt: skip
    other = json.loads(made.text_result_for_llm)
    [team] = read("/api/state")["teams"]
    step("Tell the team", lambda: post(f"/api/teams/{team['id']}/tell", text=text,
                                       to=[other["task_id"]], key="k1"))  # fmt: skip
    step("a team's page", lambda: read(f"/api/teams/{team['id']}"), True)
    step("a cancel's reason", lambda: post(f"/api/tasks/{other['task_id']}/cancel", text=text))
    step("a retry's words", lambda: post(f"/api/tasks/{other['task_id']}/retry", text=text))
    step("a rename", lambda: post(f"/api/tasks/{task}/rename", refused=True, text=text))
    step("a label", lambda: post(f"/api/sessions/{worker}/label", refused=True, text=text))
    client.sessions["ext-9"] = FakeSession("ext-9", {})
    client.metas = [external()]
    step("a session continued here", lambda: post("/api/external/ext-9/messages", text=text))
    step("Home read back", lambda: read(f"/api/sessions/{router}/messages?limit=400"), True)
    step("the state, after all", lambda: read("/api/state"), True)
    listed = runtime.tasks.listed(include_ended_since="0")
    assert len(listed) >= 2, listed
    step("each task published", lambda: [runtime.task_actions.publish(t) for t in listed], True)
    steps["a stop"] = cpu_time(stack.close)
    assert steps["a stop"] <= STEP_CEILING, ("a stop", len(text), round(steps["a stop"], 3))
    again, started = ExitStack(), {}
    took = cpu_time(lambda: started.update(http=again.enter_context(served(directory, client))))
    assert took <= STEP_CEILING, ("a restart", len(text), round(took, 3))
    steps["a restart"] = took
    with again:
        http = started["http"]
        runtime = http.app.state.runtime
        step("the state, after a restart", lambda: read("/api/state"), True)
        step("Home, after a restart", lambda: read(f"/api/sessions/{router}/messages?limit=400"),
             True)  # fmt: skip
        step("its chat, after a restart", lambda: read(f"/api/sessions/{worker}/messages"), True)
    return steps


@pytest.mark.parametrize("shape", list(SHAPES))
def test_each_step_of_a_long_messages_life_stays_linear(tmp_path, shape):
    """Each step of the owner's message's life (see life), at SMALL and at SIZE characters of
    this shape: ten times the text in at most RATIO times the CPU time, and none over
    STEP_CEILING (said at once)."""
    small = life(tmp_path / "small", SHAPES[shape](SMALL))
    large = life(tmp_path / "large", SHAPES[shape](SIZE))
    grew = {
        name: (round(small[name], 3), round(took, 3))
        for name, took in large.items()
        if took > STEP_FLOOR and took > RATIO * small[name]
    }
    assert not grew, (shape, grew)


def external():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    when = datetime(2026, 12, 1, tzinfo=UTC)
    return SimpleNamespace(session_id="ext-9", summary="Read the log", is_remote=False,
                           modified_time=when, context=None)  # fmt: skip
