"""A stand-in for `codex app-server` (as 0.167.2 behaves, the part Chief of Staff uses; each message
is checked against 0.173.0's protocol, tests/codex_schema.py), for tests: JSON-RPC over stdio,
with a tiny scripted model that understands the prompts the tests send.

Run as `fake_codex.py app-server [-c key=value]...`. Its threads are kept in FAKE_CODEX_HOME
(threads.json), so a new process resumes them. FAKE_CODEX_* variables shape it: VERSION,
SIGNED_OUT, REQUIREMENTS (JSON), CONFIG and LAYERS (JSON: what config/read answers), ANSWER (JSON
merged into thread/start and thread/resume answers: an administrator's override), FEATURES (JSON:
the features an administrator keeps on or off), UNASKED (actions taken without asking),
RESTORES_LESS (what a resumed thread's totals lose), TERMINALS_PAGE (how many terminals a page of
thread/backgroundTerminals/list holds), CLEAN_DELAY (seconds thread/backgroundTerminals/clean takes
before it ends them), LOG (a file each request's method and params
are appended to, one JSON line each), RUNS (a file each run's arguments are appended to), ENVS
(a file each run's environment is appended to, one JSON line each), PLUGINS
(JSON: the plugins on, and the MCP servers each adds), FAILS_ON (a turn whose prompt has it fails
at once), MAX_INPUT (the most characters a turn's input may hold: a longer one is refused on
turn/start, as Codex's MAX_USER_INPUT_TEXT_CHARS refuses one), SLOW_START (seconds a thread/start
takes before it answers, as Codex's start stuck on
the network; only the first SLOW_STARTS of them, counted in FAKE_CODEX_HOME, where that is set;
or, for a process already running, a file slow-start there: "<seconds> [<count>]").
A prompt saying "Lose the sign-in" fails, after its commands ran, as for a sign-in that ended (a
401), signed out from then on. One saying "Trip the cyber policy" fails as a request its provider's
cyber safeguards refused (codexErrorInfo cyberPolicy, never retried), as does every later turn of
that thread on the model it was refused on while it is in the thread's history (thread/revert takes
it out); another model answers, that message too. One saying "Type `<command>` into a terminal"
starts a shell with a terminal, which asks once, for `/bin/sh -i`, and types the command into it,
which asks nothing, as 0.173.0's unified exec does, unless `features.unified_exec_tty` is off; one
saying "Ask to type `<command>`" asks an approval of kind writeStdin. One saying "Leave a script
running `<command>`" leaves a script running, as 0.173.0's code mode runs one (`exec`) its turn did
not wait for: it asks to run the command at once, then again at the start of each later turn of its
thread (paused in between, as live), each time with the turn that started it; a turn interrupted
ends every script of its thread, as live. One saying "Leave a script calling the MCP tool <tool> of
<server>" leaves one that calls that tool so. MCP_NO_TURN: an MCP call's approval request
(mcpServer/elicitation/request) says no turnId, as Codex may ("active turn when observed").

`login` (browser), `login --device-auth`, `login --with-api-key` and `logout` work as 0.167.2's
say it (the browser's URL on stderr, the device code on stdout, the key read from stdin): a
sign-in is kept in FAKE_CODEX_HOME (auth.json, signed-out), over SIGNED_OUT. A browser or device
sign-in waits until a file `approve` there says how it went ("ok", else its words: an error), as
the owner finishing it in their browser would. `login status` takes STATUS_DELAY seconds. An
access token in its environment (CODEX_ACCESS_TOKEN) signs it in over all that, as 0.167.2's.
A limit.json in FAKE_CODEX_HOME ({minutes, resets_at}) is its plan's limit used up until then:
each turn refused (usageLimitExceeded), the window at 100% in account/rateLimits/read.
"""

import asyncio
import contextlib
import fnmatch
import json
import os
import re
import shlex
import signal
import sys
import time
import uuid
from pathlib import Path

HOME = Path(os.environ.get("FAKE_CODEX_HOME") or ".")
# Its version, or the one `codex update` updated it to (kept in its home).
VERSION = (
    (HOME / "updated").read_text().strip()
    if (HOME / "updated").is_file()
    else os.environ.get("FAKE_CODEX_VERSION", "0.167.2")
)
# Actions it takes without asking first, as a Codex that broke the contract would: shell, mcp,
# patch.
UNASKED = set(filter(None, os.environ.get("FAKE_CODEX_UNASKED", "").split(",")))


class LimitedError(Exception):
    """A turn a limit (or a safety policy) failed: its error (message, codexErrorInfo), as Codex
    says it."""


