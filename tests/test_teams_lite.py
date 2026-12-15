"""Teams lite (teams-v2.md v3.1): passive stamps on what the Router makes for one owner request,
and what the owner sees of a team from them. Workers, the Router and delivery are as before."""

import json
import re
import sys
from pathlib import Path

from conftest import call_tool, settle
from test_fork import busy, new_task

from chiefofstaff.teams import FACES
from chiefofstaff.tools import TURN_REQUEST, MessageSession, SpawnWorker


async def owner_turn(harness, runtime, text: str) -> str:
    """The owner writes to the Router and its turn on that starts: the request's id."""
    router = harness.session(harness.router_id)
    message = await runtime.owner_send(harness.router_id, text)
    router.emit("user.message", content=router.raw_sent[-1])
    await settle(runtime)
    return str(message["id"])


async def event_turn(harness, runtime, text: str = "CI finished on api#7."):
    router = harness.session(harness.router_id)
    router.emit("user.message", content=f'<message from="system" type="event">\n{text}\n</message>')
    await settle(runtime)


async def spawn(runtime, router, title, **extra) -> dict:
    extra.setdefault("instructions", title)
    result = await call_tool(runtime, "spawn_worker", router, title=title, why_new="test", **extra)
    assert result.result_type != "failure", result
    return json.loads(result.text_result_for_llm)


def stamp(harness, task_id: str) -> str | None:
    return harness.store.get(f"req:{task_id}")


def with_of(harness, task_id: str) -> list[str]:
    return json.loads(harness.store.get(f"with:{task_id}") or "[]")


async def test_a_task_made_for_an_owner_request_has_it_and_one_made_on_an_event_none(harness):
    runtime = await harness.connect()
    router = harness.router_id
    request = await owner_turn(harness, runtime, "Ship checkout v2 for acme-shop: API and UI.")
    api = await spawn(runtime, router, "Checkout API: the v2 endpoints")
    ui = await spawn(runtime, router, "Checkout UI: the v2 pages", works_with=[api["task_id"]])
    assert stamp(harness, api["task_id"]) == stamp(harness, ui["task_id"]) == request
    assert json.loads(harness.store.get(f"reqtasks:{request}")) == [api["task_id"], ui["task_id"]]
    await event_turn(harness, runtime)
    later = await spawn(runtime, router, "Rerun the flaky check · api#7")
    assert stamp(harness, later["task_id"]) is None, "an event's turn: no request"
    # Outside any Router tool call (a click, a timer): never the turn that runs.
    await owner_turn(harness, runtime, "Something else entirely.")
    direct = await runtime.toolset.t_spawn_worker(
        SpawnWorker(title="Tidy the docs", instructions="Tidy", why_new="test"), router
    )
    assert stamp(harness, direct["task_id"]) is None


async def test_with_names_only_tasks_of_the_same_request(harness):
    runtime = await harness.connect()
    router = harness.router_id
    first = await owner_turn(harness, runtime, "Fix the token flow.")
    old = await spawn(runtime, router, "Rotate the API token")
    await owner_turn(harness, runtime, "Ship checkout v2: the API, then the UI and tests.")
    api = await spawn(runtime, router, "Checkout API: the v2 endpoints", works_with=["Tests later"])
    ui = await spawn(
        runtime,
        router,
        "Checkout UI: the v2 pages",
        works_with=["checkout API:  the v2 endpoints", old["task_id"]],
    )
    tests = await spawn(runtime, router, "Tests later", works_with=[f"worker:{ui['session_id']}"])
    assert stamp(harness, old["task_id"]) == first
    assert with_of(harness, ui["task_id"]) == [api["task_id"]], "by title; never another request"
    assert set(with_of(harness, tests["task_id"])) == {ui["task_id"], api["task_id"]}
    assert with_of(harness, api["task_id"]) == [tests["task_id"]], "named before it was made"
    assert harness.store.get(f"withpending:{stamp(harness, api['task_id'])}") is None
    # wants: keeps linking workers as before (peers.candidates): the API worker works with Tests.
    assert tests["session_id"] in runtime.peers.of(api["session_id"])


async def test_a_part_named_before_it_is_made_joins_its_team_when_made(harness):
    """The Router starts the parts of a request one after the other, the first naming in
    works_with one it has not started yet (by its short name): linked both ways when it is."""
    runtime = await harness.connect()
    router = harness.router_id
    request = await owner_turn(harness, runtime, "Generate a token and write it down.")
    writer = await spawn(
        runtime, router, "Token Writer: write the token into result.txt", works_with=["Token Scout"]
    )
    pending = json.loads(harness.store.get(f"withpending:{request}"))
    assert pending == [{"task": writer["task_id"], "name": "Token Scout"}]
    scout = await spawn(runtime, router, "Token Scout: generate a token")
    assert with_of(harness, writer["task_id"]) == [scout["task_id"]]
    assert with_of(harness, scout["task_id"]) == [writer["task_id"]]
    assert harness.store.get(f"withpending:{request}") is None
    [team] = teams_of(runtime)
    assert [member["task"] for member in team["members"]] == [writer["task_id"], scout["task_id"]]


