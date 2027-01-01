"""A local stand-in for Slack's official MCP server, for live tests and demos.

It exposes the same tool names, parameters and read-only annotations as
https://mcp.slack.com/mcp, backed by an in-memory workspace, and requires
`Authorization: Bearer <token>` like the real server. It answers as the real server does
since November 2026 (JSON: {"messages": "<sections>", "pagination_info": "…"}); `--format old`
(or Workspace(fmt="old"), or CHIEFOFSTAFF_FAKE_SLACK_FORMAT=old) answers in its earlier lines.

    uv run python scripts/fake_slack_mcp.py --port 18900 --token xoxp-demo
    CHIEFOFSTAFF_SLACK_MCP_URL=http://127.0.0.1:18900/mcp \\
    CHIEFOFSTAFF_SLACK_USER_TOKEN=xoxp-demo uv run python -m chiefofstaff
"""

import argparse
import json
import os
import threading
import time
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

OWNER = "U0OWNER1"
TEAM = "T0ACME001"  # The owner's workspace.
APP = "U0COSAPP1"  # Chief of Staff's Slack app, as Slack names it after what it sent.
NAMES = {OWNER: "Owner", "U0ALICE1": "Alice Chen", "U0BOB001": "Bob Li", "U0DEPBOT1": "deploy-bot"}
# Apps that post with a user id, as Slack's bot users do (is_bot, a bot_id on their messages).
BOTS = {"U0DEPBOT1": "B0DEPBOT1"}
# The owner's own DM (only they are in it) and a private channel only they are in, as the live
# runs against the owner's real Slack use (#cos-test).
SELF_DM = "D0OWNSELF"
CHANNELS = {
    "C0DEPLOYS": "deploys",
    "C0COSTEST": "cos-test",
    "C0COSTES2": "cos-test-2",
    "D0ALICE01": "DM with Alice",
    "D0BOB0001": "DM with Bob",
    SELF_DM: "DM with yourself",
}
DM_WITH = {"D0ALICE01": "U0ALICE1", "D0BOB0001": "U0BOB001", SELF_DM: OWNER}
# Group DMs, by Slack's name for them (none in its search's lines: "Group DM").
GROUP_DMS = {"C0GROUPDM": "mpdm-owner--alice--bob-1"}
MEMBERS = {
    "C0DEPLOYS": {OWNER, "U0ALICE1", "U0BOB001"},
    "C0COSTEST": {OWNER},
    "C0COSTES2": {OWNER},
    "C0GROUPDM": {OWNER, "U0ALICE1", "U0BOB001"},
    **{dm: {OWNER, user} for dm, user in DM_WITH.items()},
}
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
MANIFEST = Path(__file__).resolve().parent.parent / "slack-manifest.json"
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False)


def answer(fields: dict) -> str:
    """A JSON answer as Slack's server writes it: non-ASCII and "/" escaped."""
    return json.dumps(fields).replace("/", "\\/")


def email(user: str) -> str:
    return f"{NAMES.get(user, user).split()[0].lower()}@example.com"


def when(stamp: str) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(float(stamp)))