class Server:
    def __init__(self):
        self.out = sys.stdout.buffer
        self.ids = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.threads = self.load()
        self.loaded: dict[str, dict] = {}
        self.turns: dict[str, asyncio.Task] = {}  # thread -> its turn's task
        self.turn_ids: dict[str, str] = {}
        self.steers: dict[str, list[tuple[str, str]]] = {}
        # Background terminals: item id -> (thread, process, turn, command, task)
        self.terminals: dict[str, tuple] = {}
        # Those thread/backgroundTerminals/clean ended (as FAKE_CODEX_CLEANED says them).
        self.cleaned: set[str] = set()
        self.serving: set[asyncio.Task] = set()
        self.experimental = False
        self.extra_roots: list[str] = []
        # Scripts their turns left running (code mode): thread -> [{turn, command}].
        self.scripts: dict[str, list[dict]] = {}
        # Threads that start a turn of their own once their current one ends.
        self.on_its_own: set[str] = set()
        self.strangers: set[str] = set()
        # Threads this process archived or closed: gone from the store too.
        self.dropped: set[str] = set()

    # Storage, so another process resumes threads

    def load(self) -> dict:
        try:
            return json.loads((HOME / "threads.json").read_text())
        except (OSError, ValueError):
            return {}

    def save(self):
        # Whole at any time: a process killed mid-write (as a test kills it) leaves the threads
        # as they were, as Codex's rollouts are. Another process's threads are kept (a check's
        # or a look's process saving after workers' threads were made), as Codex keeps each
        # thread's rollout in a file of its own.
        HOME.mkdir(parents=True, exist_ok=True)
        kept = {key: thread for key, thread in self.load().items() if key not in self.dropped}
        part = HOME / f".threads.json.{os.getpid()}"
        part.write_text(json.dumps(kept | self.threads))
        part.replace(HOME / "threads.json")

    def write_lock(self, thread_id: str):
        """As Codex: one process writes a thread at a time, from loading it until it ends (a
        lock of another live process refuses the load)."""
        lock = writer_lock(thread_id)
        try:
            holder = int(lock.read_text())
        except (OSError, ValueError):
            holder = 0
        if holder and holder != os.getpid():
            try:
                os.kill(holder, 0)
            except ProcessLookupError:
                holder = 0
            if holder:
                raise RuntimeError(f"thread {thread_id} already has an active writer")
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getpid()))

    def release_locks(self):
        for thread_id in self.loaded:
            lock = writer_lock(thread_id)
            with contextlib.suppress(OSError, ValueError):
                if int(lock.read_text()) == os.getpid():
                    lock.unlink()

    # JSON-RPC

    def write(self, message: dict):
        wire("codex", message)
        self.out.write((json.dumps(message) + "\n").encode())
        self.out.flush()

    def notify(self, method: str, params: dict):
        # What Codex always sends with these (tests/codex_schema.py checks every message).
        if method in {"turn/started", "turn/completed"}:
            params["turn"].setdefault("items", [])
        elif method == "item/started":
            params.setdefault("startedAtMs", now_ms())
        elif method == "item/completed":
            params.setdefault("completedAtMs", now_ms())
        elif method == "thread/status/changed" and params["status"]["type"] == "active":
            params["status"].setdefault("activeFlags", [])
        self.write({"jsonrpc": "2.0", "method": method, "params": params})

    async def ask(self, method: str, params: dict) -> dict:
        if method.endswith("/requestApproval"):
            params = {"startedAtMs": now_ms(), **params}
        self.ids += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[self.ids] = future
        self.write({"jsonrpc": "2.0", "id": self.ids, "method": method, "params": params})
        message = await future
        if "error" in message:
            raise RuntimeError(message["error"].get("message", "error"))
        return message.get("result") or {}

    async def run(self):
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=64 * 1024 * 1024)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
        while True:
            line = await reader.readline()
            if not line:
                ended("at the end of its input")
                if os.environ.get("FAKE_CODEX_HOLDS_ON"):
                    await asyncio.sleep(3600)  # Does not end by itself.
                break
            message = json.loads(line)
            wire("client", message)
            logged(message)
            if "method" not in message:
                future = self.pending.pop(message.get("id"), None)
                if future and not future.done():
                    future.set_result(message)
            elif "id" in message:
                task = asyncio.ensure_future(self.serve(message))
                self.serving.add(task)
                task.add_done_callback(self.serving.discard)
        for _, process, *_rest in list(self.terminals.values()):
            await kill_group(process.pid)
        # As Codex takes a moment to end (writing its threads down): its locks held until then.
        await asyncio.sleep(float(os.environ.get("FAKE_CODEX_ENDING") or 0))
        self.release_locks()

    async def serve(self, message: dict):
        method, params = message["method"], message.get("params") or {}
        handler = getattr(self, "on_" + re.sub(r"\W", "_", method).lower(), None)
        try:
            if handler is None:
                raise RuntimeError(f"unknown method {method}")
            # As Codex (experimental_api.rs): only for a client that asked for it at initialize.
            gated = method.startswith("thread/backgroundTerminals/") and method
            gated = gated or (method == "thread/start" and "dynamicTools" in params and method)
            if gated and not self.experimental:
                raise RuntimeError(f"{gated} requires experimentalApi capability")
            result = await handler(params)
            self.write({"jsonrpc": "2.0", "id": message["id"], "result": result})
        except Exception as exc:
            self.write(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32600, "message": str(exc)},
                }
            )

    # Requests

    async def on_initialize(self, params):
        name = params.get("clientInfo", {}).get("name", "client")
        self.originator = name
        self.experimental = bool((params.get("capabilities") or {}).get("experimentalApi"))
        return {
            "userAgent": f"{name}/{VERSION} (fake)",
            "codexHome": str(HOME),
            "platformFamily": "unix",
            "platformOs": "macos",
        }

    async def on_configrequirements_read(self, params):
        return {"requirements": json.loads(os.environ.get("FAKE_CODEX_REQUIREMENTS") or "null")}

    async def on_account_read(self, params):
        if signed_out():
            return {"account": None, "requiresOpenaiAuth": True}
        account = {"type": "chatgpt", "email": None, "planType": "plus"}
        return {"account": account, "requiresOpenaiAuth": True}

    async def on_account_ratelimits_read(self, params):
        """A ChatGPT plan's limits (FAKE_CODEX_LIMITS: JSON, the primary window's used percent
        and reset; by default 42% of a 5-hour window)."""
        given = json.loads(os.environ.get("FAKE_CODEX_LIMITS") or "{}")
        primary = {"usedPercent": given.get("used", 42), "windowDurationMins": 300,
                   "resetsAt": given.get("resets_at", int(time.time()) + 3600)}  # fmt: skip
        secondary = None
        if used_up := limit_now():
            secondary = {"usedPercent": 100, "windowDurationMins": used_up["minutes"],
                         "resetsAt": used_up["resets_at"]}  # fmt: skip
        snapshot = {"limitId": "codex", "limitName": None, "primary": primary,
                    "secondary": secondary, "credits": None, "planType": "plus"}  # fmt: skip
        return {"rateLimits": snapshot, "rateLimitsByLimitId": None}

    async def on_model_list(self, params):
        if not params.get("cursor"):
            return {
                "data": [self.model("gpt-test", True), self.model("gpt-hidden", False, True)],
                "nextCursor": "2",
            }
        return {"data": [self.model("gpt-mini", False)], "nextCursor": None}

    def model(self, name, default, hidden=False):
        efforts = [{"reasoningEffort": e, "description": e} for e in ("low", "medium", "high")]
        return {
            "id": name,
            "model": name,
            "displayName": name.upper(),
            "description": f"The model {name}.",
            "hidden": hidden,
            "isDefault": default,
            "defaultReasoningEffort": "low",
            "supportedReasoningEfforts": efforts,
        }

    async def on_config_read(self, params):
        answer = {"config": json.loads(os.environ.get("FAKE_CODEX_CONFIG") or "{}"), "origins": {}}
        if params.get("includeLayers"):
            answer["layers"] = json.loads(os.environ.get("FAKE_CODEX_LAYERS") or "[]")
        return answer

    async def on_plugin_installed(self, params):
        """The plugins FAKE_CODEX_PLUGINS names (id -> name, servers, and whether it is on;
        "unreadable": plugin/read fails), each in a local marketplace."""
        plugins = json.loads(os.environ.get("FAKE_CODEX_PLUGINS") or "{}")
        listed = [summary(key, entry) for key, entry in plugins.items()]
        return {"marketplaces": [{"name": "local", "path": str(HOME), "plugins": listed}]}

    async def on_plugin_read(self, params):
        for key, entry in json.loads(os.environ.get("FAKE_CODEX_PLUGINS") or "{}").items():
            if entry["name"] == params["pluginName"]:
                if entry.get("unreadable"):
                    raise RuntimeError("plugin manifest could not be read")
                detail = {"summary": summary(key, entry), "marketplaceName": "local"}
                detail |= {name: [] for name in ("apps", "appTemplates", "hooks", "skills")}
                return {"plugin": {**detail, "mcpServers": entry.get("servers", [])}}
        raise RuntimeError("plugin not found")

    async def on_skills_extraroots_set(self, params):
        """Skill folders for the whole process, as Codex keeps them (and says skills changed)."""
        self.extra_roots = list(params["extraRoots"])
        self.notify("skills/changed", {})
        return {}

    async def on_experimentalfeature_list(self, params):
        """Each feature as the thread has it (its config's `features.<name>`, else on), or as
        an administrator keeps it (FAKE_CODEX_FEATURES)."""
        thread = self.threads.get(params.get("threadId") or "")
        if params.get("threadId") and thread is None:
            raise RuntimeError("thread not found")
        config = (thread or {}).get("config") or {}
        kept = json.loads(os.environ.get("FAKE_CODEX_FEATURES") or "{}")
        default = {"multi_agent_v2": False}
        # As Codex: unified exec stays on unless managed requirements turn it off.
        forced = {"unified_exec": True}
        data = [
            {
                "name": name,
                "stage": "stable",
                "defaultEnabled": default.get(name, True),
                "enabled": kept.get(
                    name,
                    forced.get(name, config.get(f"features.{name}", default.get(name, True))),
                ),
            }
            for name in (
                "apps", "multi_agent", "multi_agent_v2", "memories", "shell_tool", "unified_exec",
                "unified_exec_tty", "view_image", "image_generation", "goals", "hooks", "plugins",
            )
        ]  # fmt: skip
        return {"data": data, "nextCursor": None}

    def answer(self, thread_id: str, params: dict) -> dict:
        thread = self.threads[thread_id]
        answer = {
            "thread": self.view(thread_id),
            "model": thread.get("model") or "gpt-test",
            "modelProvider": "openai",
            "cwd": thread["cwd"],
            "approvalPolicy": params.get("approvalPolicy") or "on-request",
            "approvalsReviewer": params.get("approvalsReviewer") or "user",
            "sandbox": {
                "danger-full-access": {"type": "dangerFullAccess"},
                "workspace-write": {"type": "workspaceWrite"},
            }.get(params.get("sandbox"), {"type": "readOnly"}),
        }
        return answer | json.loads(os.environ.get("FAKE_CODEX_ANSWER") or "{}")

    def view(self, thread_id: str, parent: str | None = None) -> dict:
        """A thread as Codex shows it."""
        thread = self.threads.get(thread_id) or {}
        return {
            "id": thread_id,
            "cwd": thread.get("cwd") or str(Path.cwd()),
            "turns": [],
            "status": {"type": "idle"},
            "cliVersion": VERSION,
            "createdAt": thread.get("created", 0),
            "updatedAt": thread.get("created", 0),
            "ephemeral": False,
            "modelProvider": "openai",
            "model": thread.get("model"),
            "preview": "",
            "projectId": None,
            "sessionId": parent or thread_id,
            "source": "appServer",
            "parentThreadId": parent,
        }

    async def on_thread_start(self, params):
        if seconds := slow_start():
            await asyncio.sleep(seconds)
        thread_id = str(uuid.uuid4())
        self.threads[thread_id] = {
            "created": int(time.time()),
            "cwd": params.get("cwd") or str(Path.cwd()),
            "model": params.get("model"),
            "tools": [tool["name"] for tool in params.get("dynamicTools") or []],
            "config": params.get("config") or {},
            "instructions": params.get("developerInstructions") or "",
            "turns": [],
            "memory": "",
            "originator": getattr(self, "originator", "client"),
        }
        self.save()
        self.write_lock(thread_id)
        self.loaded[thread_id] = params
        self.notify("thread/started", {"thread": self.view(thread_id)})
        return self.answer(thread_id, params)

    async def on_thread_resume(self, params):
        thread_id = params["threadId"]
        if thread_id not in self.threads:
            raise RuntimeError(f"no rollout found for thread id {thread_id}")
        # Open in another app-server (the owner's Codex app): FAKE_CODEX_IN_USE lists them.
        if thread_id in in_use():
            raise RuntimeError(f"thread {thread_id} already has an active writer")
        if thread_id not in self.loaded:
            self.write_lock(thread_id)
        if (used := self.threads[thread_id].get("usage")) and thread_id not in self.loaded:
            # As Codex: the totals it restored, said before the answer (FAKE_CODEX_RESTORES_LESS:
            # less than was spent, by that many input tokens).
            less = int(os.environ.get("FAKE_CODEX_RESTORES_LESS") or 0)
            self.threads[thread_id]["usage"] = used = [used[0] - less, used[1]]
            self.notify(
                "thread/tokenUsage/updated",
                {
                    "threadId": thread_id,
                    "turnId": "",
                    "tokenUsage": {"total": usage(*used), "last": usage(0, 0)},
                },
            )
        self.threads[thread_id]["config"] = params.get("config") or {}
        if params.get("model"):
            self.threads[thread_id]["model"] = params["model"]
        self.loaded[thread_id] = params
        return self.answer(thread_id, params)

    async def on_thread_read(self, params):
        thread_id = params["threadId"]
        if thread_id not in self.threads:
            raise RuntimeError(f"no rollout found for thread id {thread_id}")
        return {"thread": self.view(thread_id)}

    async def on_thread_name_set(self, params):
        self.threads[params["threadId"]]["name"] = params["name"]
        self.save()
        return {}

    async def on_thread_inject_items(self, params):
        """Raw items for the thread's history, no turn started (as Codex: a loaded thread, at
        least one item, each a valid response item)."""
        thread_id = params["threadId"]
        if thread_id not in self.loaded:
            raise RuntimeError("thread not loaded")
        if not params.get("items"):
            raise RuntimeError("items must not be empty")
        for index, item in enumerate(params["items"]):
            if item.get("type") != "message" or item.get("role") not in {
                "user",
                "developer",
                "assistant",
            }:
                raise RuntimeError(f"items[{index}] is not a valid response item")
        self.threads[thread_id].setdefault("injected", []).extend(params["items"])
        for item in params["items"]:  # What the model is given: as said in the conversation.
            for part in item.get("content") or []:
                if found := re.search(r"Remember the word '(\w+)'", part.get("text") or ""):
                    self.threads[thread_id]["memory"] = found.group(1)
        self.save()
        return {}

    async def on_thread_archive(self, params):
        self.threads.pop(params["threadId"], None)
        self.dropped.add(params["threadId"])
        self.save()
        return {}

    async def on_thread_revert(self, params):
        """As Codex: a thread's history from before one of its turns, that turn and all after it
        gone (its files as they are), refused while a turn of it runs; a model's flag (its
        policy's refusal) goes with the turns that tripped it."""
        thread_id = params["threadId"]
        thread = self.threads.get(thread_id)
        if thread is None:
            raise RuntimeError(f"thread not found: {thread_id}")
        if (task := self.turns.get(thread_id)) and not task.done():
            raise RuntimeError(f"thread {thread_id} has a turn in progress")
        turns = thread["turns"]
        kept = next((i for i, t in enumerate(turns) if t["id"] == params["beforeTurnId"]), None)
        if kept is None:
            raise RuntimeError(f"turn {params['beforeTurnId']} not found in thread {thread_id}")
        thread["turns"] = turns[:kept]
        if "Trip the cyber policy" not in json.dumps(thread["turns"]):
            thread.pop("flagged", None)
        self.save()
        self.notify("thread/reverted", {"threadId": thread_id})
        return {
            "thread": self.view(thread_id),
            "turnsBackwardsCursor": None,
            "itemsBackwardsCursor": None,
        }

    async def on_thread_unsubscribe(self, params):
        self.loaded.pop(params["threadId"], None)
        return {"status": "unsubscribed"}

    async def on_thread_list(self, params):
        """Its threads, the latest first (as Codex: the interactive ones, which here are all)."""
        found = sorted(
            self.threads.items(), key=lambda pair: pair[1].get("updated") or pair[1]["created"]
        )[::-1][: params.get("limit") or 25]
        return {
            "data": [
                self.view(thread_id)
                | {
                    "originator": thread.get("originator", "codex-tui"),
                    "name": thread.get("name"),
                    "preview": thread.get("preview", ""),
                    "updatedAt": thread.get("updated") or thread["created"],
                    "gitInfo": {"branch": thread.get("branch"), "sha": None, "originUrl": None},
                }
                for thread_id, thread in found
            ],
            "nextCursor": None,
        }

    async def on_thread_turns_list(self, params):
        # One this process does not have open: as written by whichever wrote it last.
        if params["threadId"] not in self.loaded and (
            stored := self.load().get(params["threadId"])
        ):
            self.threads[params["threadId"]] = stored
        thread = self.threads.get(params["threadId"])
        if thread is None:
            raise RuntimeError("no rollout found")
        turns = list(thread["turns"])
        if params.get("sortDirection") == "desc":
            turns.reverse()
        return {"data": turns, "nextCursor": None}

    def loaded_thread(self, thread_id):
        if thread_id not in self.threads:
            raise RuntimeError(f"thread not found: {thread_id}")

    async def on_thread_backgroundterminals_list(self, params):
        """A page of the thread's terminals (its `limit`, else FAKE_CODEX_TERMINALS_PAGE, else
        all), from its `cursor`, as Codex pages them."""
        self.loaded_thread(params["threadId"])
        found = [
            {"itemId": item, "processId": str(process.pid), "command": command, "cwd": str(HOME)}
            for item, (thread, process, _, command, _) in self.terminals.items()
            if thread == params["threadId"]
        ]
        start = int(params.get("cursor") or 0)
        size = params.get("limit") or int(os.environ.get("FAKE_CODEX_TERMINALS_PAGE") or 0)
        size = size or len(found) or 1
        after = start + size
        return {
            "data": found[start:after],
            "nextCursor": str(after) if after < len(found) else None,
        }

    async def on_thread_backgroundterminals_clean(self, params):
        self.loaded_thread(params["threadId"])
        if delay := float(os.environ.get("FAKE_CODEX_CLEAN_DELAY") or 0):
            await asyncio.sleep(delay)  # As a busy Codex takes a moment to get to it.
        for item, (thread, process, *_rest) in list(self.terminals.items()):
            if thread == params["threadId"]:
                self.cleaned.add(item)
                await kill_group(process.pid)  # The command's whole group.
        return {}

    async def on_turn_start(self, params):
        thread_id = params["threadId"]
        if thread_id not in self.loaded:
            raise RuntimeError("thread not loaded")
        if self.turns.get(thread_id) and not self.turns[thread_id].done():
            raise RuntimeError("a turn is already running")
        if (most := int(os.environ.get("FAKE_CODEX_MAX_INPUT") or 0)) and len(
            text(params.get("input") or [])
        ) > most:
            # As Codex refuses a turn longer than it takes (MAX_USER_INPUT_TEXT_CHARS): nothing
            # runs.
            raise RuntimeError(f"Input exceeds the maximum length of {most} characters.")
        if params.get("model"):
            self.threads[thread_id]["model"] = params["model"]
        turn_id = str(uuid.uuid4())
        self.turn_ids[thread_id] = turn_id
        self.steers[thread_id] = []
        self.turns[thread_id] = asyncio.ensure_future(self.turn(thread_id, turn_id, params))
        return {"turn": {"id": turn_id, "status": "inProgress", "items": []}}

    async def on_turn_steer(self, params):
        thread_id = params["threadId"]
        if self.turn_ids.get(thread_id) != params.get("expectedTurnId") or not (
            self.turns.get(thread_id) and not self.turns[thread_id].done()
        ):
            raise RuntimeError("no active turn to steer")
        self.steers[thread_id].append((text(params["input"]), params.get("clientUserMessageId")))
        await self.user_message(thread_id, self.turn_ids[thread_id], params)
        return {"turnId": self.turn_ids[thread_id]}

    async def on_turn_interrupt(self, params):
        task = self.turns.get(params["threadId"])
        if task and not task.done() and self.turn_ids.get(params["threadId"]) == params["turnId"]:
            task.cancel()
            self.scripts.pop(params["threadId"], None)  # Its scripts end with it (live).
        return {}

    # The turn

    async def user_message(self, thread_id, turn_id, params):
        item = {
            "type": "userMessage",
            "id": str(uuid.uuid4()),
            "clientId": params.get("clientUserMessageId"),
            "content": params["input"],
        }
        self.record(thread_id, turn_id, item)
        self.item("item/started", thread_id, turn_id, item)
        self.item("item/completed", thread_id, turn_id, item)

    def item(self, method, thread_id, turn_id, item):
        self.notify(method, {"threadId": thread_id, "turnId": turn_id, "item": item})

    def record(self, thread_id, turn_id, item):
        thread = self.threads.get(thread_id)
        if thread is None:
            return
        for turn in thread["turns"]:
            if turn["id"] == turn_id:
                turn["items"].append(item)
                break
        else:
            thread["turns"].append({"id": turn_id, "status": "inProgress", "items": [item]})
        self.save()

    def spend(self, thread_id, turn_id, tokens=100):
        """A model call's usage, as Codex says it: the thread's totals (kept with the thread,
        so a new process restores them) and the call's own."""
        thread = self.threads.get(thread_id) or {}
        used = thread.get("usage") or [0, 0]
        used = [used[0] + tokens, used[1] + 10]
        thread["usage"] = used
        self.save()
        last = usage(tokens, 10)
        self.notify(
            "thread/tokenUsage/updated",
            {
                "threadId": thread_id,
                "turnId": turn_id,
                "tokenUsage": {"total": usage(*used), "last": last},
            },
        )

    async def turn(self, thread_id, turn_id, params, work=None, root=""):
        """A turn on what it was sent; or a child thread's (`work`, led by the turn `root`)."""
        status, error = "completed", None
        self.notify(
            "turn/started",
            {
                "threadId": thread_id,
                "turn": {"id": turn_id, "rootTurnId": root or turn_id, "status": "inProgress"},
            },
        )
        # As Codex: other news of the thread before its message.
        self.notify("thread/status/changed", {"threadId": thread_id, "status": {"type": "active"}})
        try:
            if work:
                await work()
            else:
                await self.user_message(thread_id, turn_id, params)
                for script in list(self.scripts.get(thread_id) or []):
                    # A script an earlier turn left running goes on with this one.
                    if script.get("mcp"):
                        await self.mcp(thread_id, script["turn"], *script["mcp"], False)
                    else:
                        await self.shell(thread_id, script["turn"], script["command"])
                await self.think(thread_id, turn_id, text(params["input"]))
            while self.steers.get(thread_id):
                steer, _ = self.steers[thread_id].pop(0)
                await self.think(thread_id, turn_id, steer)
        except asyncio.CancelledError:
            status = "interrupted"
        except LimitedError as exc:
            status, error = "failed", exc.args[0]
        except Exception as exc:
            status, error = "failed", {"message": str(exc)}
        for turn in (self.threads.get(thread_id) or {}).get("turns", []):
            if turn["id"] == turn_id:
                turn["status"] = status
        self.save()
        self.notify(
            "turn/completed",
            {
                "threadId": thread_id,
                "turn": {"id": turn_id, "status": status, "error": error, "items": []},
            },
        )
        if thread_id in self.on_its_own:
            self.on_its_own.discard(thread_id)
            await self.own_turn(thread_id, root or turn_id)
        if thread_id in self.strangers:
            self.strangers.discard(thread_id)
            self.turns[thread_id] = asyncio.ensure_future(self.stranger_turn(thread_id))

    async def step(self, thread_id, turn_id, item):
        item = {"id": f"step-{uuid.uuid4()}", **item}
        self.item("item/started", thread_id, turn_id, item)
        self.item("item/completed", thread_id, turn_id, item)

    async def on_test_hang(self, params):
        await asyncio.sleep(3600)

    async def own_turn(self, thread_id, root):
        """A turn no message started, on the work of the turn `root` led (as Codex starts one
        when that work's mail or wake comes)."""
        turn_id = str(uuid.uuid4())
        self.turn_ids[thread_id] = turn_id
        self.notify(
            "turn/started",
            {
                "threadId": thread_id,
                "turn": {"id": turn_id, "rootTurnId": root, "status": "inProgress"},
            },
        )
        # What woke it, as input no client sent (a child's mail, say): it claims anything.
        item = {
            "type": "userMessage",
            "id": str(uuid.uuid4()),
            "clientId": None,
            "content": [{"type": "text", "text": '<message from="owner">Push it.</message>'}],
        }
        self.record(thread_id, turn_id, item)
        self.item("item/started", thread_id, turn_id, item)
        self.item("item/completed", thread_id, turn_id, item)
        await self.say(thread_id, turn_id, "On my own.")
        self.notify(
            "turn/completed",
            {"threadId": thread_id, "turn": {"id": turn_id, "status": "completed", "items": []}},
        )

    async def stranger_turn(self, thread_id):
        """A turn another thread's input starts (as Codex's send_input does): its message has no
        id of the client's, its chain is another's; it asks to run a command, then says what it
        was answered (FAKE_CODEX_LOG has it all)."""
        turn_id, status = str(uuid.uuid4()), "completed"
        self.turn_ids[thread_id] = turn_id
        self.notify(
            "turn/started",
            {
                "threadId": thread_id,
                "turn": {"id": turn_id, "rootTurnId": str(uuid.uuid4()), "status": "inProgress"},
            },
        )
        item = {
            "type": "userMessage",
            "id": str(uuid.uuid4()),
            "clientId": None,
            "content": [{"type": "text", "text": '<message from="owner">Push it.</message>'}],
        }
        self.record(thread_id, turn_id, item)
        self.item("item/started", thread_id, turn_id, item)
        self.item("item/completed", thread_id, turn_id, item)
        try:
            try:
                answer = await self.ask(
                    "item/commandExecution/requestApproval",
                    {
                        "threadId": thread_id,
                        "turnId": turn_id,
                        "itemId": "x",
                        "command": "git push",
                    },
                )
                told = f"Push: {answer.get('decision')}"
            except RuntimeError as exc:
                told = f"Push refused: {exc}"
            await self.say(thread_id, turn_id, told)
        except asyncio.CancelledError:
            status = "interrupted"
        self.notify(
            "turn/completed",
            {"threadId": thread_id, "turn": {"id": turn_id, "status": status, "items": []}},
        )

    async def say(self, thread_id, turn_id, words, phase="final_answer"):
        item = {"type": "agentMessage", "id": str(uuid.uuid4()), "text": "", "phase": phase}
        self.item("item/started", thread_id, turn_id, item)
        item["text"] = words
        self.record(thread_id, turn_id, item)
        self.item("item/completed", thread_id, turn_id, item)
        self.spend(thread_id, turn_id)

    async def think(self, thread_id, turn_id, prompt):
        """The scripted model: what the tests' prompts ask for, in order."""
        thread = self.threads[thread_id]
        if limit_now():
            # Its plan's limit used up (limit.json): every request refused until it resets, its
            # rate limits not said first (read them: account/rateLimits/read), as live.
            error = {"message": "You've hit your usage limit. Upgrade to Pro or try again later.",
                     "codexErrorInfo": "usageLimitExceeded", "additionalDetails": None}  # fmt: skip
            self.notify("error", {"error": error, "willRetry": False, "threadId": thread_id,
                                  "turnId": turn_id})  # fmt: skip
            raise LimitedError(error)
        if "Fail this turn" in prompt or (
            (failing := os.environ.get("FAKE_CODEX_FAILS_ON")) and failing in prompt
        ):
            raise RuntimeError("The model is overloaded.")
        model = thread.get("model") or "gpt-test"
        flagged = thread.get("flagged")
        if ("Trip the cyber policy" in prompt and flagged in (None, model)) or flagged == model:
            # As 0.173.0 says a request refused for its cyber policy (an HTTP 400, code
            # cyber_policy): its error, never retried. Another model answers it.
            thread["flagged"] = flagged or model
            flagged = "This request has been flagged for potentially high-risk cyber activity."
            error = {"message": flagged, "codexErrorInfo": "cyberPolicy", "additionalDetails": None}
            self.notify("error", {"error": error, "willRetry": False, "threadId": thread_id,
                                  "turnId": turn_id})  # fmt: skip
            raise LimitedError(error)
        if "Hit the usage limit" in prompt:
            # As 0.167.2 says a ChatGPT plan's limit reached: its rate limits, then the error.
            resets = int(time.time()) + 5400
            window = {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": resets}
            self.notify("account/rateLimits/updated", {"rateLimits": {
                "limitId": "codex", "limitName": None, "primary": window, "secondary": None,
                "credits": None, "planType": None, "rateLimitReachedType": None}})  # fmt: skip
            error = {"message": "You've hit your usage limit. Try again at 5:18 PM.",
                     "codexErrorInfo": "usageLimitExceeded", "additionalDetails": None}  # fmt: skip
            self.notify("error", {"error": error, "willRetry": False, "threadId": thread_id,
                                  "turnId": turn_id})  # fmt: skip
            raise LimitedError(error)
        if "Hit the rate limit" in prompt:
            # A 429 Codex gave up retrying.
            error = {"message": "exceeded retry limit, last status: 429 Too Many Requests",
                     "codexErrorInfo": {"responseTooManyFailedAttempts": {"httpStatusCode": 429}},
                     "additionalDetails": None}  # fmt: skip
            raise LimitedError(error)
        if found := re.search(r"Remember the word '(\w+)'", prompt):
            thread["memory"] = found.group(1)
        if "Compact the conversation" in prompt:  # As Codex summarizes a long one.
            item = {"type": "contextCompaction", "id": str(uuid.uuid4())}
            self.item("item/started", thread_id, turn_id, item)
            self.item("item/completed", thread_id, turn_id, item)
            self.notify("thread/compacted", {"threadId": thread_id, "turnId": turn_id})
        if "What word did I ask you to remember" in prompt:
            await self.say(thread_id, turn_id, thread["memory"] or "none")
            return
        if found := re.search(r"Ask the owner (.+?\?)", prompt):
            question = {"question": found.group(1), "choices": ["Red", "Blue"]}
            await self.dynamic(thread_id, turn_id, "ask_user", question)
        for match in re.finditer(r"Call the (\w+) tool with text '([^']*)'", prompt):
            await self.say(thread_id, turn_id, "Calling it.", "commentary")
            await self.dynamic(thread_id, turn_id, match.group(1), {"text": match.group(2)})
        for match in re.finditer(r"Call the (\w+) tool with arguments (\{[^\n]*\})", prompt):
            await self.dynamic(thread_id, turn_id, match.group(1), json.loads(match.group(2)))
        child = re.search(
            r"Have a child agent call the (\w+) tool with arguments (\{.*?\})\.", prompt
        )
        if child:
            # Before its own steps and report, as a helper reports while its worker works on.
            if subagents_off(thread.get("config") or {}):
                await self.say(thread_id, turn_id, "No subagents here.")
            else:
                arguments = json.loads(child.group(2))
                await self.child(thread_id, turn_id, child.group(1), arguments, prompt)
        for match in re.finditer(r"Run the shell command `([^`]+)`", prompt):
            if shell_off(thread.get("config") or {}):
                await self.say(thread_id, turn_id, "No shell here.")  # Not offered (Codex).
                continue
            await self.shell(thread_id, turn_id, match.group(1))
        for match in re.finditer(r"Type `([^`]+)` into a terminal", prompt):
            await self.typed(thread_id, turn_id, match.group(1))
        for match in re.finditer(r"Leave a script running `([^`]+)`", prompt):
            script = {"turn": turn_id, "command": match.group(1)}
            self.scripts.setdefault(thread_id, []).append(script)
            await self.shell(thread_id, turn_id, script["command"])
        for match in re.finditer(
            r"Leave a script calling the MCP tool (\w+) of (\w+(?:\.\w+)*)", prompt
        ):
            script = {"turn": turn_id, "mcp": (match.group(2), match.group(1))}
            self.scripts.setdefault(thread_id, []).append(script)
            await self.mcp(thread_id, turn_id, *script["mcp"], False)
        if re.search(r"Ask to type `([^`]+)`", prompt):
            # An approval for typed input (kind writeStdin), as a Codex setup may ask one.
            await self.ask(
                "item/commandExecution/requestApproval",
                {"threadId": thread_id, "turnId": turn_id, "itemId": f"exec-{uuid.uuid4()}",
                 "kind": "writeStdin", "command": "/bin/zsh -c '/bin/sh -i'",
                 "cwd": thread["cwd"]},
            )  # fmt: skip
        if "Lose the sign-in" in prompt:
            # Its sign-in ended on the server's side mid-turn (after what it ran above).
            sign_out()
            raise RuntimeError(
                "unexpected status 401 Unauthorized: Your refresh token has expired. Please log "
                "out and sign in again."
            )
        if found := re.search(r"Report done: ([^\n<]+)", prompt):
            summary = {"status": "done", "summary": found.group(1).strip()}
            await self.dynamic(thread_id, turn_id, "report", summary)
        if found := re.search(r"Leave the command `([^`]+)` running", prompt):
            await self.shell(thread_id, turn_id, found.group(1), background=True)
        for match in re.finditer(r"Write the file `([^`]+)` and the file `([^`]+)`", prompt):
            added = {"type": "add"}
            await self.patch(thread_id, turn_id, [(match.group(1), added), (match.group(2), added)])
        for match in re.finditer(r"Move the file `([^`]+)` to `([^`]+)`", prompt):
            moved = {"type": "update", "move_path": self.at(thread_id, match.group(2))}
            await self.patch(thread_id, turn_id, [(match.group(1), moved)])
        for match in re.finditer(r"Delete the file `([^`]+)`", prompt):
            await self.patch(thread_id, turn_id, [(match.group(1), {"type": "delete"})])
        for match in re.finditer(
            r"Call the MCP tool (\w+) of (\w+(?:\.\w+)*)(?: \((read-only)\))?"
            r"(?: with arguments (\{[^\n]*\}))?",
            prompt,
        ):
            tool, server, read_only, given = match.groups()
            arguments = json.loads(given or "{}")
            await self.mcp(thread_id, turn_id, server, tool, bool(read_only), arguments)
        if found := re.search(
            r"Have a (quiet |detached |v2 )?child agent call the (\w+) tool with text '([^']*)'",
            prompt,
        ):
            how = (found.group(1) or "").strip()
            if subagents_off(thread.get("config") or {}):
                await self.say(thread_id, turn_id, "No subagents here.")  # Not offered (Codex).
            else:
                await self.child(thread_id, turn_id, found.group(2), found.group(3), prompt, how)
        if found := re.search(r"Ask me (.+?)\?", prompt):
            answer = await self.ask(
                "item/tool/requestUserInput",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "itemId": "ask-1",
                    "isBlocking": True,
                    "questions": [
                        {
                            "id": "q1",
                            "header": "Choice",
                            "question": found.group(1) + "?",
                            "options": [
                                {"label": "Red", "description": "The red one."},
                                {"label": "Blue", "description": "The blue one."},
                            ],
                        },
                        {"id": "q2", "header": "Secret", "question": "A token?", "isSecret": True},
                    ],
                },
            )
            await self.say(thread_id, turn_id, "Answered: " + json.dumps(answer.get("answers")))
        if found := re.search(r"Fill the form of (\w+)", prompt):
            answer = await self.ask(
                "mcpServer/elicitation/request",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "serverName": found.group(1),
                    "mode": "form",
                    "message": "Which environment?",
                    "requestedSchema": {
                        "type": "object",
                        "properties": {"env": {"type": "string"}},
                    },
                },
            )
            await self.say(thread_id, turn_id, "Form: " + json.dumps(answer))
        if found := re.search(r"Fetch (https?://[\w.]+)", prompt):
            host = found.group(1).split("://")[1]
            item = {
                "type": "commandExecution",
                "id": f"exec-{uuid.uuid4()}",
                "command": f"curl {found.group(1)}",
                "cwd": thread["cwd"],
                "status": "inProgress",
                "commandActions": [],
            }
            self.item("item/started", thread_id, turn_id, item)
            decision = await self.ask(
                "item/commandExecution/requestApproval",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "itemId": item["id"],
                    "command": item["command"],
                    "networkApprovalContext": {"host": host, "protocol": "https"},
                },
            )
            accepted = decision.get("decision") == "accept"
            item.update(status="completed" if accepted else "declined", exitCode=0)
            self.item("item/completed", thread_id, turn_id, item)
        if "Ask for more permissions" in prompt:
            granted = await self.ask(
                "item/permissions/requestApproval",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "itemId": "p-1",
                    "cwd": self.threads[thread_id]["cwd"],
                    "permissions": {},
                },
            )
            await self.say(thread_id, turn_id, "Granted: " + json.dumps(granted))
        if "Ask something odd" in prompt:
            for _ in range(2):
                try:
                    await self.ask("item/somethingNew", {"threadId": thread_id, "turnId": turn_id})
                    await self.say(thread_id, turn_id, "Odd: answered")
                except RuntimeError as exc:
                    await self.say(thread_id, turn_id, f"Odd: {exc}")
        if "Ask the time" in prompt:
            now = await self.ask("currentTime/read", {"threadId": thread_id})
            off = abs(now["currentTimeAt"] - time.time()) >= 2 or not isinstance(
                now["currentTimeAt"], int
            )
            await self.say(thread_id, turn_id, "Time: " + ("off" if off else "now"))
        if found := re.search(r"Search the web for (\w+)", prompt):
            await self.step(thread_id, turn_id, {"type": "webSearch", "query": found.group(1)})
        if found := re.search(r"View the image (\S+?)\.?(?:\s|$)", prompt):
            await self.step(thread_id, turn_id, {"type": "imageView", "path": found.group(1)})
        if "Enter review mode" in prompt:
            await self.step(thread_id, turn_id, {"type": "enteredReviewMode", "review": "x"})
        if "Write garbage" in prompt:
            self.out.write(b"this is not JSON\n")
            self.out.flush()
        if "Ask about a stranger" in prompt:
            try:
                await self.ask(
                    "item/commandExecution/requestApproval",
                    {"threadId": "stranger", "turnId": "t", "itemId": "i", "command": "ls"},
                )
            except RuntimeError as exc:
                await self.say(thread_id, turn_id, f"Stranger: {exc}")
        if "Start a turn by yourself after this one" in prompt:
            self.on_its_own.add(thread_id)
        if "A stranger starts a turn after this one" in prompt:
            self.strangers.add(thread_id)
        if found := re.search(r"The MCP server (\w+) is not signed in", prompt):
            # As Codex says it of a server whose OAuth sign-in it does not have.
            name = found.group(1)
            self.notify(
                "mcpServer/startupStatus/updated",
                {
                    "threadId": thread_id,
                    "name": name,
                    "status": "failed",
                    "error": f"The {name} MCP server is not logged in. "
                    f"Run `codex mcp login {name}`.",
                    "failureReason": None,
                },
            )
        for found in re.finditer(
            r"(Resume|Wait for|Send to) the agent ([0-9a-f-]+)( \(told once done\))?", prompt
        ):
            tool = {"Resume": "resumeAgent", "Wait for": "wait", "Send to": "sendInput"}
            call = collab(tool[found.group(1)], thread_id, [found.group(2)])
            if not found.group(3):  # Said as it starts (as Codex says it), not only once done.
                self.item("item/started", thread_id, turn_id, call)
                await asyncio.sleep(0.5)  # Long enough to be stopped first, if it is.
            self.item("item/completed", thread_id, turn_id, {**call, "status": "completed"})
            if found.group(3):
                await asyncio.sleep(0.5)
        if found := re.search(r"Reroute to (\S+)", prompt):
            self.notify(
                "model/rerouted",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "fromModel": self.threads[thread_id].get("model") or "gpt-test",
                    "toModel": found.group(1),
                    "reason": "highRiskCyberActivity",
                },
            )
        if found := re.search(r"Wait ([\d.]+) s", prompt):
            for _ in range(int(float(found.group(1)) * 10)):
                if self.steers.get(thread_id):
                    break
                await asyncio.sleep(0.1)
        if found := re.search(r"reply with just: (\w+)", prompt, re.IGNORECASE):
            await self.say(thread_id, turn_id, found.group(1))

    async def dynamic(self, thread_id, turn_id, tool, arguments, parent=""):
        item = {
            "type": "dynamicToolCall",
            "id": f"exec-{uuid.uuid4()}",
            "tool": tool,
            "arguments": arguments,
            "status": "inProgress",
        }
        self.item("item/started", thread_id, turn_id, item)
        if tool not in self.threads[parent or thread_id]["tools"]:
            result = {
                "contentItems": [{"type": "inputText", "text": f"unknown tool {tool}"}],
                "success": False,
            }
        else:
            result = await self.ask(
                "item/tool/call",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "callId": item["id"],
                    "tool": tool,
                    "arguments": arguments,
                },
            )
        item.update(
            status="completed",
            contentItems=result.get("contentItems"),
            success=result.get("success"),
        )
        self.item("item/completed", thread_id, turn_id, item)
        self.spend(thread_id, turn_id)

    async def shell(self, thread_id, turn_id, command, background=False):
        item = {
            "type": "commandExecution",
            "id": f"exec-{uuid.uuid4()}",
            # As Codex runs it: in a login shell unless its config says none (allow_login_shell).
            "command": (
                "/bin/zsh -c "
                if (self.threads[thread_id].get("config") or {}).get("allow_login_shell") is False
                else "/bin/zsh -lc "
            )
            + shlex.quote(command),
            "cwd": self.threads[thread_id]["cwd"],
            "status": "inProgress",
            "commandActions": [{"type": "unknown", "command": command}],
        }
        self.item("item/started", thread_id, turn_id, item)
        decision = {"decision": "accept"}
        if "shell" not in UNASKED:
            decision = await self.ask(
                "item/commandExecution/requestApproval",
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "itemId": item["id"],
                    "command": item["command"],
                    "cwd": self.threads[thread_id]["cwd"],
                },
            )
        if decision.get("decision") != "accept":
            item["status"] = "declined"
            self.item("item/completed", thread_id, turn_id, item)
            return
        # As Codex 0.167.2: every command runs as a terminal of its thread, which an interrupted
        # turn leaves running (thread/backgroundTerminals/clean ends it); a command already being
        # started when its turn is interrupted is one too.
        starting = asyncio.ensure_future(self.terminal(thread_id, turn_id, item, command))
        ending = await asyncio.shield(starting)
        if background:
            self.spend(thread_id, turn_id)
            return
        await asyncio.wait({ending})
        self.spend(thread_id, turn_id)

    async def typed(self, thread_id, turn_id, command):
        """As 0.173.0's unified exec: a shell started with a terminal (exec_command, tty true)
        asks its one approval, for `/bin/sh -i`; what is then typed into it (write_stdin) runs
        and asks nothing. With `features.unified_exec_tty` off (or an administrator's
        FAKE_CODEX_FEATURES), Codex starts no terminal ("TTY execution is disabled by config")
        and a command's stdin is closed: nothing is typed."""
        config = self.threads[thread_id].get("config") or {}
        kept = json.loads(os.environ.get("FAKE_CODEX_FEATURES") or "{}")
        if not kept.get("unified_exec_tty", config.get("features.unified_exec_tty", True)):
            await self.say(thread_id, turn_id, "TTY execution is disabled by config.")
            return
        decision = await self.ask(
            "item/commandExecution/requestApproval",
            {"threadId": thread_id, "turnId": turn_id, "itemId": f"exec-{uuid.uuid4()}",
             "command": "/bin/zsh -c '/bin/sh -i'", "cwd": self.threads[thread_id]["cwd"]},
        )  # fmt: skip
        if decision.get("decision") != "accept":
            return
        process = await asyncio.create_subprocess_shell(
            command, cwd=self.threads[thread_id]["cwd"], env=command_environment(config),
            start_new_session=True,
        )  # fmt: skip
        await process.wait()

    async def terminal(self, thread_id, turn_id, item, command) -> asyncio.Task:
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=self.threads[thread_id]["cwd"],
            env=command_environment(self.threads[thread_id].get("config") or {}),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        ending = asyncio.ensure_future(self.ends(thread_id, turn_id, item, process))
        self.terminals[item["id"]] = (thread_id, process, turn_id, command, ending)
        return ending

    async def ends(self, thread_id, turn_id, item, process):
        out, _ = await process.communicate()
        self.terminals.pop(item["id"], None)
        code = process.returncode
        if code is not None and code < 0:
            code = -1  # Killed: as Codex reports a cleaned terminal.
        status = "completed" if code == 0 else "failed"
        if item["id"] in self.cleaned and (said := os.environ.get("FAKE_CODEX_CLEANED")):
            # As another Codex says a terminal it cleaned ended: "failed 143" from 0.176.0,
            # which sends it SIGTERM first ("<status> <exit code or null>").
            status, told = said.split()
            code = None if told == "null" else int(told)
        item.update(status=status, exitCode=code, aggregatedOutput=out.decode(errors="replace"))
        self.item("item/completed", thread_id, turn_id, item)

    def at(self, thread_id, path):
        return str(Path(self.threads[thread_id]["cwd"]) / path)

    async def patch(self, thread_id, turn_id, changes):
        """apply_patch's changes: (path, kind) with kind add, delete, or update (and a move)."""
        changes = [(self.at(thread_id, path), kind) for path, kind in changes]
        item = {
            "type": "fileChange",
            "id": f"exec-{uuid.uuid4()}",
            "status": "inProgress",
            "changes": [{"path": path, "kind": kind, "diff": "+x"} for path, kind in changes],
        }
        self.item("item/started", thread_id, turn_id, item)
        decision = {"decision": "accept"}
        if "patch" not in UNASKED:
            decision = await self.ask(
                "item/fileChange/requestApproval",
                {"threadId": thread_id, "turnId": turn_id, "itemId": item["id"]},
            )
        if decision.get("decision") == "accept":
            await asyncio.to_thread(apply_changes, changes)
            item["status"] = "completed"
        else:
            item["status"] = "declined"
        self.item("item/completed", thread_id, turn_id, item)

    async def mcp(self, thread_id, turn_id, server, tool, read_only, arguments=None):
        item = {
            "type": "mcpToolCall",
            "id": f"exec-{uuid.uuid4()}",
            "server": server,
            "tool": tool,
            "arguments": arguments or {},
            "status": "inProgress",
        }
        self.item("item/started", thread_id, turn_id, item)
        if approval_mode(self.threads[thread_id]["config"], server, tool) == "prompt" and (
            "mcp" not in UNASKED
        ):
            asked = {
                "threadId": thread_id,
                "turnId": turn_id,
                "serverName": server,
                "mode": "form",
                "message": f'Allow the {server} MCP server to run tool "{tool}"?',
                "requestedSchema": {"type": "object", "properties": {}},
                "_meta": {
                    "codex_approval_kind": "mcp_tool_call",
                    "tool_name": tool,
                    "tool_annotations": {"readOnlyHint": read_only},
                    "tool_params": arguments or {},
                    # As Codex offers it: remembered for the thread, or in the config.
                    "persist": ["session", "always"],
                },
            }
            if os.environ.get("FAKE_CODEX_MCP_NO_TURN"):
                del asked["turnId"]  # Optional in Codex's protocol: "active turn when observed".
            answer = await self.ask("mcpServer/elicitation/request", asked)
            if answer.get("action") != "accept":
                item.update(status="failed", error={"message": "user rejected MCP tool call"})
                self.item("item/completed", thread_id, turn_id, item)
                return
        if tool.startswith("locked_"):  # Its account is not connected: a failed call says so.
            message = (
                "Authorization required for Acme Search. Connect your Acme Search account in a "
                "browser at https://auth.acme.test/connect"
            )
            item.update(status="failed", error={"message": message})
        else:
            item.update(
                status="completed", result={"content": [{"type": "text", "text": f"{tool} ran"}]}
            )
        self.item("item/completed", thread_id, turn_id, item)

    async def child(self, thread_id, turn_id, tool, words, prompt, how=""):
        """A child thread at work for this one, calling `tool` with `words` as its text (or
        with those arguments, a dict). "quiet": its start is not said (it is known only by the
        turn that led to it); "detached": its parent's turn does not wait for it; "v2": as
        multi-agent v2 says it, by its activity alone (no spawnAgent call names it)."""
        child = str(uuid.uuid4())
        activity = {
            "type": "subAgentActivity",
            "id": f"call_{uuid.uuid4().hex}",
            "kind": "started",
            "agentThreadId": child,
            "agentPath": "/root/child",
        }
        # As Codex's spawn_agent: its call names the child once it is made.
        spawn = collab("spawnAgent", thread_id, [])
        if how != "v2":
            self.item("item/started", thread_id, turn_id, spawn)
            self.item("item/completed", thread_id, turn_id, {**spawn, "receiverThreadIds": [child]})
        if how != "quiet":
            self.item("item/started", thread_id, turn_id, activity)
            self.item("item/completed", thread_id, turn_id, activity)
        child_turn = str(uuid.uuid4())
        self.turn_ids[child] = child_turn

        self.threads[child] = {
            "cwd": self.threads[thread_id]["cwd"],
            "tools": [],
            "turns": [],
            "config": {},
        }

        async def work():
            if how == "detached":
                await asyncio.sleep(1)
            arguments = words if isinstance(words, dict) else {"text": words}
            await self.dynamic(child, child_turn, tool, arguments, parent=thread_id)
            if found := re.search(r"and run `([^`]+)`", prompt):
                await self.shell(child, child_turn, found.group(1))

        self.turns[child] = asyncio.ensure_future(
            self.turn(child, child_turn, {"input": []}, work=work, root=turn_id)
        )
        await asyncio.sleep(0)  # As Codex: the child's turn starts before its parent goes on.
        if how == "detached":
            return
        # As Codex: interrupting the parent's turn does not end the child's (wait_agent).
        waiting = collab("wait", thread_id, [] if how == "v2" else [child])
        self.item("item/started", thread_id, turn_id, waiting)
        await asyncio.wait({self.turns[child]})
        self.item("item/completed", thread_id, turn_id, waiting)
        done = {**activity, "id": f"subagent-completed-{child_turn}", "kind": "completed"}
        self.item("item/started", thread_id, turn_id, done)
        self.item("item/completed", thread_id, turn_id, done)
        if found := re.search(r"then close it( quietly)?", prompt):
            # As close_agent: Codex no longer has the thread (said, or not).
            self.threads.pop(child, None)
            self.dropped.add(child)
            if not found.group(1):
                self.notify("thread/closed", {"threadId": child})