async def test_a_name_no_task_of_its_request_comes_to_makes_no_team_and_goes(harness):
    """A name given before its task is made that a task of another request takes, or none
    does: no team; once no task of its request is open, the name is dropped."""
    runtime = await harness.connect()
    router = harness.router_id
    first = await owner_turn(harness, runtime, "Generate a token and write it down.")
    writer = await spawn(runtime, router, "Token Writer", works_with=["Token Scout"])
    helper = await spawn(runtime, router, "Token docs", works_with=["Ghost part"])
    await owner_turn(harness, runtime, "Also scout tokens for the other service.")
    await spawn(runtime, router, "Token Scout")
    assert with_of(harness, writer["task_id"]) == [], "a task of another request: never"
    assert teams_of(runtime) == []
    assert len(json.loads(harness.store.get(f"withpending:{first}"))) == 2, "kept while open"
    runtime.tasks.move(writer["task_id"], "cancelled")
    assert harness.store.get(f"withpending:{first}"), "its other task still open"
    runtime.tasks.move(helper["task_id"], "review")
    assert harness.store.get(f"withpending:{first}") is None, "none open: dropped"
    assert teams_of(runtime) == []


async def test_message_session_new_its_fork_and_compare_sides_have_the_request(harness):
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "Make the export.")
    made = await spawn(runtime, router, "Export the report")
    request = await owner_turn(harness, runtime, "Now the import too, and docs.")
    reply = await call_tool(
        runtime,
        "message_session",
        router,
        session_id=made["session_id"],
        earlier="keep",
        text="Also the import.",
        task="new",
        title="Import the report",
        why_new="more",
    )
    assert reply.result_type != "failure", reply
    task = runtime.tasks.current(made["session_id"])
    assert task["title"] == "Import the report" and stamp(harness, task["id"]) == request
    # A busy worker's new task goes to a second worker (its fork): the same request.
    worker = await busy(runtime, harness)
    forked = await owner_turn(harness, runtime, "And a CSV export.")
    second = await new_task(runtime, harness, worker, "Export CSV", "Add a CSV export.")
    assert second["session_id"] != worker
    assert stamp(harness, runtime.tasks.current(second["session_id"])["id"]) == forked
    # A Compare: a task per side, each of the request.
    token = TURN_REQUEST.set(forked)
    try:
        compared = await runtime.toolset.spawn_compare(
            SpawnWorker(title="Try the cache", instructions="Try", why_new="t"),
            router,
            ["copilot", "copilot"],
            TURN_REQUEST.get(),
        )
    finally:
        TURN_REQUEST.reset(token)
    sides = [side["task_id"] for side in compared["workers"]]
    assert len(sides) == 2 and {stamp(harness, side) for side in sides} == {forked}


async def test_a_replayed_start_keeps_the_request_it_was_asked_in(harness, monkeypatch):
    """A start refused for its agent and replayed later, while the Router answers another
    message: the request of its record, never the turn running then; none in it, none."""
    runtime = await harness.connect()
    first = await owner_turn(harness, runtime, "Fix the login test.")
    monkeypatch.setattr(runtime, "unready", lambda agent, why: {"status": "", "said": why})
    params = SpawnWorker(title="Fix the login test", instructions="Fix it", why_new="test")
    token = TURN_REQUEST.set(first)
    try:
        runtime.agent_refused_card(
            "codex", "Codex is not signed in.", params.model_dump(), request=TURN_REQUEST.get()
        )
    finally:
        TURN_REQUEST.reset(token)
    [(key, raw)] = harness.store.items("agentrefusal:").items()
    found = json.loads(raw)
    assert found["request"] == first
    await owner_turn(harness, runtime, "Something else entirely.")
    found["agent"] = "copilot"
    await runtime.resume_refused(key, found, after="started")
    [task] = [t for t in runtime.tasks.listed() if t["title"] == "Fix the login test"]
    assert stamp(harness, task["id"]) == first
    # A record from before (no request): no stamp, never the turn running now.
    old = {"agent": "copilot", "params": params.model_dump() | {"title": "Fix the sign-up test"}}
    harness.store.set("agentrefusal:k2", json.dumps(old))
    await runtime.resume_refused("k2", old, after="started")
    [task] = [t for t in runtime.tasks.listed() if t["title"] == "Fix the sign-up test"]
    assert stamp(harness, task["id"]) is None


async def test_every_replay_branch_passes_the_stored_request(harness, monkeypatch):
    """message_session's replay, the instead start and refusal_to_continuation (task="new"):
    each its record's request."""
    runtime = await harness.connect()
    router = harness.router_id
    first = await owner_turn(harness, runtime, "Export, then import.")
    made = await spawn(runtime, router, "Export the report")
    await owner_turn(harness, runtime, "Unrelated: the docs.")
    replay = MessageSession(
        session_id=made["session_id"],
        text="Also the import.",
        task="new",
        title="Import the report",
        why_new="more",
        earlier="keep",
    ).model_dump()
    record = {
        "agent": "copilot",
        "params": {"title": "Export the report"},
        "request": first,
        "worker": made["session_id"],
        "text": "Also the import.",
        "replay": replay,
    }
    harness.store.set("agentrefusal:k1", json.dumps(record))
    await runtime.resume_refused("k1", record, after="started")
    task = runtime.tasks.current(made["session_id"])
    assert task["title"] == "Import the report" and stamp(harness, task["id"]) == first
    params = SpawnWorker(title="Count the rows", instructions="Count", why_new="t").model_dump()
    held = {"agent": "codex", "params": params, "instead": "copilot", "request": first}
    harness.store.set("agentrefusal:k2", json.dumps(held))
    await runtime.answer_refusal("k2", "copilot")
    [task] = [t for t in runtime.tasks.listed() if t["title"] == "Count the rows"]
    assert stamp(harness, task["id"]) == first
    replay["title"] = "Sort the rows"
    record = {
        "agent": "codex",
        "params": {"title": "Export"},
        "request": first,
        "replay": replay,
        "worker": made["session_id"],
        "text": "Sort them.",
    }
    await runtime.refusal_to_continuation("k3", record, {"session_id": made["session_id"]})
    [task] = [t for t in runtime.tasks.listed() if t["title"] == "Sort the rows"]
    assert stamp(harness, task["id"]) == first