class Workspace:
    def __init__(
        self,
        fmt: str = "",
        reaction_lag: float | None = None,
        reactions_read: bool | None = None,
        attribution: bool | None = None,
    ):
        self.fmt = fmt or os.environ.get("CHIEFOFSTAFF_FAKE_SLACK_FORMAT", "") or "new"
        # As Slack's search index: a reaction is found by `hasmy::`/`has::` only this many
        # seconds after it was made (live: about 6.5 minutes). Reads see it at once.
        self.reaction_lag = (
            float(os.environ.get("CHIEFOFSTAFF_FAKE_SLACK_REACTION_LAG") or 0)
            if reaction_lag is None
            else reaction_lag
        )
        # As Slack keeps a message sent through its MCP server: "<text> *Sent using* <@app>".
        self.attribution = (
            os.environ.get("CHIEFOFSTAFF_FAKE_SLACK_ATTRIBUTION", "") == "1"
            if attribution is None
            else attribution
        )
        # Whether the token may read who reacted (reactions:read, which Chief of Staff's Slack
        # app asks for since 0.1.62; an app installed before cannot).
        self.reactions_read = (
            os.environ.get("CHIEFOFSTAFF_FAKE_SLACK_REACTIONS_READ", "1") != "0"
            if reactions_read is None
            else reactions_read
        )
        self.messages: list[dict] = []
        self.sent: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self.unauthorized = 0
        # Channels Slack's search has indexed nothing new of yet (live r64: the owner's message
        # in #cos-test, minutes after it was posted): it lists none of their messages. Reads
        # see them at once.
        self.unindexed: set[str] = set()
        self.lock = threading.Lock()
        # Who is not of the owner's workspace (TEAM): their fields in users.info ({"team_id": …},
        # a guest's {"is_restricted": True}); conversations shared with another: theirs in
        # conversations.info ({"is_ext_shared": True}). None: Slack leaves those fields out.
        self.people: dict[str, dict | None] = {}
        self.shared: dict[str, dict | None] = {}

    def post(self, channel: str, user: str, text: str, thread_ts: str = "") -> dict:
        with self.lock:
            stamp = f"{time.time():.6f}"
            while any(m["ts"] == stamp for m in self.messages):
                stamp = f"{float(stamp) + 0.000001:.6f}"
            message = {
                "channel": channel,
                "ts": stamp,
                "user": user,
                "text": text,
                "thread_ts": thread_ts,
                "reactions": {},
                "reacted_at": {},
            }
            self.messages.append(message)
            return message

    def scopes(self) -> list[str]:
        """The token's scopes: Chief of Staff's Slack app's (slack-manifest.json), without
        reactions:read when `reactions_read` is off (an app installed before 0.1.62)."""
        listed = json.loads(MANIFEST.read_text())["oauth_config"]["scopes"]["user"]
        return [scope for scope in listed if self.reactions_read or scope != "reactions:read"]

    def web(self, method: str, params: dict) -> dict:
        """Slack's Web API, as it answers the few methods Chief of Staff reads with (JSON:
        a conversation's messages with who reacted, by user id; reactions.get with
        reactions:read only). Reads see a reaction at once (only search lags)."""
        channel = str(params.get("channel") or "")
        limit = int(params.get("limit") or 100)
        oldest = float(params.get("oldest") or 0)
        if method == "auth.test":
            return {"ok": True, "user_id": OWNER, "user": "owner", "team_id": TEAM}
        if method == "users.info":
            user = str(params.get("user") or "")
            if user not in NAMES:
                return {"ok": False, "error": "user_not_found"}
            found = {"id": user, "name": NAMES[user].split()[0].lower(), "real_name": NAMES[user]}
            theirs = self.people.get(user, {})
            whose = {} if theirs is None else {"team_id": TEAM, "is_restricted": False} | theirs
            return {"ok": True, "user": found | {"is_bot": user in BOTS} | whose}
        if method == "conversations.info":
            if channel.startswith("D"):
                if channel not in DM_WITH:
                    return {"ok": False, "error": "channel_not_found"}
                # An IM: who the owner talks with in it (themself, in their own DM).
                return {"ok": True, "channel": {"id": channel, "is_im": True,
                                                "user": DM_WITH[channel]}}  # fmt: skip
            if channel in GROUP_DMS:
                return {"ok": True, "channel": {"id": channel, "name": GROUP_DMS[channel],
                                                "is_mpim": True, "is_private": True,
                                                **self.shares(channel)}}  # fmt: skip
            if channel not in CHANNELS:
                return {"ok": False, "error": "channel_not_found"}
            return {"ok": True, "channel": {"id": channel, "name": CHANNELS[channel],
                                            "is_channel": True, "is_mpim": False,
                                            **self.shares(channel)}}  # fmt: skip
        if method == "conversations.history":
            with self.lock:
                found = [
                    m
                    for m in self.messages
                    if m["channel"] == channel
                    and m["thread_ts"] in ("", m["ts"])
                    and float(m["ts"]) > oldest
                ]
            listed = [self.json_message(m) for m in reversed(found)][:limit]
            return {"ok": True, "messages": listed, "has_more": len(found) > limit}
        here = self.find(channel, str(params.get("ts") or params.get("timestamp") or ""))
        if method == "conversations.replies":
            if not here:
                return {"ok": False, "error": "thread_not_found"}
            root = here["thread_ts"] or here["ts"]
            thread = self.thread(channel, root)
            kept = [m for m in thread if m["ts"] == root or float(m["ts"]) > oldest][:limit]
            return {"ok": True, "messages": [self.json_message(m) for m in kept], "has_more": False}
        if method == "reactions.get":
            if not self.reactions_read:
                return {"ok": False, "error": "missing_scope", "needed": "reactions:read"}
            if not here:
                return {"ok": False, "error": "message_not_found"}
            return {"ok": True, "type": "message", "channel": channel,
                    "message": self.json_message(here)}  # fmt: skip
        return {"ok": False, "error": "unknown_method"}

    def shares(self, channel: str) -> dict:
        """Whether a conversation is shared with another workspace, as Slack says it."""
        said = self.shared.get(channel, {})
        none = {"is_shared": False, "is_ext_shared": False, "is_org_shared": False}
        return {} if said is None else none | said

    def find(self, channel: str, stamp: str) -> dict | None:
        with self.lock:
            return next(
                (m for m in self.messages if (m["channel"], m["ts"]) == (channel, stamp)), None
            )

    def json_message(self, message: dict) -> dict:
        """A message as Slack's Web API gives it: who reacted listed only with reactions:read."""
        found = {
            "type": "message",
            "user": message["user"],
            "text": message["text"],
            "ts": message["ts"],
        }
        if message["user"] in BOTS:
            bot = BOTS[message["user"]]
            found |= {"bot_id": bot, "bot_profile": {"id": bot, "name": NAMES[message["user"]]}}
        replies = self.replies(message)
        if message["thread_ts"]:
            found["thread_ts"] = message["thread_ts"]
        elif replies:
            found |= {"thread_ts": message["ts"], "reply_count": len(replies)}
        if message["reactions"]:
            found["reactions"] = [
                {"name": name, "count": len(users)}
                | ({"users": sorted(users)} if self.reactions_read else {})
                for name, users in message["reactions"].items()
            ]
        return found

    def post_old(self, channel: str, user: str, text: str, days: float) -> dict:
        """A message posted that many days ago (kept in time order)."""
        message = self.post(channel, user, text)
        with self.lock:
            message["ts"] = f"{float(message['ts']) - days * 86400:.6f}"
            self.messages.sort(key=lambda m: float(m["ts"]))
        return message

    def react(self, message: dict, user: str, emoji: str):
        with self.lock:
            message["reactions"].setdefault(emoji, set()).add(user)
            message.setdefault("reacted_at", {})[(emoji, user)] = time.time()

    def unreact(self, message: dict, user: str, emoji: str):
        with self.lock:
            message["reactions"].get(emoji, set()).discard(user)
            if not message["reactions"].get(emoji):
                message["reactions"].pop(emoji, None)

    def edit(self, message: dict, text: str):
        """As Slack edits a message: its words change, its ts stays."""
        with self.lock:
            message["text"] = text

    def thread(self, channel: str, root: str) -> list[dict]:
        """A thread's messages, oldest first (its first message, then its replies)."""
        with self.lock:
            return [
                m
                for m in self.messages
                if m["channel"] == channel and root in (m["ts"], m["thread_ts"])
            ]

    @staticmethod
    def permalink(message: dict) -> str:
        stamp = message["ts"].replace(".", "")
        link = f"https://acme.slack.com/archives/{message['channel']}/p{stamp}"
        if message["thread_ts"] and message["thread_ts"] != message["ts"]:
            link += f"?thread_ts={message['thread_ts']}&cid={message['channel']}"
        return link

    def replies(self, message: dict) -> list[dict]:
        return [
            m
            for m in self.messages
            if m["channel"] == message["channel"]
            and m["thread_ts"] == message["ts"]
            and m["ts"] != message["ts"]
        ]

    @staticmethod
    def reactions(message: dict) -> str:
        said = ", ".join(f"{name} ({len(users)})" for name, users in message["reactions"].items())
        return f"\nReactions: {said}" if said else ""

    @staticmethod
    def person(user: str, ids: bool = False) -> str:
        return f"{NAMES.get(user, user)} <{email(user)}> ({'ID: ' if ids else ''}{user})"

    @staticmethod
    def where(channel: str) -> str:
        if channel.startswith("D"):
            return "DM"
        if channel in GROUP_DMS:
            return "Group DM"
        return f"#{CHANNELS.get(channel, channel)}"

    def thread_answer(self, thread: list[dict]) -> str:
        parent, replies = thread[0], thread[1:]
        lines = (
            f"=== THREAD PARENT MESSAGE ===\nFrom: {self.person(parent['user'])}\n"
            f"Time: {when(parent['ts'])}\nMessage TS: {parent['ts']}\n{parent['text']}"
            + self.reactions(parent)
            + "\n\n"
        )
        if not replies:
            lines += "No thread messsages\n"
        else:
            lines += f"=== THREAD REPLIES ({len(replies)} total) ===\n"
            for number, reply in enumerate(replies, start=1):
                lines += (
                    f"\n--- Reply {number} of {len(replies)} ---\n"
                    f"From: {self.person(reply['user'])}\nTime: {when(reply['ts'])}\n"
                    f"Message TS: {reply['ts']}\n{reply['text']}{self.reactions(reply)}\n"
                )
        return answer(
            {"messages": lines, "pagination_info": "There are no more messages in this thread.\n"}
        )

    def channel_answer(self, channel: str, found: list[dict]) -> str:
        lines = f"Channel: {self.where(channel)} ({channel})\n"
        for message in found:
            replies = self.replies(message)
            thread = (
                f"\nThread: {len(replies)} replies (latest: {when(replies[-1]['ts'])})"
                if replies
                else ""
            )
            lines += (
                f"\n=== Message from {self.person(message['user'])} at {when(message['ts'])} === "
                f"\nMessage TS: {message['ts']}\n{message['text']}{thread}"
                f"{self.reactions(message)}\n"
            )
        return answer({"messages": lines, "pagination_info": "There are no more messages.\n"})

    def search_answer(self, query: str, found: list[dict]) -> str:
        lines = f"# Search Results for: {query}\n\n"
        if not found:
            lines += "No results found.\n"
        else:
            lines += f"## Messages ({len(found)} results)\n"
            for number, message in enumerate(found, start=1):
                channel = message["channel"]
                other = DM_WITH.get(channel, message["user"])
                people = (
                    f"Participants: {NAMES[OWNER]} (ID: {OWNER}), "
                    f"{NAMES.get(other, other)} (ID: {other})\n"
                    if channel.startswith("D")
                    else ""
                )
                count = len(self.replies(message))
                lines += (
                    f"### Result {number} of {len(found)}\n"
                    f"Channel: {self.where(channel)} (ID: {channel})\n{people}"
                    f"From: {self.person(message['user'], ids=True)} \n"
                    f"Time: {when(message['ts'])}\nMessage_ts: {message['ts']}\n"
                    + (f"Reply count: {count}\n" if count else "")
                    + f"Permalink: [link]({self.permalink(message)})\nText: \n{message['text']}"
                    "\n\n---\n\n"
                )
        return answer(
            {"results": lines, "pagination_info": "End of results - No more pages available.\\n"}
        )

    def render(self, message: dict) -> str:
        channel = message["channel"]
        where = f"<#{channel}> ({CHANNELS.get(channel, channel)})"
        thread = f" | thread_ts: {message['thread_ts']}" if message["thread_ts"] else ""
        return (
            f"Channel: {where} | From: <@{message['user']}> ({NAMES.get(message['user'], '?')})"
            f" | ts: {message['ts']}{thread}\nText: {message['text']}\n"
            f"Permalink: {self.permalink(message)}"
        )


