"""0.1.80, r80-slack-429: the owner's 0.1.79 log had 56 "Slack watcher failed … 429 Too Many
Requests" streaks in 6.5 hours (slack_search_public_and_private). Slack's search allows a user 10
requests a minute ("sustained usage at or above this rate will hit daily user limits", its
assistant.search.context page), and a 429 says how long to wait (Retry-After). Chief of Staff
heeded neither: the 429's Retry-After was dropped (SlackMcp turned it into words), the watcher's
reads between polls (poll_hot, every FAST_SECONDS) went on through a failing streak, and each
poll searched three times (to:me, <@you>, hasmy::emoji:). Now a 429 is waited out as long as Slack
asks, nothing is read between polls while they fail, and the watcher's own searches stay well
under Slack's limit.

At rest, too, each call to Slack's MCP server opened a session of its own and ended it: initialize,
notifications/initialized, the stream of Slack's own messages (GET), the call, DELETE: 4 to 6
requests for one. One session serves them now, kept across polls, one call at a time."""

import asyncio
import contextvars
import json
import logging
import threading
import time
from contextlib import asynccontextmanager

import anyio
import pytest
import uvicorn
from conftest import FakeSlackMcp, FakeTokens, slack_tool
from mcp.shared.exceptions import McpError
from mcp.types import CONNECTION_CLOSED, CallToolResult, ErrorData, TextContent
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_send import free_port
from test_slack_source import FakeHost

from chiefofstaff import bounded
from chiefofstaff.models import Settings
from chiefofstaff.sources import slack as slack_module
from chiefofstaff.sources.slack import (
    PLACES,
    SEARCH_TOOL,
    SEND_TOOL,
    Held,
    SentUnknownError,
    SlackError,
    SlackMcp,
    SlackSource,
)
from chiefofstaff.store import Store


class SlackHere:
    """Slack's MCP server (Streamable HTTP, with sessions as it keeps them: an id each, a request
    on one it ended answered `gone`) and its Web API, here: each request counted ("initialize",
    "tools/call", "GET", "DELETE", "web:<method>"), a 429 with Retry-After where `limited` says (by
    MCP method, or "web:<method>"), calls held while `holding` (the session's DELETE too while
    `delete_held`), and how many calls were under way at once, at most."""

    ANSWER = '{"messages": "", "pagination_info": ""}'

    def __init__(self):
        self.requests: list[str] = []
        self.limited: dict[str, str] = {}
        self.sessions: set[str] = set()
        self.opened = 0
        self.authorized: list[str] = []  # (Each session's token, as it was opened.)
        self.gone = 404  # (What a request on a session Slack ended gets: 404; some say 400.)
        self.ends_each = False  # (Each call answered `gone`: Slack ending each session at once.)
        self.holding = self.delete_held = False
        self.released = threading.Event()  # (Set as the test ends: what is held is let go.)
        self.slow = 0.0
        self.busy = self.most_busy = 0

    async def held(self):
        await asyncio.to_thread(self.released.wait)

    async def mcp(self, request: Request):
        session = request.headers.get("mcp-session-id", "")
        if request.method == "DELETE":
            self.requests.append("DELETE")
            if self.delete_held:
                await self.held()
            if session not in self.sessions:
                return Response(status_code=404)
            self.sessions.discard(session)
            return Response(status_code=200)
        if request.method != "POST":
            self.requests.append(request.method)
            return Response(status_code=405)
        body = await request.json()
        method = body.get("method", "")
        self.requests.append(method)
        if method in self.limited:
            return JSONResponse({"error": "ratelimited"}, status_code=429,
                                headers={"Retry-After": self.limited[method]})  # fmt: skip
        if method == "initialize":
            self.opened += 1
            session = f"s{self.opened}"
            self.sessions.add(session)
            self.authorized.append(request.headers.get("authorization", ""))
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": body["params"]["protocolVersion"],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "slack", "version": "1"},
                    },
                },
                headers={"mcp-session-id": session},
            )
        if session not in self.sessions or (self.ends_each and method == "tools/call"):
            return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"),
                                 "error": {"code": -32001, "message": "Session not found"}},
                                status_code=self.gone)  # fmt: skip
        if "id" not in body:
            return Response(status_code=202)
        if method == "tools/list":
            tools = [{"name": SEARCH_TOOL, "inputSchema": {"type": "object"}}]
            return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools}})
        self.busy += 1
        self.most_busy = max(self.most_busy, self.busy)
        try:
            if self.holding:
                await self.held()
            await asyncio.sleep(self.slow)
        finally:
            self.busy -= 1
        content = [{"type": "text", "text": self.ANSWER}]
        return JSONResponse({"jsonrpc": "2.0", "id": body["id"],
                             "result": {"content": content, "isError": False}})  # fmt: skip

    async def web(self, request: Request):
        method = request.path_params["method"]
        self.requests.append(f"web:{method}")
        if f"web:{method}" in self.limited:
            return JSONResponse({"ok": False, "error": "ratelimited"}, status_code=429,
                                headers={"Retry-After": self.limited[f"web:{method}"]})  # fmt: skip
        return JSONResponse({"ok": True, "messages": [], "user_id": "U0OWNER1"})