async def test_continue_with_stamps_only_what_every_piece_agrees_on(harness, monkeypatch):
    runtime = await harness.connect()
    router = harness.router_id
    monkeypatch.setattr(runtime, "handoff_summary", _summary)
    # Moved to another agent as Continue with… does; which one is beside the point here.
    monkeypatch.setattr(runtime, "continue_checks", lambda row, agent: None)
    first = await owner_turn(harness, runtime, "Export, then import.")
    one = await spawn(runtime, router, "Export the report")
    two = await spawn(runtime, router, "Import the report", works_with=[one["task_id"]])
    for made in (one, two):
        runtime.update_session(made["session_id"], status="idle")
    moved = await runtime.continue_on(one["session_id"], "copilot")
    assert stamp(harness, moved["task_id"]) == first, "the one task it replaces: its request"
    other = await owner_turn(harness, runtime, "Unrelated: the docs.")
    mixed = await runtime.continue_on(
        two["session_id"], "copilot", also="Docs too.", also_request=other
    )
    assert stamp(harness, mixed["task_id"]) is None, "an also of another request: none"
    third = await spawn(runtime, router, "Write the docs")
    runtime.update_session(third["session_id"], status="idle")
    old = await runtime.continue_on(third["session_id"], "copilot", also="And the FAQ.")
    assert stamp(harness, old["task_id"]) is None, "an also from a record without one: none"


async def _summary(row, agent):
    return f"Go on with {row['title']}."


async def test_an_exchange_is_stamped_with_its_tasks_and_listed_for_each(harness):
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "Rotate the token and use it.")
    scout = await spawn(runtime, router, "Rotate the API token")
    writer = await spawn(runtime, router, "Use the new token", works_with=[scout["task_id"]])
    await call_tool(
        runtime,
        "tell_session",
        scout["session_id"],
        session_id=writer["session_id"],
        text="The token is in vault:api/v2.",
    )
    asked = await call_tool(
        runtime,
        "ask_session",
        writer["session_id"],
        session_id=scout["session_id"],
        question="Which scope?",
    )
    question = re.search(r"\((q\w+)\)", asked.text_result_for_llm).group(1)
    tell = next(m for m in harness.store.messages(scout["session_id"]) if m["kind"] == "tell")
    ask = next(m for m in harness.store.messages(writer["session_id"]) if m["kind"] == "ask")
    assert (tell["meta"]["from_task"], tell["meta"]["to_task"]) == (
        scout["task_id"],
        writer["task_id"],
    )
    assert (ask["meta"]["from_task"], ask["meta"]["to_task"], ask["meta"]["question_id"]) == (
        writer["task_id"],
        scout["task_id"],
        question,
    )
    listed = json.loads(harness.store.get(f"xchg:{scout['task_id']}"))
    assert listed == [tell["id"], ask["id"]]
    assert json.loads(harness.store.get(f"xchg:{writer['task_id']}")) == [tell["id"], ask["id"]]
    peers = [m["meta"] for m in harness.store.messages(router) if m["kind"] == "peer"]
    assert [(p["from_task"], p["to_task"]) for p in peers] == [
        (scout["task_id"], writer["task_id"]),
        (writer["task_id"], scout["task_id"]),
    ]


async def test_an_ambiguous_recipient_gets_no_to_task_and_lists_keep_the_latest(harness):
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "Export it.")
    one = await spawn(runtime, router, "Export the report")
    await owner_turn(harness, runtime, "Import it.")
    two = await spawn(runtime, router, "Import the report")
    await owner_turn(harness, runtime, "And sort it.")
    await call_tool(
        runtime,
        "message_session",
        router,
        session_id=two["session_id"],
        text="Also sort.",
        task="new",
        title="Sort the rows",
        why_new="more",
        earlier="keep",
    )
    await call_tool(
        runtime, "tell_session", one["session_id"], session_id=two["session_id"], text="FYI."
    )
    tell = next(m for m in harness.store.messages(one["session_id"]) if m["kind"] == "tell")
    assert "to_task" not in tell["meta"], "two open tasks, neither of its request"
    harness.store.set(f"xchg:{one['task_id']}", json.dumps(list(range(500))))
    runtime.teams_lite.exchanged(900, {"from_task": one["task_id"]})
    assert json.loads(harness.store.get(f"xchg:{one['task_id']}")) == [*range(1, 500), 900]


def test_every_task_creation_says_its_request_or_why_none():
    """A new tasks.create( path must stamp its request or say why it has none."""
    source = Path(__file__).parents[1] / "src" / "chiefofstaff"
    missing = []
    for path in source.glob("*.py"):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if "self.tasks.create(" not in line:
                continue
            call = "\n".join(lines[index : index + 12])
            call = call[: call.find(")\n") + 1] if ")\n" in call else call
            before = "\n".join(lines[max(0, index - 3) : index])
            if "request=" not in call and "No request:" not in before:
                missing.append(f"{path.name}:{index + 1}")
    assert not missing, missing


def teams_of(runtime) -> list[dict]:
    return runtime.snapshot()["teams"]


