"""A worker's relations in its own chat (owner, 0.1.64): what it and other workers told, asked and
answered each other is a line each in its Work (its own answers too), counted by worker for the
map above it; its intro note names who it works with, never by id; and each worker has a color
of its own, given in turn, so those started together never share one."""

import json

from conftest import call_tool, settle
from fastapi.testclient import TestClient


async def spawn(runtime, router, title, **extra):
    result = await call_tool(
        runtime, "spawn_worker", router, title=title, instructions=title, why_new="test", **extra
    )
    await settle(runtime)
    return json.loads(result.text_result_for_llm)["session_id"]


def view_of(runtime, session_id):
    return runtime.view(runtime.store.session(session_id))


async def question_of(runtime, asker, target, words):
    asked = await call_tool(runtime, "ask_session", asker, session_id=target, question=words)
    return asked.text_result_for_llm.split("(")[1].split(")")[0]


async def test_its_own_answer_is_a_line_in_its_chat_and_the_router_copy_is_one(harness):
    """Its answer to another worker's question is in its own chat (it was only a step), as what
    it told or asked is; the asker gets it as before, the Router one passive copy."""
    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token scout")
    writer = await spawn(runtime, router, "Token writer")
    question = await question_of(runtime, writer, scout, "Read or write scope?")
    await call_tool(runtime, "answer_session", scout, question_id=question, answer="Read only.")
    [reply] = [m for m in harness.store.messages(scout) if m["kind"] == "reply"]
    assert reply["text"] == "Read only."
    assert reply["meta"]["target"] == writer and reply["meta"]["question_id"] == question
    assert not reply["meta"].get("prompt")  # A record, never sent to anyone.
    [got] = [m for m in harness.store.messages(writer) if m["meta"].get("answered_by") == scout]
    assert got["text"] == "Read only."
    copies = [m for m in harness.store.messages(router) if m["kind"] == "peer"]
    assert [m["meta"]["peer_kind"] for m in copies] == ["asked", "answered"]
    assert not runtime.store.session(scout)["unread"]


async def test_its_own_answer_record_reaches_no_agent(harness):
    """Review, 0.1.64: the record of its answer is the owner's to read only. The Router's
    read_session lists it as on v0.1.63 (a step, no "reply"); the Watchdog's packet, a search
    for a worker and the brief of its work for another agent leave it out; and no agent is
    given its words but the asker (its answer, as before)."""
    from chiefofstaff.watchdog import review_packet

    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token scout")
    writer = await spawn(runtime, router, "Token writer")
    question = await question_of(runtime, writer, scout, "Read or write scope?")
    answer = "Scope zebracorn-read only."
    await call_tool(runtime, "answer_session", scout, question_id=question, answer=answer)
    assert [m["kind"] for m in harness.store.messages(scout)].count("reply") == 1
    read = await call_tool(runtime, "read_session", router, session_id=scout)
    told = read.text_result_for_llm
    assert "reply:" not in told and answer not in told, told
    packet = review_packet(runtime.store.session(scout), harness.store.messages(scout), ["x"], 0)
    assert answer not in packet, packet
    assert not runtime.workers.find("zebracorn")
    brief = await runtime.handoff_summary(runtime.store.session(scout), "codex")
    assert answer not in brief, brief
    given = {
        key: "\n".join(str(sent) for sent in session.sent)
        for key, session in harness.client.sessions.items()
    }
    has_it = [key for key, sent in given.items() if answer in sent]
    writer_key = harness.store.get(f"copilot:{writer}") or writer
    assert has_it == [writer_key], (has_it, writer_key)