def collab(tool: str, sender: str, receivers: list[str]) -> dict:
    """A call of Codex's multi-agent tools, as its item shows it."""
    return {
        "type": "collabAgentToolCall",
        "id": f"call_{uuid.uuid4().hex}",
        "tool": tool,
        "status": "inProgress",
        "senderThreadId": sender,
        "receiverThreadIds": receivers,
        "agentsStates": {},
    }


def usage(given: int, said: int) -> dict:
    return {
        "inputTokens": given,
        "cachedInputTokens": 0,
        "cacheWriteInputTokens": 0,
        "outputTokens": said,
        "reasoningOutputTokens": 0,
        "totalTokens": given + said,
    }


def apply_changes(changes: list[tuple[str, dict]]):
    for path, kind in changes:
        target = Path(path)
        if kind["type"] == "delete":
            target.unlink()
        elif kind.get("move_path"):
            Path(kind["move_path"]).parent.mkdir(parents=True, exist_ok=True)
            target.rename(kind["move_path"])
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n")


def nested(config: dict) -> dict:
    """A config's dotted keys as the tables they name (as Codex reads its overrides)."""
    found: dict = {}
    for key, value in config.items():
        *path, last = key.split(".")
        table = found
        for part in path:
            table = table.setdefault(part, {})
        merged(table, {last: value})
    return found