def parts(team) -> list[tuple[str, str]]:
    return [(member["name"], member["avatar"]) for member in team["members"]]


async def test_a_request_split_into_parts_is_one_team_named_from_its_words(harness):
    runtime = await harness.connect()
    router = harness.router_id
    request = await owner_turn(
        harness,
        runtime,
        "Ship checkout v2 for acme-shop: the API and the UI side by side, then end-to-end tests.",
    )
    api = await spawn(runtime, router, "Checkout API: the v2 endpoints")
    ui = await spawn(
        runtime, router, "Checkout UI: the v2 pages", works_with=["Checkout API: the v2 endpoints"]
    )
    tests = await spawn(
        runtime, router, "Checkout tests: end to end", after=[api["task_id"], ui["task_id"]]
    )
    [team] = teams_of(runtime)
    assert team["id"] == f"team-{request}-{api['task_id']}"
    assert team["request"]["id"] == request and team["request"]["text"].startswith("Ship checkout")
    assert team["goal"] == "Ship checkout v2 for acme-shop"
    assert parts(team) == [("Checkout API", "A"), ("Checkout UI", "U"), ("Checkout tests", "T")]
    assert [m["task"] for m in team["members"]] == [api["task_id"], ui["task_id"], tests["task_id"]]
    # Each part its worker's own color, given in turn (0.1.64): never two alike in a team.
    assert [m["color"] for m in team["members"]] == list(FACES[:3])
    assert [m["color"] for m in team["members"]] == [
        runtime.teams.face(runtime.store.session(m["session"])) for m in team["members"]
    ]
    assert sorted((e["kind"], e["from"], e["to"], e["state"]) for e in team["edges"]) == sorted(
        [
            ("after", api["task_id"], tests["task_id"], "pending"),
            ("after", ui["task_id"], tests["task_id"], "pending"),
        ]
    )
    assert team["seen"] is None and team["waiting"] == []
    assert runtime.snapshot()["past_teams"] == 0


async def test_b4_a_team_made_or_changed_asks_the_page_to_read_it_again(harness):
    """B4 (0.1.66 RC4's live QA): a team made after Home was opened never showed there until a
    reload: the page has teams only from a read of the whole state, and nothing asked for one.
    The page is told (a state event) when a request's tasks become a team, when a part joins
    it and when its parts exchange a note; never for a part's progress, which its task's own
    event tells."""
    runtime = await harness.connect()
    router = harness.router_id
    told: list[str] = []
    publish = runtime.publish_state

    def publish_state():
        told.append(sys._getframe(1).f_code.co_name)
        publish()

    runtime.publish_state = publish_state
    teams = lambda: told.count("mark_changes")  # noqa: E731
    await owner_turn(harness, runtime, "Ship checkout v2: the API and the UI side by side.")
    api = await spawn(runtime, router, "Checkout API: the v2 endpoints")
    await settle(runtime)
    assert teams() == 0, "one task: no team"
    ui = await spawn(runtime, router, "Checkout UI: the v2 pages", works_with=[api["task_id"]])
    await settle(runtime)
    assert teams() == 1, "a team made: the page reads it"
    runtime.tasks.update(api["task_id"], progress="The endpoints answer.")
    await settle(runtime)
    assert teams() == 1, "a part's progress: its task's own event"
    await call_tool(runtime, "tell_session", api["session_id"], session_id=ui["session_id"],
                    text="The v2 endpoints are up.")  # fmt: skip
    await settle(runtime)
    assert teams() == 2, "its newest exchange: its row says it"
    await spawn(runtime, router, "Checkout tests: end to end", after=[api["task_id"]])
    await settle(runtime)
    assert teams() == 3, "a part joined"
    [team] = teams_of(runtime)
    assert len(team["members"]) == 3


async def bridge(harness, runtime, order: str) -> list[dict]:
    router = harness.router_id
    await owner_turn(harness, runtime, "Two pairs, then one piece joining them.")
    one = await spawn(runtime, router, "Alpha one")
    two = await spawn(runtime, router, "Alpha two", works_with=[one["task_id"]])
    if order == "bridge-last":
        three = await spawn(runtime, router, "Beta one")
        four = await spawn(runtime, router, "Beta two", after=[three["task_id"]])
        await spawn(runtime, router, "Gamma bridge", works_with=["Alpha two", "Beta two"])
    else:
        bridge = await spawn(runtime, router, "Gamma bridge", works_with=["Alpha two"])
        three = await spawn(runtime, router, "Beta one")
        four = await spawn(
            runtime, router, "Beta two", after=[three["task_id"]], works_with=[bridge["task_id"]]
        )
    assert two and four
    return teams_of(runtime)


async def test_a_bridge_task_makes_one_team_whichever_order(harness, tmp_path):
    from conftest import Harness

    runtime = await harness.connect()
    [team] = await bridge(harness, runtime, "bridge-last")
    assert len(team["members"]) == 5
    other = Harness(tmp_path / "other")
    runtime = await other.connect()
    [team] = await bridge(other, runtime, "bridge-first")
    assert len(team["members"]) == 5