@pytest.fixture
def slack_here():
    here = SlackHere()
    app = Starlette(routes=[
        Route("/mcp", here.mcp, methods=["GET", "POST", "DELETE"]),
        Route("/api/{method}", here.web, methods=["POST"]),
    ])  # fmt: skip
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    here.url = f"http://127.0.0.1:{port}"
    yield here
    here.released.set()
    server.should_exit = True
    thread.join(10)


@pytest.fixture
async def slack_mcp(slack_here):
    """SlackMcp on the stand-in (`api`: its Web API too), each closed after the test."""
    made: list[SlackMcp] = []

    def make(api: bool = False, token=lambda: "xoxp-test") -> SlackMcp:
        url = slack_here.url
        made.append(SlackMcp(token, url=f"{url}/mcp", api=f"{url}/api" if api else ""))
        return made[-1]

    yield make
    for mcp in made:
        await mcp.close()


@pytest.mark.parametrize("where", ["tools/call", "notifications/initialized"])
async def test_a_429_from_slacks_mcp_server_is_waited_out_as_long_as_slack_asks(
    slack_here, slack_mcp, where
):
    """Slack's search answered 429, Retry-After 30 (on the call, or on the session's own
    notification, which mcp only logs): the call says how long to wait, and nothing more is sent
    to Slack's search until then (no session opened again to try it once more either)."""
    slack_here.limited[where] = "30"
    mcp = slack_mcp()
    with pytest.raises(SlackError) as first:
        await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    assert getattr(first.value, "seconds", None) == 30, first.value
    assert slack_here.requests.count("initialize") == 1, slack_here.requests
    sent = len(slack_here.requests)
    with pytest.raises(SlackError) as again:
        await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    assert len(slack_here.requests) == sent, "nothing sent while Slack asked to wait"
    assert 28 <= getattr(again.value, "seconds", 0) <= 30, again.value


async def test_a_429_from_slacks_web_api_is_waited_out_and_holds_up_that_method_only(
    slack_here, slack_mcp
):
    slack_here.limited["web:conversations.history"] = "45"
    mcp = slack_mcp(api=True)
    with pytest.raises(SlackError) as first:
        await mcp.web("conversations.history", channel="D0OWNSELF")
    assert getattr(first.value, "seconds", None) == 45, first.value
    sent = len(slack_here.requests)
    with pytest.raises(SlackError):
        await mcp.web("conversations.history", channel="D0OWNSELF")
    assert len(slack_here.requests) == sent, "nothing sent while Slack asked to wait"
    # (Slack: "Calls to other methods on behalf of this workspace are not restricted.")
    assert (await mcp.web("conversations.replies", channel="D0OWNSELF", ts="1.000001"))["ok"]


def polling(store: Store, mcp: SlackMcp) -> SlackSource:
    """The watcher on Slack's MCP server (the stand-in), polling from now."""
    store.save_settings(Settings(slack_enabled=True))
    store.set("slack_cursor", str(time.time()))
    return SlackSource(store, FakeHost(store), tokens=FakeTokens(), mcp=mcp)


