"""0.1.80, r80-slack-429: the owner's 0.1.79 log had 56 "Slack watcher failed … 429 Too Many
Requests" streaks in 6.5 hours (slack_search_public_and_private). Slack's search allows a user 10
requests a minute ("sustained usage at or above this rate will hit daily user limits", its
assistant.search.context page), and a 429 says how long to wait (Retry-After). Chief of Staff
heeded neither: the 429's Retry-After was dropped (SlackMcp turned it into words), the watcher's
reads between polls (poll_hot, every FAST_SECONDS) went on through a failing streak, and each
poll searched three times (to:me, <@you>, hasmy::emoji:). Now a 429 is waited out as long as Slack
asks, nothing is read between polls while they fail, and the watcher's own searches stay well
under Slack's limit."""

import asyncio
import json
import threading
import time

import pytest
import uvicorn
from conftest import FakeSlackMcp, FakeTokens, slack_tool
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_send import free_port
from test_slack_source import FakeHost

from chiefofstaff.models import Settings
from chiefofstaff.sources import slack as slack_module
from chiefofstaff.sources.slack import PLACES, SEARCH_TOOL, SlackError, SlackMcp, SlackSource
from chiefofstaff.store import Store


class SlackHere:
    """Slack's MCP server (Streamable HTTP, with a session) and its Web API, here: each request
    counted, and a 429 with Retry-After where `limited` says (by MCP method, or "web:<method>")."""

    def __init__(self):
        self.requests: list[str] = []
        self.limited: dict[str, str] = {}

    async def mcp(self, request: Request):
        if request.method != "POST":
            self.requests.append(request.method)
            return Response(status_code=405 if request.method == "GET" else 200)
        body = await request.json()
        method = body.get("method", "")
        self.requests.append(method)
        if method in self.limited:
            return JSONResponse({"error": "ratelimited"}, status_code=429,
                                headers={"Retry-After": self.limited[method]})  # fmt: skip
        if method == "initialize":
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
                headers={"mcp-session-id": "s1"},
            )
        if "id" not in body:
            return Response(status_code=202)
        if method == "tools/list":
            tools = [{"name": SEARCH_TOOL, "inputSchema": {"type": "object"}}]
            return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools}})
        content = [{"type": "text", "text": '{"messages": "", "pagination_info": ""}'}]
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
    server.should_exit = True
    thread.join(10)


@pytest.mark.parametrize("where", ["tools/call", "notifications/initialized"])
async def test_a_429_from_slacks_mcp_server_is_waited_out_as_long_as_slack_asks(slack_here, where):
    """Slack's search answered 429, Retry-After 30 (on the call, or on the session's own
    notification, which mcp only logs): the call says how long to wait, and nothing more is sent
    to Slack's search until then."""
    slack_here.limited[where] = "30"
    mcp = SlackMcp(lambda: "xoxp-test", url=f"{slack_here.url}/mcp", api="")
    with pytest.raises(SlackError) as first:
        await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    assert getattr(first.value, "seconds", None) == 30, first.value
    sent = len(slack_here.requests)
    with pytest.raises(SlackError) as again:
        await mcp.call(SEARCH_TOOL, {"query": "to:me"})
    assert len(slack_here.requests) == sent, "nothing sent while Slack asked to wait"
    assert 28 <= getattr(again.value, "seconds", 0) <= 30, again.value


async def test_a_429_from_slacks_web_api_is_waited_out_and_holds_up_that_method_only(
    slack_here,
):
    slack_here.limited["web:conversations.history"] = "45"
    mcp = SlackMcp(lambda: "xoxp-test", url=f"{slack_here.url}/mcp", api=f"{slack_here.url}/api")
    with pytest.raises(SlackError) as first:
        await mcp.web("conversations.history", channel="D0OWNSELF")
    assert getattr(first.value, "seconds", None) == 45, first.value
    sent = len(slack_here.requests)
    with pytest.raises(SlackError):
        await mcp.web("conversations.history", channel="D0OWNSELF")
    assert len(slack_here.requests) == sent, "nothing sent while Slack asked to wait"
    # (Slack: "Calls to other methods on behalf of this workspace are not restricted.")
    assert (await mcp.web("conversations.replies", channel="D0OWNSELF", ts="1.000001"))["ok"]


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