async def test_exchanges_count_every_message_with_each_worker_by_kind_and_latest(harness):
    """By worker, newest first: how many messages passed (both ways), of which kinds, and the
    latest; with a worker of another request too; never the Router's answers."""
    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token scout")
    writer = await spawn(runtime, router, "Token writer")
    other = await spawn(runtime, router, "Billing export")
    await call_tool(runtime, "tell_session", scout, session_id=writer, text="Token in vault.")
    question = await question_of(runtime, writer, scout, "Read or write scope?")
    await call_tool(runtime, "answer_session", scout, question_id=question, answer="Read only.")
    await call_tool(runtime, "tell_session", other, session_id=scout, text="Export moved.")
    # The Router's answer to a question asked of it is no exchange between workers.
    asked_router = await question_of(runtime, scout, router, "Who owns the vault?")
    await call_tool(runtime, "answer_session", router, question_id=asked_router, answer="Ops.")
    found = runtime.peers.exchanges(scout)
    assert [entry["id"] for entry in found] == [other, writer]
    billing, token = found
    assert billing["count"] == 1 and billing["kinds"] == {"told:in": 1}
    assert billing["last"]["rel"] == "told" and billing["last"]["dir"] == "in"
    assert token["count"] == 3
    assert token["kinds"] == {"told:out": 1, "asked:in": 1, "answered:out": 1}
    [reply] = [m for m in harness.store.messages(scout) if m["kind"] == "reply"]
    assert token["last"] == {"rel": "answered", "dir": "out", "message": reply["id"],
                             "at": reply["created_at"]}  # fmt: skip
    assert token["label"] == "Token writer" and not token["closed"]
    assert token["face"] == view_of(runtime, writer)["face"]
    # From the other side: the same messages, the other way.
    [back] = runtime.peers.exchanges(writer)
    assert back["id"] == scout
    assert back["kinds"] == {"told:in": 1, "asked:out": 1, "answered:in": 1}


async def test_a_closed_worker_stays_with_what_passed(harness):
    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token scout")
    writer = await spawn(runtime, router, "Token writer")
    await call_tool(runtime, "tell_session", scout, session_id=writer, text="Token in vault.")
    await runtime.workers.close(scout)
    [entry] = runtime.peers.exchanges(writer)
    assert entry["id"] == scout and entry["closed"] and entry["count"] == 1


async def test_the_intro_note_names_who_it_works_with_never_by_id(harness):
    """What the owner reads says who; the id stays in what the worker reads (it tells it with
    it)."""
    runtime = await harness.connect()
    router = harness.router_id
    scout = await spawn(runtime, router, "Token scout")
    task = runtime.tasks.current(scout)["id"]
    writer = await spawn(runtime, router, "Token writer", works_with=[task])
    [note] = [m for m in harness.store.messages(scout) if m["meta"].get("peer") == writer]
    assert "(worker:" not in note["text"] and note["text"].startswith("“Token writer” now works")
    assert f"(worker:{writer[:8]})" in note["meta"]["prompt"]


async def test_each_worker_has_a_color_given_in_turn_and_kept(harness):
    """Started together, never the same color; the same after a reload and once closed; a
    team's parts take the same colors in the same order."""
    from chiefofstaff.teams import FACES

    runtime = await harness.connect()
    router = harness.router_id
    workers = [await spawn(runtime, router, f"Part {n}") for n in range(len(FACES) + 1)]
    faces = [view_of(runtime, worker)["face"] for worker in workers]
    assert len(set(faces[: len(FACES)])) == len(FACES)
    assert all(face in FACES for face in faces)
    assert [view_of(runtime, worker)["face"] for worker in workers] == faces
    await runtime.workers.close(workers[0])
    [closed] = [row for row in runtime.snapshot()["closed"] if row["id"] == workers[0]]
    assert closed["face"] == faces[0]


def test_the_peers_route_needs_the_key(tmp_path):
    from conftest import FakeClient, FakeSlackMcp, FakeTokens

    from chiefofstaff.runtime import Runtime
    from chiefofstaff.sources.slack import SlackSource
    from chiefofstaff.web import create_app

    def factory(store, bus):
        async def notifier(title, text):
            pass

        runtime = Runtime(
            store, bus, backend_factory=lambda settings: FakeClient(), notifier=notifier
        )
        runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
        return runtime

    app = create_app(tmp_path / "data", "key", 8765, runtime_factory=factory)
    with TestClient(app, base_url="http://127.0.0.1:8765") as http:
        router = http.get("/api/state", headers={"X-Chief-Key": "key"}).json()
        router_id = next(s["id"] for s in router["sessions"] if s["role"] == "router")
        path = f"/api/sessions/{router_id}/peers"
        assert http.get(path).status_code == 401
        found = http.get(path, headers={"X-Chief-Key": "key"})
        assert found.status_code == 200 and found.json() == {"peers": []}