async def test_one_session_of_slacks_mcp_server_serves_the_watchers_polls(
    slack_here, slack_mcp, tmp_path
):
    """Each call opened a session of its own (initialize, notifications/initialized, the GET
    stream, the call, the tools/list mcp checks its answer with, DELETE). One session serves them
    now: opened once, kept from poll to poll, each call one request. A new token opens a new one
    (its tools listed once, for mcp's check), the old one ended."""
    slack = polling(Store(tmp_path / "data"), mcp := slack_mcp())
    await slack.poll_once()
    first = list(slack_here.requests)
    slack_here.requests.clear()
    await slack.poll_once()
    await slack.poll_once()
    calls = slack_here.requests.count("tools/call")
    assert calls >= 2 and slack_here.requests == ["tools/call"] * calls, slack_here.requests
    assert first.count("initialize") == 1 and "GET" not in first, first
    mcp.token = lambda: "xoxp-new"
    slack_here.requests.clear()
    await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    assert slack_here.authorized == ["Bearer xoxp-test", "Bearer xoxp-new"]
    for _ in range(100):  # (The old session ends as the new one works.)
        if "DELETE" in slack_here.requests:
            break
        await asyncio.sleep(0.02)
    assert sorted(slack_here.requests) == sorted(
        ["DELETE", "initialize", "notifications/initialized", "tools/list", "tools/call"]
    ), slack_here.requests


async def test_calls_to_slack_go_one_at_a_time_on_its_one_session(slack_here, slack_mcp):
    """Calls made at once (the owner's DM's threads, read together): one at a time, on the one
    session."""
    slack_here.slow = 0.2
    mcp = slack_mcp()
    said = await asyncio.gather(*(mcp.call(SEARCH_TOOL, {"query": f"q{n}"}) for n in range(3)))
    assert said == [SlackHere.ANSWER] * 3
    assert slack_here.most_busy == 1 and slack_here.requests.count("initialize") == 1


@pytest.mark.parametrize("gone", [404, 400])
async def test_a_session_slack_ended_is_opened_again_and_the_call_tried_once_more(
    slack_here, slack_mcp, gone, caplog
):
    """Slack ended the session (expired: 404 on its id, as the MCP spec says; 400, as some
    servers say): another is opened, and the call tried again on it, once (mcp's warning as it
    ends the one Slack had ended, a 404 on its DELETE, not said). One that Slack ends again at
    once is said, not tried again and again."""
    slack_here.gone = gone
    mcp = slack_mcp()
    await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    slack_here.sessions.clear()  # (Slack ended it.)
    slack_here.requests.clear()
    assert await mcp.call(SEARCH_TOOL, {"query": "to:me"}) == SlackHere.ANSWER
    assert slack_here.requests.count("tools/call") == 2, slack_here.requests
    assert slack_here.requests.count("initialize") == 1, slack_here.requests
    for _ in range(100):
        if gone != 404 or "DELETE" in slack_here.requests:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], caplog.text
    slack_here.ends_each = True
    slack_here.requests.clear()
    with pytest.raises(SlackError):
        await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    assert slack_here.requests.count("tools/call") == 2, slack_here.requests


async def test_a_session_whose_connection_closed_is_opened_again():
    """The session's connection closed under it (anyio's ClosedResourceError, as mcp's streams
    say it once its writer ended): another is opened, and the call tried again on it."""

    class Closed:
        async def call_tool(self, name, arguments):
            raise anyio.ClosedResourceError

    class Answers:
        async def call_tool(self, name, arguments):
            return CallToolResult(content=[TextContent(type="text", text="ok")], isError=False)

    sessions = [Closed(), Answers()]
    opened = []

    @asynccontextmanager
    async def connect():
        opened.append(sessions[len(opened)])
        yield opened[-1]

    mcp = SlackMcp(lambda: "xoxp-test", url="http://127.0.0.1:9/mcp", api="")
    mcp.connect = connect  # type: ignore[method-assign]
    try:
        assert await mcp.call(SEARCH_TOOL, {"query": "to:me"}) == "ok"
        assert len(opened) == 2
    finally:
        await mcp.close()


# A send is asked once (an independent review of 0.1.82, R-8: the call was tried again when its
# connection closed, slack_send_message too, and posted twice).

SEND = (SEND_TOOL, {"channel_id": "C0DEPLOYS", "message": "On it."})


class Calls:
    """A session of Slack's that answers each tool call as `call_tool` says."""

    async def send_request(self, request, _result_type):
        return await self.call_tool(request.root.params.name, request.root.params.arguments)


async def test_a_send_on_a_session_slack_ended_is_refused_not_repeated(slack_here, slack_mcp):
    """Slack refused it (404 on the session's id): it wasn't taken, and isn't tried again."""
    mcp = slack_mcp()
    await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    slack_here.sessions.clear()
    slack_here.requests.clear()
    with pytest.raises(SlackError) as refused:
        await mcp.call(*SEND)
    assert not isinstance(refused.value, SentUnknownError), refused.value
    assert slack_here.requests.count("tools/call") == 1, slack_here.requests