def matches(message: dict, query: str, lag: float = 0.0) -> bool:
    """Slack-like search: every term must match; supports to:me, in:, from:, has::emoji:,
    hasmy::emoji: and @mentions. As Slack's own search: `<@U…>` lists that person's own
    messages too, `to:me` the owner's own in their own DM, and a reaction only `lag` seconds
    after it was made."""
    channel, user, text = message["channel"], message["user"], message["text"].lower()
    for term in query.split():
        term = term.strip('"')
        lowered = term.lower()
        if lowered == "to:me":
            if not (channel.startswith("D") and (user != OWNER or channel == SELF_DM)):
                return False
        elif lowered.startswith("<@") and lowered.endswith(">"):
            if lowered not in text and user.lower() != lowered[2:-1].split("|")[0]:
                return False
        elif lowered.startswith("in:"):
            target = term[3:].strip("<>#").split("|")[0]
            if target not in (channel, CHANNELS.get(channel, "")):
                return False
        elif lowered.startswith("from:"):
            target = term[5:].strip("<>@")
            target = OWNER if target.lower() == "me" else target
            if target != user and target.lower() not in NAMES.get(user, "").lower():
                return False
        elif lowered.startswith(("has::", "hasmy::")):
            if message.get("unindexed_reactions"):
                return False  # (Real #cos-test: days-old reactions its search did not list.)
            emoji = lowered.split("::", 1)[1].rstrip(":")
            made = message.get("reacted_at", {})
            users = {
                who
                for who in message.get("reactions", {}).get(emoji, set())
                if time.time() - made.get((emoji, who), 0) >= lag
            }
            if not users or (lowered.startswith("hasmy") and OWNER not in users):
                return False
        elif lowered.startswith(("after:", "before:", "on:", "during:", "is:", "has:")):
            continue
        elif lowered not in text:
            return False
    return True