async def test_a_worker_s_face_is_read_once_and_given_in_one_write(harness, monkeypatch):
    """The state names every worker's face, each time it is sent: from memory once read, not a
    read per worker; a new one gets its face and the next turn in one write."""
    runtime = await harness.connect()
    router = harness.router_id
    workers = [await spawn(runtime, router, f"Part {n}") for n in range(3)]
    faces = [view_of(runtime, worker)["face"] for worker in workers]
    store = harness.store
    asked: list[str] = []
    real = store.get
    monkeypatch.setattr(store, "get", lambda key, *rest: asked.append(key) or real(key, *rest))
    state = runtime.snapshot()
    assert [s["face"] for s in state["sessions"] if s["id"] in workers] == faces
    assert not [key for key in asked if key.startswith("face")], asked
    store.create_session("w-new", "worker", "Part new", "idle")
    statements: list[str] = []
    store.db.set_trace_callback(statements.append)
    try:
        face = runtime.teams.face(store.session("w-new"))
    finally:
        store.db.set_trace_callback(None)
    assert face and face not in faces
    assert [s for s in statements if s.startswith("BEGIN")] == ["BEGIN "], statements
    assert runtime.teams.face({"id": "w-new"}) == face == store.get("face:w-new")


async def test_a_worker_waiting_for_another_s_word_names_it_for_its_map(harness):
    """Bug bash WK1, 0.1.64: the Footer writer, to wait until Find footer text told it the
    text, ended its turn waiting for it. Home said so; its map had no one until a message
    passed, and the Version writer's own node said running. Whom it waits for is in its view
    (its map's, and the other's), as long as it waits."""
    from test_round12_checkbacks import idle, turn

    runtime = await harness.connect()
    router = harness.router_id
    finder = await spawn(runtime, router, "Find footer text: notes-site")
    task = runtime.tasks.current(finder)["id"]
    writer = await spawn(runtime, router, "Footer writer: notes-site", works_with=[task])
    session = harness.session(writer)
    await turn(runtime, session)
    await idle(runtime, session, "Waiting for Find footer text to tell me the footer text.")
    assert harness.store.session(writer)["activity"].startswith("waiting for “Find footer")
    assert view_of(runtime, writer)["waits_for"] == [finder]
    assert "waits_for" not in view_of(runtime, finder)
    # Told, it goes on: it waits no more.
    await call_tool(runtime, "tell_session", finder, session_id=writer, text="Made with care.")
    session.emit("assistant.turn_start")
    await settle(runtime)
    assert "waits_for" not in view_of(runtime, writer)
    # Its report says it is blocked on it (E157): the same, until it reports again.
    blocked = "Blocked until Find footer text tells me the footer's link."
    await call_tool(runtime, "report", writer, status="blocked", summary=blocked)
    await idle(runtime, session)
    assert view_of(runtime, writer)["waits_for"] == [finder]
    await call_tool(runtime, "report", writer, status="progress", summary="Footer added.")
    assert "waits_for" not in view_of(runtime, writer)


