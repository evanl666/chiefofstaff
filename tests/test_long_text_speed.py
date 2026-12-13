"""0.1.72 RC1 QA, HX-1: what the owner writes may hold 200,000 characters (MAX_OWNER_TEXT), and
Chief of Staff scans it (regexes, splits) on its event loop. A scan that is super-linear on some
shape of text froze the whole app: envelope.language() took 80 s on one unbroken run of letters
(a hex or base64url blob, a token, a line of dots), every request waited, and the owner's next
message took as long again. On each adversarial shape here, each step from the owner's send to
their agent, and each scan of their words, stays well within its budget."""

import json
import random
import time

import pytest
from conftest import FakeSession, call_tool, settle
from copilot.tools import ToolInvocation
from test_web import ORIGIN, app_client, sign_in

from chiefofstaff import asks, catalog, envelope, peers, sharing, team_names, tools
from chiefofstaff.limits import MAX_OWNER_TEXT

__all__ = ["app_client"]

SIZE = MAX_OWNER_TEXT
# One step from the owner's send to their agent (a request, a turn's start, the Router handing
# their words on): tens of milliseconds here. The budget leaves a slow runner room, and none to
# a super-linear scan, which takes seconds to minutes at this size.
STEP_BUDGET = 1.0
# One scan of their words: at most about 80 ms here on these shapes (a clause by clause one on
# 100,000 short lines), most a few. The budget leaves a slow runner room, and none to a
# super-linear scan.
SCAN_BUDGET = 0.25