async def test_what_is_not_a_deliberate_link_of_one_request_makes_no_team(harness):
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "Export and import, separately.")
    await spawn(runtime, router, "Export the report")
    await spawn(runtime, router, "Import the report")
    assert teams_of(runtime) == [], "two tasks of one request, no link"
    await owner_turn(harness, runtime, "Fix the token flow.")
    await spawn(runtime, router, "Rotate the API token", works_with=["Use the new token"])
    await owner_turn(harness, runtime, "Use the new token in the client.")
    # Its worker's wants: names this title (stale, another request): linked as before, no team.
    later = await spawn(
        runtime, router, "Use the new token", instructions="Use what Rotate the API token made."
    )
    assert runtime.peers.of(later["session_id"]), "workers linked as in 0.1.56"
    assert teams_of(runtime) == [], "a stale wants: or a title mentioned: no team"
    # All of a request's tasks in one worker: no team.
    await owner_turn(harness, runtime, "Plan then write.")
    plan = await spawn(runtime, router, "Plan the rollout")
    await call_tool(
        runtime,
        "message_session",
        router,
        session_id=plan["session_id"],
        task="new",
        text="Then write it.",
        title="Write the rollout",
        why_new="next",
        earlier="keep",
    )
    assert teams_of(runtime) == []
    # A worker's discovered wait links workers (as before), never a team.
    runtime.peers.waiting_on(later["session_id"], "I wait for Rotate the API token.")
    assert teams_of(runtime) == []


async def test_workers_of_two_requests_that_talk_are_no_team_and_a_held_question_comes_once(
    harness,
):
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "Research billing.")
    expert = await spawn(runtime, router, "Billing research")
    await owner_turn(harness, runtime, "Fix the invoice bug.")
    asker = await spawn(runtime, router, "Invoice bug")
    await call_tool(
        runtime,
        "tell_session",
        expert["session_id"],
        session_id=asker["session_id"],
        text="Invoices live in billing.inv.",
    )
    asked = await call_tool(
        runtime,
        "ask_session",
        asker["session_id"],
        session_id=expert["session_id"],
        question="Which column?",
    )
    question = re.search(r"\((q\w+)\)", asked.text_result_for_llm).group(1)
    assert teams_of(runtime) == []
    runtime.update_session(asker["session_id"], status="idle")  # Its turn ended, to wait.
    harness.store.execute("UPDATE questions SET asked=asked-45*60 WHERE id=?", (question,))
    [held] = runtime.snapshot()["held_questions"]
    assert (held["id"], held["team"], held["minutes"], held["blocks"]) == (question, "", 45, True)
    said = await runtime.teams_lite.nudge(question)
    assert said == "Nudged “Billing research”: “Invoice bug” waits for its answer."
    assert runtime.snapshot()["held_questions"][0]["nudged"]


async def test_a_part_continued_outside_its_request_has_moved_out(harness, monkeypatch):
    runtime = await harness.connect()
    router = harness.router_id
    monkeypatch.setattr(runtime, "handoff_summary", _summary)
    monkeypatch.setattr(runtime, "continue_checks", lambda row, agent: None)
    await owner_turn(harness, runtime, "Export, then import.")
    one = await spawn(runtime, router, "Export the report")
    two = await spawn(runtime, router, "Import the report", after=[one["task_id"]])
    for made in (one, two):
        runtime.update_session(made["session_id"], status="idle")
    inside = await runtime.continue_on(one["session_id"], "copilot")
    [team] = teams_of(runtime)
    first = team["members"][0]
    assert (first["id"], first["task"], first["tasks"]) == (
        one["task_id"],
        inside["task_id"],
        [one["task_id"], inside["task_id"]],
    )
    assert first["name"] == "Export the report" and first["moved_out"] is None
    other = await owner_turn(harness, runtime, "Unrelated: docs.")
    runtime.update_session(two["session_id"], status="idle")
    outside = await runtime.continue_on(
        two["session_id"], "copilot", also="Docs.", also_request=other
    )
    [team] = teams_of(runtime)
    moved = team["members"][1]
    assert moved["task"] == two["task_id"]
    assert moved["moved_out"] == {
        "task": outside["task_id"],
        "title": "Import the report",
        "session": outside["session_id"],
    }
    assert stamp(harness, outside["task_id"]) is None


async def test_a_moved_out_part_keeps_its_team_with_what_waited_on_it(harness, monkeypatch):
    """Continue with… moves what waited on a part onto its continuation (outside the request):
    still a link to the part it was, so the team stays, the part moved out."""
    runtime = await harness.connect()
    router = harness.router_id
    monkeypatch.setattr(runtime, "handoff_summary", _summary)
    monkeypatch.setattr(runtime, "continue_checks", lambda row, agent: None)
    await owner_turn(harness, runtime, "Export, then import.")
    one = await spawn(runtime, router, "Sales report export")
    two = await spawn(runtime, router, "Warehouse import", after=[one["task_id"]])
    other = await owner_turn(harness, runtime, "Also archive.")
    runtime.update_session(one["session_id"], status="idle")
    made = await runtime.continue_on(
        one["session_id"], "copilot", also="Archive.", also_request=other
    )
    assert [d["id"] for d in runtime.tasks.deps(two["task_id"])] == [made["task_id"]]
    [team] = teams_of(runtime)
    assert [m["moved_out"]["task"] if m["moved_out"] else "" for m in team["members"]] == [
        made["task_id"],
        "",
    ]
    assert [(e["from"], e["to"], e["state"]) for e in team["edges"]] == [
        (one["task_id"], two["task_id"], "pending")
    ]