async def test_a_result_handed_to_a_worker_is_counted_at_both_ends(harness):
    """Bug bash WK6: the UI worker's map said answered · 4 toward the API worker, the API
    worker's answered · 3 toward the UI worker: the result one handed the other was counted
    by the one that got it only. The latest name is the same both ways; a line's name shows
    the latest message in this chat (the result is in the other's)."""
    runtime = await harness.connect()
    router = harness.router_id
    api = await spawn(runtime, router, "Checkout API: the v2 endpoints")
    task = runtime.tasks.current(api)["id"]
    ui = await spawn(runtime, router, "Checkout UI: the v2 pages", works_with=[task])
    await call_tool(runtime, "tell_session", api, session_id=ui, text="Endpoints frozen.")
    await call_tool(runtime, "report", api, status="done", summary="The endpoints: docs/api.md.")
    await settle(runtime)
    [there] = runtime.peers.exchanges(ui)
    [here] = runtime.peers.exchanges(api)
    assert there["kinds"] == {"told:in": 1, "delivered:in": 1}
    assert here["kinds"] == {"told:out": 1, "delivered:out": 1}
    assert here["count"] == there["count"] == 2
    assert here["last"]["rel"] == there["last"]["rel"] == "delivered"
    assert (here["last"]["dir"], there["last"]["dir"]) == ("out", "in")
    [told] = [m for m in harness.store.messages(api) if m["kind"] == "tell"]
    assert here["last"]["message"] == told["id"]


async def test_a_wait_stays_on_the_map_once_its_parts_are_accepted(harness, monkeypatch):
    """Bug bash WK7: the Page editor's map lost the Release note that had waited on it once
    the owner accepted the parts (and Home no longer lists tasks finished days ago). The
    waits between its tasks and other workers' come with what passed: still on while one
    holds the other up, else waited on."""
    runtime = await harness.connect()
    router = harness.router_id
    editor = await spawn(runtime, router, "Page editor: notes-site")
    task = runtime.tasks.current(editor)["id"]
    note = await spawn(runtime, router, "Release note: notes-site", after=[task])
    waiting = runtime.tasks.current(note)["id"]
    [held] = runtime.peers.exchanges(editor)
    assert held["id"] == note and held["count"] == 0
    assert held["waits"] == [{"rel": "waits", "dir": "in", "pending": True, "task": waiting,
                              "on": task}]  # fmt: skip
    [holds] = runtime.peers.exchanges(note)
    assert holds["waits"] == [{"rel": "waits", "dir": "out", "pending": True, "task": waiting,
                               "on": task}]  # fmt: skip
    for one in (task, waiting):
        runtime.tasks.move(one, "done", result="Done.")
    # Long after: no task of theirs listed on Home.
    assert not runtime.tasks.listed()
    [held] = runtime.peers.exchanges(editor)
    assert held["waits"] == [{"rel": "waits", "dir": "in", "pending": False, "task": waiting,
                              "on": task}]  # fmt: skip
    [holds] = runtime.peers.exchanges(note)
    assert [wait["pending"] for wait in holds["waits"]] == [False]


async def test_a_worker_s_id_in_an_agent_s_words_never_reaches_the_owner_s_page(harness):
    """Bug bash WK8: the Page editor's report read "Asked the Build check worker (worker
    08f50ec6) which h1 text…": the model wrote its intro note's "(worker:08f50ec6)" again
    without the colon. Its card and its share show it without; the Router reads it as sent."""
    runtime = await harness.connect()
    router = harness.router_id
    checker = await spawn(runtime, router, "Run build check: notes-site")
    editor = await spawn(runtime, router, "Change h1: notes-site")
    task = runtime.tasks.current(editor)["id"]
    said = (
        f"Asked the Build check worker (worker {checker[:8]}) which h1 text to use; "
        f"worker:{checker[:8]} said Hello. worker deadbeef is no worker of ours."
    )
    await call_tool(runtime, "report", editor, status="done", summary=said)
    await settle(runtime)
    shown = runtime.task_actions.view(runtime.tasks.get(task))["result"]
    assert shown == (
        "Asked the Build check worker which h1 text to use; “Run build check” said Hello. "
        "worker deadbeef is no worker of ours."
    ), shown
    assert runtime.tasks.get(task)["result"] == said
    told = [m for m in harness.store.messages(router) if m["meta"].get("task_id") == task]
    assert any(said in m["text"] or said in (m["meta"].get("prompt") or "") for m in told)