def repeated(unit: str) -> str:
    return (unit * (SIZE // len(unit) + 1))[:SIZE]


def drawn(alphabet: str) -> str:
    rnd = random.Random(7)  # noqa: S311  (a fixed sample, not a secret)
    return "".join(rnd.choice(alphabet) for _ in range(SIZE))


SHAPES = {
    "one long word": lambda: "a" * SIZE,
    "a hex blob": lambda: drawn("0123456789abcdef"),
    "base64url": lambda: drawn("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"),
    "a.a.a.": lambda: repeated("a."),
    "a line of dots": lambda: "." * SIZE,
    "a line of dashes": lambda: "-" * SIZE,
    "digits": lambda: "7" * SIZE,
    "spaces between two words": lambda: "x" + " " * (SIZE - 2) + "x",
    "tabs": lambda: "x" + "\t" * (SIZE - 2) + "x",
    "blank lines": lambda: "x" + "\n" * (SIZE - 2) + "x",
    "Windows line ends": lambda: "x" + repeated("\r\n")[: SIZE - 2] + "x",
    "many short lines": lambda: repeated("a\n"),
    "one line of words": lambda: repeated("word "),
    "punctuation": lambda: repeated("?!.,;:-_*#@[](){}|/\\'\"`~=+<>"),
    "a tag before spaces": lambda: "<" + " " * (SIZE - 1),
    "a question mark before spaces": lambda: "Why?" + " " * (SIZE - 5) + "x",
    "a colon before spaces": lambda: "Note:" + " " * (SIZE - 6) + "x",
    "a bracket before spaces": lambda: "(see" + " " * (SIZE - 5) + "x",
    "backticks": lambda: "`" * SIZE,
    "a code fence never closed": lambda: "```" + repeated("x ")[: SIZE - 3],
    "Chinese": lambda: repeated("帮我看看这个日志"),
    "Chinese with spaces": lambda: repeated("中 "),
    "emoji": lambda: repeated("😀"),
    "a long link": lambda: "https://example.com/" + "a" * (SIZE - 20),
    "headings": lambda: repeated("# a\n"),
    "refs": lambda: repeated("{owner:o1a2b3c} "),
    "envelopes": lambda: repeated('<message from="owner" type="message">'),
}


@pytest.mark.parametrize("shape", list(SHAPES))
def test_each_scan_of_the_owners_words_stays_linear(shape):
    """The scans that read the owner's words whole on their way, one by one, each within
    SCAN_BUDGET: their language, their envelope, a title from them, whether they ask back,
    ask for work in place or for something risky, name pull requests to act on or a share link
    alone, the workers they are related to, a worker's id in them, and a team's name."""
    text = SHAPES[shape]()
    docs = {
        f"w{n}": {"title": f"Fix the build {n}", "task": "Fix the failing build step",
                  "messages": "Read the log"}
        for n in range(50)
    }  # fmt: skip
    scans = {
        "language": lambda: envelope.language(text),
        "wrap": lambda: envelope.wrap("owner", "message", text, ref="o1a2b3c"),
        "inert": lambda: envelope.inert(text),
        "owner_text": lambda: envelope.owner_text(envelope.wrap("owner", "message", text)),
        "a title": lambda: envelope.clean_title(text),
        "a question back": lambda: asks.asks_back(text),
        "in place": lambda: tools.in_place_words(text),
        "risky": lambda: tools.risky(text),
        "pull requests to act on": lambda: tools.acted_pulls(text, "Read the paste"),
        "a share link alone": lambda: sharing.link_alone(text),
        "related workers": lambda: catalog.rank(text, docs),
        "a worker's id": lambda: peers.RAW_ID.sub("", text),
        "a team's name": lambda: team_names.goal_name(text, ["Read the log", "Fix the build"]),
    }
    slow = {}
    for name, scan in scans.items():
        began = time.perf_counter()
        scan()
        if (took := time.perf_counter() - began) > SCAN_BUDGET:
            slow[name] = round(took, 3)
    assert not slow, (shape, slow)


@pytest.mark.parametrize("shape", list(SHAPES))
def test_each_step_from_the_owners_send_to_their_agent_stays_fast(app_client, shape):
    """Home, a worker's chat, @worker, a follow-up, changes asked, an answer (on its card and in
    the chat), a decision in the chat, Tell the team, a cancel's and a retry's words, a rename,
    a label, a session continued here, the Router handing their words on by ref, and the turns
    that read them: each step within STEP_BUDGET."""
    sign_in(app_client)
    runtime = app_client.app.state.runtime
    router = runtime.router_id()
    text = SHAPES[shape]()
    steps: dict[str, float] = {}

    def step(name, run):
        began = time.perf_counter()
        result = run()
        steps[name] = time.perf_counter() - began
        return result

    def post(path, refused=False, **body):
        """`refused`: a title it may refuse (one that says nothing it delivers), its answer as
        fast."""
        answer = app_client.post(path, json=body, headers=ORIGIN)
        assert answer.status_code == 200 or (refused and answer.status_code < 500), (
            path, answer.status_code, answer.text[:300]
        )  # fmt: skip
        return answer.json()

    def tool(name, caller, **arguments):
        found = next(t for t in runtime.options(runtime.store.session(caller))["tools"]
                     if t.name == name)  # fmt: skip
        invocation = ToolInvocation(session_id=caller, tool_call_id="t1", tool_name=name,
                                    arguments=arguments)  # fmt: skip
        result = app_client.portal.call(lambda: found.handler(invocation))
        assert result.result_type != "failure", (name, result.error)
        return result

    def turn(session_id):
        """Its agent's turn on what it was sent: its start, a reply, its end."""
        session = app_client.fake.sessions[runtime.store.get(f"copilot:{session_id}") or session_id]

        async def run():
            session.emit("user.message", content=session.raw_sent[-1])
            session.emit("assistant.message", content="On it.")
            session.emit("session.idle")
            await settle(runtime)

        app_client.portal.call(run)

    def report(worker, task, **said):
        app_client.portal.call(lambda: call_tool(runtime, "report", worker, task_id=task, **said))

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
    app_client.portal.call(lambda: call_tool(runtime, "ask_decision", worker,
                                             question="Symbol before or after?"))  # fmt: skip
    step("a decision in its chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    turn(worker)
    made = tool("spawn_worker", router, title="Use the token", why_new="t",
                instructions="Use the token", works_with=[task])  # fmt: skip
    other = json.loads(made.text_result_for_llm)
    [team] = app_client.get("/api/state").json()["teams"]
    step("Tell the team", lambda: post(f"/api/teams/{team['id']}/tell", text=text,
                                       to=[other["task_id"]], key="k1"))  # fmt: skip
    step("a team's page", lambda: app_client.get(f"/api/teams/{team['id']}"))
    step("a cancel's reason", lambda: post(f"/api/tasks/{other['task_id']}/cancel", text=text))
    step("a retry's words", lambda: post(f"/api/tasks/{other['task_id']}/retry", text=text))
    step("a rename", lambda: post(f"/api/tasks/{task}/rename", refused=True, text=text))
    step("a label", lambda: post(f"/api/sessions/{worker}/label", refused=True, text=text))
    step("Home's timeline", lambda: app_client.get(f"/api/sessions/{router}/messages?limit=400"))
    step("the state", lambda: app_client.get("/api/state"))
    app_client.fake.sessions["ext-9"] = FakeSession("ext-9", {})
    app_client.fake.metas = [external()]
    step("a session continued here", lambda: post("/api/external/ext-9/messages", text=text))
    slow = {name: round(took, 3) for name, took in steps.items() if took > STEP_BUDGET}
    assert not slow, (shape, slow)


def external():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    when = datetime(2026, 12, 1, tzinfo=UTC)
    return SimpleNamespace(session_id="ext-9", summary="Read the log", is_remote=False,
                           modified_time=when, context=None)  # fmt: skip
