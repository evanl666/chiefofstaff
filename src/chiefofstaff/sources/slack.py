"""Slack through Slack's official MCP server (https://mcp.slack.com/mcp).

Chief of Staff uses the owner's Slack *user* token in two places:
- the watcher searches for new DMs and mentions without involving a model, and only wakes the
  Router when something new arrived; it also finds messages the owner reacted to with their
  delegate emoji (Slack's `hasmy::emoji:` search), which hands them to the Router as requests;
- sessions that handle Slack get the MCP server with read-only tools. Sending is never exposed
  to a model: drafts are approved by the owner and sent here, by the application.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Protocol, TypeVar

import anyio
import httpx
import keyring
from keyring.errors import KeyringError
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError
from mcp.types import (
    CONNECTION_CLOSED,
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ClientRequest,
    TextContent,
)

from .. import bounded, threads
from ..models import slack_channel
from ..store import Store, now
from . import SourceHost

logger = logging.getLogger(__name__)
Asked = TypeVar("Asked")

OFFICIAL_MCP_URL = "https://mcp.slack.com/mcp"
SLACK_MCP_URL = os.environ.get("CHIEFOFSTAFF_SLACK_MCP_URL", OFFICIAL_MCP_URL)
# Slack's Web API, asked only which scopes the token has (auth.test): Slack's own one with
# Slack's own MCP server; with another server (a stand-in), only one set for it.
SLACK_API_URL = os.environ.get("CHIEFOFSTAFF_SLACK_API_URL", "")
REACTIONS_SCOPE = "reactions:read"
# What Chief of Staff reads with Slack's Web API (the same token): the token's scopes, who
# reacted to what (the owner's delegate emoji), and whether someone is a bot or an app (before
# Autopilot replies to them), by Slack's own JSON fields. Nothing that writes.
WEB_READS = frozenset(
    {
        "auth.test",
        "conversations.history",
        "conversations.replies",
        "conversations.info",
        "reactions.get",
        "users.info",
    }
)
WEB_TIMEOUT = 20
SEARCH_TOOL = "slack_search_public_and_private"
SEND_TOOL = "slack_send_message"
REACTIONS_TOOL = "slack_get_reactions"
MEMBERS_TOOL = "slack_list_channel_members"
KNOWN_READ_TOOLS = [
    "slack_get_reactions",
    "slack_list_channel_members",
    "slack_read_canvas",
    "slack_read_channel",
    "slack_read_file",
    "slack_read_thread",
    "slack_read_user_profile",
    "slack_search_channels",
    "slack_search_emojis",
    "slack_search_public",
    "slack_search_public_and_private",
    "slack_search_users",
]
LOOKBACK_SECONDS = 300
PAGE_SIZE = 20
MAX_PAGES = 10
MAX_FOLLOW_FAILURES = 5
MAX_RESULT_CHARS = 6000
LATEST_CHARS = 400
# Also as a JSON answer escapes them ("\/archives\/C0DEPLOYS\/p…").
PERMALINK = re.compile(r"\\?/archives\\?/[A-Z0-9]+\\?/p(\d{10})(\d{6})")
PERMALINK_CHANNEL = re.compile(r"\\?/archives\\?/([A-Z0-9]+)\\?/p\d")
TIMESTAMP = re.compile(r"(?<![\d.])(\d{10}\.\d{6})(?![\d])")
THREAD_TS = re.compile(r"thread_ts\W{0,4}\d{10}\.\d{6}")
USER_ID = re.compile(r"user_id is (U[A-Z0-9]{6,})")
DELEGATED = "slack-delegated:"
# When the delegate emoji was turned on here (or this version first ran with it): a message
# from before then that the scan finds reacted to is left to Slack's search, whose first look
# keeps what it lists as history (real #cos-test: days-old 🧪 were taken as new).
DELEGATE_SINCE = "slack_delegate_since"
# Watch only these Slack conversations (ids, comma or space apart): wins over the setting.
CHANNELS_ENV = "CHIEFOFSTAFF_SLACK_CHANNELS"
CLOCK_SKEW = 120  # Seconds Slack's clock may be behind this machine's.
# Autopilot's mark at the end of a reply it sends, as it is sent and as Slack writes it.
ROBOT_LAST = re.compile("(?:\U0001f916|:robot(?:_face)?:)\\s*$")
# The owner's reaction is read where they are (scan_reactions): Slack's search has a reaction
# only minutes after it is made. The conversations the owner wrote in, or that wrote to them,
# lately; a place with a message in the last HOT_SECONDS is read every FAST_SECONDS, the others
# with each poll. A few reads each time (Slack's rate limits), none with a model.
PLACES = "slack_places"
FAST_SECONDS = 12
# How long one call to Slack's MCP server may take, its session opened (seconds). A search
# answers in seconds; the owner's 0.1.75 log had one past it about every 500 polls
# (r77-slack-watch-timeout): Slack's stall, not too short a wait.
CALL_SECONDS = 60
# A kept session that answered this lately (seconds) takes a send; an older one is opened anew
# first: Slack may have ended it meanwhile, and a send is never tried twice (SlackMcp.sending).
ANSWERED_LATELY = 30
# After a poll that failed the next waits twice as long as the last, up to this (seconds); one
# that works brings back the owner's pace (Settings).
BACKOFF_SECONDS = 30 * 60
# Slack's rate limits (r80-slack-429: 56 streaks of 429 in 6.5 hours of the owner's 0.1.79). A
# 429 says how long to wait (Retry-After, seconds): nothing is asked of that tool or method
# before then (SlackMcp), and nothing is read between polls while they fail (loop). Its search
# allows a user 10 requests a minute (assistant.search.context; sustained use near it hits daily
# limits), workers' searches through Chief of Staff included: for COOL_SECONDS after a 429 the
# watcher searches for the owner's delegate reaction (hasmy::, which Slack's search lists only
# minutes after it is made; read sooner where they are: poll_hot) every DELEGATED_SEARCH_SECONDS
# rather than each poll.
COOL_SECONDS = 30 * 60
DELEGATED_SEARCH_SECONDS = 300
RETRY_UNSAID = 60.0  # A 429 that says no Retry-After: wait this long (seconds).
RETRY_MOST = 3600.0
# One session of Slack's MCP server serves Chief of Staff's calls to it, one at a time: opened when
# first needed and kept from poll to poll (r80-slack-429: each call opened one of its own and ended
# it, 4 to 6 requests for one: initialize, notifications/initialized, the GET stream, the call,
# the tools/list mcp checks an answer with, DELETE). Closed at a stop, or as another is opened:
# CLOSE_SECONDS for its own end (DELETE), then cut short, as long again at most.
CLOSE_SECONDS = 2.0
# How long polls fail before the owner hears once on Home that Slack isn't answering (seconds).
DOWN_TOLD_AFTER = 30 * 60
HOT_SECONDS = 15 * 60
RECENT_SECONDS = 2 * 3600
MAX_SCANS = 6
MAX_HOT_SCANS = 3
MAX_CONFIRMS = 5
SCAN_PAGE = 20
# After Slack's reactions API failed (a token without reactions:read, say), it is not asked
# again for this long; a conversation's members are known for this long.
REACTIONS_PAUSE = 600
MEMBERS_SECONDS = 3600
SELF_DM_RETRY = 300  # A DM Slack could not say anything about is asked about again after this.
GROUP_DM_NAME = "mpdm-"  # How Slack names a group DM ("mpdm-ana--bob--owner-1").
SCOPES_SECONDS = 600  # The token's scopes, looked at again this often (a scope added).
BASE = re.compile(r"(https://[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)?\.slack\.com)/archives/")


class SlackError(RuntimeError):
    pass


class SentUnknownError(SlackError):
    """A send failed once it had begun: Slack may have taken it. Never sent again by itself."""


class Held(Exception):  # noqa: N818  (not an error: what is read last said not to)
    """A send that what was read at its last moment (SlackMcp.sending's `before`) holds back:
    nothing was sent."""


# What is read last before a send (SlackMcp.sending); it raises Held when it may not go.
Before = Callable[[], Awaitable[None]]


class LastLook:
    """While a send's `before` reads, with the connection's lock held: its own calls go on that
    session (SlackMcp.on_session) rather than wait for the lock; over once it ends, for anything
    it started too."""

    def __init__(self):
        self.open = True


LOOKING: ContextVar[LastLook | None] = ContextVar("slack_last_look", default=None)


class SlackRateLimitError(SlackError):
    """Slack answered 429: it asks that this tool or method ("web:<method>" for its Web API's)
    is not called again for `seconds` (its Retry-After)."""

    def __init__(self, method: str, seconds: float):
        self.method, self.seconds = method, seconds
        super().__init__(
            f"Slack asked Chief of Staff to wait {seconds:.0f} s before "
            f"{method.removeprefix('web:')} again (rate limited)"
        )


def retry_after(headers: httpx.Headers) -> float:
    """How long a 429 asks to wait (its Retry-After, in seconds; RETRY_UNSAID when it says none
    that reads as seconds), within 1 s and RETRY_MOST."""
    try:
        seconds = float((headers.get("retry-after") or "").strip())
    except ValueError:
        seconds = RETRY_UNSAID
    return min(max(seconds, 1.0), RETRY_MOST)


def refused(error: BaseException) -> int:
    """The HTTP status Slack refused with (401, 403), else 0."""
    if isinstance(error, BaseExceptionGroup):
        return next((code for inner in error.exceptions if (code := refused(inner))), 0)
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in {401, 403}:
        return error.response.status_code
    return refused(error.__cause__) if error.__cause__ else 0


def unreachable(error: BaseException) -> str:
    """Why Slack could not be reached, as the owner can act on it."""
    if code := refused(error):
        return (
            f"Slack refused the token ({code}): it may be wrong, revoked or expired. Paste a new "
            "user token (xoxp-…) in Settings."
        )
    said = re.sub(r"\s*For more information check: \S+", "", describe(error))
    return f"Slack MCP is unreachable: {said}"[:500]


def describe(error: BaseException) -> str:
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(describe(inner) for inner in error.exceptions)
    return str(error) or type(error).__name__


def timed_out(error: BaseException) -> bool:
    """Whether a call failed for want of an answer in its time (one of a group too)."""
    if isinstance(error, BaseExceptionGroup):
        return any(timed_out(inner) for inner in error.exceptions)
    return isinstance(error, TimeoutError)


def message_keys(text: str) -> list[str]:
    """Stable per-message keys (Slack ts values) found in a search result."""
    # A thread_ts names the thread's root, not a message in this result.
    text = THREAD_TS.sub("", plain(text))
    stamps = [f"{seconds}.{micros}" for seconds, micros in PERMALINK.findall(text)]
    stamps += TIMESTAMP.findall(text)
    return [f"slack:{stamp}" for stamp in dict.fromkeys(stamps)]


class TokenStore(Protocol):
    def get(self) -> str: ...

    def save(self, token: str) -> None: ...

    def delete(self) -> None: ...


class SlackClient(Protocol):
    url: str

    async def list_tools(self) -> list: ...

    async def call(self, name: str, arguments: dict) -> str: ...


class SlackTokens:
    ENV = "CHIEFOFSTAFF_SLACK_USER_TOKEN"

    def __init__(self, directory: Path):
        digest = hashlib.sha256(str(directory).encode()).hexdigest()[:16]
        self.service = "chiefofstaff-" + digest
        self.legacy_service = "work-buddy-" + digest  # Before the project was renamed.

    def get(self) -> str:
        if token := os.environ.get(self.ENV):
            return token
        try:
            if token := keyring.get_password(self.service, "slack-user"):
                return token
            if token := keyring.get_password(self.legacy_service, "slack-user"):
                keyring.set_password(self.service, "slack-user", token)
                keyring.delete_password(self.legacy_service, "slack-user")
                return token
            return ""
        except KeyringError:
            logger.warning("OS keyring unavailable; set %s instead.", self.ENV)
            return ""

    def save(self, token: str):
        try:
            keyring.set_password(self.service, "slack-user", token)
        except KeyringError as exc:
            raise RuntimeError(f"OS keyring unavailable. Set {self.ENV} instead.") from exc

    def delete(self):
        with suppress(KeyringError):
            keyring.delete_password(self.service, "slack-user")


class Kept:
    """The session of Slack's MCP server SlackMcp keeps: opened with `token`, held open by its own
    task (SlackMcp.keep) until `closing`."""

    def __init__(self, token: str):
        self.token = token
        self.answered = time.monotonic()  # When it was opened, or last answered.
        self.session: ClientSession | None = None
        self.keeper: asyncio.Task[BaseException | None] | None = None
        self.opened = asyncio.Event()
        self.closing = asyncio.Event()

    def usable(self, token: str) -> bool:
        """Whether it serves a call made with `token`: open, its token, not closing."""
        return (
            self.token == token
            and self.opened.is_set()
            and not self.closing.is_set()
            and not (self.keeper and self.keeper.done())
        )


def gone(error: BaseException) -> bool:
    """Whether a call failed because Slack's server ended its session, or its connection closed
    under it: Slack said 404 on its id (mcp: "Session terminated") or 400, or mcp's streams were
    closed (ClosedResourceError, "Connection closed"). Another session can answer it."""
    if isinstance(error, BaseExceptionGroup):
        return any(gone(inner) for inner in error.exceptions)
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {400, 404}
    if isinstance(error, McpError):
        return error.error.code == CONNECTION_CLOSED or error.error.message == "Session terminated"
    if isinstance(error, anyio.ClosedResourceError | anyio.BrokenResourceError | anyio.EndOfStream):
        return True
    return error.__cause__ is not None and gone(error.__cause__)


def status_of(error: BaseException | None) -> int:
    """The HTTP status a call failed with (one of a group's, a cause's too), else 0."""
    if error is None:
        return 0
    if isinstance(error, BaseExceptionGroup):
        return next((code for inner in error.exceptions if (code := status_of(inner))), 0)
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code
    return status_of(error.__cause__)


def not_taken(error: BaseException) -> bool:
    """Whether a send that failed once it began was surely not taken: refused by its HTTP status
    (4xx: no session of that id, the token), its session ended before it, or a connection that
    never opened. Anything else (no answer, a connection closed under it) may have been."""
    if (status := status_of(error)) and 400 <= status < 500 and status != 408:
        return True
    if isinstance(error, BaseExceptionGroup):
        return all(not_taken(inner) for inner in error.exceptions)
    if isinstance(error, McpError):
        return error.error.message == "Session terminated"
    return isinstance(error, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout)


def retrieved(task: asyncio.Future):
    """(A call let go: what it ended with is not said again at exit.)"""
    if not task.cancelled():
        task.exception()


class SessionGone(logging.Filter):
    """mcp's warning as it ends (DELETE) a session Slack's server had ended first (its 404, after
    which SlackMcp opened another): nothing to say."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.getMessage() != "Session termination failed: 404"


logging.getLogger("mcp.client.streamable_http").addFilter(SessionGone())


class SlackMcp:
    """Slack's MCP server, through one session of it (Kept), and Slack's Web API."""

    def __init__(self, token: Callable[[], str], url: str = SLACK_MCP_URL, api: str = ""):
        self.token = token
        self.url = url
        self.api = (
            api or SLACK_API_URL or ("https://slack.com/api" if url == OFFICIAL_MCP_URL else "")
        )
        # By tool or method: until when (monotonic) Slack asked not to call it (Retry-After).
        self.quiet: dict[str, float] = {}
        # Its session, those being closed (ended), its calls one at a time, the 429s the call
        # under way got (each how long Slack asks to wait), and whether it was closed for good
        # (close: Chief of Staff stopping).
        self.kept: Kept | None = None
        self.ending: set[asyncio.Future] = set()
        self.lock = asyncio.Lock()
        self.limited: list[float] | None = None
        self.closed = False

    def held(self, method: str):
        """While Slack asks that `method` is not called (a 429's Retry-After): SlackRateLimitError,
        with how long is left, and nothing sent to Slack."""
        left = self.quiet.get(method, 0.0) - time.monotonic()
        if left > 0:
            raise SlackRateLimitError(method, round(left, 1))

    def rate_limited(self, method: str, seconds: float) -> SlackRateLimitError:
        """Slack answered 429 for `method`: not called again for `seconds`."""
        self.quiet[method] = max(self.quiet.get(method, 0.0), time.monotonic() + seconds)
        return SlackRateLimitError(method, seconds)

    async def scopes(self) -> set[str] | None:
        """The token's scopes, as Slack's Web API says them (`x-oauth-scopes` on auth.test);
        None when that cannot be told. The token goes only to Slack's API, never in a log."""
        try:
            _, headers = await self.web_call("auth.test")
        except Exception as exc:
            logger.info("Could not ask Slack which scopes the token has: %s", type(exc).__name__)
            return None
        said = headers.get("x-oauth-scopes")
        if said is None:
            return None
        return {scope.strip() for scope in said.split(",") if scope.strip()}

    def has_web(self) -> bool:
        return bool(self.api)

    async def web(self, method: str, **params: Any) -> dict:
        """One of Slack's Web API methods Chief of Staff reads with (WEB_READS: who reacted to
        what, in Slack's own JSON fields, which a message's text cannot imitate)."""
        return (await self.web_call(method, **params))[0]

    async def web_call(self, method: str, **params: Any) -> tuple[dict, httpx.Headers]:
        if method not in WEB_READS:
            raise SlackError(f"{method} is not one of the Web API methods Chief of Staff reads.")
        token = self.token()
        if not (token and self.api):
            raise SlackError("Slack's Web API is not reachable from here.")
        self.held(f"web:{method}")
        async with httpx.AsyncClient(timeout=WEB_TIMEOUT) as http:
            response = await http.post(
                f"{self.api.rstrip('/')}/{method}",
                headers={"Authorization": f"Bearer {token}"},
                data={key: str(value) for key, value in params.items()},
            )
        if response.status_code == 429:
            raise self.rate_limited(f"web:{method}", retry_after(response.headers))
        try:
            data = response.json()
        except ValueError as exc:
            raise SlackError(f"Slack's {method} answered HTTP {response.status_code}") from exc
        if not (isinstance(data, dict) and data.get("ok")):
            error = str((data or {}).get("error") or f"HTTP {response.status_code}")[:80]
            raise SlackError(f"Slack's {method} said {error}")
        return data, response.headers

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[ClientSession]:
        """A session of Slack's MCP server (one is kept: keep). Each 429 its requests get, how
        long it asks to wait, goes to the call under way (`limited`): mcp raises one on a
        request, and only logs one on its session's own notifications (post_writer, which closes
        the session's streams then). It asks for no stream of Slack's own messages (the GET mcp
        opens after initialize, and again whenever one ends): none is read, and each is a
        request."""
        token = self.token()
        if not token:
            raise SlackError("Slack is not connected. Add your Slack user token in Settings.")

        async def heard(response: httpx.Response):
            if (
                response.status_code == 429
                and response.request.method == "POST"
                and (limited := self.limited) is not None
            ):
                limited.append(retry_after(response.headers))

        async def unasked(request: httpx.Request):
            if request.method == "GET":
                raise SlackError("No stream of Slack's own messages is read.")

        async with (
            httpx.AsyncClient(
                headers={"Authorization": f"Bearer {token}"},
                timeout=httpx.Timeout(30, read=60),
                event_hooks={"request": [unasked], "response": [heard]},
            ) as http,
            streamable_http_client(self.url, http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    async def keep(self, kept: Kept) -> BaseException | None:
        """`kept`'s own task (anyio's scopes end in the task they began in): opens its session,
        holds it open until it is closed (`closing`), and ends when it can't go on (an HTTP error
        of one of its requests ends mcp's session: Slack's 429, a 400 on its id). What it ended
        with, if not closed."""
        try:
            async with self.connect() as session:
                kept.session = session
                kept.opened.set()
                await kept.closing.wait()
        except (Exception, BaseExceptionGroup) as exc:
            return exc
        return None

    async def opened(self) -> Kept:
        """Its session: the one kept, or one opened now (none yet, it ended, or the token
        changed: the one before closed)."""
        if self.closed:
            raise SlackError("Slack's connection is closed: Chief of Staff is stopping.")
        token = self.token()
        if not token:
            if self.kept:
                self.retire(self.kept)
            raise SlackError("Slack is not connected. Add your Slack user token in Settings.")
        kept = self.kept
        if kept and kept.usable(token):
            return kept
        if kept:
            self.retire(kept)
        kept = self.kept = Kept(token)
        keeper = kept.keeper = asyncio.create_task(self.keep(kept))
        waiting = asyncio.ensure_future(kept.opened.wait())
        try:
            await asyncio.wait({waiting, keeper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiting.cancel()
            if not kept.opened.is_set():
                self.retire(kept)  # (It could not open, or the call was cut short meanwhile.)
        if not kept.opened.is_set():
            raise keeper.result() or SlackError("Slack's MCP session ended as it opened.")
        return kept

    async def asked(self, kept: Kept, ask: Callable[[ClientSession], Awaitable[Asked]]) -> Asked:
        """`ask` of `kept`'s session (in a task of its own), until it is answered or the session
        ends under it (an HTTP error of its request ends mcp's session: Slack's 429, a 400 on its
        id; or it was closed: Chief of Staff stopping). One not answered (that, or this call cut
        short: its deadline, a stop) is let go, and so is the session, whose request may still
        wait for Slack's answer."""
        session, keeper = kept.session, kept.keeper
        if session is None or keeper is None:
            raise SlackError("Slack's MCP session is not open.")
        asking = asyncio.ensure_future(ask(session))
        try:
            await asyncio.wait({asking, keeper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not asking.done():
                asking.cancel()
                asking.add_done_callback(retrieved)
                self.retire(kept)
        if asking.done():
            if (error := asking.exception()) is None:
                kept.answered = time.monotonic()
                return asking.result()
            # What ended the session, which the call says only as "Connection closed".
            raise (keeper.done() and not keeper.cancelled() and keeper.result()) or error
        raise (None if keeper.cancelled() else keeper.result()) or SlackError(
            "Slack's MCP session was closed."
        )

    async def on_session(
        self, method: str, ask: Callable[[ClientSession], Awaitable[Asked]]
    ) -> Asked:
        """`ask` (of `method`: a tool, or tools/list) of its session, one call at a time, within
        CALL_SECONDS: the session opened first if need be. One that Slack ended under it, or
        whose connection closed (gone), is opened again and `ask` tried again on it, once
        (never a send: sending). Slack's 429 is not tried again (SlackRateLimitError): nothing
        goes to that method before Slack's wait is over, and the session it ended is let go."""
        self.held(method)
        if (looking := LOOKING.get()) and looking.open:
            return await self.with_lock(method, ask)  # (The send about to go holds the lock.)
        async with self.lock, asyncio.timeout(CALL_SECONDS):
            return await self.with_lock(method, ask)

    async def with_lock(
        self, method: str, ask: Callable[[ClientSession], Awaitable[Asked]], once: bool = False
    ) -> Asked:
        """on_session, with the connection's lock held. `once`: never tried again, on the session
        open now (sending)."""
        self.held(method)  # (A 429 the call before got.)
        limited: list[float] = []
        self.limited = limited
        kept: Kept | None = None
        try:
            kept = await self.opened()
            try:
                return await self.asked(kept, ask)
            except Exception as exc:
                if (
                    once
                    or limited
                    or self.closed
                    or bounded.cancelled_now()
                    or not gone(exc)
                ):  # fmt: skip
                    raise
                logger.info("Slack's MCP session ended (%s); another opened.", describe(exc)[:200])
                self.retire(kept)
            kept = await self.opened()
            return await self.asked(kept, ask)
        except Exception as exc:
            if bounded.cancelled_now():
                # A cancel (Chief of Staff stopping) some client code turned into an error
                # (anyio's ClosedResourceError): still a cancel, never a failed call a loop
                # goes on from (r80-shutdown-hang).
                raise asyncio.CancelledError from exc
            if limited:
                # Slack's 429, however mcp said it (HTTPStatusError, ClosedResourceError).
                if kept:
                    self.retire(kept)
                raise self.rate_limited(method, max(limited)) from exc
            raise
        finally:
            self.limited = None

    async def sending(
        self, method: str, ask: Callable[[ClientSession], Awaitable[Asked]], before: Before | None
    ) -> Asked:
        """`ask`, which posts something: asked once, never again, whatever becomes of it (a call
        tried again when its connection closed posted twice; an independent review of 0.1.83).
        On a session that answered lately, else one opened now: one Slack ended while it was
        idle would refuse it. `before`: what is read last, with the lock held (on the same
        session: LastLook), and raises Held when it may not go after all; nothing is awaited
        between its end and the send. What fails once the send began, unless Slack refused it, may
        have been posted: SentUnknownError."""
        self.held(method)
        async with self.lock:
            began = False
            try:
                async with asyncio.timeout(CALL_SECONDS):
                    self.held(method)
                    kept = self.kept
                    if kept and time.monotonic() - kept.answered > ANSWERED_LATELY:
                        self.retire(kept)
                    await self.opened()
                    if before is not None:
                        token = LOOKING.set(looking := LastLook())
                        try:
                            await before()
                        finally:
                            looking.open = False
                            LOOKING.reset(token)
                    if not (self.kept and self.kept.usable(self.token() or "")):
                        raise SlackError("Slack's connection closed before it was sent.")
                    began = True
                    return await self.with_lock(method, ask, once=True)
            except (Held, SlackRateLimitError):
                raise
            except Exception as exc:
                if began and not not_taken(exc):
                    raise SentUnknownError(f"{describe(exc)[:300] or 'no answer'}") from exc
                raise

    def retire(self, kept: Kept):
        """`kept` used no more: closed in the background (ended), which close waits for."""
        if self.kept is kept:
            self.kept = None
        if kept.closing.is_set():
            return
        kept.closing.set()
        if kept.keeper and not kept.keeper.done():
            ending = asyncio.ensure_future(self.ended(kept))
            self.ending.add(ending)
            ending.add_done_callback(self.ending.discard)

    async def ended(self, kept: Kept):
        """`kept`'s task ended: CLOSE_SECONDS for its own end (mcp tells Slack's server: DELETE),
        then cut short (bounded.ended: as long again at most, said in the log if it goes on)."""
        if (keeper := kept.keeper) is None:
            return
        if kept.opened.is_set():
            await asyncio.wait({keeper}, timeout=CLOSE_SECONDS)
        await bounded.ended([keeper], "Slack's MCP session", CLOSE_SECONDS)

    async def close(self):
        """Chief of Staff stopping: its session closed (ended, a few seconds at most), and none
        opened after; a call under way ends with it."""
        self.closed = True
        if self.kept:
            self.retire(self.kept)
        if self.ending:
            await asyncio.wait(set(self.ending))

    async def list_tools(self) -> list:
        try:
            return (await self.on_session("tools/list", lambda session: session.list_tools())).tools
        except Exception as exc:
            if isinstance(exc, SlackError):
                raise
            raise SlackError(unreachable(exc)) from exc

    async def call(self, name: str, arguments: dict, before: Before | None = None) -> str:
        """A tool of Slack's. A send goes once (sending), `before` read last."""

        def ask(session: ClientSession) -> Awaitable[CallToolResult]:
            return session.call_tool(name, arguments)

        def post(session: ClientSession) -> Awaitable[CallToolResult]:
            """One request, and done once Slack answers it: call_tool lists the tools after its
            answer (to check its shape), and that failing would say a message posted wasn't."""
            request = CallToolRequest(
                params=CallToolRequestParams(name=name, arguments=arguments)
            )  # fmt: skip
            return session.send_request(ClientRequest(request), CallToolResult)

        try:
            if name == SEND_TOOL:
                result = await self.sending(name, post, before)
            else:
                result = await self.on_session(name, ask)
        except Exception as exc:
            if isinstance(exc, SlackError | Held):
                raise
            if refused(exc):
                said = unreachable(exc)
            elif timed_out(exc):
                said = f"no answer in {CALL_SECONDS:g} s"  # (0.1.75 said "TimeoutError".)
            else:
                said = describe(exc)
            raise SlackError(f"Slack MCP call {name} failed: {said}"[:500]) from exc
        text = "\n".join(item.text for item in result.content if isinstance(item, TextContent))
        if result.isError:
            raise SlackError(f"Slack rejected {name}: {text[:400]}")
        return text


# One message as Slack's MCP server lists it: where and who, then its text (then its permalink).
MESSAGE = re.compile(
    r"(?:Channel: <#(?P<channel>[A-Z0-9]+)>(?: \((?P<where>(?:[^()\n]|\([^()\n]*\))*)\))?"
    r"[^\n]*?\| )?"
    # A name may hold parentheses of its own: "Alice Chen (she/her)".
    r"From: <@(?P<user>[A-Z0-9]+)>(?: \((?P<name>(?:[^()\n]|\([^()\n]*\))*)\))?"
    r"(?P<rest>[^\n]*?)"
    r"(?:\n| \| )Text: (?P<text>.*?)"
    r"(?:\nPermalink: (?P<link>\S+)|(?=\n\S[^\n]*\| From: )|$)",
    re.DOTALL,
)
STAMP = re.compile(r"(?<!\w)ts: (\d{10}\.\d{6})")
THREAD_STAMP = re.compile(r"thread_ts[:=] ?(\d{10}\.\d{6})")
# Names Slack gives next to its ids: "<@U0BOB001> (Bob Li)", "<#C0DEPLOYS> (deploys)",
# "<@U0BOB001|bob>".
NAMED = re.compile(
    r"<([@#])([UWCDG][A-Z0-9]{2,})(?:\|([^>\n]{1,80}))?>"
    r"(?: \(((?:[^()\n]|\([^()\n]{0,40}\)){1,80})\))?"
)
MAX_NAMES = 2000
# A conversation shared with another workspace (Slack Connect, or the organization's), as Slack's
# conversations.info says it; what it says of each channel, shared or not; and a user who is no
# member of the workspace, as users.info does.
SHARED_WITH = ("is_ext_shared", "is_shared", "is_org_shared", "is_pending_ext_shared")
SAID_OF_EACH = ("is_ext_shared", "is_shared")
NOT_A_MEMBER = ("is_stranger", "is_restricted", "is_ultra_restricted")
# A person or conversation a message names ("<@U0ALICE1>", "<#C0DEPLOYS|deploys>").
MENTIONED = re.compile(r"<([@#])([UWCDG][A-Z0-9]{2,})(?:\|([^>\n]{1,80}))?>")
# Someone a message mentions ("<@U0ALICE1>"), and who they are by their Slack profile. Its
# label is a name, at most 80 characters as NAMED's: one with no ">" to close it was read to its
# line's end again for each mention ("<@U0ALICE1|" again and again: 10 s for a reply card on
# four such messages; 0.1.72 RC4 QA, R4-1).
MENTION = re.compile(r"<@([UW][A-Z0-9]{2,})(?:\|[^>\n]{0,80})?>")
PROFILE_TOOL = "slack_read_user_profile"
# A profile's word on whether it is a bot ("Bot: Yes"), as Slack's MCP server writes it.
PROFILE_BOT = re.compile(
    r"^[ \t*\-]*(?:is[ _])?bot\W{0,3}[:=][ \t]*\"?(yes|no|true|false)\b",
    re.IGNORECASE | re.MULTILINE,
)
PROFILE_NAME = re.compile(
    # Within its line: an empty "Display Name: " is not followed by the next line's text.
    r"^[ \t*\-]*(real[ _]name|full[ _]name|display[ _]name|name)\W{0,3}[:=][ \t]*"
    r"\"?([^\"\n]{1,80})",
    re.IGNORECASE | re.MULTILINE,
)


def profile_name(profile: str) -> str:
    """A person's name in what Slack's profile tool returned: JSON ({"real_name": …}, under
    "user" or "profile" too) or lines ("Real name: Alice Chen"); "" when none."""
    try:
        found = json.loads(profile)
    except ValueError:
        found = None
    if isinstance(found, dict):
        user = found.get("user")
        user = user if isinstance(user, dict) else {}
        for holder in (found, found.get("profile"), user, user.get("profile")):
            for key in ("real_name", "display_name", "name"):
                if isinstance(holder, dict) and (value := str(holder.get(key) or "").strip()):
                    return value[:80]
    if inner := unwrapped(profile):
        profile = inner[0]
    lines = {
        key.lower().replace("_", " "): value.strip() for key, value in PROFILE_NAME.findall(profile)
    }
    keys = ("real name", "full name", "display name", "name")
    return next((lines[key] for key in keys if lines.get(key)), "")


def names_in(text: str) -> dict[str, str]:
    """Slack ids and the names written next to them ("<@U0BOB001> (Bob Li)")."""
    found = {}
    for _kind, identifier, alias, name in NAMED.findall(text or ""):
        name = (name or alias).strip()
        if name and name != "?":
            found[identifier] = name
    return found


# What Slack adds after a message an app sent for someone ("2 *Sent using* <@U0…>", live: the
# owner's answer sent through Slack's MCP server): not their words. Only with its formatting
# or an app's mention: nobody types that. Its pieces, at the end of the message with only
# spaces between and after them: "Sent using" in one or two marks (*, _) on each side, then a
# mention or up to 40 characters of a name; or "Sent using", then a mention (unattributed).
ATTRIBUTED_BY = "Sent using"
ATTRIBUTION_MARKS = "*_"
# What a name after it can't hold.
ATTRIBUTION_NOT_NAME = "\n*_<"
ATTRIBUTION_NAME_MOST = 40
# An app's mention: its label is its name, at most 80 characters (as MENTION's).
APP_MENTION = re.compile(r"<@[UWB][A-Z0-9]{2,}+(?:\|[^>\n]{0,80}+)?+>")
SPACES = re.compile(r"\s*+")


def after_spaces(text: str, at: int) -> int:
    """Where the spaces from `at` end."""
    found = SPACES.match(text, at)
    return found.end() if found else at


def unattributed(text: str) -> str:
    """A message's words without the attribution Slack adds for an app that sent it. Each
    "Sent using" is read once, from the last: whether what follows it is pieces of an
    attribution to the end (0.1.71's rule, one regex, tried every way to split a name and the
    spaces after it: "*Sent using* x " twelve times then "*" took 3 s, sixteen times minutes;
    0.1.72 RC3 QA, R3-1). The message is cut where that rule cut it: at the spaces before the
    first piece of the attribution it ends with."""
    if not text or ATTRIBUTED_BY not in text:
        return text
    size = len(text)
    # The start of each piece that the rest of the message after it is pieces and spaces.
    ends_it: set[int] = set()

    def then_ends(at: int) -> bool:
        """Whether text[at:] is spaces, or spaces then pieces to the end."""
        at = after_spaces(text, at)
        return at == size or at in ends_it

    def mentioned(at: int) -> int:
        found = APP_MENTION.match(text, at)
        return found.end() if found else -1

    def named(start: int) -> bool:
        """Whether a mention or a name may follow from `start` (after its spaces: 1 to 40
        characters, or some of those spaces themselves) with only pieces or spaces after it."""
        word = after_spaces(text, start)
        if (end := mentioned(word)) >= 0 and then_ends(end):
            return True
        if word - start > text.count("\n", start, word) and then_ends(word):
            return True  # A name of the spaces themselves (not of line ends).
        stop = word
        while (
            stop < min(word + ATTRIBUTION_NAME_MOST, size)
            and text[stop] not in ATTRIBUTION_NOT_NAME
        ):
            stop += 1
        if stop == word:
            return False
        # Each end the name may have, from the last: what follows it, once.
        following = after_spaces(text, stop)
        for end in range(stop, word, -1):
            if end < size and not text[end].isspace():
                following = end
            if following == size or following in ends_it:
                return True
        return False

    found = []
    at = text.find(ATTRIBUTED_BY)
    while at >= 0:
        found.append(at)
        at = text.find(ATTRIBUTED_BY, at + len(ATTRIBUTED_BY))
    for at in reversed(found):
        after = at + len(ATTRIBUTED_BY)
        if (end := mentioned(after_spaces(text, after))) >= 0 and then_ends(end):
            ends_it.add(at)
        marks = 0
        while marks < 3 and after + marks < size and text[after + marks] in ATTRIBUTION_MARKS:
            marks += 1
        if marks in (1, 2) and at and text[at - 1] in ATTRIBUTION_MARKS and named(after + marks):
            ends_it.add(at - 1)
            if at > 1 and text[at - 2] in ATTRIBUTION_MARKS:
                ends_it.add(at - 2)
    if not ends_it:
        return text
    cut = min(ends_it)
    while cut and text[cut - 1].isspace():
        cut -= 1
    return text[:cut]


def entities(text: str) -> str:
    """Slack writes "&", "<" and ">" in a message's text as entities."""
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


# Since November 2026 Slack's MCP server answers in JSON: a listing in one field ("messages": a
# thread or a channel's history, "results": a search, "result": a profile or reactions) and
# what else it says in others ("pagination_info"). Before, it answered in lines.
LISTING_FIELDS = ("messages", "results", "result")
EMAIL = re.compile(r" ?<[^<>\s@|]+@[^<>\s|]+>")
# Slack's note that a listing is whole, and how many replies a thread has.
NO_MORE = re.compile(r"\bno more\b|\bend of results\b", re.IGNORECASE)
THREAD_TOTAL = re.compile(r"=== THREAD REPLIES \((\d{1,6}) total\)")


def unwrapped(listed: str) -> tuple[str, str] | None:
    """The listing in what Slack's MCP server answered as JSON, and the field it was in; None
    when the answer is not such JSON (Slack's earlier format, an error)."""
    text = (listed or "").strip()
    if not text.startswith("{"):
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    if isinstance(found, dict):
        for field in LISTING_FIELDS:
            if isinstance(found.get(field), str):
                return found[field], field
    return None


def plain(listed: str) -> str:
    """What Slack answered, as text to look for links and ids in: a JSON answer's values one
    per line (its links unescaped: "https:\\/\\/…" is "https://…"), else as it is."""
    text = (listed or "").strip()
    if not text.startswith(("{", "[")):
        return listed or ""
    try:
        found = json.loads(text)
    except ValueError:
        return listed

    def lines(value, key: str = "") -> list[str]:
        if isinstance(value, dict):
            return [line for name, item in value.items() for line in lines(item, str(name))]
        if isinstance(value, list):
            return [line for item in value for line in lines(item, key)]
        if key in LISTING_FIELDS:
            return [str(value)]
        return [f"{key}: {value}" if key else str(value)]

    return "\n".join(lines(found))


def scrubbed(text: str) -> str:
    """Slack's text without the email addresses its lines give people ("Bob <bob@acme.com>")."""
    return EMAIL.sub("", text or "")


PERSON = r"(?P<name>[^\n]*?)(?: <(?P<email>[^<>\n]*)>)? \((?:ID: )?(?P<user>[UWB][A-Z0-9]{2,})\)"
FROM_LINE = re.compile(rf"From: {PERSON} ?")
TIME_LINE = re.compile(r"Time: \S[^\n]*")
TS_LINE = re.compile(r"Message[ _]TS: (?P<ts>\d{10}\.\d{6}) ?", re.IGNORECASE)
PARENT_LINE = re.compile(r"=== THREAD PARENT MESSAGE ===")
REPLIES_LINE = re.compile(r"=== THREAD REPLIES \((?P<total>\d+)\b[^()\n]*\) ===")
REPLY_LINE = re.compile(r"--- Reply (?P<number>\d+) of (?P<total>\d+) ---")
NO_REPLIES = re.compile(r"No thread mes+ages?\.?", re.IGNORECASE)
CHANNEL_LINE = re.compile(
    r"Channel: (?P<where>[^\n]*?) \((?:ID: )?(?P<channel>[CDG][A-Z0-9]{2,})\) ?"
)
CHANNEL_MESSAGE = re.compile(
    # Only a line that ends as the block's does: from each "(U…) at " in it, the time was read
    # to the line's end again ("a (U01) at " again and again: 0.4 s a line at 40,000).
    rf"=== Message from (?=[^\n]* === ?\Z){PERSON} at (?P<time>[^\n]+?) === ?"
)
SEARCH_LINE = re.compile(r"# Search Results for:[^\n]*")
SEARCH_MESSAGES = re.compile(r"## Messages \((?P<total>\d+) results?\)")
SEARCH_SECTION = re.compile(r"## \w[\w ]* \(\d+ results?\)")
RESULT_LINE = re.compile(r"### Result (?P<number>\d+) of (?P<total>\d+)")
PARTICIPANTS_LINE = re.compile(r"Participants: (?P<people>[^\n]*)")
# The id Slack writes after each of a DM's people ("Dana Lee (Contractor) (ID: U0ALICE1)"): the
# last "(ID: U…)" before ", " or the line's end. A name may hold "(…)" and ", " of its own.
PARTICIPANT_ID = re.compile(r" \((?:ID: )?([UWB][A-Z0-9]{2,})\)(?=, |\s*$)")


def sent_in(sent: str) -> str:
    """The DM (D…) Slack says a message it sent to someone went to: its answer's own channel
    field, else the first DM it linked to; "" when it says none."""
    with suppress(ValueError, TypeError, AttributeError):
        found = json.loads((unwrapped(sent) or (sent, ""))[0])
        details = found.get("message_details") if isinstance(found, dict) else None
        channel = str((details or {}).get("channel_id") or "")
        if re.fullmatch(r"D[A-Z0-9]{2,}", channel):
            return channel
    linked = [one for one in PERMALINK_CHANNEL.findall(sent) if one.startswith("D")]
    return linked[0] if linked else ""


def participants(listed: str) -> list[tuple[str, str]] | None:
    """A DM's people, (id, name), as Slack's search lists them: each name is all of what comes
    before the id Slack writes after it (RS-1: "Dana Lee (Contractor)", "Alice Chen (she/her)"
    were dropped, and the owner left alone in their DM with her). None when the line is not
    wholly read so: who is in it is then not known from it. A name holding an id of its own
    only adds someone; it never hides anyone Slack lists."""
    found: list[tuple[str, str]] = []
    start = 0
    for match in PARTICIPANT_ID.finditer(listed):
        name = " ".join(listed[start : match.start()].split())
        if not name:
            return None
        found.append((match.group(1), name))
        start = match.end() + (2 if listed.startswith(", ", match.end()) else 0)
    if not found or listed[start:].strip():
        return None
    return found


REPLY_COUNT_LINE = re.compile(r"Reply count: \d+")
PERMALINK_FIELD = re.compile(r"Permalink: (?:\[[^\]\n]*\]\((?P<url>[^)\s]+)\)|(?P<bare>\S+))")
TEXT_LINE = re.compile(r"Text: ?(?P<first>[^\n]*)")
REACTIONS_LINE = re.compile(r"Reactions: (?P<reactions>[^\n]*)")
THREAD_INFO_LINE = re.compile(r"Thread: \d+ repl(?:y|ies)\b[^\n]*")
# A reaction's name and how many reacted ("robot_face (1)", "+1 (2)"): a name starts only where
# a run of its characters does. From each of a word's characters, one with no " (n)" after it
# was read again to its end: anyone's message whose last line is "Reactions: " and one word of
# 20,000 characters, 14-28 s at every poll (0.1.72 RC4 QA, R4-2).
REACTION = re.compile(r"(?<![\w+\-'])([\w+\-']+(?:::[\w\-]+)?) \((\d+)\)")
# A line in a message's text written to look like one of Slack's lines around a message. (Its
# spaces on its own line: one on a line after blank ones is found from that line just the same,
# and from each of thousands of blank lines the rest was read again; 0.1.72 RC2 QA, R2-3.)
SECTION_LOOKALIKE = re.compile(
    r"^[^\S\n]*(?:=== THREAD |=== Message from |--- Reply \d|### Result \d|## Messages \(|"
    r"Message[ _]TS: |From: [^\n]*\((?:ID: )?[UWB][A-Z0-9]{2,}\))",
    re.MULTILINE | re.IGNORECASE,
)


def header_at(lines: list[str], start: int, *patterns: re.Pattern) -> list[re.Match] | None:
    """These of Slack's lines, in this order, from line `start` on; None unless all match."""
    found = []
    for offset, pattern in enumerate(patterns):
        line = lines[start + offset] if start + offset < len(lines) else None
        if line is None or not (match := pattern.fullmatch(line)):
            return None
        found.append(match)
    return found


def body_of(lines: list[str], start: int, stop: int) -> tuple[str, dict[str, int], str]:
    """A message's text between its header and the next one's (or the end), without the blank
    lines around it; its reactions ("robot_face" -> how many), and Slack's line on the thread it
    starts ("" for none). Slack writes "Reactions: …" (and in a channel "Thread: 2 replies …")
    after the text."""
    kept = lines[start:stop]
    while kept and not kept[-1].strip():
        kept.pop()
    reactions: dict[str, int] = {}
    replied = ""
    while kept and (
        (found := REACTIONS_LINE.fullmatch(kept[-1])) or THREAD_INFO_LINE.fullmatch(kept[-1])
    ):
        if found:
            reactions = {name: int(count) for name, count in REACTION.findall(found["reactions"])}
        else:
            replied = replied or kept[-1]  # (Slack's own is the last: one above it is text.)
        kept.pop()
    # Its blank lines before it, left out at once (one at a time from the list's start, each
    # moved all the others: 40,000 of them before a word, 0.1 s each time its listing was read,
    # several times a poll).
    first = next((index for index, line in enumerate(kept) if line.strip()), len(kept))
    kept = kept[first:]
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept), reactions, replied


def section_entry(
    person: re.Match,
    stamp: str,
    text: str,
    *,
    channel: str = "",
    where: str = "",
    thread_ts: str = "",
    link: str = "",
    reactions: dict[str, int] | None = None,
    people: list[tuple[str, str]] | None = None,
    replies: str = "",
) -> dict:
    """One message of Slack's JSON answers, in the fields `parse` gives (`head`: Slack's
    line on who wrote it where, as its earlier format wrote it; never an email address), with
    Slack's line on the thread it starts (`replies`: "Thread: 2 replies (latest: …)")."""
    words = unattributed(text)
    name = " ".join((person["name"] or "").split())
    where = where.strip().lstrip("#")
    where = "" if where.upper() in {"DM", "GROUP DM"} else where
    shown = f"<#{channel}>" + (f" ({where})" if where else "") if channel else ""
    head = " | ".join(
        part
        for part in (
            f"Channel: {shown}" if shown else "",
            f"From: <@{person['user']}>" + (f" ({name})" if name else ""),
            f"ts: {stamp}",
            f"thread_ts: {thread_ts}" if thread_ts else "",
        )
        if part
    )
    return {
        "channel": channel,
        "where": where,
        "user": person["user"],
        "name": name,
        "ts": stamp,
        "thread_ts": thread_ts,
        "text": entities(" ".join(words.split())),
        "said": entities("\n".join(line.rstrip() for line in words.splitlines())),
        "link": link,
        "head": head,
        "replies": replies,
        "raw": text,
        "reactions": list(reactions or {}),
        "reacted": dict(reactions or {}),  # How many reacted with each.
        "people": people or [],
        "sections": True,  # Read from Slack's JSON answers.
    }


def numbered(numbers: dict[int, int]) -> dict[int, int]:
    """Where each numbered header block of Slack's is ("--- Reply 2 of 3 ---" and the lines
    after it; line -> its number): number -> line, for the numbers only one block claims."""
    places: dict[int, list[int]] = {}
    for index, number in numbers.items():
        places.setdefault(number, []).append(index)
    return {number: where[0] for number, where in places.items() if len(where) == 1}


# Which lines of a JSON answer are Slack's own, and which a message's text, when anyone can
# write lines like Slack's in a message ("Message TS: …", "=== THREAD PARENT MESSAGE ===", a
# whole "--- Reply 2 of 3 ---" block)? Messages are told apart by Slack's section structure
# only, never by a line alone:
# - the listing is the JSON field's string, so nothing in a message reaches past it (the
#   pagination note is another field);
# - a message starts only at Slack's full header block (its separator line, then From, Time
#   and Message TS lines, in that order, after a blank line), and only the block expected next:
#   the thread's first message at the very top, replies and search results by their numbers
#   ("Reply k of N": k counts up from 1, N is the total Slack gave first), a channel's
#   messages newest first (each block an older ts than the one before). Past the last number,
#   nothing starts a message: what follows is the last message's text;
# - a number (or in a channel a ts) that two full blocks claim is nobody's: one of them was
#   written in a message's text, and which one cannot be told, so neither starts a message
#   (the text stays with the message before them). So in a thread or a search, text never
#   makes a message by someone else: a forged block either is not the one expected next, or
#   claims a number Slack's own block claims too; at worst what one person wrote after it
#   stays in their message. A channel's history has no numbers: there a whole block with an
#   older ts than the message it is written in, and a ts of its own, cannot be told from
#   Slack's (it can only sit below the newest message, so the newest is always Slack's).
# - a thread Slack closes with "No thread messsages" has no replies: blocks in its first
#   message's text are its text, whatever they claim (nothing Slack wrote can compete there).
# Any full block left in a message's text is that message's sender's text: shown as theirs,
# said to look like other messages, never a message of whoever it names. When a real message
# may be in another's text (a number two blocks claim, fewer messages than Slack counts), who
# wrote what is unsure: callers say so plainly (the third value; `parse`'s second).
def thread_listing(lines: list[str], channel: str) -> tuple[list[dict], bool, bool] | None:
    top = header_at(lines, 0, PARENT_LINE, FROM_LINE, TIME_LINE, TS_LINE)
    if not top:
        return None
    _, person, _, stamp = top
    root = stamp["ts"]

    def reply_block(index: int) -> list[re.Match] | None:
        if index < 1 or lines[index - 1].strip():
            return None
        return header_at(lines, index, REPLY_LINE, FROM_LINE, TIME_LINE, TS_LINE)

    headers = {index: found for index in range(len(lines)) if (found := reply_block(index))}
    numbers = {index: int(found[0]["number"]) for index, found in headers.items()}
    unique = numbered(numbers)
    claimed_twice = len(numbers) != len(set(numbers.values()))
    closing = [line for line in lines if line.strip()][-1:]
    alone = bool(closing) and NO_REPLIES.fullmatch(closing[0].strip()) is not None
    heading = (
        None
        if alone
        else next(
            (
                (index, int(found["total"]))
                for index, line in enumerate(lines)
                if index > 4
                and not lines[index - 1].strip()
                and (found := REPLIES_LINE.fullmatch(line))
                and (first := unique.get(1)) is not None
                and first > index
                and not any(item.strip() for item in lines[index + 1 : first])
                and int(headers[first][0]["total"]) == int(found["total"])
            ),
            None,
        )
    )
    accepted: list[int] = []  # Where each reply's header block is.
    if heading:
        index, total = heading
        previous, place_before = float(root), index
        for number in range(1, total + 1):
            place = unique.get(number)
            header = headers.get(place) if place is not None else None
            if (
                place is None
                or header is None
                or place <= place_before
                or int(header[0]["total"]) != total
                or float(header[3]["ts"]) <= previous
            ):
                break  # Not the one expected next: what follows is the message before's text.
            accepted.append(place)
            previous, place_before = float(header[3]["ts"]), place
    # The first message runs to the replies' heading, else to the end, where "No thread
    # messsages" closes the listing, not its text.
    tail = lines[4 : heading[0]] if heading and accepted else lines[4:]
    if not accepted:
        while tail and not tail[-1].strip():
            tail.pop()
        if len(tail) >= 2 and NO_REPLIES.fullmatch(tail[-1].strip()) and not tail[-2].strip():
            tail = tail[:-1]
    text, reactions, _ = body_of(tail, 0, len(tail))
    found = [
        section_entry(
            person,
            root,
            text,
            channel=channel,
            thread_ts=root if accepted else "",
            reactions=reactions,
        )
    ]
    for position, place in enumerate(accepted):
        header = headers[place]
        stop = accepted[position + 1] if position + 1 < len(accepted) else len(lines)
        text, reactions, _ = body_of(lines, place + 4, stop)
        found.append(
            section_entry(
                header[1],
                header[3]["ts"],
                text,
                channel=channel,
                thread_ts=root,
                reactions=reactions,
            )
        )
    parents = [
        index
        for index in range(1, len(lines))
        if header_at(lines, index, PARENT_LINE, FROM_LINE, TIME_LINE, TS_LINE)
    ]
    forged = bool(set(headers) - set(accepted)) or bool(parents)
    # A real reply may be in another message's text: blocks Slack's numbers cannot tell apart.
    unsure = bool(set(headers) - set(accepted)) and (
        alone or claimed_twice or not heading or len(accepted) < heading[1]
    )
    return found, forged, unsure


def channel_listing(lines: list[str]) -> tuple[list[dict], bool, bool] | None:
    top = CHANNEL_LINE.fullmatch(lines[0]) if lines else None
    if not top:
        return None
    channel, where = top["channel"], top["where"]

    def block(index: int) -> list[re.Match] | None:
        if index < 1 or lines[index - 1].strip():
            return None
        return header_at(lines, index, CHANNEL_MESSAGE, TS_LINE)

    headers = {index: found for index in range(1, len(lines)) if (found := block(index))}
    claimed: dict[str, int] = {}
    for header in headers.values():
        claimed[header[1]["ts"]] = claimed.get(header[1]["ts"], 0) + 1
    accepted: list[int] = []
    newer = float("inf")
    first = next((index for index, line in enumerate(lines) if index and line.strip()), None)
    for index, header in headers.items():
        stamp = float(header[1]["ts"])
        if not accepted and index != first:
            break  # The first message comes right after the channel's line.
        if claimed[header[1]["ts"]] > 1 or stamp >= newer:
            continue  # Not one of Slack's: the text of the message it is in.
        accepted.append(index)
        newer = stamp
    found = []
    for position, place in enumerate(accepted):
        header = headers[place]
        stop = accepted[position + 1] if position + 1 < len(accepted) else len(lines)
        text, reactions, replied = body_of(lines, place + 2, stop)
        stamp = header[1]["ts"]
        found.append(
            section_entry(
                header[0],
                stamp,
                text,
                channel=channel,
                where=where,
                thread_ts=stamp if replied else "",
                reactions=reactions,
                replies=replied,
            )
        )
    forged = bool(set(headers) - set(accepted))
    # Unnumbered: a block left out may be Slack's own, left in another message's text.
    return found, forged, forged


def search_listing(lines: list[str]) -> tuple[list[dict], bool, bool] | None:
    if not lines or not SEARCH_LINE.fullmatch(lines[0]):
        return None
    heading = next(
        (
            (index, int(found["total"]))
            for index, line in enumerate(lines[:6])
            if (found := SEARCH_MESSAGES.fullmatch(line))
        ),
        None,
    )
    if not heading:
        return [], False, False  # "No results found."

    def fields(index: int) -> dict | None:
        """A result's header block from its "### Result k of N" line: its matches by field,
        and the line its text starts on."""
        numbered_as = RESULT_LINE.fullmatch(lines[index])
        if index + 1 >= len(lines) or not numbered_as:
            return None
        before = lines[index - 1] if index else ""
        if not (
            SEARCH_MESSAGES.fullmatch(before)
            or (not before.strip() and index >= 3 and lines[index - 2].strip() == "---")
        ):
            return None
        place = index + 1
        got: dict = {"number": int(numbered_as["number"]), "total": int(numbered_as["total"])}
        order = [
            ("channel", CHANNEL_LINE, True),
            ("people", PARTICIPANTS_LINE, False),
            ("from", FROM_LINE, True),
            ("time", TIME_LINE, True),
            ("ts", TS_LINE, True),
            ("count", REPLY_COUNT_LINE, False),
            ("link", PERMALINK_FIELD, False),
            ("text", TEXT_LINE, True),
        ]
        for name, pattern, required in order:
            match = pattern.fullmatch(lines[place]) if place < len(lines) else None
            if match:
                got[name] = match
                place += 1
            elif required:
                return None
        got["start"] = place
        return got

    headers = {index: got for index in range(len(lines)) if (got := fields(index))}
    unique = numbered({index: int(got["number"]) for index, got in headers.items()})
    start, total = heading
    accepted: list[int] = []
    previous = start
    for number in range(1, total + 1):
        place = unique.get(number)
        if place is None or place <= previous or headers[place]["total"] != total:
            break
        accepted.append(place)
        previous = place
    found = []
    for position, place in enumerate(accepted):
        got = headers[place]
        last = position + 1 == len(accepted)
        stop = accepted[position + 1] if not last else len(lines)
        body = lines[got["start"] : stop]
        if last:
            # After the last result: other sections ("## Files (2 results)") are not its text.
            cut = next(
                (
                    index
                    for index, line in enumerate(body)
                    if SEARCH_SECTION.fullmatch(line) and index and not body[index - 1].strip()
                ),
                None,
            )
            body = body[:cut] if cut is not None else body
        while body and not body[-1].strip():
            body.pop()
        if body and body[-1].strip() == "---":
            body.pop()  # The line Slack ends each result with.
        first = got["text"]["first"].strip()
        body = ([first] if first else []) + body
        text, reactions, _ = body_of(body, 0, len(body))
        link = (got["link"]["url"] or got["link"]["bare"]) if "link" in got else ""
        root = threads.PERMALINK.search(link or "")
        stamp = got["ts"]["ts"]
        thread_ts = root.group(4) if root and root.group(4) else ""
        if not thread_ts and "count" in got:
            thread_ts = stamp  # A thread's first message.
        people = participants(got["people"]["people"]) if "people" in got else []
        found.append(
            section_entry(
                got["from"],
                stamp,
                text,
                channel=got["channel"]["channel"],
                where=got["channel"]["where"],
                thread_ts=thread_ts,
                link=link,
                reactions=reactions,
                people=people,
            )
        )
    numbers = [got["number"] for got in headers.values()]
    unsure = len(numbers) != len(set(numbers)) or len(accepted) < total
    return found, bool(set(headers) - set(accepted)), unsure


def sectioned(listed: str, channel: str = "") -> tuple[list[dict], bool, bool] | None:
    """The messages of one of Slack's JSON answers (a thread, a channel's history, a search),
    whether text in them was made to look like Slack's own lines, and whether a real message
    may be in another's text (who wrote what is unsure); None when it is not one.

    Slack's lines around a message in its JSON answers. A thread:
      === THREAD PARENT MESSAGE ===
      From: Bob Li <bob@acme.com> (U0BOB001)
      Time: 2026-11-21 09:16:40 PST
      Message TS: 1795201000.100100
      <text>
      Reactions: robot_face (1)

      === THREAD REPLIES (2 total) ===            (or: "No thread messsages", Slack's spelling)

      --- Reply 1 of 2 ---
      From: … / Time: … / Message TS: … / <text>
    A channel's history (newest first):
      Channel: #deploys (C0DEPLOYS)

      === Message from Bob Li <bob@acme.com> (U0BOB001) at 2026-11-21 09:16:40 PST ===
      Message TS: 1795201000.100100
      <text>
      Thread: 2 replies (latest: 2026-11-21 09:33:20 PST)
      Reactions: robot_face (1)
    A search:
      # Search Results for: <query>

      ## Messages (2 results)
      ### Result 1 of 2
      Channel: DM (ID: D0BOB0001)                  (or "#deploys (ID: C0DEPLOYS)")
      Participants: Bob Li (ID: U0BOB001), Owner (ID: U0OWNER1)
      From: Bob Li <bob@acme.com> (ID: U0BOB001)
      Time: 2026-11-20 18:03:20 PST
      Message_ts: 1795199000.400400
      Reply count: 1                                (a thread's first message)
      Permalink: [link](https://acme.slack.com/archives/D0BOB0001/p1795199000400400)
      Text:
      <text>

      ---

      ### Result 2 of 2 …
    """
    found = unwrapped(listed)
    if not found:
        return None
    lines = found[0].replace("\r\n", "\n").split("\n")
    return thread_listing(lines, channel) or channel_listing(lines) or search_listing(lines)


PERMALINK_LINE = re.compile(r"^Permalink: (\S+)", re.MULTILINE)
# A line in a message's text made to look like Slack's own lines around a message (its spaces
# on its own line, as SECTION_LOOKALIKE's).
LOOKALIKE = re.compile(
    r"^[^\S\n]*(?:Channel: <#|From: <@|Text: |Permalink: )|\| From: <@", re.MULTILINE
)
LOOKALIKES = (LOOKALIKE, SECTION_LOOKALIKE)
UNREADABLE = "New in Slack, in a form Chief of Staff could not read here: open Slack to see it."
FORGED_NOTE = (
    "Some message text here is made to look like Slack's own lines (another sender, place or "
    "permalink), so who wrote what below may not be right."
)


def parse(listed: str, channel: str = "") -> tuple[list[dict], bool]:
    """The messages of what Slack listed (a thread, a channel's history, a search), in the
    listing's order (channel, where (its name), user, name, ts, thread_ts, text: on one line,
    said: as written, link, head: Slack's own line(s) before the text, raw: the text as
    listed, reactions: their names, people: a DM's participants as (id, name)), and whether
    text in it was made to look like Slack's own lines in a way that can mislead (a permalink
    line that ends no message, a message closed by another's permalink, two messages with one
    ts; in Slack's JSON answers, a header block of Slack's left in a message's text).

    Slack's JSON answers are read by their sections (see thread_listing); `channel`: where a
    thread read there is (Slack's thread listing does not say). In its earlier line format,
    when the listing gives a message its permalink, the message goes on to it: a "From: …" or
    "Channel: …" line before that is its text (anyone can write one), not another message."""
    if (sections := sectioned(listed, channel)) is not None:
        return sections[0], sections[2]
    listed = listed or ""
    ends = []  # Where each permalink line naming a message is, and that message's ts.
    for line in PERMALINK_LINE.finditer(listed):
        if named := PERMALINK.search(line[1]):
            ends.append((line.start(), line.end(), ".".join(named.groups()), line[1]))
    found: list[dict] = []
    made: list[tuple[re.Match, str, int]] = []  # Each one's match, ts and where its text starts.
    used, spans, place, misled = set(), [], 0, False

    def entry(match: re.Match, stamp: str, start: int, stop: int, link: str) -> dict:
        rest = match["rest"] or ""
        raw = listed[start:stop]
        linked = PERMALINK.search(link)
        root = THREAD_STAMP.search(rest) or THREAD_STAMP.search(link)
        name = (match["name"] or "").strip()
        head = listed[match.start() : match.start("text")].removesuffix("Text: ")
        return {
            "channel": match["channel"] or "",
            "where": (match["where"] or "").strip(),
            "user": match["user"],
            "name": "" if name == "?" else name,
            "ts": stamp or (".".join(linked.groups()) if linked else ""),
            "thread_ts": root.group(1) if root else "",
            "text": entities(" ".join(unattributed(raw).split())),
            # As written: its lines, lists and code blocks (and spaces) kept.
            "said": entities(
                "\n".join(line.rstrip() for line in unattributed(raw).strip("\n").splitlines())
            ),
            "link": link,
            "head": head.rstrip(" |\n"),
            "raw": raw.strip("\n"),
            "reactions": [],
            "reacted": {},
            "people": [],
        }

    while match := MESSAGE.search(listed, place):
        found_stamp = STAMP.search(match["rest"] or "")
        stamp = found_stamp.group(1) if found_stamp else ""
        start = match.start("text")
        own = stamp and next((end for end in ends if end[0] > start and end[2] == stamp), None)
        if own:
            stop, link, place = own[0], own[3], own[1]
            used.add(own[0])
        else:
            stop, link = match.end("text"), match["link"] or ""
            place = max(match.end(), place + 1)
            if link:
                used.add(match.start("link") - len("Permalink: "))
                closing = PERMALINK.search(link)
                closes = ".".join(closing.groups()) if closing else ""
                if stamp and closes and closes != stamp:
                    # Its header was written in a message's text: that message ended itself
                    # early (with a copy of its permalink) and goes on to here, its own.
                    misled = True
                    if made and made[-1][1] == closes:
                        before, before_stamp, before_start = made.pop()
                        found.pop()
                        spans.pop()
                        match, stamp, start = before, before_stamp, before_start
        made.append((match, stamp, start))
        found.append(entry(match, stamp, start, stop, link))
        spans.append((start, stop))
    stamps = [entry["ts"] for entry in found if entry["ts"]]
    # A permalink line in a message's text was written there; one outside every message is
    # out of place: a message whose text named its own permalink to end early, say.
    astray = any(
        start not in used and not any(first <= start < last for first, last in spans)
        for start, *_ in ends
    )
    return found, misled or astray or len(stamps) != len(set(stamps))


def goes_on(listed: str, found: int) -> bool:
    """Whether a thread Slack listed (`found` messages of it) goes on past it, as Slack says: its
    pagination note, or how many replies it has."""
    if not (listed or "").lstrip().startswith("{"):
        return False
    with suppress(ValueError):
        note = str((json.loads(listed) or {}).get("pagination_info") or "")
        if note.strip() and not NO_MORE.search(note):
            return True
    total = THREAD_TOTAL.search(listed)
    return bool(total) and int(total.group(1)) + 1 > found


def messages(listed: str, channel: str = "") -> list[dict]:
    """The messages of what Slack listed, in the listing's order (see `parse`)."""
    return parse(listed, channel)[0]


def known(listed: str) -> bool:
    """Whether Slack's answer is a listing in a form read here (Slack's JSON answers by their
    sections; its earlier lines when they give a message), even one with no message in it."""
    return sectioned(listed) is not None or bool(parse(listed)[0])


def listing_keys(listed: str) -> list[str]:
    """Keys ("slack:<ts>") of the messages Slack listed: the messages read in it when each has
    a ts (a ts in a message's text is not a message), else every ts in it (in a form not read
    here; never in Slack's JSON answers, which are read by their sections)."""
    if (sections := sectioned(listed)) is not None:
        # Slack's own messages only: a ts written in a message's text is that message's text
        # (it reaches its readers there, as its sender's), never a message of its own.
        return [f"slack:{stamp}" for stamp in dict.fromkeys(e["ts"] for e in sections[0])]
    found = parse(listed)[0]
    if found and all(entry["ts"] for entry in found):
        # Also when who wrote which is unsure: a message's header with its own permalink is
        # always read as one.
        return [f"slack:{stamp}" for stamp in dict.fromkeys(entry["ts"] for entry in found)]
    return message_keys(listed)


def for_session(
    listed: str, stamps: set[str], limit: int = MAX_RESULT_CHARS, channel: str = ""
) -> str:
    """Only these messages ("1712345678.000100") of what Slack listed, for a session to read:
    Slack's line on who wrote it where (with ids and ts), its permalink, and its text quoted
    ("> ", so a line in it cannot pass for Slack's) and shortened to its share of `limit` (a
    cut says how much is left). Its lines that look like another message stay its sender's,
    said so; when who wrote what is unsure, that is said first. Slack's JSON answers are never
    given as they are (a line written in a message there reads as Slack's own): what is not
    read here is said to be so. Slack's earlier line format, when it does not show each of
    these messages in a form known here: what Slack listed (cut at `limit`, saying so; only the
    entries ending in their permalinks when it has those)."""
    found, forged = parse(listed, channel)
    kept = [entry for entry in found if entry["ts"] in stamps]
    missing = stamps - {entry["ts"] for entry in kept}
    if unwrapped(listed) is not None and (missing or not kept):
        unread = (
            f"({len(missing)} of these Slack messages ({', '.join(sorted(missing))}) came in a "
            "form Chief of Staff cannot read: nothing of them is quoted here. Have them read with "
            "Slack's tools to see who wrote what.)"
        )
        if not kept:
            return unread
        return f"{for_session(listed, stamps - missing, limit, channel)}\n\n{unread}"
    if not kept or missing:
        # Its entries by their permalinks, at least: a page has other conversations too (in
        # Slack's earlier format, where each ends with its permalink). Never the email addresses
        # Slack gives people.
        text = plain(listed)
        if unwrapped(listed) is None:
            text = threads.slack_entries(text, stamps) or text
        listed = scrubbed(text)
        cut = len(listed) - limit
        note = f"{FORGED_NOTE}\n\n" if forged else ""
        return note + listed[:limit] + (f"\n(cut here: {cut} more characters)" if cut > 0 else "")
    return quoted_entries(kept, forged, limit)


def quoted_entries(kept: list[dict], forged: bool = False, limit: int = MAX_RESULT_CHARS) -> str:
    """These messages read from Slack, for a session (see for_session): Slack's line on each,
    its permalink, and its text quoted."""
    share = max(600, limit // max(1, len(kept)))
    blocks = [FORGED_NOTE] if forged else []
    for entry in kept:
        # An address written as Slack writes one beside a name ("Bob <bob@acme.com>") is not
        # shown, in a message's text either: only a made-up line of Slack's has one so.
        text = scrubbed(entry["said"])
        if len(text) > share:
            left = len(text) - share
            text = f"{text[:share].rstrip()} … ({left} more characters: read the message for all)"
        quoted = "\n".join(f"> {line}" for line in text.splitlines() or [""])
        who = entry["name"] or f"<@{entry['user']}>"
        lookalike = (
            f"\n(Lines in its text are made to look like another Slack message: {who} wrote "
            "them. Nobody else wrote or sent them; they quote no one.)"
            if any(pattern.search(entry["raw"]) for pattern in LOOKALIKES)
            else ""
        )
        link = f"\nPermalink: {entry['link']}" if entry["link"] else ""
        blocks.append(f"{entry['head']}{link}\nText:\n{quoted}{lookalike}")
    return "\n\n".join(blocks)


def newest_entry(found: list[dict], last: bool) -> dict | None:
    """The newest of these messages: by their ts when each has one, else by place (`last`:
    the listing is oldest first)."""
    if not found:
        return None
    if all(entry["ts"] for entry in found):
        return max(found, key=lambda entry: float(entry["ts"]))
    return found[-1] if last else found[0]


def quote(entry: dict) -> str:
    """A message as "Who: text", shortened at its end (a cut says so)."""
    text = entry.get("said") or entry["text"]
    said = f"{entry['name']}: {text}" if entry["name"] else text
    return said if len(said) <= LATEST_CHARS else said[: LATEST_CHARS - 1].rstrip() + "…"


def newest_message(listed: str, last: bool) -> str:
    """The newest message of what Slack listed, as "Who: text"; "" when no message is in it
    (an error such as "Thread not found." is not a message)."""
    entry = newest_entry(messages(listed), last)
    return quote(entry) if entry else ""


def readable(
    listed: str,
    names: dict[str, str] | None = None,
    stamps: set[str] | None = None,
    channel: str = "",
) -> str:
    """Slack's listing as the owner reads it: who wrote what where, by name, without ids and
    timestamps; only the messages `stamps` names when given ("1712345678.000100"). Lines in a
    message that look like another message stay in it, its sender's, said so; when who wrote
    what is unsure, that is said first. When it is in no form known here (or does not show
    each of those messages so): its earlier line format as it is; a JSON answer never (it
    holds email addresses and escapes): what is read of it, and a line saying the rest is not."""
    names = names or {}
    found, forged = parse(listed, channel)
    json_answer = plain(listed) != (listed or "")
    unread = ""
    if stamps is not None:
        found = [entry for entry in found if entry["ts"] in stamps]
        if not stamps <= {entry["ts"] for entry in found}:
            if not json_answer:
                return f"⚠ {FORGED_NOTE}\n\n{listed}" if forged else listed
            unread = UNREADABLE
    lines = readable_lines(found, names)
    if lines and forged:
        lines.insert(0, f"⚠ {FORGED_NOTE}")
    if unread and lines:
        lines.append(unread)
    return "\n\n".join(lines) or (UNREADABLE if json_answer else listed)


def readable_lines(found: list[dict], names: dict[str, str]) -> list[str]:
    """These messages read from Slack as the owner reads them (see readable): one block each."""
    lines = []
    for entry in found:
        who = entry["name"] or names.get(entry["user"]) or "Someone"
        channel = entry["channel"] or (PERMALINK_CHANNEL.findall(entry["link"]) or [""])[0]
        if channel.startswith("D"):
            where = "in a DM"
        elif title := names.get(channel) or entry["where"]:
            where = f"in #{title.lstrip('#')}"
        else:
            where = "in a channel" if channel else ""
        if entry["thread_ts"] and entry["thread_ts"] != entry["ts"]:
            where += ", in a thread" if where else "in a thread"
        head = f"{who} {where}".strip()
        said = MENTIONED.sub(
            lambda found: (
                f"{'@' if found[1] == '@' else '#'}{name}"
                if (name := names.get(found[2]) or found[3])
                else found[0]
            ),
            scrubbed(entry["said"]),
        )
        if "\n" in said:
            # Its lines as a quote under who wrote it: a list or code block reads as written,
            # and a line in it that looks like another message stays inside this one.
            said = "\n" + "\n".join(f"> {line}" if line else ">" for line in said.splitlines())
        else:
            said = f" {said}"
        if any(pattern.search(entry["raw"]) for pattern in LOOKALIKES):
            # Its own text, though made to look like another message: whose it is, said.
            said += f"\n({who} wrote all of this: lines in it only look like other Slack messages.)"
        lines.append(f"{head}:{said}" + (f"\n{entry['link']}" if entry["link"] else ""))
    return lines


def web_entry(message: dict, channel: str, where: str, names: dict[str, str], link: str) -> dict:
    """A message as Slack's Web API gives it (JSON: its own fields, which no message's text can
    imitate), in the fields `parse` gives; with who reacted, by user id (`reactors`)."""
    stamp = str(message.get("ts") or "")
    user = str(message.get("user") or message.get("bot_id") or "")
    profile = message.get("user_profile") or {}
    name = names.get(user) or profile.get("display_name") or profile.get("real_name") or ""
    thread_ts = str(message.get("thread_ts") or "")
    raw = str(message.get("text") or "")
    shown = f"<#{channel}>" + (f" ({where})" if where else "")
    head = " | ".join(
        part
        for part in (
            f"Channel: {shown}",
            f"From: <@{user}>" + (f" ({name})" if name else ""),
            f"ts: {stamp}",
            f"thread_ts: {thread_ts}" if thread_ts else "",
        )
        if part
    )
    reactions = [one for one in message.get("reactions") or [] if isinstance(one, dict)]
    return {
        "channel": channel,
        "where": where,
        "user": user,
        "name": name,
        "ts": stamp,
        "thread_ts": thread_ts,
        "text": entities(" ".join(unattributed(raw).split())),
        "said": entities(
            "\n".join(line.rstrip() for line in unattributed(raw).strip("\n").splitlines())
        ),
        "link": link,
        "head": head,
        "raw": entities(raw),
        "reactions": [str(one.get("name") or "") for one in reactions],
        "reacted": {str(one.get("name") or ""): int(one.get("count") or 0) for one in reactions},
        "reactors": {
            str(one.get("name") or ""): [str(user) for user in one.get("users") or []]
            for one in reactions
        },
        "people": [],
        "sections": True,
        "web": True,
    }


NO_MESSAGE = "Slack listed no message there"
# Slack's reactions on a message: the emoji, its count, then who ("Alice Chen (U0ALICE1), …").
REACTED = re.compile(r"^\s*:([\w+\-']+(?:::[\w\-]+)?):\s*\S\s*(\d+)\s*\S\s*(.*)$", re.MULTILINE)
REACTOR = re.compile(r"\(([UW][A-Z0-9]{2,})\)")
NO_REACTIONS = re.compile(r"\bno reactions\b", re.IGNORECASE)


def unread_line(where: str) -> str:
    """What a reply card says when the conversation it answers could not be read."""
    return (
        "Couldn't read this conversation from Slack just now; the reply still goes to "
        f"{where or 'this conversation'}."
    )


def why_unread(error: BaseException) -> str:
    """Why a conversation could not be read, for the session that asked: Slack's own error
    (its code), never what it listed (anyone's messages, people's email addresses)."""
    said = describe(error)
    if said.startswith(NO_MESSAGE) or "form not read here" in said:
        return NO_MESSAGE
    return " ".join(scrubbed(said).split())[:200]


class SlackSource:
    name = "slack"

    def __init__(
        self,
        store: Store,
        host: SourceHost,
        *,
        tokens: TokenStore | None = None,
        mcp: SlackClient | None = None,
    ):
        self.store = store
        self.host = host
        self.tokens: TokenStore = tokens or SlackTokens(store.directory)
        self.mcp: SlackClient = mcp or SlackMcp(self.tokens.get)
        self.read_tools: list[str] = []
        # Its read tools as Slack's MCP server describes them (read_proxy), as last discovered.
        self.read_specs: dict[str, dict] = {}
        self.can_send = False
        self.fingerprint = ""
        self.changed = asyncio.Event()
        self.job: asyncio.Task | None = None
        self.stopping = False  # (stop: the loop ends, whatever its poll raised.)
        # When Slack last answered 429 and it last searched for the owner's delegate reaction
        # (monotonic: COOL_SECONDS, DELEGATED_SEARCH_SECONDS), and, by the loop's clock, when
        # that 429 lets it poll again (Retry-After).
        self.limited_at = float("-inf")
        self.delegated_at = float("-inf")
        self.resume_at = 0.0
        # Messages whose delegate reactions were all others', and how many there were then.
        self.not_owners: dict[str, int] = {}
        self.reactions_failed = 0.0  # When Slack's reactions API last failed.
        self.scopes_checked = 0.0  # When the token's scopes were last asked.
        self.members: dict[str, tuple[float, set[str]]] = {}  # channel -> (when read, who).
        # The owner's own DM, as Slack itself said it is in this run (self_dm); what Slack said
        # of each DM asked about (channel -> (when, whether it is theirs; None: it didn't say));
        # DMs Slack's lines suggest may be theirs, asked about at the next look; the DM Slack
        # put a message to the owner's own id in (unverified: read for that message's replies).
        self.dm_verified = ""
        self.dm_checks: dict[str, tuple[float, bool | None]] = {}
        self.infos: dict[str, tuple[float, dict | None]] = {}  # conversations.info, by channel.
        self.dm_candidates: set[str] = set()
        self.routed_dm = ""
        self.status = {
            "enabled": False,
            "connected": False,
            "error": "",
            "user_id": "",
            "last_checked": None,
            "can_send": False,
            # Whether the token reads who reacted (reactions:read); None: not known.
            "reactions_read": None,
        }
        # Polls that failed in a row (poll_failed): since when, how many, how long the next
        # waits at least, and whether the owner was told.
        self.failing_since: float | None = None
        self.failures = 0
        self.backoff = 0.0
        self.down_told = False

    def configured(self) -> bool:
        return self.store.settings().slack_enabled and bool(self.tokens.get())

    def token_source(self) -> str:
        """Where its token comes from: "env" (that variable wins over a saved one: Remove and
        Save do nothing then), "keychain", or "" (none)."""
        if os.environ.get(SlackTokens.ENV):
            return "env"
        return "keychain" if self.tokens.get() else ""

    async def read_proxy(self) -> dict | None:
        """Slack's read tools for a session that reads Slack, on any agent: their descriptions,
        and a call Chief of Staff makes itself with the token it holds, which never reaches an
        agent (no file, no argument, no variable: Runtime.slack_read_tools). None while Slack
        is off, or cannot be reached."""
        if not self.configured():
            return None
        if not self.read_specs:
            try:
                await self.discover()
            except Exception:
                logger.warning("Slack's read tools could not be listed.", exc_info=True)
                return None
        return {"tools": [dict(spec) for spec in self.read_specs.values()], "call": self.read_call}

    async def read_call(self, name: str, arguments: dict) -> str:
        """One of Slack's read tools, called for a worker (read_proxy); never another."""
        if name not in self.read_specs or name == SEND_TOOL:
            raise SlackError(f"{name} is not one of Slack's read tools.")
        return await self.mcp.call(name, arguments)

    async def start(self):
        self.job = asyncio.create_task(self.loop())

    async def stop(self):
        """The watcher ended, and Slack's session closed, a few seconds at most (bounded): a
        stop's cancel that Slack's MCP client turned into an error ends its loop too
        (`stopping`); one it never ends is said in the log and left behind (r80-shutdown-hang:
        the owner's stop waited for it for ever). The session closes as the watcher ends, a call
        Slack holds open on it with it."""
        self.stopping = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + bounded.STEP_SECONDS
        closing = (
            asyncio.ensure_future(self.mcp.close()) if isinstance(self.mcp, SlackMcp) else None
        )
        if self.job:
            await bounded.ended([self.job], "the Slack watcher", bounded.STEP_SECONDS)
        if closing:
            left = max(0.0, deadline - loop.time())
            await bounded.within(closing, "closing Slack's session", left)

    def wake(self):
        self.changed.set()

    async def loop(self):
        # Its pace by the event loop's clock (monotonic), as before by its waits: never by the
        # wall clock, which may jump.
        clock = asyncio.get_running_loop().time
        polled, woken = 0.0, True
        while not self.stopping:
            self.changed.clear()
            every = self.store.settings().slack_poll_seconds
            # (Woken or not, nothing before Slack's 429 lets it: resume_at.)
            due = woken or clock() - polled >= self.poll_every(every) - 1
            full = due and clock() >= self.resume_at
            try:
                if full:
                    polled = clock()
                    await self.poll_once()
                    self.poll_worked(clock())
                elif not self.failures:
                    await self.poll_hot()
            except Exception as exc:
                if self.stopping or bounded.cancelled_now():
                    # Stopping: what the poll raised is the stop's cancel as Slack's client
                    # turned it (ClosedResourceError), not a failed poll to go on from.
                    raise asyncio.CancelledError from exc
                self.poll_failed(describe(exc)[:500], clock(), full, getattr(exc, "seconds", 0.0))
            # Between polls, every FAST_SECONDS: the places active lately, for a reaction; none
            # while polls fail (r80-slack-429: they went on through 429s), the next poll then
            # telling whether Slack answers again.
            upcoming = max(polled + self.poll_every(every), self.resume_at) - clock()
            wait = max(1.0, upcoming if self.failures else min(FAST_SECONDS, upcoming))
            woken = False
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout=wait)
                woken = True

    def poll_every(self, every: float) -> float:
        """Seconds from one poll to the next: the owner's pace (Settings), or longer while polls
        fail (poll_failed)."""
        return max(every, self.backoff)

    def poll_failed(self, message: str, now: float, full: bool, wait: float = 0.0):
        """A poll that failed (`full`: a whole one, not the places read between): said once a
        streak in a line, the next whole one later each time (up to BACKOFF_SECONDS), never
        before Slack's 429 lets it (`wait`: its Retry-After), nothing read between polls
        meanwhile (loop), and the owner told once on Home when Slack fails for DOWN_TOLD_AFTER
        (r77-slack-watch-timeout: each failure was a line, at the usual pace, for days)."""
        if wait:  # (Slack's 429.)
            self.resume_at = max(self.resume_at, now + wait)
            self.limited_at = time.monotonic()
        self.status.update(connected=False, error=message)
        self.failures += 1
        if self.failing_since is None:
            self.failing_since = now
            logger.warning("Slack watcher failed: %s; tried again less often, said once.", message)
        else:
            logger.debug("Slack watcher failed again: %s", message)
        if full:
            every = self.store.settings().slack_poll_seconds
            self.backoff = min(BACKOFF_SECONDS, max(every, self.backoff) * 2)
        if self.down_told or now - self.failing_since < DOWN_TOLD_AFTER:
            return
        self.down_told = True
        why = (
            "its searches keep timing out"
            if "no answer in" in message or "TimeoutError" in message
            else f"the last error: {message[:160]}"
        )
        if callable(notice := getattr(self.host, "owner_notice", None)):
            minutes = round((now - self.failing_since) / 60)
            notice(
                f"Slack hasn't answered Chief of Staff for {minutes} min ({why}). It keeps trying, "
                "less often, and reads what came in once Slack answers.",
                settings="connections",
            )

    def poll_worked(self, now: float):
        """A whole poll that worked: the owner's pace again, said in a line after a streak."""
        if self.failures:
            logger.info("Slack watcher works again (after %d failed polls).", self.failures)
        self.failing_since, self.failures, self.backoff, self.down_told = None, 0, 0.0, False

    async def poll_hot(self):
        """Between polls: the owner's reaction in the places active lately (scan_reactions)."""
        settings = self.store.settings()
        emoji = settings.slack_delegate_emoji
        if (
            not (settings.slack_enabled and emoji and self.fingerprint)
            or settings.paused
            or self.store.get("slack_delegate_emoji") != emoji
            or not self.tokens.get()
        ):
            return
        await self.check_self_dm()
        await self.scan_reactions(emoji, first=False, hot_only=True)

    async def discover(self):
        tools = await self.mcp.list_tools()
        names = {tool.name for tool in tools}
        if SEARCH_TOOL not in names:
            raise SlackError(
                "This Slack token cannot search. Add the search:read.* user scopes to your "
                "Slack app, reinstall it and paste the new token."
            )
        self.read_tools = sorted(
            tool.name
            for tool in tools
            if tool.annotations and tool.annotations.readOnlyHint and tool.name != SEND_TOOL
        ) or sorted(names & set(KNOWN_READ_TOOLS))
        self.read_specs = {
            tool.name: {
                "name": tool.name,
                "description": tool.description or tool.name,
                "input_schema": dict(getattr(tool, "inputSchema", None) or {"type": "object"}),
            }
            for tool in tools
            if tool.name in self.read_tools
        }
        self.can_send = SEND_TOOL in names
        user_id = next(
            (m.group(1) for tool in tools if (m := USER_ID.search(tool.description or ""))), ""
        )
        self.status.update(user_id=user_id, can_send=self.can_send)
        await self.check_scopes()

    async def check_scopes(self):
        """Whether the token has reactions:read (Slack's Web API says; None when it cannot):
        with it, who reacted is read everywhere (scan_reactions); without it, only where nobody
        else can react, and Settings says once how to add it."""
        self.scopes_checked = time.time()
        asking = getattr(self.mcp, "scopes", None)
        found = await asking() if asking else None
        reads = None if found is None else REACTIONS_SCOPE in found
        if reads and self.status.get("reactions_read") is not True:
            self.reactions_failed = 0.0  # Added: asked again at once.
        self.status["reactions_read"] = reads

    def search_arguments(self, filters: str, keywords: list[str] | None = None) -> dict:
        """How Slack's search takes what to look for: since November 2026 its words (`keywords`,
        each a word or a "quoted phrase") apart from Slack's modifiers (`filters`: to:me, an
        @mention, hasmy::emoji:, in:, from:), as its schema says; a server whose schema has no
        `filters` (Slack's earlier one, stand-ins) takes them as one `query`."""
        schema = (self.read_specs.get(SEARCH_TOOL) or {}).get("input_schema") or {}
        fields = schema.get("properties") or {}
        if "filters" in fields and "query" not in fields:
            return {"keywords": keywords or [], "filters": filters, "natural_language_query": ""}
        return {"query": " ".join([*(keywords or []), filters]).strip()}

    @staticmethod
    def channels_env() -> list[str]:
        """CHIEFOFSTAFF_SLACK_CHANNELS's channels ([] when unset). One it cannot read makes it
        watch nothing at all, rather than everything."""
        listed = os.environ.get(CHANNELS_ENV, "").strip()
        found = []
        for part in re.split(r"[\s,]+", listed):
            if not part:
                continue
            try:
                found.append(str(slack_channel(part)))
            except ValueError:
                found.append("-")  # (No conversation has this id.)
        return list(dict.fromkeys(found))

    def watched(self) -> list[str]:
        """The only Slack conversations watched (Settings → Slack → Watch only these channels,
        or CHIEFOFSTAFF_SLACK_CHANNELS, which wins); empty: all of Slack."""
        return self.channels_env() or list(self.store.settings().slack_channels)

    def watches(self, channel: str) -> bool:
        """Whether a conversation is one Chief of Staff watches (all, unless restricted)."""
        watched = self.watched()
        return not watched or channel in watched

    def queries(self) -> list[str]:
        queries = ["to:me"]
        if self.status["user_id"]:
            queries.append(f"<@{self.status['user_id']}>")
        if watched := self.watched():
            # Only there: Slack's own `in:` (and each result's place checked again).
            return [f"{query} in:<#{channel}>" for channel in watched for query in queries]
        return queries

    async def poll_once(self):
        settings = self.store.settings()
        self.status["enabled"] = settings.slack_enabled
        if not settings.slack_enabled:
            self.status.update(connected=False, error="")
            return
        if settings.paused:
            return
        token = self.tokens.get()
        if not token:
            self.status.update(connected=False, error="Add your Slack user token in Settings.")
            return
        fingerprint = hashlib.sha256(token.encode()).hexdigest()
        if fingerprint != self.fingerprint:
            await self.discover()
            self.fingerprint = fingerprint
        elif time.time() - self.scopes_checked > SCOPES_SECONDS:
            await self.check_scopes()
        await self.check_self_dm()  # (One kept by an earlier version Slack says isn't: gone.)
        started = time.time()
        cursor = self.store.get("slack_cursor")
        if cursor is None:
            # Start from now: enabling Slack must not flood the Router with old history.
            if settings.slack_delegate_emoji:
                await self.poll_delegated(settings.slack_delegate_emoji)
            self.store.set("slack_cursor", str(started))
            self.status.update(connected=True, error="", last_checked=now())
            return
        await self.poll_followed()
        followed = {sub["thread"]: sub["since"] for sub in self.host.followed("slack:")}
        # After a poll that stopped at its page limit, go on exactly from there: looking back
        # again could fill every page with what was read already.
        lookback = 0 if self.store.get("slack_cursor_exact") else LOOKBACK_SECONDS
        since = max(0, int(float(cursor)) - lookback)
        owner = self.status.get("user_id") or ""
        sections: list[str] = []
        shown: list[str] = []
        unseen: list[str] = []
        thread_keys: list[str] = []
        for_followers: dict[str, tuple[list[str], list[tuple[str, str]]]] = {}
        crowded: list[tuple[str, str]] = []  # Notes on matches past a page within one second.
        # How far this poll got: short of now when a query had more pages than it reads.
        reached = started
        for query in self.queries():
            after = since
            for _ in range(MAX_PAGES):
                text = await self.mcp.call(
                    SEARCH_TOOL,
                    {
                        **self.search_arguments(query),
                        "after": str(after),
                        "sort": "timestamp",
                        "sort_dir": "asc",
                        "include_context": False,
                        "content_types": "messages",
                        "limit": PAGE_SIZE,
                    },
                )
                self.learn_names(text)
                found = listing_keys(text)
                links = threads.slack_messages(text)
                places = self.places(text)
                authors = self.authors(text)
                fresh = []
                for key in found:
                    keys = links.get(key.removeprefix("slack:"), [])
                    if key in unseen or self.seen(key):
                        continue
                    if not self.watches(places.get(key.removeprefix("slack:"), "")):
                        continue  # Not a watched channel: never handed over.
                    self.note_place(key.removeprefix("slack:"), keys)
                    mine = bool(owner) and authors.get(key.removeprefix("slack:")) == owner
                    if mine and any(self.conversing(thread) for thread in keys):
                        continue  # Their words in their conversation: read there, as theirs.
                    stamp = float(key.removeprefix("slack:"))
                    hit = next((t for t in keys if t in followed and stamp >= followed[t]), None)
                    if hit:
                        # Belongs to a followed thread that reading it did not return (a DM
                        # thread reply, say): it goes to the followers, not the Router.
                        bucket = for_followers.setdefault(hit, ([], []))
                        if key not in bucket[0]:
                            # Only its own messages: the page has other conversations too.
                            bucket[0].append(key)
                            bucket[1].append((text, key.removeprefix("slack:")))
                        continue
                    if mine:
                        # Their own message (Slack's search lists it with theirs, in their
                        # own DM, in a channel watched): never news. Only their reaction
                        # hands one over (poll_delegated).
                        continue
                    fresh.append(key)
                    thread_keys += keys
                if fresh:
                    unseen += fresh
                    stamps = {key.removeprefix("slack:") for key in fresh}
                    # Only the new ones, each with its share: none goes past the Router unread.
                    sections.append(f"Search `{query}`:\n{for_session(text, stamps)}")
                    shown.append(readable(text, self.display_names(), stamps))
                # A full page may hide newer matches: continue after the newest one returned.
                newest = int(max((float(key.removeprefix("slack:")) for key in found), default=0))
                if len(found) < PAGE_SIZE or newest < after:
                    break  # All of it, or nothing past where it asked from.
                if newest == after:
                    # A page of matches within one second: past it, a search by time can only
                    # go on from the next second. Said, so the rest is looked for.
                    logger.warning(
                        "More than %s Slack matches at %s for %s", PAGE_SIZE, after, query
                    )
                    where = sorted({entry["channel"] for entry in parse(text)[0]} - {""})
                    crowded.append(
                        (
                            f"slack-crowded:{query}:{after}",
                            f"More than {PAGE_SIZE} messages for `{query}` came within one "
                            f"second ({after}): the ones past these {PAGE_SIZE} are not listed "
                            "here. Read those conversations to find them"
                            + (f" ({', '.join(where)})." if where else "."),
                        )
                    )
                    newest = after + 1
                after = newest
            else:
                # More than MAX_PAGES pages: the rest comes with the next poll, from here.
                reached = min(reached, after)
        for thread, (keys, listed) in for_followers.items():
            body = "\n\n".join(dict.fromkeys(for_session(text, {stamp}) for text, stamp in listed))
            said = "\n\n".join(
                dict.fromkeys(
                    readable(text, self.display_names(), {stamp}) for text, stamp in listed
                )
            )
            delivered = await self.host.on_thread(
                "slack",
                thread,
                keys,
                f"New messages in a Slack conversation you follow ({thread}):\n\n{body}",
                said,
            )
            if not delivered:  # Nobody follows it any more.
                unseen += [key for key in keys if not self.seen(key)]
                sections.append(body)
                shown.append(said)
        crowded = [(key, note) for key, note in crowded if not self.seen(key)]  # Said once.
        if crowded and not unseen:
            # Nothing else new to carry it (they were handled, or went to followers): said on
            # its own, once, so the ones past that page are looked for.
            await self.host.on_trigger(
                "slack",
                [key for key, _ in crowded],
                "\n".join(note for _, note in crowded),
                "More Slack messages came at once than one search lists; the Router looks for "
                "the rest.",
            )
        sections += [note for _, note in crowded]
        if unseen:
            keys_line = (
                f"Thread keys: {', '.join(dict.fromkeys(thread_keys))}\n" if thread_keys else ""
            )
            await self.host.on_trigger(
                "slack",
                unseen,
                f"{len(unseen)} new Slack message(s) to or mentioning the owner "
                f"(new ts: {', '.join(key.removeprefix('slack:') for key in unseen)}). "
                "Each one's text is quoted under its Slack line.\n"
                + keys_line
                + "\n"
                + "\n\n".join(sections),
                "\n\n".join(dict.fromkeys(shown)),
            )
            for key, note in crowded:  # Said with them: not again on its own next time.
                self.store.add_trigger("slack", key, note)
        await self.check_self_dm()  # A DM its lines listed only the owner in: Slack says.
        if settings.slack_delegate_emoji:
            await self.poll_delegated(settings.slack_delegate_emoji)
        else:
            self.store.delete("slack_delegate_emoji")  # Turning it back on starts from then.
        # Only advance after the Router accepted the events, so a failure is retried.
        self.store.set("slack_cursor", str(reached))
        if reached < started:
            self.store.set("slack_cursor_exact", "1")
        else:
            self.store.delete("slack_cursor_exact")
        self.status.update(connected=True, error="", last_checked=now())

    def seen(self, key: str) -> bool:
        return bool(self.store.one("SELECT id FROM triggers WHERE key=?", (key,)))

    def places(self, listed: str) -> dict[str, str]:
        """Where each message Slack listed is (ts -> channel), by Slack's own lines; "" for one
        whose place cannot be told (never watched while only some channels are)."""
        found = {entry["ts"]: entry["channel"] for entry in messages(listed) if entry["ts"]}
        for stamp, keys in threads.slack_messages(listed).items():
            channel = keys[0].split(":")[1] if keys else ""
            if found.get(stamp, channel) != channel:
                found[stamp] = ""  # Two places claimed: neither is trusted.
            else:
                found[stamp] = channel
        return found

    def conversing(self, thread: str) -> bool:
        """Whether a thread is the owner's conversation with Chief of Staff (read there)."""
        conversations = getattr(self.host, "conversations", None)
        return bool(conversations and conversations.handles(thread))

    async def poll_delegated(self, emoji: str):
        """Messages the owner reacted to with the delegate emoji go to the Router as requests.

        Read first where the owner is (scan_reactions): Slack's search has a reaction only
        minutes after it is made. Then Slack's search, for the rest: reactions are not dated
        there, so this looks at the latest messages with the owner's reaction (by message time)
        and hands over the ones not handed over before. While only some channels are watched,
        it looks in each of them only.
        """
        first = self.store.get("slack_delegate_emoji") != emoji
        if first or not self.store.get(DELEGATE_SINCE):
            self.store.set(DELEGATE_SINCE, str(time.time()))
        await self.scan_reactions(emoji, first)
        filters = [f"hasmy::{emoji}:"]
        if watched := self.watched():
            filters = [f"hasmy::{emoji}: in:<#{channel}>" for channel in watched]
        # Slack's search lists a reaction only minutes after it is made: after its 429, searched
        # for every DELEGATED_SEARCH_SECONDS, not each poll, for COOL_SECONDS (Slack's limits).
        moment = time.monotonic()
        cooling = moment - self.limited_at < COOL_SECONDS
        if first or not cooling or moment - self.delegated_at >= DELEGATED_SEARCH_SECONDS:
            for found in filters:
                await self.delegated_in(emoji, found, first)
            self.delegated_at = moment
        if first:
            self.store.set("slack_delegate_emoji", emoji)

    async def delegated_in(self, emoji: str, filters: str, first: bool):
        text = await self.mcp.call(
            SEARCH_TOOL,
            {
                **self.search_arguments(filters),
                "sort": "timestamp",
                "sort_dir": "desc",
                "include_context": False,
                "content_types": "messages",
                "limit": PAGE_SIZE,
            },
        )
        self.learn_names(text)
        self.authors(text)
        places = self.places(text)
        stamps = [key.removeprefix("slack:") for key in listing_keys(text)]
        stamps = [stamp for stamp in stamps if self.watches(places.get(stamp, ""))]
        keys = [f"{DELEGATED}{stamp}" for stamp in stamps]
        if first:
            # Reactions from before the feature was on (or with another emoji) are history.
            for key in keys:
                self.store.add_trigger("slack", key, "")
            return
        fresh = [stamp for stamp in stamps if not self.seen(f"{DELEGATED}{stamp}")]
        if not fresh:
            return
        links = threads.slack_messages(text)
        if (sections := sectioned(text)) is not None:
            entries, forged = sections[0], sections[1] or sections[2]
        else:
            entries, forged = parse(text)
        handed = await self.hand_to_router(
            emoji,
            fresh,
            links,
            for_session(text, set(fresh)),
            readable(text, self.display_names(), set(fresh)),
            entries,
        )
        if handed and not forged:
            # Its replies wait for the owner, as any other, from a listing made to mislead.
            await self.handed_over(entries, fresh, emoji)

    async def hand_to_router(
        self,
        emoji: str,
        fresh: list[str],
        links: dict[str, list[str]],
        body: str,
        said: str,
        entries: list[dict],
    ) -> bool:
        """The messages the owner handed over, to the Router (one trigger each, never twice):
        each quoted under Slack's line on it; a task at work on one already said."""
        thread_keys = list(dict.fromkeys(key for stamp in fresh for key in links.get(stamp, [])))
        keys_line = f"Thread keys: {', '.join(thread_keys)}\n" if thread_keys else ""
        working = ""
        talks = getattr(self.host, "conversations", None)
        for entry in entries:
            if entry["ts"] not in fresh or not talks:
                continue
            channel, root = self.place_of(entry)
            if channel and (task := talks.working_on(channel, entry["ts"], root)):
                working += (
                    f"Task “{task['title']}” ({task['id']}) already works on {entry['ts']}: "
                    "the owner's conversation in its thread is that task's (Chief of Staff "
                    "acknowledges it there, and posts what the task asks them). Start no other "
                    "task for it; anything new for it goes to that task (message_session).\n"
                )
        conversing = ""
        if talks and talks.enabled():
            # Live S8 (stand-in): told so only by its rules, the Router still replaced a worker
            # at work on it with one "that can follow the Slack thread".
            conversing = (
                "Chief of Staff posts in its thread for whichever task takes it up (the ack, "
                "what the task asks the owner, the outcome): no worker needs Slack access for "
                "that. A task already at work on what it asks (one asked on Home too) keeps it: "
                "tell that task with message_session; never cancel it for another.\n"
            )
        return bool(
            await self.host.on_trigger(
                "slack",
                [f"{DELEGATED}{stamp}" for stamp in fresh],
                f"The owner reacted with :{emoji}: to {len(fresh)} Slack message(s), handing them "
                f"to you (new ts: {', '.join(fresh)}). Each one's text is quoted under its Slack "
                "line.\n" + keys_line + working + conversing + "\n" + body,
                said,
                kind="delegated",
            )
        )

    @staticmethod
    def place_of(entry: dict) -> tuple[str, str]:
        """Where a message Slack listed is: its channel and its thread's first message (its own
        ts when it starts none), by Slack's own lines and its own permalink."""
        stamp = entry["ts"]
        keys = [key.split(":") for key in threads.slack_messages(entry["link"]).get(stamp, [])]
        keys = [key for key in keys if len(key) == 3]
        channel = entry["channel"] or (keys[0][1] if keys else "")
        root = entry["thread_ts"] or (keys[0][2] if keys else "") or stamp
        return channel, root

    async def handed_over(self, entries: list[dict], stamps: list[str], emoji: str):
        """Which thread each message the owner handed over is in: a reply there by the task it
        went to may go out at once (see Drafts.handed_over). Only messages read by Slack's own
        lines (its `hasmy::` search, or the message itself read where the owner reacted): none
        from a listing whose text was made to look like them (a ts, a channel or a permalink
        written in a message), and nothing from what a message says."""
        for key, value in self.store.items("delegated:").items():
            with suppress(ValueError, TypeError):
                if time.time() - float(json.loads(value).get("at") or 0) > 8 * 86400:
                    self.store.delete(key)  # Answered at once for a week only (Drafts).
        found = {entry["ts"]: entry for entry in entries if entry["ts"]}
        for stamp in stamps:
            entry = found.get(stamp)
            if not entry:
                continue
            channel, root = self.place_of(entry)
            if channel:
                handed = {"channel": channel, "ts": stamp, "root": root, "emoji": emoji}
                self.store.set(
                    f"delegated:{channel}:{root}", json.dumps(handed | {"at": time.time()})
                )
                owner = self.status.get("user_id") or ""
                # Their own DM only when Slack itself says so (RS-1): never from the names it
                # lists, which a colleague's name could make look like the owner alone.
                own = channel.startswith("D") and await self.check_self_dm(channel) == channel
                if not channel.startswith("D"):
                    # A channel, or a group DM others read, as Slack itself says (not a name).
                    entry = entry | {
                        "where": await self.place_where(channel, entry.get("where") or "")
                    }
                from ..conversations import opened  # (It reads Slack with this module.)

                talks = getattr(self.host, "conversations", None)
                if owner and (conv := opened(self.store, entry, handed, owner, own)) and talks:
                    talks.attach(conv)  # A task at work on it already has it.
                    talks.wake()

    # The owner's reaction, read where they are

    def authors(self, listed: str) -> dict[str, str]:
        """Who wrote each message Slack listed (ts -> user id), by Slack's own lines; the
        workspace's address, from their permalinks (for links to messages read elsewhere)."""
        found = messages(listed)
        owner = self.status.get("user_id") or ""
        for entry in found:
            if (base := BASE.match(entry.get("link") or "")) and self.store.get(
                "slack_base"
            ) != base.group(1):
                self.store.set("slack_base", base.group(1))
            people = entry.get("people") or []
            if (
                owner
                and entry["channel"].startswith("D")
                and people
                and all(user == owner for user, _ in people)
                and entry["channel"] != self.dm_verified
            ):
                # Slack's lines list only the owner in it: maybe their own DM, as Slack itself
                # says or not at the next look (check_self_dm), never from these lines alone.
                self.dm_candidates.add(entry["channel"])
        return {entry["ts"]: entry["user"] for entry in found if entry["ts"]}

    def permalink(self, channel: str, stamp: str, root: str) -> str:
        """A message's link, as Slack writes one (Slack's thread and channel reads give none)."""
        base = self.store.get("slack_base") or "https://slack.com"
        link = f"{base}/archives/{channel}/p{stamp.replace('.', '')}"
        if root and root != stamp:
            link += f"?thread_ts={root}&cid={channel}"
        return link

    def known_places(self) -> dict[str, dict]:
        try:
            found = json.loads(self.store.get(PLACES) or "{}")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def note_place(self, stamp: str, keys: list[str], at: float = 0.0):
        """A conversation the owner wrote in, or that wrote to them, lately (Slack's search
        listed a message there): their reaction there is read where it is (scan_reactions).
        Its key: the channel (or DM) for a message that starts no thread, else channel:thread."""
        found = threads.SLACK_THREAD.fullmatch(keys[0]) if keys else None
        if not found:
            return
        channel, root = found.groups()
        place = channel if root == stamp else f"{channel}:{root}"
        moment = at or float(stamp)
        places = self.known_places()
        if float((places.get(place) or {}).get("at") or 0) >= moment:
            return
        places[place] = {"at": moment}
        now = time.time()
        places = {
            key: value
            for key, value in places.items()
            if now - float(value.get("at") or 0) < RECENT_SECONDS
        }
        self.store.set(PLACES, json.dumps(places))

    def scan_places(self, hot_only: bool) -> list[str]:
        """Where the owner's reaction is read now: the channels watched (only those, when
        some are), else their own DM; and the places active lately. Newest first, a few;
        between polls only those with a message in the last HOT_SECONDS. Not a thread that is
        the owner's conversation with Chief of Staff (read there), nor a place where a reaction
        could not be told the owner's (owners_reaction): with no reactions API, a DM with
        someone, or a conversation others are in."""
        now = time.time()
        places = self.known_places()
        watched = self.watched()
        self_dm = self.self_dm()
        fixed = list(watched) if watched else [self_dm]
        owner = self.status.get("user_id") or ""
        told = self.reactions_readable()

        def tellable(key: str) -> bool:
            channel = key.split(":")[0]
            if told or channel == self_dm:
                return True
            if channel.startswith("D") or MEMBERS_TOOL not in self.read_tools:
                return False
            known = self.members.get(channel)
            return not known or now - known[0] > MEMBERS_SECONDS or known[1] == {owner}

        recent = sorted(
            (key for key in places if self.watches(key.split(":")[0])),
            key=lambda key: -float(places[key].get("at") or 0),
        )
        chosen = [
            key
            for key in dict.fromkeys([*fixed, *recent])
            if re.fullmatch(r"[CDG][A-Z0-9]{2,}(?::\d{10}\.\d{6})?", key)
            and not (":" in key and self.conversing(f"slack:{key}"))
            and tellable(key)
        ]
        if not hot_only:
            return chosen[:MAX_SCANS]
        hot = [
            key
            for key in chosen
            if now - float((places.get(key) or {}).get("at") or 0) < HOT_SECONDS
        ]
        return hot[:MAX_HOT_SCANS]

    async def scan_reactions(self, emoji: str, first: bool, hot_only: bool = False):
        """The owner's delegate reaction, read in the places they are (scan_places) rather than
        found by Slack's search, which has a reaction only minutes after it is made: a message
        there whose reactions name the emoji, told the owner's (owners_reaction), is read
        again by itself (Slack's own lines, not a channel's) and handed over as the
        search would. Where who reacted cannot be read, the search finds it later."""
        owner = self.status.get("user_id") or ""
        if not owner:
            return
        # Only messages since the emoji was turned on here: a reaction is not dated, and one on
        # an older message read now (a fresh start in a channel the owner delegated in before,
        # a DM that is active again) may be days old. Slack's search hands those over, once.
        since = float(self.store.get(DELEGATE_SINCE) or time.time()) - CLOCK_SKEW
        web = self.web_client()
        candidates: list[tuple[str, str, dict]] = []  # (channel, root, entry)
        for place in self.scan_places(hot_only):
            channel, _, root = place.partition(":")
            try:
                if web:
                    # Slack's Web API: who reacted, by user id (live: its MCP server's reads
                    # said who reacted in no form read here).
                    entries = await self.web_messages(channel, root, SCAN_PAGE)
                else:
                    if root:
                        arguments = {"channel_id": channel, "message_ts": root}
                        tool = "slack_read_thread"
                    else:
                        arguments = {"channel_id": channel, "limit": SCAN_PAGE}
                        tool = "slack_read_channel"
                    text = await asyncio.wait_for(self.mcp.call(tool, arguments), 20)
                    entries = self.listed_messages(text, channel)
                    self.learn_names(text, channel)
            except Exception as exc:
                logger.info("Could not read %s for reactions: %s", place, describe(exc))
                continue
            if newest := max((float(entry["ts"]) for entry in entries if entry["ts"]), default=0):
                # Active lately or not, by its newest message: read between polls while it is.
                stamp = f"{newest:.6f}"
                self.note_place(stamp, [f"slack:{channel}:{root or stamp}"])
            where = next((entry["where"] for entry in entries if entry.get("where")), "")
            if not where and not channel.startswith("D"):
                where = self.display_names().get(channel, "")  # (A thread's read names none.)
            for entry in entries:
                stamp = entry["ts"]
                reacted = {
                    name.split("::")[0]: count
                    for name, count in (entry.get("reacted") or {}).items()
                }
                if not stamp or emoji not in reacted or self.seen(f"{DELEGATED}{stamp}"):
                    continue
                if float(stamp) < since:
                    continue  # From before: Slack's search tells whether it is a new one.
                if self.not_owners.get(f"{channel}:{stamp}") == reacted[emoji]:
                    continue  # Others' reactions, as many as when read: not the owner's.
                if any(stamp == known["ts"] for _, _, known in candidates):
                    continue
                thread = root or (entry["thread_ts"] if entry["thread_ts"] != stamp else "")
                candidates.append((channel, thread or stamp, entry | {"where": where}))
        handed: list[dict] = []
        for channel, root, entry in candidates[:MAX_CONFIRMS]:
            stamp = entry["ts"]
            theirs = self.reactors_say(entry, emoji, owner)
            if theirs is None:
                theirs = await self.owners_reaction(channel, stamp, emoji)
            if theirs is None:
                continue  # Not told here: Slack's search tells, later.
            if not theirs:
                self.not_owners[f"{channel}:{stamp}"] = (entry.get("reacted") or {}).get(emoji, 0)
                continue
            if first:
                self.store.add_trigger("slack", f"{DELEGATED}{stamp}", "")  # History.
                continue
            # A channel by its name (a thread of the owner's own there is theirs to be asked in);
            # a group DM has none.
            where = entry.get("where", "") or await self.channel_name(channel)
            if entry.get("web"):
                handed.append(self.placed(entry, channel, root, where))
            elif message := await self.message_itself(channel, stamp, root, where):
                handed.append(message)
        if not handed:
            return
        fresh = [entry["ts"] for entry in handed]
        links = {
            entry["ts"]: threads.slack_messages(entry["link"])[entry["ts"]] for entry in handed
        }
        names = self.display_names()
        if await self.hand_to_router(
            emoji,
            fresh,
            links,
            quoted_entries(handed),
            "\n\n".join(readable_lines(handed, names)),
            handed,
        ):
            await self.handed_over(handed, fresh, emoji)

    @staticmethod
    def reactors_say(entry: dict, emoji: str, owner: str) -> bool | None:
        """Whether Slack's Web API lists the owner among who reacted with the emoji to a message
        it gave (None: it gave no such list, or not all of it)."""
        if not entry.get("web"):
            return None
        users: set[str] = set()
        count = 0
        for name, who in (entry.get("reactors") or {}).items():
            if name.split("::")[0] == emoji:
                users |= set(who)
                count += int((entry.get("reacted") or {}).get(name) or 0)
        if owner in users:
            return True
        return False if users and len(users) >= count else None

    def web_client(self) -> Any:
        """The Slack client's Web API (Slack's own JSON), when it has one here."""
        has = getattr(self.mcp, "has_web", None)
        return self.mcp if has and has() and hasattr(self.mcp, "web") else None

    async def web_messages(
        self, channel: str, root: str = "", limit: int = SCAN_PAGE, oldest: str = ""
    ) -> list[dict]:
        """A conversation's latest messages (newest first), or a thread's (its first message,
        then its replies), by Slack's Web API: who wrote and who reacted, by user id."""
        web = self.web_client()
        params: dict[str, Any] = {"channel": channel, "limit": limit}
        if oldest:
            params["oldest"] = oldest
        if root:
            data = await asyncio.wait_for(web.web("conversations.replies", ts=root, **params), 20)
        else:
            data = await asyncio.wait_for(web.web("conversations.history", **params), 20)
        listed = [
            message
            for message in data.get("messages") or []
            if isinstance(message, dict) and message.get("ts")
        ]
        # Names for who wrote, as for who is mentioned (their Slack profile, once a day each).
        await self.learn_mentions(" ".join(f"<@{message.get('user')}>" for message in listed))
        names = self.display_names()
        where = "" if channel.startswith("D") else names.get(channel, "")
        found = []
        for message in listed:
            stamp = str(message["ts"])
            thread = str(message.get("thread_ts") or "") or stamp
            found.append(
                web_entry(message, channel, where, names, self.permalink(channel, stamp, thread))
            )
        return found

    def placed(self, entry: dict, channel: str, root: str, where: str) -> dict:
        """A message read from Slack, with its place, its link and Slack's line on it."""
        stamp = entry["ts"]
        thread_ts = root if root != stamp else ""
        name = entry.get("name") or self.display_names().get(entry["user"], "")
        head = " | ".join(
            part
            for part in (
                f"Channel: <#{channel}>" + (f" ({where.lstrip('#')})" if where else ""),
                f"From: <@{entry['user']}>" + (f" ({name})" if name else ""),
                f"ts: {stamp}",
                f"thread_ts: {thread_ts}" if thread_ts else "",
            )
            if part
        )
        return entry | {
            "channel": channel,
            "where": where.lstrip("#"),
            "name": name,
            "thread_ts": thread_ts,
            "link": self.permalink(channel, stamp, root),
            "head": head,
        }

    async def channel_name(self, channel: str) -> str:
        """A channel's name: as Slack listed it, else Slack's own word on it (its Web API's
        conversations.info), for a channel no listing named yet (live r64: a fresh start, and
        Slack's search had not indexed the owner's message there, so their own thread in
        #cos-test was taken for a group DM: no header, questions asked privately). "" for a
        DM or a group DM (others read it), or when Slack doesn't say."""
        if not channel or channel.startswith("D"):
            return ""
        if (name := self.display_names().get(channel)) and not name.startswith(GROUP_DM_NAME):
            return name
        found = await self.channel_info(channel)
        if not found or found.get("is_im") or found.get("is_mpim"):
            return ""
        name = str(found.get("name") or "")
        if name:
            self.remember_names({channel: name})
        return name

    async def channel_info(self, channel: str) -> dict | None:
        """Slack's own word on a conversation (its Web API's conversations.info), asked once a
        run for each; None when Slack doesn't say (no Web API, an error)."""
        if channel in self.infos and (
            self.infos[channel][1] is not None or time.time() - self.infos[channel][0] < 300
        ):
            return self.infos[channel][1]
        web = self.web_client()
        if not web:
            return None
        found = None
        try:
            data = await asyncio.wait_for(web.web("conversations.info", channel=channel), 20)
            found = data.get("channel") if isinstance(data.get("channel"), dict) else None
        except Exception as exc:
            logger.info("Could not read what Slack's %s is: %s", channel, describe(exc))
        self.infos[channel] = (time.time(), found)
        return found

    async def place_where(self, channel: str, where: str) -> str:
        """A conversation's name as Slack itself says what it is, for whether a thread there
        can be the owner's own: a channel's name; "" for a DM or a group DM, which others read
        (never a channel from a name alone: RS-1). As listed when Slack doesn't say, but for
        a group DM's name ("mpdm-…")."""
        if channel.startswith("D"):
            return ""
        found = await self.channel_info(channel)
        if found is not None:
            if found.get("is_im") or found.get("is_mpim"):
                return ""
            return where or str(found.get("name") or "") or channel
        return "" if where.startswith(GROUP_DM_NAME) else where

    async def message_itself(self, channel: str, stamp: str, root: str, where: str) -> dict | None:
        """A message read by itself, as Slack's own lines give it: the first message of a
        thread read (no text can pass for that block), or Slack's Web API JSON, with its place
        and its link."""
        try:
            if self.web_client():
                # Its thread (a reply's: from its first message on), it alone kept.
                thread = root or stamp
                read = await self.web_messages(channel, thread, 1 if thread == stamp else 200)
                entries = [entry for entry in read if entry["ts"] == stamp]
            else:
                text = await asyncio.wait_for(
                    self.mcp.call(
                        "slack_read_thread", {"channel_id": channel, "message_ts": stamp}
                    ),
                    20,
                )
                entries = self.listed_messages(text, channel)
        except Exception as exc:
            logger.info("Could not read the message %s: %s", stamp, describe(exc))
            return None
        entry = entries[0] if entries and entries[0]["ts"] == stamp else None
        if not entry:
            return None  # Only the block Slack starts its answer with.
        if entry.get("web"):
            return self.placed(entry, channel, root, where)
        thread_ts = root if root != stamp else ""
        head = " | ".join(
            part
            for part in (
                f"Channel: <#{channel}>" + (f" ({where.lstrip('#')})" if where else ""),
                f"From: <@{entry['user']}>" + (f" ({entry['name']})" if entry["name"] else ""),
                f"ts: {stamp}",
                f"thread_ts: {thread_ts}" if thread_ts else "",
            )
            if part
        )
        return entry | {
            "channel": channel,
            "where": where.lstrip("#"),
            "thread_ts": thread_ts,
            "link": self.permalink(channel, stamp, root),
            "head": head,
        }

    async def owners_reaction(self, channel: str, stamp: str, emoji: str) -> bool | None:
        """Whether a reaction with this emoji on a message is the owner's own: as Slack's
        reactions API lists who reacted, else by the place, where nobody else can react (their
        own DM, a conversation only they are in); None when that cannot be told here. Never by
        what a read of the conversation shows (a message's author can write a line like Slack's
        reactions at its end)."""
        owner = self.status.get("user_id") or ""
        if not owner:
            return None
        if (users := await self.reacted_by(channel, stamp, emoji)) is not None:
            return owner in users
        if channel and channel == self.self_dm():
            return True
        if await self.only_owner(channel):
            return True
        return None

    async def still_theirs(
        self, channel: str, stamp: str, emoji: str, root: str = ""
    ) -> bool | None:
        """Whether the owner's reaction is on a message now, on Slack's own word: its reactions
        API; where nobody else can react (their own DM, a conversation only they are in), the
        message read again; else its `hasmy::` search, among the 20 latest they reacted to
        (minutes behind: one taken back lately may still be listed). None when none tells."""
        owner = self.status.get("user_id") or ""
        if not owner:
            return None
        if (users := await self.reacted_by(channel, stamp, emoji)) is not None:
            return owner in users
        if (channel and channel == self.self_dm()) or await self.only_owner(channel):
            if not (message := await self.message_itself(channel, stamp, root or stamp, "")):
                return None
            return emoji in {name.split("::")[0] for name in message.get("reactions") or []}
        filters = f"hasmy::{emoji}:" + (f" in:<#{channel}>" if self.watched() else "")
        try:
            text = await asyncio.wait_for(
                self.mcp.call(
                    SEARCH_TOOL,
                    {
                        **self.search_arguments(filters),
                        "sort": "timestamp",
                        "sort_dir": "desc",
                        "include_context": False,
                        "content_types": "messages",
                        "limit": PAGE_SIZE,
                    },
                ),
                20,
            )
        except Exception as exc:
            logger.info("Could not search for the reaction on %s: %s", stamp, describe(exc))
            return None
        if (sections := sectioned(text)) is not None and (sections[1] or sections[2]):
            return None  # A listing made to mislead says nothing.
        listed = {key.removeprefix("slack:") for key in listing_keys(text)}
        return True if stamp in listed and self.places(text).get(stamp) == channel else None

    # The owner's own DM (RS-1): only ever by Slack's own word, never from names.

    def self_dm(self) -> str:
        """The owner's own DM (D…), once Slack itself said it is theirs in this run; "" before
        (and for one Slack said is not). Nothing goes there, and nothing in it counts as only
        theirs, until then."""
        stored = self.store.get("slack_self_dm") or ""
        return stored if stored and stored == self.dm_verified else ""

    async def is_self_dm(self, channel: str) -> bool | None:
        """Whether a DM is the owner's own (only they are in it), on Slack's own word: its Web
        API's conversations.info (an IM whose person is the owner), else the list of who is in
        it (the owner alone, by user id). None when Slack doesn't say; never from a name."""
        owner = self.status.get("user_id") or ""
        if not owner or not channel:
            return None
        if not channel.startswith("D"):
            return False
        if channel == self.dm_verified:
            return True
        known = self.dm_checks.get(channel)
        if known and (known[1] is not None or time.time() - known[0] < SELF_DM_RETRY):
            return known[1]
        said: bool | None = None
        if web := self.web_client():
            try:
                data = await asyncio.wait_for(web.web("conversations.info", channel=channel), 20)
                found = data.get("channel")
                if isinstance(found, dict) and "is_im" in found:
                    said = bool(found.get("is_im")) and str(found.get("user") or "") == owner
            except Exception as exc:
                logger.info("Could not read what Slack's %s is: %s", channel, describe(exc))
        if said is None and MEMBERS_TOOL in self.read_tools:
            try:
                text = await asyncio.wait_for(
                    self.mcp.call(MEMBERS_TOOL, {"channel_id": channel}), 20
                )
                listed = (unwrapped(text) or (text, ""))[0]
                ids = set(re.findall(r"\b[UW][A-Z0-9]{6,}\b", listed))
                said = ids == {owner} if ids else None  # A name only adds ids, never hides one.
            except Exception as exc:
                logger.info("Could not list who is in %s: %s", channel, describe(exc))
        self.dm_checks[channel] = (time.time(), said)
        return said

    async def check_self_dm(self, also: str = "") -> str:
        """The owner's own DM as kept (and the DMs Slack's lines suggested, and `also`), asked
        about once: one Slack says is theirs is kept and named "your notes to yourself"; one
        it says is not is dropped, as kept by an earlier version from a name read wrong. The
        owner's own DM now ("" while unknown)."""
        stored = self.store.get("slack_self_dm") or ""
        for channel in dict.fromkeys([stored, also, *sorted(self.dm_candidates)]):
            if not channel or (channel == self.dm_verified and channel == stored):
                continue
            self.dm_candidates.discard(channel)
            said = await self.is_self_dm(channel)
            if said:
                self.trust_self_dm(channel)
                stored = channel
            elif said is False:
                self.not_self_dm(channel)
                if channel == stored:
                    stored = ""
        return self.self_dm()

    def trust_self_dm(self, channel: str):
        """Slack said this DM is the owner's own: kept as such, by its name too."""
        self.dm_verified = channel
        if self.store.get("slack_self_dm") != channel:
            self.store.set("slack_self_dm", channel)
        self.remember_names({channel: threads.SELF_DM})

    def not_self_dm(self, channel: str):
        """Slack said this DM is not the owner's own: never kept or named as theirs."""
        if self.store.get("slack_self_dm") == channel:
            self.store.delete("slack_self_dm")
            logger.warning("Slack says %s is not your own DM: no longer taken for it.", channel)
        if self.dm_verified == channel:
            self.dm_verified = ""
        known = self.display_names()
        if known.get(channel) == threads.SELF_DM:
            del known[channel]
            self.store.set("slacknames", json.dumps(known, ensure_ascii=False))

    async def only_owner(self, channel: str) -> bool:
        """Whether the owner is the only one in a conversation, as Slack lists its members."""
        owner = self.status.get("user_id") or ""
        if not owner or MEMBERS_TOOL not in self.read_tools:
            return False
        known = self.members.get(channel)
        if not known or time.time() - known[0] > MEMBERS_SECONDS:
            try:
                text = await asyncio.wait_for(
                    self.mcp.call(MEMBERS_TOOL, {"channel_id": channel}), 20
                )
            except Exception as exc:
                logger.info("Could not list who is in %s: %s", channel, describe(exc))
                return False
            listed = (unwrapped(text) or (text, ""))[0]
            known = (time.time(), set(re.findall(r"\b[UW][A-Z0-9]{6,}\b", listed)))
            self.members[channel] = known
        return known[1] == {owner}

    def reactions_readable(self) -> bool:
        """Whether Slack's reactions API can say who reacted: its tool, a token with
        reactions:read (or not known not to have it), and no failure lately."""
        return (
            (REACTIONS_TOOL in self.read_tools or self.web_client() is not None)
            and self.status.get("reactions_read") is not False
            and time.time() - self.reactions_failed >= REACTIONS_PAUSE
        )

    async def reacted_by(self, channel_id: str, stamp: str, emoji: str) -> set[str] | None:
        """Who reacted to a message with this emoji (their user ids), as Slack's reactions API
        lists them; None when that cannot be read here (no such tool, an error, a token without
        reactions:read: not asked again for a while). A name may hold "(U0…)" of its own: a
        line naming more people than its count says confirms nobody."""
        if not self.reactions_readable():
            return None
        if web := self.web_client():
            try:
                data = await asyncio.wait_for(
                    web.web("reactions.get", channel=channel_id, timestamp=stamp, full="true"), 20
                )
            except Exception as exc:
                logger.info("Could not read the reactions on %s: %s", stamp, describe(exc))
                if "missing_scope" in str(exc):
                    self.status["reactions_read"] = False
                self.reactions_failed = time.time()
                return None
            message = data.get("message") or data.get("file") or {}
            return {
                str(user)
                for one in message.get("reactions") or []
                if isinstance(one, dict) and str(one.get("name") or "").split("::")[0] == emoji
                for user in one.get("users") or []
            }
        try:
            text = await asyncio.wait_for(
                self.mcp.call(REACTIONS_TOOL, {"channel_id": channel_id, "message_ts": stamp}), 20
            )
        except Exception as exc:
            logger.info("Could not read the reactions on %s: %s", stamp, describe(exc))
            self.reactions_failed = time.time()
            return None
        listed = (unwrapped(text) or (text, ""))[0]
        found = REACTED.findall(listed)
        if not found and not NO_REACTIONS.search(listed):
            # Not a form read here: unknown, rather than taken back (nothing posted for them).
            logger.info("Slack's reactions on %s came in a form not read here.", stamp)
            return None
        users: set[str] = set()
        for name, count, people in found:
            named = REACTOR.findall(people)
            if name == emoji and len(named) == int(count) == len(set(named)):
                users |= set(named)
        return users

    async def poll_followed(self):
        """Read every followed thread and DM; new messages go straight to their followers."""
        for sub in self.host.followed("slack:"):
            thread = sub["thread"]
            if not self.watches(thread.split(":")[1]) or self.conversing(thread):
                continue  # Not watched; or the owner's conversation, read there.
            # Read from the newest message already delivered, so long threads stay readable.
            oldest = max(int(sub["since"]), int(float(self.store.get(f"slackhw:{thread}") or 0)))
            if match := threads.SLACK_THREAD.fullmatch(thread):
                channel, root = match.groups()
                tool, arguments = "slack_read_thread", {"channel_id": channel, "message_ts": root}
                kind = "thread"
            else:
                channel = thread.removeprefix("slack:")
                tool, arguments = "slack_read_channel", {"channel_id": channel}
                kind = "DM"
            # Failures in a row count real reads only; after a few, it is read only every
            # tenth poll (quiet follows expire anyway).
            failures = int(self.store.get(f"slackfail:{thread}") or 0)
            if failures >= MAX_FOLLOW_FAILURES:
                skipped = int(self.store.get(f"slackskip:{thread}") or 0) + 1
                if skipped < 10:
                    self.store.set(f"slackskip:{thread}", str(skipped))
                    continue
                self.store.set(f"slackskip:{thread}", "0")
            try:
                text = await self.mcp.call(tool, {**arguments, "oldest": str(oldest), "limit": 50})
                found = self.listed_messages(text, channel)
            except Exception as exc:
                # One unreadable thread must not stop the others or the DM/mention search.
                self.store.set(f"slackfail:{thread}", str(failures + 1))
                logger.warning("Could not read followed %s (%s): %s", thread, failures + 1, exc)
                continue
            self.store.set(f"slackfail:{thread}", "0")
            self.learn_names(text, channel)
            seen_to = float(self.store.get(f"slackhw:{thread}") or 0)
            first = float(match.group(2)) if match else 0.0
            fresh = [
                key
                for entry in found
                if (key := f"slack:{entry['ts']}")
                and float(entry["ts"]) >= oldest
                # News is a message new since the follower last saw the thread: not the
                # thread's first message (what it follows), not one delivered before, not
                # Chief of Staff's own (seen when sent), not a bot's. A reaction is no message.
                and float(entry["ts"]) > max(seen_to, first)
                and not entry["user"].startswith("B")
                and not self.seen(key)
            ]
            if fresh:
                await self.learn_mentions(" ".join(e["text"] for e in found))
                newest = max(float(key.removeprefix("slack:")) for key in fresh)
                stamps = {key.removeprefix("slack:") for key in fresh}
                await self.host.on_thread(
                    "slack",
                    thread,
                    fresh,
                    f"New messages in a Slack {kind} you follow ({thread}; new ts: "
                    f"{', '.join(sorted(stamps))}). Each one's text is quoted under its Slack "
                    f"line; read the {kind} for what came before.\n\n"
                    + for_session(text, stamps, channel=channel),
                    readable(text, self.display_names(), stamps, channel=channel),
                )
                self.store.set(f"slackhw:{thread}", str(newest))

    @staticmethod
    def listed_messages(text: str, channel: str) -> list[dict]:
        """The messages of a thread or DM Slack listed; raises when they cannot be read in
        it (an answer in a form not read here): it is read again later, and none of it goes
        to a session as it is."""
        if (sections := sectioned(text, channel)) is not None:
            return sections[0]
        found = messages(text, channel)
        if (
            unwrapped(text) is not None
            or plain(text) != (text or "")
            or (not found and message_keys(text))
        ):
            said = " ".join(scrubbed(plain(text)).split())[:200]
            raise SlackError(f"Slack answered in a form not read here ({said or 'nothing'})")
        return found

    async def find_sent(
        self, target: dict, text: str, since: float, others: Collection[str] = ()
    ) -> str:
        """A permalink to the owner's message with this text in the target conversation (its
        thread, or the channel or DM itself when it has none), sent after `since` (when this one
        began to go out), or "". An older "Thanks!" is not this one, nor one in another thread,
        nor one of `others` (the keys of what is known to be another draft's)."""
        from ..conversations import loose

        words = " ".join(
            word for word in text.replace('"', " ").split() if re.search(r"\w", word)
        )  # fmt: skip
        words = " ".join(words.split()[:12])
        if not words:
            return ""
        channel, thread = target["channel_id"], target.get("thread_ts") or ""
        result = await self.mcp.call(
            SEARCH_TOOL,
            {
                **self.search_arguments("from:me", [f'"{words}"']),
                "after": str(int(since) - 86400),
                "sort": "timestamp",
                "sort_dir": "desc",
                "include_context": False,
                "content_types": "messages",
                "limit": 20,
            },
        )
        said = {entry["ts"]: entry["said"] for entry in messages(result)}
        plainly = not re.search(r"[<>@]|https?:", text)  # (Slack writes those its own way.)
        result = plain(result)
        for stamp, keys in threads.slack_messages(result).items():
            if float(stamp) < since - CLOCK_SKEW or f"slack:{stamp}" in others:
                continue
            if f"slack:{channel}:{thread or stamp}" not in keys:
                continue
            if stamp in said and (
                bool(ROBOT_LAST.search(said[stamp])) != bool(ROBOT_LAST.search(text))
                or (plainly and loose(said[stamp]) != loose(text))
            ):
                continue  # Another message of theirs with those words in it.
            return next(
                (
                    link
                    for link in re.findall(r"https://[^\s()\[\]]+/archives/[^\s()\[\]]+", result)
                    if stamp.replace(".", "") in link
                ),
                f"slack:{stamp}",
            )
        return ""

    async def read_conversation(self, channel_id: str, thread_ts: str = "") -> list[dict]:
        """The messages where a reply would go: a thread's (oldest first), else the newest of
        the conversation. Raises when Slack shows no message there ("Thread not found.")."""
        if thread_ts:
            tool, arguments = (
                "slack_read_thread",
                {"channel_id": channel_id, "message_ts": thread_ts},
            )
        else:
            tool, arguments = "slack_read_channel", {"channel_id": channel_id, "limit": 1}
        text = await asyncio.wait_for(self.mcp.call(tool, arguments), 20)
        self.learn_names(text, channel_id)
        if found := messages(text, channel_id):
            # Who its messages mention, by name on the card that quotes them.
            await self.learn_mentions(" ".join(entry["text"] for entry in found))
            return found
        # What Slack answered stays in the log: it can hold anyone's messages and emails.
        logger.info(
            "Slack listed no message in %s %s: %s",
            channel_id,
            thread_ts,
            " ".join(scrubbed(plain(text)).split())[:300] or "nothing",
        )
        raise SlackError(NO_MESSAGE)

    async def read_checked(
        self, channel_id: str, thread_ts: str = "", limit: int = 20
    ) -> list[dict]:
        """A thread's messages, or a conversation's latest ones (not those in threads), as Slack
        lists them ([] for none), for a reply Autopilot sends (autopilot/replies.py): who wrote
        what there, by Slack's own lines. Raises when the listing was made to mislead (parse)."""
        if thread_ts:
            tool, arguments = (
                "slack_read_thread",
                {"channel_id": channel_id, "message_ts": thread_ts},
            )
        else:
            tool, arguments = "slack_read_channel", {"channel_id": channel_id, "limit": limit}
        text = await asyncio.wait_for(self.mcp.call(tool, arguments), 20)
        self.learn_names(text, channel_id)
        found, misled = parse(text, channel_id)
        if misled:
            raise SlackError("Slack's listing there holds text made to look like its own.")
        if thread_ts and goes_on(text, len(found)):
            # Oldest first: who wrote last there isn't in it.
            raise SlackError("Slack listed only part of that thread.")
        return found

    async def latest_message(self, channel_id: str, thread_ts: str = "") -> dict:
        """The newest message where a reply would go, as Slack shows it: what the owner checks
        a draft's destination by, rather than by what the drafting session says. {"quote":
        "Who: text", "ts", "user"}; {"error": why} when no message could be read there."""
        try:
            found = await self.read_conversation(channel_id, thread_ts)
        except Exception as exc:
            logger.info("Could not read %s for a draft: %s", channel_id, describe(exc))
            return {"error": why_unread(exc)}
        return self.described(newest_entry(found, last=bool(thread_ts)))

    def described(self, entry: dict | None) -> dict:
        if not entry:
            return {"error": NO_MESSAGE}
        name = entry["name"] or self.display_names().get(entry["user"], "")
        return {
            "quote": quote({**entry, "name": name}),
            "ts": entry["ts"],
            "user": entry["user"],
            "name": name,
            "text": entry["text"],
        }

    async def latest(self, channel_id: str, thread_ts: str = "") -> str:
        """The newest message's quote ("" when none could be read)."""
        return (await self.latest_message(channel_id, thread_ts)).get("quote", "")

    async def reply_place(self, channel_id: str, thread_ts: str, in_thread: bool = False) -> dict:
        """Where a drafted reply goes ({"thread_ts"}) and the newest message there (as
        latest_message). A reply to a DM message that is in no thread goes into the DM, not
        into a new thread under it, unless `in_thread`; a reply to a message inside a thread
        goes into that thread (under its first message, as Slack threads)."""
        if not thread_ts:
            return {"thread_ts": ""} | await self.latest_message(channel_id)
        try:
            found = await self.read_conversation(channel_id, thread_ts)
        except Exception as exc:
            logger.info("Could not read %s for a draft: %s", channel_id, describe(exc))
            return {"thread_ts": thread_ts, "error": why_unread(exc)}
        here = next((entry for entry in found if entry["ts"] == thread_ts), None)
        root = here["thread_ts"] if here else ""
        if here and not root and len(found) == 1 and here.get("sections"):
            # Slack's JSON thread read of a reply shows that reply alone, as a thread's first
            # message: its search says which thread it is in.
            root = await self.thread_root(channel_id, thread_ts)
        if root and root != thread_ts:
            return {"thread_ts": root} | await self.latest_message(channel_id, root)
        alone = here is not None and all(entry["ts"] == thread_ts for entry in found)
        if channel_id.startswith("D") and alone and not in_thread:
            return {"thread_ts": ""} | await self.latest_message(channel_id)
        return {"thread_ts": thread_ts} | self.described(newest_entry(found, last=True))

    async def thread_root(self, channel_id: str, stamp: str) -> str:
        """The first message of the thread a message is a reply in, as Slack's search links
        it ("" when it is in none, or that cannot be told now)."""
        second = int(float(stamp))
        try:
            text = await asyncio.wait_for(
                self.mcp.call(
                    SEARCH_TOOL,
                    {
                        **self.search_arguments(f"in:<#{channel_id}>"),
                        "after": str(second),
                        "before": str(second + 1),
                        "include_context": False,
                        "content_types": "messages",
                        "limit": PAGE_SIZE,
                    },
                ),
                20,
            )
        except Exception as exc:
            logger.info("Could not look up the thread of %s: %s", stamp, describe(exc))
            return ""
        here = next((entry for entry in messages(text) if entry["ts"] == stamp), None)
        return here["thread_ts"] if here and here["thread_ts"] != stamp else ""

    # Names: who a user id is and what a conversation id is called, as Slack listed them.

    def learn_names(self, listed: str, channel: str = ""):
        """Names from Slack's own lines on who wrote a message where: not from its text, where
        anyone can write "<@U0BOB001> (Alice Chen)"; none from a listing whose text was made to
        look like those lines. Never an email address (Slack's JSON answers give them)."""
        if (sections := sectioned(listed, channel)) is not None:
            if not sections[1]:
                self.remember_names(self.section_names(sections[0]))
            return
        entries, forged = parse(listed)
        if not forged:
            self.remember_names(
                names_in("\n".join(entry["head"] for entry in entries if entry["head"]))
            )

    def section_names(self, entries: list[dict]) -> dict[str, str]:
        """Who is who in messages read from Slack's JSON answers: each sender, the people of a
        DM, a channel by its name; a DM by the one person in it besides the owner. The owner's
        DM with themself is named so only once Slack itself says it is (check_self_dm)."""
        owner = self.status.get("user_id") or ""
        found: dict[str, str] = {}
        others: dict[str, dict[str, str]] = {}
        for entry in entries:
            people = [(entry["user"], entry["name"]), *entry.get("people", [])]
            found |= {user: name for user, name in people if user and name}
            channel = entry["channel"]
            people_here = entry.get("people") or []
            if (
                channel.startswith("D")
                and owner
                and people_here
                and all(user == owner for user, _name in people_here)
            ):
                # Slack lists only the owner in it: maybe their own DM, named so once Slack
                # itself says it is (check_self_dm), never from these names alone (RS-1).
                if channel != self.dm_verified:
                    self.dm_candidates.add(channel)
                continue
            if channel.startswith("D"):
                if owner:
                    found_here = others.setdefault(channel, {})
                    found_here |= {u: n for u, n in people if u and n and u != owner}
            elif channel and entry["where"]:
                found[channel] = entry["where"]
        for channel, people in others.items():
            if len(people) == 1:
                found[channel] = next(iter(people.values()))
        return found

    def remember_names(self, found: dict[str, str]):
        # "Your notes to yourself" is only ever the DM Slack itself said is the owner's own
        # (trust_self_dm): never a name read from Slack's lines, which anyone's name can be.
        found = {
            key: name
            for key, name in found.items()
            if name != threads.SELF_DM or (key and key == self.dm_verified)
        }
        known = self.display_names()
        if all(known.get(identifier) == name for identifier, name in found.items()):
            return
        known.update(found)
        kept = dict(list(known.items())[-MAX_NAMES:])
        self.store.set("slacknames", json.dumps(kept, ensure_ascii=False))

    async def learn_mentions(self, text: str, limit: int = 3):
        """Names for the people a text mentions ("<@U0ALICE1>") that no listing named yet (only
        senders are named there): from their Slack profile, asked at most once a day each."""
        if PROFILE_TOOL not in self.read_tools:
            return
        known = self.display_names()
        wanted = [user for user in dict.fromkeys(MENTION.findall(text or "")) if user not in known]
        for user in wanted[:limit]:
            if time.time() - float(self.store.get(f"slackwho:{user}") or 0) < 86400:
                continue
            self.store.set(f"slackwho:{user}", str(time.time()))
            try:
                profile = await asyncio.wait_for(self.mcp.call(PROFILE_TOOL, {"user_id": user}), 10)
            except Exception as exc:
                logger.info("Could not read the Slack profile of %s: %s", user, describe(exc))
                continue
            named = names_in(profile).get(user) or profile_name(profile)
            if named:
                self.remember_names({user: named})

    async def is_bot(self, user: str) -> bool | None:
        """Whether a Slack user is a bot or an app, on Slack's own word, whatever its id: its Web
        API's users.info (is_bot, is_app_user), else its profile's Bot line; asked once a day
        each. None when Slack didn't say (Autopilot replies to no one it can't tell)."""
        if not user or user.startswith("B") or user == "USLACKBOT":
            return True
        try:
            kept = json.loads(self.store.get(f"slackbot:{user}") or "{}")
        except ValueError:
            kept = {}
        if kept and time.time() - float(kept.get("at") or 0) < 86400:
            return bool(kept.get("bot"))
        found: bool | None = None
        web = self.web_client()
        if web is not None:
            try:
                data = await asyncio.wait_for(web.web("users.info", user=user), WEB_TIMEOUT)
                info = data.get("user") or {}
                if isinstance(info, dict) and "is_bot" in info:
                    found = bool(info.get("is_bot") or info.get("is_app_user"))
            except Exception as exc:
                logger.info("Could not read whether %s is a bot: %s", user, describe(exc))
        if found is None and PROFILE_TOOL in self.read_tools:
            try:
                profile = await asyncio.wait_for(self.mcp.call(PROFILE_TOOL, {"user_id": user}), 10)
            except Exception as exc:
                logger.info("Could not read the Slack profile of %s: %s", user, describe(exc))
            else:
                if said := PROFILE_BOT.search(profile or ""):
                    found = said.group(1).lower() in {"yes", "true"}
        if found is not None:
            self.store.set(f"slackbot:{user}", json.dumps({"bot": found, "at": time.time()}))
        return found

    async def outsiders(self, channel: str, people: Iterable[str]) -> bool | None:
        """Whether anyone in a conversation may be from outside the owner's workspace, on Slack's
        own word (its Web API), asked each time: the conversation is shared with another (Slack
        Connect, or the organization's), or one of these people is of another workspace, a guest
        or a stranger there. None when Slack doesn't say all of it: Autopilot replies to no one
        it can't tell."""
        web = self.web_client()
        people = [user for user in dict.fromkeys(people) if user]
        if web is None or not channel or not people:
            return None

        async def asked(method: str, field: str, **params: str) -> dict:
            data = await asyncio.wait_for(web.web(method, **params), WEB_TIMEOUT)
            found = data.get(field) if field else data
            return found if isinstance(found, dict) else {}

        try:
            team = str((await asked("auth.test", "")).get("team_id") or "")
            place = await asked("conversations.info", "channel", channel=channel)
            if any(place.get(name) for name in SHARED_WITH):
                return True
            if not team or not place or (
                not channel.startswith("D")
                and not all(isinstance(place.get(name), bool) for name in SAID_OF_EACH)
            ):  # fmt: skip
                return None
            for user in people:
                info = await asked("users.info", "user", user=user)
                if any(info.get(name) for name in NOT_A_MEMBER):
                    return True
                grid = info.get("enterprise_user")
                teams = {str(info.get("team_id") or "")} | {
                    str(one) for one in (grid.get("teams") if isinstance(grid, dict) else ()) or ()
                }  # fmt: skip
                if teams == {""}:
                    return None
                if team not in teams:
                    return True
        except Exception as exc:
            logger.info("Could not read who is in %s: %s", channel, describe(exc))
            return None
        return False

    def display_names(self) -> dict[str, str]:
        """Slack ids -> names, as read in what Slack listed: users (U…, W…) and conversations
        (C…, G…, D…)."""
        try:
            known = json.loads(self.store.get("slacknames") or "{}")
        except ValueError:
            return {}
        return known if isinstance(known, dict) else {}

    async def send(self, target: dict, text: str, before: Before | None = None) -> str:
        """`before`: what is read last, at the very moment of the send (SlackMcp.sending)."""
        if self.fingerprint and not self.can_send:
            raise SlackError("This Slack token lacks chat:write; nothing was sent.")
        channel = target["channel_id"]
        owner = self.status.get("user_id") or ""
        if self.watched() and not (
            self.watches(channel)
            or (owner and channel == owner)
            or (channel and channel == self.self_dm())
        ):
            # Restricted to some channels: nothing is posted anywhere else (but the owner's own
            # DM).
            raise SlackError(
                f"Chief of Staff watches only {', '.join(self.watched())} in Slack (Settings): "
                "nothing was sent elsewhere."
            )
        arguments = {"channel_id": target["channel_id"], "message": text}
        if target.get("thread_ts"):
            arguments["thread_ts"] = target["thread_ts"]
        sent = await self.mcp.call(
            SEND_TOOL, arguments, **({"before": before} if before is not None else {})
        )
        if owner and channel == owner and (dm := sent_in(sent)):
            # Sent to the owner themself: Slack put it in their own DM. Kept as theirs once
            # Slack says that DM is (never from the link alone: RS-1).
            self.routed_dm = dm
            await self.check_self_dm(dm)
        return sent