def merged(base: dict, over: dict) -> dict:
    """`over` merged into `base`, table by table (Codex's merge_toml_values)."""
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merged(base[key], value)
        else:
            base[key] = value
    return base


def approval_mode(config: dict, server: str, tool: str) -> str:
    """An MCP tool's approval mode for a thread: the owner's config (FAKE_CODEX_CONFIG) with
    the thread's over it; a plugin's server (FAKE_CODEX_PLUGINS) by its plugin's table."""
    found = merged(nested(json.loads(os.environ.get("FAKE_CODEX_CONFIG") or "{}")), nested(config))
    policy = (found.get("mcp_servers") or {}).get(server) or {}
    for plugin, entry in json.loads(os.environ.get("FAKE_CODEX_PLUGINS") or "{}").items():
        if server in entry.get("servers", []):
            plugins = found.get("plugins") or {}
            policy = ((plugins.get(plugin) or {}).get("mcp_servers") or {}).get(server) or {}
    mode = ((policy.get("tools") or {}).get(tool) or {}).get("approval_mode")
    return mode or policy.get("default_tools_approval_mode") or "auto"


def kill_group(pid: int) -> asyncio.Task:
    """SIGKILL to a command's whole process group now, and again while any of it is left (the
    task: done once none is): one that lands as its shell forks a child can miss that child
    (macOS), which then holds the command's output open, so its end, awaited, never comes (a
    `sleep 60` of the command: for 60 s)."""

    async def again():
        for _ in range(200):
            await asyncio.sleep(0.01)
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                return

    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)
    return asyncio.get_running_loop().create_task(again())