def build_server(workspace: Workspace) -> FastMCP:
    server = FastMCP("fake-slack", stateless_http=True, json_response=True, log_level="WARNING")

    def record(name: str, arguments: dict):
        with workspace.lock:
            workspace.calls.append((name, arguments))

    def searched(query: str, after: str, sort_dir: str, limit: int) -> str:
        record("slack_search_public_and_private", {"query": query, "after": after})
        found = [
            message
            for message in workspace.messages
            if not (after and float(message["ts"]) < float(after))
            and message["channel"] not in workspace.unindexed
            and matches(message, query, workspace.reaction_lag)
        ]
        if sort_dir == "desc":
            found.reverse()
        if workspace.fmt != "old":
            return workspace.search_answer(query, found[:limit])
        return "\n\n".join(workspace.render(m) for m in found[:limit]) or "No results found."

    search_tool = server.tool(
        name="slack_search_public_and_private",
        description=(
            "Searches for messages, files in ALL Slack channels, including public channels, "
            f"private channels, DMs, and group DMs. Current logged in user's user_id is {OWNER}."
        ),
        annotations=READ,
    )

    # As Slack's server takes a search now: words (`keywords`) apart from Slack's modifiers
    # (`filters`), no `query`; its earlier `query` with the earlier format.
    def search_now(
        keywords: list[str] | None = None,
        filters: str = "",
        natural_language_query: str = "",
        after: str = "",
        before: str = "",
        sort: str = "score",
        sort_dir: str = "desc",
        include_context: bool = True,
        limit: int = 20,
        channel_types: str = "",
        content_types: str = "",
        response_format: str = "detailed",
        cursor: str = "",
        include_bots: bool = False,
        max_context_length: int = 0,
        context_channel_id: str = "",
        only_my_channels: bool = False,
    ) -> str:
        if not (keywords or filters.strip()):
            raise ValueError(
                "parameter_validation_failed: Require at least one of `keywords` or `filters`."
            )
        return searched(" ".join([*(keywords or []), filters]).strip(), after, sort_dir, limit)

    def search_then(
        query: str,
        after: str = "",
        before: str = "",
        sort: str = "score",
        sort_dir: str = "desc",
        include_context: bool = True,
        limit: int = 20,
        channel_types: str = "",
        content_types: str = "",
        response_format: str = "detailed",
        cursor: str = "",
        include_bots: bool = False,
        max_context_length: int = 0,
        context_channel_id: str = "",
    ) -> str:
        return searched(query, after, sort_dir, limit)

    search_tool(search_then if workspace.fmt == "old" else search_now)

    @server.tool(
        name="slack_search_channels",
        description="Search for channels by name or description. Returns channel IDs.",
        annotations=READ,
    )
    def search_channels(query: str, limit: int = 20, response_format: str = "detailed") -> str:
        record("slack_search_channels", {"query": query})
        needle = query.lower().lstrip("#")
        found = [
            f"{channel_id} #{name}"
            for channel_id, name in CHANNELS.items()
            if channel_id.startswith("C") and needle in name.lower()
        ]
        return "\n".join(found) or "No channels found."

    @server.tool(
        name="slack_read_thread",
        description="Reads messages from a specific Slack thread (parent message + all replies).",
        annotations=READ,
    )
    def read_thread(
        channel_id: str,
        message_ts: str,
        limit: int = 50,
        cursor: str = "",
        latest: str = "",
        oldest: str = "",
        response_format: str = "detailed",
    ) -> str:
        record("slack_read_thread", {"channel_id": channel_id, "message_ts": message_ts})
        thread = [
            m
            for m in workspace.messages
            if m["channel"] == channel_id
            and message_ts in (m["ts"], m["thread_ts"])
            and (not oldest or m["ts"] == message_ts or float(m["ts"]) >= float(oldest))
        ]
        if workspace.fmt != "old":
            # As Slack reads it now: a reply's ts reads that reply alone, as a thread's first.
            here = next((m for m in thread if m["ts"] == message_ts), None)
            if not here:
                raise ValueError("thread_not_found")
            if here["thread_ts"] and here["thread_ts"] != here["ts"]:
                return workspace.thread_answer([here])
            return workspace.thread_answer([here, *(m for m in thread if m is not here)])
        return "\n\n".join(workspace.render(m) for m in thread) or "Thread not found."

    @server.tool(
        name="slack_read_channel",
        description="Reads messages from a Slack channel in reverse chronological order.",
        annotations=READ,
    )
    def read_channel(
        channel_id: str,
        limit: int = 20,
        cursor: str = "",
        latest: str = "",
        oldest: str = "",
        response_format: str = "detailed",
    ) -> str:
        record("slack_read_channel", {"channel_id": channel_id})
        found = [
            m
            for m in workspace.messages
            if m["channel"] == channel_id
            and not m["thread_ts"]
            and (not oldest or float(m["ts"]) >= float(oldest))
        ][-limit:]
        if workspace.fmt != "old":
            return workspace.channel_answer(channel_id, list(reversed(found)))
        return "\n\n".join(workspace.render(m) for m in reversed(found)) or "No messages."

    @server.tool(
        name="slack_get_reactions",
        description="Retrieves all reactions (emoji) on a specific Slack message.",
        annotations=READ,
    )
    def get_reactions(channel_id: str, message_ts: str) -> str:
        record("slack_get_reactions", {"channel_id": channel_id, "message_ts": message_ts})
        if not workspace.reactions_read:
            raise ValueError("missing_scope: reactions:read")
        here = next(
            (m for m in workspace.messages if (m["channel"], m["ts"]) == (channel_id, message_ts)),
            None,
        )
        if not here:
            raise ValueError("message_not_found")
        lines = [
            f":{name}: \u00d7 {len(users)} \u2014 "  # As Slack writes it.
            + ", ".join(f"{NAMES.get(user, user)} ({user})" for user in sorted(users))
            for name, users in here["reactions"].items()
        ]
        said = "Reactions on message:\n\n" + "\n".join(lines) if lines else "No reactions."
        return answer({"result": said})

    @server.tool(
        name="slack_list_channel_members",
        description="Lists the user IDs of the members of a Slack channel or conversation.",
        annotations=READ,
    )
    def list_members(channel_id: str, limit: int = 100, cursor: str = "") -> str:
        record("slack_list_channel_members", {"channel_id": channel_id})
        people = MEMBERS.get(channel_id)
        if people is None:
            raise ValueError("channel_not_found")
        said = "\n".join(f"{NAMES.get(user, user)} ({user})" for user in sorted(people))
        return answer({"result": f"Members of {channel_id}:\n{said}"})

    @server.tool(
        name="slack_read_user_profile",
        description="Retrieves profile information for a Slack user.",
        annotations=READ,
    )
    def read_profile(
        user_id: str = OWNER, include_locale: bool = False, response_format: str = "detailed"
    ) -> str:
        record("slack_read_user_profile", {"user_id": user_id})
        if workspace.fmt != "old":
            name = NAMES.get(user_id, "Unknown")
            return answer(
                {
                    "result": f"User ID: {user_id}\nUsername: {name.split()[0].lower()}\n"
                    f"Display Name: \nReal Name: {name}\nTitle: \nEmail: {email(user_id)}\n"
                    f"Timezone: America/Los_Angeles\nBot: {'Yes' if user_id in BOTS else 'No'}\n"
                }
            )
        return f"User {user_id}: {NAMES.get(user_id, 'Unknown')}, timezone America/Los_Angeles"

    @server.tool(
        name="slack_send_message",
        description="Sends a message to a Slack channel or user. Return the message link.",
        annotations=WRITE,
    )
    def send_message(
        channel_id: str,
        message: str,
        thread_ts: str = "",
        reply_broadcast: bool = False,
        draft_id: str = "",
    ) -> str:
        record("slack_send_message", {"channel_id": channel_id, "thread_ts": thread_ts})
        if channel_id.startswith(("U", "W")):
            # To a person: the DM with them (with the owner themself: their own DM).
            channel_id = next(
                (dm for dm, user in DM_WITH.items() if user == channel_id), f"D{channel_id[1:]}"
            )
        if workspace.attribution:
            message += f" *Sent using* <@{APP}>"
        posted = workspace.post(channel_id, OWNER, message, thread_ts)
        with workspace.lock:
            workspace.sent.append(posted)
        if workspace.fmt != "old":
            return answer(
                {
                    "message_link": workspace.permalink(posted),
                    "message_details": {"message_ts": posted["ts"], "channel_id": channel_id},
                }
            )
        return f"Message sent: {workspace.permalink(posted)}"

    @server.tool(
        name="slack_schedule_message",
        description="Schedules a message for future delivery.",
        annotations=WRITE,
    )
    def schedule_message(channel_id: str, message: str, post_at: int, thread_ts: str = "") -> str:
        record("slack_schedule_message", {"channel_id": channel_id})
        return "Scheduled."

    return server