async def test_a_seen_mark_is_kept_as_given_first_look_per_key(harness):
    runtime = await harness.connect()
    team = "team-12-tabcdef0"
    first = runtime.teams_lite.seen(team, "k1")
    assert runtime.teams_lite.seen(team, "k1") == first, "another tab: the first look stands"
    dismissed = runtime.teams_lite.seen(team, "k1", dismissed=True)
    assert dismissed == {**first, "dismissed": True}
    again = runtime.teams_lite.seen(team, "k2")
    assert again["key"] == "k2" and not again["dismissed"], "a new key: a new look"
    for bad in [("team-x", "k1"), (team, "K 1"), (team, "")]:
        try:
            runtime.teams_lite.seen(*bad)
        except ValueError:
            continue
        raise AssertionError(bad)


async def test_past_teams_come_a_page_at_a_time_by_request(harness, monkeypatch):
    from chiefofstaff import teams_lite

    runtime = await harness.connect()
    router = harness.router_id
    made = []
    for n in range(3):
        await owner_turn(harness, runtime, f"Job {n}: two parts.")
        one = await spawn(runtime, router, f"Job {n} part one")
        two = await spawn(runtime, router, f"Job {n} part two", works_with=[one["task_id"]])
        made.append((one, two))
    assert len(teams_of(runtime)) == 3
    monkeypatch.setattr(teams_lite, "WINDOW_DAYS", 0)
    for one, two in made:
        for task in (one, two):
            runtime.tasks.move(task["task_id"], "done", result="Done.")
    harness.store.execute("UPDATE tasks SET updated_at='2020-01-01', ended_at='2020-01-01'")
    runtime.teams_lite.loaded = 0
    snapshot = runtime.snapshot()
    assert snapshot["teams"] == [] and snapshot["past_teams"] == 3
    page = runtime.teams_lite.past(limit=2)
    assert [t["goal"] for t in page["teams"]] == ["Job 2", "Job 1"] and page["next"]
    rest = runtime.teams_lite.past(page["next"], limit=2)
    assert [t["goal"] for t in rest["teams"]] == ["Job 0"]


async def test_a_teams_history_is_only_what_its_parts_handed_each_other(harness):
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "Rotate the token and use it.")
    scout = await spawn(runtime, router, "Rotate the API token")
    writer = await spawn(runtime, router, "Use the new token", works_with=[scout["task_id"]])
    await owner_turn(harness, runtime, "Unrelated: billing.")
    other = await spawn(runtime, router, "Billing research")
    for n in range(3):  # A reused worker's exchanges about other work.
        await call_tool(
            runtime,
            "tell_session",
            other["session_id"],
            session_id=scout["session_id"],
            text=f"Billing note {n}.",
        )
    await call_tool(
        runtime,
        "tell_session",
        scout["session_id"],
        session_id=writer["session_id"],
        text="Handshake checks the signature; a bad one disconnects.",
    )
    asked = await call_tool(
        runtime,
        "ask_session",
        writer["session_id"],
        session_id=scout["session_id"],
        question="Thanks. Does /v2/cart return cents? The mock has both.",
    )
    question = re.search(r"\((q\w+)\)", asked.text_result_for_llm).group(1)
    [team] = teams_of(runtime)
    page = runtime.teams_lite.page(team["id"])
    talk = [i for i in page["items"] if i["kind"] in {"tell", "ask"}]
    assert [(i["kind"], i["from"], i["to"], i["title"], i["rest"]) for i in talk] == [
        (
            "ask",
            writer["task_id"],
            scout["task_id"],
            "Does /v2/cart return cents?",
            "The mock has both.",
        ),
        (
            "tell",
            scout["task_id"],
            writer["task_id"],
            "Handshake checks the signature",
            "A bad one disconnects.",
        ),
    ]
    assert talk[0]["question"] == question and talk[0]["status"] == "open"
    assert [i["kind"] for i in page["items"]][-1] == "request", "the request, oldest"
    assert {view["id"] for view in page["tasks"]} == {scout["task_id"], writer["task_id"]}


async def test_a_worker_has_one_short_name_everywhere_and_it_ends_on_a_whole_phrase(harness):
    """Bug bash WK5: a worker's short name was cut at 24 characters at a word ("Add status
    filter to", "Check prices in the") in its map, peer rows and Home's lines, while its team
    page named it otherwise ("Add status filter"); two parts could even share one ("Add status
    filter to" twice). A worker's short name is its part's name on its team page, everywhere;
    one in no team ends on a whole phrase; the owner's own name for it is the team page's too."""
    from chiefofstaff.teams import short_label

    assert short_label("Add status filter to list_orders · shop api") == "Add status filter"
    assert short_label("Check prices in the exported CSV") == "Check prices"
    assert short_label("Change h1 in site/index.html") == "Change h1"
    assert short_label("Log in") == "Log in", "a whole title is never shortened"
    runtime = await harness.connect()
    router = harness.router_id
    await owner_turn(harness, runtime, "In the shop repo, add filtering orders by status.")
    api = await spawn(runtime, router, "Add status filter to list_orders · shop api")
    page = await spawn(
        runtime, router, "Add status filter to orders page UI", works_with=[api["task_id"]]
    )
    notes = await spawn(
        runtime, router, "Add CHANGELOG.md for status filter", after=[api["task_id"]]
    )
    lone = await spawn(runtime, router, "Check prices in the exported CSV for rounding")
    await call_tool(runtime, "tell_session", api["session_id"], session_id=page["session_id"],
                    text="The parameter is status.")  # fmt: skip
    [team] = teams_of(runtime)
    named = {member["session"]: member["name"] for member in team["members"]}
    assert list(named.values()) == ["Add status filter", "Add status filter 2", "Add CHANGELOG.md"]
    views = {s["id"]: s for s in runtime.snapshot()["sessions"]}
    for session, name in named.items():
        assert views[session]["label"] == name
    assert views[lone["session_id"]]["label"] == "Check prices"
    [peer] = runtime.peers.exchanges(page["session_id"])
    assert peer["label"] == "Add status filter"
    # The owner's own name for one is its name on its team page too.
    runtime.teams.set_label(notes["session_id"], "Changelog")
    [team] = teams_of(runtime)
    assert [m["name"] for m in team["members"]][2] == "Changelog"
    assert runtime.view(harness.store.session(notes["session_id"]))["label"] == "Changelog"
    assert runtime.teams.set_label(notes["session_id"], "") == "Add CHANGELOG.md"