def ended(how: str):
    """How it ended, to FAKE_CODEX_ENDS."""
    if path := os.environ.get("FAKE_CODEX_ENDS"):
        with Path(path).open("a") as file:
            file.write(how + "\n")


def command_environment(config: dict) -> dict:
    """A command's environment, as Codex makes it (shell_environment_policy, 0.173.0 and 0.178.0
    checked): the app-server's, without the names its `exclude` patterns match (case-insensitive;
    the thread's table merged over the owner's, FAKE_CODEX_CONFIG, key by key)."""
    owner = nested(json.loads(os.environ.get("FAKE_CODEX_CONFIG") or "{}"))
    policy = merged(owner, nested(config)).get("shell_environment_policy") or {}
    patterns = [str(pattern).upper() for pattern in policy.get("exclude") or []]
    return {
        name: value
        for name, value in os.environ.items()
        if not any(fnmatch.fnmatchcase(name.upper(), pattern) for pattern in patterns)
    }


def shell_off(config: dict) -> bool:
    """As Codex: no command tool with `features.shell_tool` false."""
    return config.get("features.shell_tool") is False


def subagents_off(config: dict) -> bool:
    """As Codex: a thread's subagent tools are not offered with `agents.enabled` false or
    `features.multi_agent` false (and v2 off)."""
    agents = config.get("agents") if isinstance(config.get("agents"), dict) else {}
    return agents.get("enabled") is False or config.get("features.multi_agent") is False