def build_app(workspace: Workspace, token: str):
    server = build_server(workspace)

    class RequireToken(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            if request.headers.get("authorization") != f"Bearer {token}":
                workspace.unauthorized += 1
                return JSONResponse({"error": "invalid_auth"}, status_code=401)
            return await call_next(request)

    async def web_api(request):
        """Slack's Web API (Workspace.web), its token's scopes on every answer, as Slack's."""
        params = dict(request.query_params) | dict(await request.form())
        method = request.path_params["method"]
        with workspace.lock:
            workspace.calls.append((f"web:{method}", params))
        return JSONResponse(
            workspace.web(method, params),
            headers={"x-oauth-scopes": ",".join(workspace.scopes())},
        )

    app = server.streamable_http_app()
    app.router.add_route("/api/{method}", web_api, methods=["GET", "POST"])
    app.add_middleware(RequireToken)
    return app


def serve_in_thread(workspace: Workspace, token: str, port: int) -> uvicorn.Server:
    config = uvicorn.Config(
        build_app(workspace, token), host="127.0.0.1", port=port, log_level="warning"
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("Fake Slack MCP did not start.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=18900)
    parser.add_argument("--token", default="xoxp-demo")
    parser.add_argument("--format", choices=["new", "old"], default="new")
    args = parser.parse_args()
    workspace = Workspace(args.format)
    serve_in_thread(workspace, args.token, args.port)
    print(f"Fake Slack MCP on http://127.0.0.1:{args.port}/mcp. Type a DM from Alice:")
    try:
        while True:
            text = input("> ").strip()
            if text:
                message = workspace.post("D0ALICE01", "U0ALICE1", text)
                print(f"posted ts={message['ts']}")
            for sent in workspace.sent:
                print(f"[sent by owner] {sent['channel']}: {sent['text']}")
            workspace.sent.clear()
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