async def test_a_send_after_a_quiet_while_opens_a_session_first(slack_here, slack_mcp):
    """The owner's Send after an hour: the session kept may have been ended by Slack meanwhile.
    Another is opened first, and it goes, once."""
    mcp = slack_mcp()
    await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    slack_here.sessions.clear()
    mcp.kept.answered -= 3600
    slack_here.requests.clear()
    assert await mcp.call(*SEND) == SlackHere.ANSWER
    assert slack_here.requests.count("tools/call") == 1, slack_here.requests
    assert slack_here.requests.count("initialize") == 1, slack_here.requests
    slack_here.requests.clear()
    assert await mcp.call(*SEND) == SlackHere.ANSWER
    assert slack_here.requests == ["tools/call"], "one that answered just now is kept"


async def test_nothing_after_slacks_answer_makes_a_send_failed(slack_here, slack_mcp):
    """mcp lists the server's tools after a tool's first answer: Slack refusing that (429, its
    session ended) said a message posted had not been, for the owner to send again."""
    slack_here.limited["tools/list"] = "30"
    mcp = slack_mcp()
    assert await mcp.call(*SEND) == SlackHere.ANSWER
    assert "tools/list" not in slack_here.requests


@pytest.mark.parametrize(
    "error", [anyio.ClosedResourceError(), anyio.EndOfStream(), TimeoutError(),
              McpError(ErrorData(code=CONNECTION_CLOSED, message="Connection closed"))],
    ids=["closed", "ended", "no answer", "mcp's"],
)  # fmt: skip
async def test_a_send_whose_connection_closed_may_have_been_taken(error):
    """Nobody can tell: never asked again, and said so. A read is tried again, as before."""
    asked, opened = [], []

    class Closes(Calls):
        async def call_tool(self, name, arguments):
            asked.append(name)
            raise error

    @asynccontextmanager
    async def connect():
        opened.append(Closes())
        yield opened[-1]

    mcp = SlackMcp(lambda: "xoxp-test", url="http://127.0.0.1:9/mcp", api="")
    mcp.connect = connect  # type: ignore[method-assign]
    try:
        with pytest.raises(SentUnknownError):
            await mcp.call(*SEND)
        assert (asked, len(opened)) == ([SEND_TOOL], 1)
    finally:
        await mcp.close()


async def test_what_is_read_last_reads_on_the_sends_own_connection():
    """The last look before a send (`before`) holds the one connection to Slack: its reads go on
    it, nothing else between it and the send, and one it holds back is never asked."""
    asked = []

    class Session(Calls):
        async def call_tool(self, name, arguments):
            asked.append((name, arguments.get("query", "")))
            return CallToolResult(content=[TextContent(type="text", text="ok")], isError=False)

    @asynccontextmanager
    async def connect():
        yield Session()

    mcp = SlackMcp(lambda: "xoxp-test", url="http://127.0.0.1:9/mcp", api="")
    mcp.connect = connect  # type: ignore[method-assign]
    others = []

    async def look():
        another = mcp.call(SEARCH_TOOL, {"query": "another's"})
        others.append(asyncio.create_task(another, context=contextvars.Context()))
        await asyncio.sleep(0.01)
        assert await mcp.call(SEARCH_TOOL, {"query": "the last look"}) == "ok"

    async def no():
        await look()
        raise Held("no")

    try:
        assert await mcp.call(*SEND, before=look) == "ok"
        await others[0]
        assert asked == [
            (SEARCH_TOOL, "the last look"),
            (SEND_TOOL, ""),
            (SEARCH_TOOL, "another's"),
        ]
        asked.clear()
        with pytest.raises(Held):
            await mcp.call(*SEND, before=no)
        await others[1]
        assert SEND_TOOL not in [name for name, _ in asked]
    finally:
        await mcp.close()


@pytest.mark.parametrize("delete_held", [False, True], ids=["delete-answered", "delete-held"])
async def test_a_stop_closes_slacks_session_in_its_few_seconds_a_call_held_open_on_it(
    slack_here, slack_mcp, tmp_path, delete_held
):
    """The watcher's search held open by Slack on the session it keeps (and Slack's end of that
    session held too): the stop ends both within its few seconds, nothing of it left running."""
    slack = polling(Store(tmp_path / "data"), mcp := slack_mcp())
    await slack.poll_once()  # (The session opened, its first calls answered.)
    slack_here.holding, slack_here.delete_held = True, delete_held
    await slack.start()
    for _ in range(250):
        if slack_here.busy:
            break
        await asyncio.sleep(0.02)
    assert slack_here.busy == 1 and slack_here.requests.count("initialize") == 1
    began = time.monotonic()
    await slack.stop()
    assert time.monotonic() - began < bounded.STEP_SECONDS
    assert slack.job and slack.job.done()
    assert mcp.kept is None and not mcp.ending, "its session closed"
    assert "DELETE" in slack_here.requests, "Slack told the session ended"


