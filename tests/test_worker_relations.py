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