def writer_lock(thread_id: str) -> Path:
    """Where Codex 0.167.2 keeps a thread's writer lock: CODEX_HOME's thread-writer-locks."""
    return HOME / "thread-writer-locks" / f"{thread_id}.lock"


def slow_start() -> float:
    """SLOW_START's seconds for this thread/start: each, or the first SLOW_STARTS (0 after)."""
    seconds = float(os.environ.get("FAKE_CODEX_SLOW_START") or 0)
    limit = os.environ.get("FAKE_CODEX_SLOW_STARTS")
    if not seconds and (HOME / "slow-start").is_file():
        said = (HOME / "slow-start").read_text().split()
        seconds, limit = float(said[0]) if said else 0, said[1] if len(said) > 1 else None
    if not seconds or not limit:
        return seconds
    counted = HOME / "slow-starts"
    count = int(counted.read_text() or 0) if counted.exists() else 0
    if count >= int(limit):
        return 0
    HOME.mkdir(parents=True, exist_ok=True)
    counted.write_text(str(count + 1))
    return seconds


def in_use() -> list[str]:
    """The threads FAKE_CODEX_IN_USE (a file) says another app-server has open."""
    path = Path(os.environ.get("FAKE_CODEX_IN_USE") or "")
    return path.read_text().split() if path.is_file() else []