class Limited(FakeSlackMcp):
    """Slack whose search answers 429 (as SlackMcp says one: how long to wait, when it can)."""

    async def call(self, name, arguments):
        if name == SEARCH_TOOL:
            self.calls.append((name, arguments))
            limited = getattr(slack_module, "SlackRateLimitError", None)
            if limited:
                raise limited(SEARCH_TOOL, 30.0)
            raise SlackError(f"Slack MCP call {SEARCH_TOOL} failed: Client error '429 Too Many "
                             "Requests'")  # fmt: skip
        return await super().call(name, arguments)


async def test_nothing_is_read_between_polls_while_the_watchers_polls_fail(tmp_path, monkeypatch):
    """A poll that failed (Slack's 429): the reads between polls (poll_hot: the places active
    lately, every FAST_SECONDS) wait for the next poll that works, as the polls do."""
    monkeypatch.setattr(slack_module, "FAST_SECONDS", 0.5)
    store = Store(tmp_path / "data")
    store.save_settings(Settings(slack_enabled=True, slack_delegate_emoji="robot_face"))
    store.set("slack_delegate_emoji", "robot_face")
    store.set("slack_cursor", str(time.time()))
    store.set(PLACES, json.dumps({"C0DEPLOYS": {"at": time.time()}}))  # (Active lately.)
    mcp = Limited()
    mcp.tools.append(slack_tool("slack_get_reactions"))  # (Who reacted can be told there.)
    slack = SlackSource(store, FakeHost(store), tokens=FakeTokens(), mcp=mcp)
    await slack.start()
    try:
        for _ in range(100):
            if any(name == SEARCH_TOOL for name, _ in mcp.calls):
                break
            await asyncio.sleep(0.05)
        failed = len(mcp.calls)
        await asyncio.sleep(3)
        assert mcp.calls[failed:] == [], "read between polls while they fail"
    finally:
        await slack.stop()


class Counted(FakeSlackMcp):
    def searches(self) -> list[str]:
        return [
            arguments.get("query")
            or " ".join([*arguments.get("keywords", []), arguments.get("filters", "")])
            for name, arguments in self.calls
            if name == SEARCH_TOOL
        ]


@pytest.fixture
def watcher(tmp_path):
    store = Store(tmp_path / "data")
    store.save_settings(Settings(slack_enabled=True, slack_delegate_emoji="robot_face"))
    mcp = Counted()
    return SlackSource(store, FakeHost(store), tokens=FakeTokens(), mcp=mcp), mcp


async def test_after_slacks_429_its_search_for_reactions_runs_every_few_minutes(watcher):
    """Each poll searches for `to:me` and the owner's mentions, and for their delegate reaction
    (hasmy::). After Slack's 429, for a while, the last (which Slack's search lists only minutes
    after a reaction is made; read sooner where they are, between polls) every few minutes only:
    the watcher's searches go down by a third, new messages as soon as ever."""
    slack, mcp = watcher
    await slack.poll_once()  # (The first: from now on, and the reactions so far.)
    first = len(mcp.searches())
    await slack.poll_once()
    assert [q for q in mcp.searches()[first:] if "hasmy::" in q], "each poll, before any 429"
    limited = getattr(slack_module, "SlackRateLimitError", None)
    said = limited(SEARCH_TOOL, 30.0) if limited else SlackError("… 429 Too Many Requests")
    slack.poll_failed(str(said), 0.0, True, *([30.0] if limited else []))  # (As the loop does.)
    slack.poll_worked(1.0)  # (Its next poll worked.)
    before = len(mcp.searches())
    for _ in range(5):
        await slack.poll_once()
    later = mcp.searches()[before:]
    assert len(later) == 2 * 5 and not [q for q in later if "hasmy::" in q], later
    slack.limited_at -= getattr(slack_module, "COOL_SECONDS", 0)  # (Its cool-down over.)
    await slack.poll_once()
    assert [q for q in mcp.searches()[before + 10 :] if "hasmy::" in q], "each poll again"