def member_tasks(team) -> list[str]:
    return [member["task"] for member in team["members"]]


async def invoice_pair(harness, runtime) -> tuple[str, dict, dict]:
    router = harness.router_id
    request = await owner_turn(
        harness, runtime, "Ship invoices v3: the API and the PDF side by side."
    )
    api = await spawn(runtime, router, "Invoices API: the v3 endpoints")
    pdf = await spawn(runtime, router, "Invoice PDF: the v3 layout", works_with=[api["task_id"]])
    return request, api, pdf


async def test_more_of_a_teams_request_joins_it_and_a_new_request_stays_apart(harness):
    """Owner report, Dec 14 23:03 (0.1.71, the same in 0.1.73's candidate): a team was started,
    and a worker started later for more of its work never joined it: the team stayed the workers
    it began with. The Router says so (part_of: a task or a worker of the team's request), from a
    later message of the owner's or an event's turn, for a new worker or more work for a part's
    worker: the task is filed under the team's request and joins it. A helper an event's turn
    starts for a part (works_with by its title) joins it too. A new request of the owner's that
    only waits on or works with a part stays apart, as do its own parts."""
    runtime = await harness.connect()
    router = harness.router_id
    request, api, pdf = await invoice_pair(harness, runtime)
    await owner_turn(harness, runtime, "Also have Codex add tests for that.")
    tests = await spawn(
        runtime,
        router,
        "Invoice tests: end to end",
        after=[api["task_id"], pdf["task_id"]],
        part_of=api["task_id"],
    )
    assert stamp(harness, tests["task_id"]) == request
    [team] = teams_of(runtime)
    assert member_tasks(team) == [api["task_id"], pdf["task_id"], tests["task_id"]]
    # The Router sees which tasks are a team's parts (what part_of names).
    listed = json.loads((await call_tool(runtime, "list_sessions", router)).text_result_for_llm)
    told = {task["task_id"]: task.get("team") for task in listed["tasks"]}
    assert told[pdf["task_id"]] == f"{team['goal']} (this part: {team['members'][1]['name']})"
    assert told[tests["task_id"]].endswith(f"(this part: {team['members'][2]['name']})")
    # More work for a part's worker, named by the worker: a part of its own on that worker.
    await owner_turn(harness, runtime, "And have the PDF worker add a CSV export.")
    told = await call_tool(runtime, "message_session", router, session_id=pdf["session_id"],
                           task="new", title="Invoice CSV export", text="Add a CSV export.",
                           why_new="more", earlier="keep",
                           part_of=f"worker:{pdf['session_id']}")  # fmt: skip
    assert told.result_type != "failure", told
    csv = runtime.tasks.current(pdf["session_id"])
    assert csv["title"] == "Invoice CSV export" and stamp(harness, csv["id"]) == request
    # A part asks for a helper; the Router's turn on its report starts one that works with it.
    await event_turn(harness, runtime, "PDF asked: a helper for the invoice fonts?")
    fonts = await spawn(
        runtime, router, "Invoice fonts: embed them", works_with=["Invoice PDF: the v3 layout"]
    )
    assert stamp(harness, fonts["task_id"]) == request
    [team] = teams_of(runtime)
    assert member_tasks(team) == [
        api["task_id"], pdf["task_id"], tests["task_id"], csv["id"], fonts["task_id"],
    ]  # fmt: skip
    assert team["id"] == f"team-{request}-{api['task_id']}", "the same team"
    # Look-alikes: a new request that waits on a part, and one of two parts of its own.
    other = await owner_turn(harness, runtime, "Deploy the docs site once the invoices API is in.")
    docs = await spawn(runtime, router, "Deploy the docs site", after=[api["task_id"]])
    assert stamp(harness, docs["task_id"]) == other
    pair = await owner_turn(harness, runtime, "Ship the referral program: the rules and the page.")
    rules = await spawn(runtime, router, "Referral rules: credit and limits")
    page = await spawn(runtime, router, "Referral page: share links", works_with=[rules["task_id"]])
    teams = {team["request"]["id"]: member_tasks(team) for team in teams_of(runtime)}
    assert teams == {
        request: [api["task_id"], pdf["task_id"], tests["task_id"], csv["id"], fonts["task_id"]],
        pair: [rules["task_id"], page["task_id"]],
    }
    # Only a worker's task: never a helper of Chief of Staff's own, nor one that is no task.
    refused = await spawn_refused(runtime, router, "Invoice notes", part_of="t0000000")
    assert "No task or worker t0000000" in refused


async def spawn_refused(runtime, router, title, **extra) -> str:
    result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                             why_new="test", **extra)  # fmt: skip
    assert result.result_type == "failure", result.text_result_for_llm
    return result.text_result_for_llm