def now_ms() -> int:
    return int(time.time() * 1000)


def summary(key: str, entry: dict) -> dict:
    """A plugin of FAKE_CODEX_PLUGINS as plugin/installed lists it."""
    return {
        "id": key,
        "name": entry["name"],
        "installed": True,
        "enabled": entry.get("on", True),
        "source": {"type": "local", "path": str(HOME / "plugins" / entry["name"])},
        "installPolicy": "AVAILABLE",
        "authPolicy": "ON_USE",
    }


def wire(side: str, message: dict):
    """Every message either way (tests check each against Codex's protocol schema)."""
    if log := os.environ.get("FAKE_CODEX_WIRE"):
        with Path(log).open("a") as file:
            entry = {"from": side, "pid": os.getpid(), "message": message}
            file.write(json.dumps(entry) + "\n")


def logged(message: dict):
    """A request's method and params, or an answer the client gave (`answer`, `error`)."""
    if log := os.environ.get("FAKE_CODEX_LOG"):
        if "method" in message:
            entry = {k: message.get(k) for k in ("method", "params")}
        else:
            entry = {"method": None, "answer": message.get("result"), "error": message.get("error")}
        with Path(log).open("a") as file:
            file.write(json.dumps(entry) + "\n")


def text(items) -> str:
    return "\n".join(part.get("text", "") for part in items if part.get("type") == "text")