async def test_work_that_grows_out_of_a_part_stays_in_its_team(harness, monkeypatch):
    """What grows out of a part is that part's team's: work split off it (by the Router or its
    worker), a replacement asked for in a message that asks for other work too (before, it moved
    out of the team), and a split undone leaves no part behind."""
    runtime = await harness.connect()
    router = harness.router_id
    request, api, pdf = await invoice_pair(harness, runtime)
    worker = pdf["session_id"]
    # The Router splits off more work the owner asked of a part (its follow-up's result).
    await call_tool(runtime, "report", worker, status="done", summary="The v3 layout is in.")
    await settle(runtime)
    await runtime.task_actions.follow_up(pdf["task_id"], "Also add a CSV export.")
    await call_tool(runtime, "report", worker, status="done", task_id=pdf["task_id"],
                    summary="The CSV export is in too.")  # fmt: skip
    split = await call_tool(runtime, "split_task", router, task_id=pdf["task_id"],
                            title="Add the CSV export to invoices")  # fmt: skip
    assert split.result_type == "success", split.text_result_for_llm
    [csv] = [t for t in runtime.tasks.for_session(worker) if t["id"] != pdf["task_id"]]
    assert stamp(harness, csv["id"]) == request
    # Its worker files work apart from its task as a task of its own.
    await call_tool(runtime, "report", api["session_id"], status="done",
                    summary="Webhook signatures are in.",
                    new_task_title="Sign the invoice webhooks")  # fmt: skip
    [signed] = [
        t for t in runtime.tasks.for_session(api["session_id"]) if t["id"] != api["task_id"]
    ]
    assert stamp(harness, signed["id"]) == request
    [team] = teams_of(runtime)
    assert member_tasks(team) == [api["task_id"], pdf["task_id"], csv["id"], signed["id"]]
    # A failed part replaced at the owner's word, in a message that asks for more besides.
    await call_tool(runtime, "report", api["session_id"], status="failed", task_id=api["task_id"],
                    summary="The API's migrations fail.")  # fmt: skip
    await owner_turn(harness, runtime, "Have a new worker redo the API. And tidy the README.")
    again = await spawn(
        runtime, router, "Invoices API: the v3 endpoints, again", replaces=[api["task_id"]]
    )
    readme = await spawn(runtime, router, "Tidy the README")
    assert stamp(harness, again["task_id"]) == request
    [team] = teams_of(runtime)
    first = team["members"][0]
    assert (first["task"], first["tasks"], first["moved_out"]) == (
        again["task_id"], [api["task_id"], again["task_id"]], None,
    )  # fmt: skip
    assert readme["task_id"] not in [t for m in team["members"] for t in m["tasks"]]
    # The split undone: its work back in the part, no part left for it.
    runtime.task_actions.merge_back(csv["id"])
    [team] = teams_of(runtime)
    assert member_tasks(team) == [again["task_id"], pdf["task_id"], signed["id"]]
    assert stamp(harness, csv["id"]) is None


async def test_a_part_that_joins_a_team_says_so_on_homes_routing_line(harness):
    """Live 0.1.73 run (L7, T-3): nothing on Home said a worker started later had joined the
    team; only the Teams row's new segment showed it. Its routing line says so, one line as the
    other routing updates: a worker started later for more of a team's request, a helper an
    event's turn started for a part, more work for a part's worker. Never the parts a team
    starts with, nor a new request's."""
    harness.store.save_settings(harness.store.settings().model_copy(update={"max_workers": 100}))
    runtime = await harness.connect()
    router = harness.router_id
    _, api, pdf = await invoice_pair(harness, runtime)
    [team] = teams_of(runtime)
    joined = f", joining \u201c{team['goal']}\u201d"

    def notices() -> list[str]:
        return [m["text"] for m in harness.store.messages(router) if m["kind"] == "notice"]

    assert not [text for text in notices() if "joining" in text], "a team's first parts"
    await owner_turn(harness, runtime, "Also have another worker add a short FAQ for that.")
    await spawn(runtime, router, "Draft short invoice FAQ", part_of=api["task_id"],
                context_from=[api["task_id"]])  # fmt: skip
    assert (
        notices()[-1] == f"Started \u201cDraft short invoice FAQ\u201d{joined} · new because test"
    )
    await event_turn(harness, runtime, "PDF asked: a helper for the invoice fonts?")
    await spawn(runtime, router, "Invoice fonts: embed them",
                works_with=["Invoice PDF: the v3 layout"])  # fmt: skip
    assert notices()[-1] == (
        f"Started \u201cInvoice fonts: embed them\u201d{joined} · new because test"
    )
    await owner_turn(harness, runtime, "And have the PDF worker add a CSV export.")
    name = runtime.display_title(harness.store.session(pdf["session_id"]))
    told = await call_tool(runtime, "message_session", router, session_id=pdf["session_id"],
                           task="new", title="Invoice CSV export", text="Add a CSV export.",
                           why_new="more", earlier="keep", part_of=pdf["task_id"])  # fmt: skip
    assert told.result_type != "failure", told
    assert notices()[-1] == (
        f"New task \u201cInvoice CSV export\u201d for the worker of \u201c{name}\u201d{joined}"
        " · new because more"
    )
    await owner_turn(harness, runtime, "Separately, look up which weather APIs have a free tier.")
    await spawn(runtime, router, "Find weather APIs with free tiers")
    assert (
        notices()[-1] == "Started \u201cFind weather APIs with free tiers\u201d · new because test"
    )