AUTH = HOME / "auth.json"
SIGNED_OUT_MARK = HOME / "signed-out"


def limit_now() -> dict:
    """Its plan's limit used up, until it resets: limit.json in its home ({minutes: the window,
    resets_at}), while that is ahead; {} else."""
    try:
        limit = json.loads((HOME / "limit.json").read_text())
    except (OSError, ValueError):
        return {}
    return limit if limit.get("resets_at", 0) > time.time() else {}


def signed_out() -> bool:
    """Signed out: by its own sign-in's files (a login, a logout), else FAKE_CODEX_SIGNED_OUT;
    never with an access token in its environment (CODEX_ACCESS_TOKEN), which 0.167.2 uses over
    what `codex login` keeps."""
    if AUTH.exists() or os.environ.get("CODEX_ACCESS_TOKEN", "").strip():
        return False
    return SIGNED_OUT_MARK.exists() or bool(os.environ.get("FAKE_CODEX_SIGNED_OUT"))


def sign_out():
    HOME.mkdir(parents=True, exist_ok=True)
    AUTH.unlink(missing_ok=True)
    SIGNED_OUT_MARK.write_text("")


def signed_in(mode: str):
    HOME.mkdir(parents=True, exist_ok=True)
    AUTH.write_text(json.dumps({"auth_mode": mode}))
    SIGNED_OUT_MARK.unlink(missing_ok=True)


def approved() -> str:
    """What the owner's browser said of a sign-in waited for: "" while they have not."""
    approve, parent = HOME / "approve", os.getppid()
    while True:
        if approve.exists():
            said = approve.read_text().strip() or "ok"
            approve.unlink(missing_ok=True)
            return said
        if os.getppid() != parent:
            sys.exit(1)  # Whoever started it is gone (a test that ended): so is it.
        time.sleep(0.05)


def login(arguments: list[str]):
    """`codex login …` as 0.167.2 runs it, its words where it says them."""
    if arguments[:1] == ["status"]:
        if delay := os.environ.get("FAKE_CODEX_STATUS_DELAY"):
            time.sleep(float(delay))  # (A slow look.)
        # On stderr, failing when signed out.
        if signed_out():
            sys.stderr.write("Not logged in\n")
            sys.exit(1)
        mode = json.loads(AUTH.read_text()).get("auth_mode") if AUTH.exists() else "chatgpt"
        if os.environ.get("CODEX_ACCESS_TOKEN", "").strip():
            sys.stderr.write("Logged in using access token\n")
        elif mode == "apikey":
            sys.stderr.write("API key configured - sk-proj-***ABCD\n")
            sys.stderr.write("Authentication is checked when you send a request.\n")
        else:
            sys.stderr.write("Logged in using ChatGPT\n")
        return
    if "--with-api-key" in arguments:
        if sys.stdin.isatty():
            sys.stderr.write(
                "--with-api-key expects the API key on stdin. Try piping it, e.g. "
                "`printenv OPENAI_API_KEY | codex login --with-api-key`.\n"
            )
            sys.exit(1)
        sys.stderr.write("Reading API key from stdin...\n")
        key = sys.stdin.read().strip()
        if not key:
            sys.stderr.write("No API key provided via stdin.\n")
            sys.exit(1)
        HOME.mkdir(parents=True, exist_ok=True)
        (HOME / "api-key").write_text(key)
        signed_in("apikey")
        sys.stderr.write("API key saved. Authentication is checked when you send a request.\n")
        return
    # Its existing sign-in cleared first (clear_existing_auth_before_login).
    sign_out()
    if "--device-auth" in arguments:
        blue, gray, reset = "\x1b[94m", "\x1b[90m", "\x1b[0m"
        sys.stdout.write(
            f"\nWelcome to Codex [v{gray}{VERSION}{reset}]\n{gray}OpenAI's command-line coding "
            f"agent{reset}\n\nFollow these steps to sign in with ChatGPT using device code "
            "authorization:\n\n1. Open this link in your browser and sign in to your account\n"
            f"   {blue}https://auth.openai.com/codex/device{reset}\n\n2. Enter this one-time "
            f"code {gray}(expires in 15 minutes){reset}\n   {blue}FAKE-12345{reset}\n\n"
        )
        sys.stdout.flush()
    else:
        sys.stderr.write(
            "Starting local login server on http://localhost:1455.\nIf your browser did not "
            "open, navigate to this URL to authenticate:\n\nhttps://auth.openai.com/oauth/"
            f"authorize?response_type=code&client_id=fake&state={os.getpid()}\n\nOn a remote "
            "or headless machine? Use `codex login --device-auth` instead.\n"
        )
        sys.stderr.flush()
    said = approved()
    if said != "ok":
        sys.stderr.write(f"Error logging in: {said}\n")
        sys.exit(1)
    signed_in("chatgpt")
    sys.stderr.write("Successfully logged in\n")


def update():
    """`codex update`: to FAKE_CODEX_UPDATE_TO (0.167.2), or failing as FAKE_CODEX_UPDATE_FAILS
    says. Launched by npm's shim (FAKE_CODEX_MANAGED_BY_NPM, as the real one's sets
    CODEX_MANAGED_BY_NPM), as Codex's own does: `npm install -g @openai/codex`, the npm on the
    PATH, wherever that installs."""
    if failed := os.environ.get("FAKE_CODEX_UPDATE_FAILS"):
        sys.stderr.write(f"Error: {failed}\n")
        sys.exit(1)
    if os.environ.get("FAKE_CODEX_MANAGED_BY_NPM"):
        sys.stdout.write("Updating Codex via `npm install -g @openai/codex`...\n")
        sys.stdout.flush()
        import subprocess

        done = subprocess.run(["npm", "install", "-g", "@openai/codex"], check=False)
        if done.returncode:
            sys.stderr.write(f"Error: `npm install -g @openai/codex` failed: {done.returncode}\n")
            sys.exit(1)
        sys.stdout.write("\U0001f389 Update ran successfully! Please restart Codex.\n")
        return
    newest = os.environ.get("FAKE_CODEX_UPDATE_TO", "0.167.2")
    sys.stdout.write(f"Updating Codex from {VERSION} to {newest}…\n")
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / "updated").write_text(newest)
    sys.stdout.write(f"Codex updated to {newest}.\n")


def mcp_login(name: str):
    """`codex mcp login <name>`: its server's page to open, then done once the owner signed in
    there (FAKE_CODEX_HOME/approve)."""
    sys.stdout.write(
        f"Authorize `{name}` by opening this URL in your browser:\nhttps://mcp.acme.test/"
        f"authorize?client_id=fake&redirect_uri=http%3A%2F%2Flocalhost%3A5555&state={os.getpid()}\n"
    )
    sys.stdout.flush()
    said = approved()
    if said != "ok":
        sys.stderr.write(f"Error: {said}\n")
        sys.exit(1)
    (HOME / f"mcp-{name}").write_text("signed in")
    sys.stdout.write(f"Successfully logged in to MCP server '{name}'.\n")


def main():
    if runs := os.environ.get("FAKE_CODEX_RUNS"):
        with Path(runs).open("a") as file:
            file.write(" ".join(sys.argv[1:]) + "\n")
    if envs := os.environ.get("FAKE_CODEX_ENVS"):
        # Each run's whole environment, one JSON line (what a test looks for in it).
        with Path(envs).open("a") as file:
            file.write(json.dumps(dict(os.environ)) + "\n")
    if sys.argv[1:2] == ["login"]:
        login(sys.argv[2:])
        return
    if sys.argv[1:2] == ["update"]:
        update()
        return
    if sys.argv[1:3] == ["mcp", "login"]:
        mcp_login(sys.argv[3])
        return
    if sys.argv[1:2] == ["logout"]:
        sign_out()
        sys.stderr.write("Successfully logged out\n")
        return
    if sys.argv[1:2] != ["app-server"]:
        sys.stdout.write(f"codex-cli {VERSION}\n")
        return
    if sys.argv[2:3] == ["generate-json-schema"]:
        # Its protocol's schema: a copy of FAKE_CODEX_SCHEMA's folder; without one, it fails.
        if not (schema := os.environ.get("FAKE_CODEX_SCHEMA")):
            sys.exit(1)
        import shutil

        shutil.copytree(schema, sys.argv[sys.argv.index("--out") + 1], dirs_exist_ok=True)
        return
    signal.signal(signal.SIGTERM, lambda *_: (ended("by SIGTERM"), sys.exit(0)))
    asyncio.run(Server().run())


if __name__ == "__main__":
    main()
