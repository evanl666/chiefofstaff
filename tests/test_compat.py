"""Copilot versions never stop Chief of Staff (compat.py, CopilotBackend.start): the protocol of
the owner's CLI told before it starts, protocol 4 spoken through the adapter, Copilot's fallback
set up ahead, the runtimes already on this machine when it can't be, one plain line when nothing
runs, a CLI that updates itself while Chief of Staff runs, a newer Copilot's mismatch errors and
events it can't read."""

import asyncio
import concurrent.futures
import json
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from conftest import HELPER_REFUSED, FakeClient, Harness, settle
from copilot._jsonrpc import JsonRpcClient
from copilot.generated.session_events import (
    SessionEventType,
    ShutdownType,
    session_event_from_dict,
)
from copilot.session import CopilotSession
from copilot.tools import Tool, ToolResult
from test_progress import spawn
from test_runtime import FALLBACK_PATH, fake_copilot

from chiefofstaff import agents, compat, stderr_relay
from chiefofstaff import backend as backend_module
from chiefofstaff.backend_claude import ClaudeWorker
from chiefofstaff.delivery import FreshStartError
from chiefofstaff.models import Settings
from chiefofstaff.runtime import CONTINUED_AFRESH, CONTINUED_FRESH

needs_sh = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in CLI is a shell script")


def refusal(protocol: int) -> str:
    return (
        "SDK protocol version mismatch: SDK supports versions 3-3, but server reports version "
        f"{protocol}. Please update your SDK or server to ensure compatibility."
    )


def package(folder: Path, version: str, protocol: int) -> Path:
    """A Copilot CLI package of this version whose bundled SDK speaks this protocol."""
    (folder / "copilot-sdk").mkdir(parents=True, exist_ok=True)
    named = {"name": "@github/copilot", "version": version}
    (folder / "package.json").write_text(json.dumps(named))
    (folder / compat.PROTOCOL_FILE).write_text(
        f"export declare const SDK_PROTOCOL_VERSION = {protocol};\n"
    )
    return folder


def test_a_clis_protocol_is_known_before_it_starts(tmp_path, monkeypatch):
    """Without starting it: what its package says (beside its program, or where it updated
    itself to), else what its version is known to speak; nothing beyond that."""
    assert compat.protocol_by_version("1.0.105") == 3
    assert compat.protocol_by_version("1.0.112") == 3
    assert compat.protocol_by_version("1.0.113") == 4
    assert compat.protocol_by_version("1.0.115-1") == 4
    assert compat.protocol_by_version("1.0.116") is None
    assert compat.protocol_by_version("") is None
    roots = tmp_path / "pkg"
    monkeypatch.setattr(compat, "package_roots", lambda: [roots])
    program = tmp_path / "npm" / "copilot"
    program.parent.mkdir()
    program.write_text("")
    assert compat.cli_protocol(str(program), "1.0.130") is None, "only its handshake tells"
    package(roots / "darwin-arm64" / "1.0.130", "1.0.130", 5)
    assert compat.cli_protocol(str(program), "1.0.130") == 5, "where it updated itself to"
    package(program.parent, "1.0.131", 6)
    assert compat.cli_protocol(str(program), "1.0.131") == 6, "beside its program"
    package(roots / "darwin-arm64" / "1.0.112", "1.0.111", 9)
    assert compat.cli_protocol(str(program), "1.0.112") == 3, "another version's package is not"
    assert compat.cli_protocol(str(program), "") is None


@needs_sh
async def test_a_cli_whose_package_says_a_newer_protocol_is_not_started(tmp_path, monkeypatch):
    """Its package says protocol 5: Copilot FALLBACK_CLI runs at once, the owner's never
    started (a refused start took 2.5-4 s), and kept as refused."""
    starts = tmp_path / "starts"
    monkeypatch.setenv("FAKE_COPILOT_STARTS", str(starts))
    owner = tmp_path / "bin" / "copilot"
    fake_copilot(owner, "1.0.130", 5)
    package(owner.parent, "1.0.130", 5)
    ours = fake_copilot(tmp_path / "sdk" / "copilot-runtime", "1.0.112", 3)
    monkeypatch.setattr(backend_module, "fallback_runtime", lambda: ours)
    backend = backend_module.copilot_backend(str(owner))
    backend.refusals = tmp_path / backend_module.REFUSED_CLI
    await backend.start()
    try:
        assert backend.fallback == ("1.0.130", "1.0.112")
        assert starts.read_text().split() == ["1.0.112"]
        assert backend_module.read_refusal(backend.refusals)["key"]["version"] == "1.0.130"
    finally:
        await backend.stop()


def requests_of(log: Path, method: str) -> list[dict]:
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    return [line["params"] for line in lines if line["method"] == method]


@needs_sh
async def test_a_protocol_4_cli_runs_through_the_adapter(tmp_path, monkeypatch):
    """Copilot 1.0.113 and later speak protocol 4, which this SDK (3) was refused for: the
    owner's CLI now runs, spoken to through the adapter, which sends what opens and updates a
    session as protocol 4 has it (grouped); one of protocol 3 gets them as before."""
    log = tmp_path / "requests"
    monkeypatch.setenv("FAKE_COPILOT_REQUESTS", str(log))
    monkeypatch.setattr(backend_module, "fallback_runtime", lambda: pytest.fail("not needed"))
    for version, protocol in (("1.0.114", 4), ("1.0.112", 3)):
        log.write_text("")
        owner = fake_copilot(tmp_path / version / "copilot", version, protocol)
        backend = backend_module.copilot_backend(owner)
        await backend.start()
        try:
            assert backend.fallback is None and backend.client is not backend.refused
            options = {
                "on_permission_request": lambda *_: None, "working_directory": str(tmp_path),
                "reasoning_effort": "high", "streaming": True, "available_tools": ["view"],
                "enable_config_discovery": True,
            }  # fmt: skip
            session = await backend.create_session(session_id="s1", name="x", **options)
            await backend_module.shell_init(session, ["/w/init.sh"])
            await backend.resume_session("s1", **options)
        finally:
            await backend.stop()
        created, resumed = requests_of(log, "session.create"), requests_of(log, "session.resume")
        updated = requests_of(log, "session.options.update")
        if protocol == 4:
            assert created[0]["inference"] == {"reasoningEffort": "high"}
            assert created[0]["events"]["streaming"] is True
            assert created[0]["tools"] == {"availableTools": ["view"]}
            assert created[0]["permissions"] == {"request": True}
            assert created[0]["enableConfigDiscovery"] is True, "at the root, as protocol 4 has it"
            assert "toolFilterPrecedence" not in created[0] and "streaming" not in created[0]
            assert resumed[0]["tools"] == {"availableTools": ["view"]}
            assert updated[0]["tools"]["shell"]["initScripts"][0]["path"] == "/w/init.sh"
        else:
            assert created[0]["reasoningEffort"] == "high" and created[0]["streaming"] is True
            assert created[0]["availableTools"] == ["view"] and "inference" not in created[0]
            assert updated[0]["shell"]["initScripts"][0]["path"] == "/w/init.sh"


@needs_sh
async def test_the_fallback_is_set_up_ahead_and_runs_at_once_when_needed(tmp_path, monkeypatch):
    """Copilot FALLBACK_CLI is set up in the background at a start on the owner's CLI (nothing
    said), so that when that CLI updates itself past this SDK the next start runs it at once:
    no 100 MB wait, nothing said about setting it up, set up once."""
    monkeypatch.setattr(backend_module, "PREFETCH", True)
    starts = tmp_path / "starts"
    monkeypatch.setenv("FAKE_COPILOT_STARTS", str(starts))
    ours = fake_copilot(tmp_path / "sdk" / "copilot-runtime", "1.0.112", 3)
    calls = []

    def fallback_runtime():
        calls.append(threading.current_thread().name)
        return ours

    monkeypatch.setattr(backend_module, "fallback_runtime", fallback_runtime)
    owner = tmp_path / "bin" / "copilot"
    fake_copilot(owner, "1.0.112", 3)
    notes = []
    backend = backend_module.copilot_backend(str(owner))
    backend.note = notes.append
    await backend.start()
    await asyncio.wrap_future(backend_module.PROVISIONED[backend_module.FALLBACK_CLI])
    await backend.stop()
    assert backend.fallback is None and calls == ["copilot-runtime"], "in a thread of its own"
    fake_copilot(owner, "1.0.130", 5)  # It updated itself.
    backend = backend_module.copilot_backend(str(owner))
    backend.note = notes.append
    await backend.start()
    try:
        assert backend.fallback == ("1.0.130", "1.0.112")
        assert starts.read_text().split() == ["1.0.112", "1.0.130", "1.0.112"]
        assert notes == [] and calls == ["copilot-runtime"], "set up once, ahead"
    finally:
        await backend.stop()


def bundle(root: Path, version: str, program: str = "", complete: bool = True) -> Path:
    """A Copilot runtime in the SDK's cache (its layout: <version>/prebuilds/<platform>)."""
    from copilot._cli_version import get_runtime_platform

    folder = root / version / "prebuilds" / get_runtime_platform()
    folder.mkdir(parents=True)
    wrapper = folder / ("copilot-runtime.exe" if sys.platform == "win32" else "copilot-runtime")
    if program:
        fake_copilot(wrapper, version, compat.protocol_by_version(version) or 3)
    else:
        wrapper.write_text("x")
    (folder / "runtime.node").write_text("x")
    if complete:
        (folder / ".hostless-runtime-assets-v2").write_text("1\n")
    return wrapper


def test_the_runtimes_on_this_machine_are_those_this_sdk_speaks_best_first(tmp_path, monkeypatch):
    """The SDK's complete bundles (newest first), then the owner's CLI's own versions (run with
    node), of a protocol spoken here; not an incomplete bundle, nor an unknown or newer one."""
    cache, roots = tmp_path / "sdk", tmp_path / "pkg"
    monkeypatch.setattr(compat, "sdk_cache_root", lambda: cache)
    monkeypatch.setattr(compat, "package_roots", lambda: [roots])
    monkeypatch.setattr(compat.shutil, "which", lambda name: "/usr/bin/node")
    old = bundle(cache, "1.0.105")
    newer = bundle(cache, "1.0.114")
    bundle(cache, "1.0.111", complete=False)
    bundle(cache, "1.0.140")  # Beyond what is known here.
    (cache / "stray").mkdir()
    packaged = package(roots / "darwin-arm64" / "1.0.110", "1.0.110", 3)
    (packaged / "index.js").write_text("x")
    package(roots / "darwin-arm64" / "1.0.150", "1.0.150", 7).joinpath("index.js").write_text("x")
    found = compat.installed_runtimes()
    assert [(each.version, each.path, each.protocol) for each in found] == [
        ("1.0.114", str(newer), 4),
        ("1.0.105", str(old), 3),
        ("1.0.110", str(packaged / "index.js"), 3),
    ]
    monkeypatch.setattr(compat.shutil, "which", lambda name: None)
    assert [each.version for each in compat.installed_runtimes()] == ["1.0.114", "1.0.105"]
    assert compat.installed_runtimes(frozenset({3})) == [found[1]]


@needs_sh
@pytest.mark.parametrize(
    "failure",
    [
        "Failed to download from https://example.invalid/SUMS.txt: <urlopen error [Errno 8]>",
        "Checksum mismatch for github-copilot-1.0.112-darwin-arm64.tgz:\n  expected: 00",
    ],
)
async def test_an_unreachable_fallback_runs_the_best_copilot_on_this_machine(
    tmp_path, monkeypatch, failure
):
    """Copilot FALLBACK_CLI can't be set up (offline; a download that does not match its
    checksum): the best Copilot this SDK speaks already on this machine runs instead."""
    cache = tmp_path / "sdk"
    monkeypatch.setattr(compat, "sdk_cache_root", lambda: cache)

    def fallback_runtime():
        raise RuntimeError(failure)

    monkeypatch.setattr(backend_module, "fallback_runtime", fallback_runtime)
    bundle(cache, "1.0.108", program="yes")
    bundle(cache, "1.0.109")  # Not a program: it does not start.
    owner = fake_copilot(tmp_path / "bin" / "copilot", "1.0.130", 5)
    backend = backend_module.copilot_backend(owner)
    await backend.start()
    try:
        assert backend.fallback == ("1.0.130", "1.0.108")
    finally:
        await backend.stop()


@needs_sh
async def test_nothing_to_run_is_said_in_one_line_with_its_fix(tmp_path, monkeypatch, caplog):
    """No Copilot this SDK speaks can be set up or found: Chief of Staff says so in one line,
    with what to do, and logs no traceback; nothing reaches a client that did not start."""

    def offline():
        raise RuntimeError("Failed to download from https://example.invalid: <urlopen error>")

    monkeypatch.setattr(backend_module, "fallback_runtime", offline)
    owner = fake_copilot(tmp_path / "bin" / "copilot", "1.0.130", 5)
    harness = Harness(tmp_path / "data", Settings())
    caplog.set_level(logging.INFO)
    runtime = await harness.connect()
    runtime.backend_factory = lambda settings: backend_module.copilot_backend(owner)
    try:
        await runtime.reconnect()
        line = (
            "Your Copilot CLI (1.0.130) is newer than Chief of Staff supports, and Copilot "
            "1.0.112, which it works with, could not be set up: it could not be downloaded. "
            "Connect to the internet, then restart Chief of Staff (a download of about 100 MB)."
        )
        assert runtime.status["state"] == "error"
        assert runtime.status["error"].startswith(line + " A newer Chief of Staff may fix this")
        assert not [r for r in caplog.records if r.exc_info], "no traceback"
        with pytest.raises(backend_module.NotStartedError):
            await runtime.backend.list_models()  # type: ignore[union-attr]
    finally:
        await runtime.stop()


def test_why_a_fallback_could_not_be_set_up_is_said_with_its_fix():
    def said(error: str) -> str:
        return backend_module.unavailable("1.0.130", RuntimeError(error)).split(": ", 1)[1]

    assert said("Checksum mismatch for x.tgz:\n expected: 0") == (
        "its download did not match its checksum. Restart Chief of Staff to try again."
    )
    assert said("Copilot runtime bundle is not cached in /x and automatic downloads are "
                "disabled.") == (
        "downloads are turned off (COPILOT_SKIP_CLI_DOWNLOAD). Unset COPILOT_SKIP_CLI_DOWNLOAD, "
        "then restart Chief of Staff."
    )  # fmt: skip
    assert said("disk full") == "disk full."


def sea_stand_in(path: Path, binary: str, cached: str = "") -> str:
    """A Copilot CLI as its native bootstrap runs: its binary's own version (`--binary-version`),
    the newest its updater left in its package cache run instead (`--version` and any start
    without --no-auto-update), a version named by --prefer-version, else its own."""
    path.parent.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).parent / "fake_copilot.py"
    path.write_text(
        "#!/bin/sh\n"
        f'case " $* " in *" --binary-version "*) echo "Copilot binary version: {binary}"; exit 0;; '
        "esac\n"
        f'version={binary}; prefer=""; previous=""\n'
        'for arg in "$@"; do [ "$previous" = --prefer-version ] && prefer="$arg"; '
        'previous="$arg"; done\n'
        f'case " $* " in *" --no-auto-update "*) ;; *) version={cached or binary};; esac\n'
        '[ -n "$prefer" ] && version="$prefer"\n'
        "export FAKE_COPILOT_VERSION=$version FAKE_COPILOT_PROTOCOL=3\n"
        f'exec "{sys.executable}" "{script}" "$@"\n'
    )
    path.chmod(0o755)
    return str(path)


@needs_sh
async def test_copilot_runs_the_version_its_terminal_runs_where_its_binary_could_not_update(
    tmp_path,
):
    """An npm install whose binary Copilot's updater could not replace (a root-owned npm
    prefix: `copilot update` downloaded 1.0.119 into its cache, the binary stays 1.0.91): a
    terminal's `copilot` runs 1.0.119, and so does Chief of Staff, which says 1.0.119, rather than
    1.0.91 under the SDK's --no-auto-update (then older than tested, its Update failing for good).
    A CLI whose binary is its own newest starts as it is."""
    owner = sea_stand_in(tmp_path / "npm" / "copilot", "1.0.91", cached="1.0.119")
    assert await backend_module.cli_version(owner) == "1.0.119"
    backend = backend_module.copilot_backend(owner)
    await backend.start()
    try:
        assert await backend.version() == "1.0.119"
    finally:
        await backend.stop()
    current = sea_stand_in(tmp_path / "current" / "copilot", "1.0.119")
    backend = backend_module.copilot_backend(current)
    await backend.start()
    try:
        assert await backend.version() == "1.0.119"
        assert "--prefer-version" not in backend.client._connection.args
    finally:
        await backend.stop()


@needs_sh
async def test_a_copilot_too_old_to_start_says_it_is_older_than_tested_with_update(tmp_path):
    """Copilot 0.0.400 knows no --headless, which the SDK starts it with: what is said is that
    it is older than the versions tested, so its row offers Update, not a bare error."""
    owner = tmp_path / "bin" / "copilot"
    owner.parent.mkdir(parents=True)
    owner.write_text(
        "#!/bin/sh\n"
        'case " $* " in *" --version "*) echo "GitHub Copilot CLI 0.0.400."; exit 0;; esac\n'
        "echo \"error: unknown option '$1'\" >&2; echo >&2\n"
        "echo \"Try 'copilot --help' for more information.\" >&2; exit 1\n"
    )
    owner.chmod(0o755)
    backend = backend_module.copilot_backend(str(owner))
    try:
        with pytest.raises(RuntimeError) as raised:
            await backend.start()
    finally:
        await backend.stop()
    assert str(raised.value).startswith(
        "Copilot CLI 0.0.400 is older than the versions tested (1.0.100) and could not start "
        "(error: unknown option '--headless')"
    )
    assert agents.status_of("copilot", str(raised.value))["update"]["command"] == "copilot update"


def copilot_that_wont_start(path: Path, version: str, said: str) -> Path:
    """A stand-in Copilot CLI at `path`: `--version` says `version`; started, it says `said` and
    exits."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f'case " $* " in *" --version "*) echo "GitHub Copilot CLI {version}."; exit 0;; esac\n'
        f'echo "{said}" >&2; exit 1\n'
    )
    path.chmod(0o755)
    return path


@needs_sh
async def test_a_copilot_too_old_to_start_says_its_update_fixes_it_with_its_command(
    tmp_path, monkeypatch
):
    """Copilot 0.0.400, installed with npm, can't start: what Home says names its Update and the
    very command Update runs for that install, never a newer Chief of Staff, which would not
    start it either."""
    from test_agent_setup import fake_npm

    prefix = tmp_path / "npm-prefix"
    package = prefix / "lib" / "node_modules" / "@github" / "copilot"
    loader = copilot_that_wont_start(
        package / "npm-loader.js", "0.0.400", "error: unknown option '--headless'"
    )
    (prefix / "bin").mkdir()
    (prefix / "bin" / "copilot").symlink_to(loader)
    npm = fake_npm(tmp_path / "npm-bin", prefix, tmp_path / "unused")
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(prefix / "bin"), str(npm.parent), os.environ["PATH"]])
    )
    harness = Harness(tmp_path / "data", Settings())
    runtime = await harness.connect()
    runtime.backend_factory = lambda settings: backend_module.copilot_backend(
        str(prefix / "bin" / "copilot")
    )
    try:
        await runtime.reconnect()
        assert runtime.status["state"] == "error"
        assert runtime.status["error"] == (
            "Copilot CLI 0.0.400 is older than the versions tested (1.0.100) and could not start "
            "(error: unknown option '--headless'). Update Copilot to fix this: "
            "npm install -g @github/copilot@latest"
        )
    finally:
        await runtime.stop()


@needs_sh
@pytest.mark.parametrize(
    ("version", "hint"),
    [
        ("1.0.105", ""),
        ("1.0.130", " A newer Chief of Staff may fix this: uv tool upgrade chiefofstaff"),
    ],
)
async def test_a_newer_chief_of_staff_is_suggested_only_for_a_copilot_newer_than_tested(
    tmp_path, monkeypatch, version, hint
):
    """A Copilot CLI that would not start for a reason of its own (neither too old nor of a newer
    protocol): a newer Chief of Staff, with the command that updates it as it was installed, is
    said to may fix it only for a CLI newer than this release was tested with (0.1.46 ran one
    that had updated itself past 0.1.45); for one of the versions tested, nothing is claimed."""
    from chiefofstaff import updates

    monkeypatch.setattr(updates, "upgrade_command", lambda: "uv tool upgrade chiefofstaff")
    owner = copilot_that_wont_start(
        tmp_path / "bin" / "copilot", version, "Error: the session store could not be opened"
    )
    harness = Harness(tmp_path / "data", Settings())
    runtime = await harness.connect()
    runtime.backend_factory = lambda settings: backend_module.copilot_backend(str(owner))
    try:
        await runtime.reconnect()
        assert runtime.status["state"] == "error"
        error = runtime.status["error"]
        assert error.endswith(hint)
        assert error.count("Chief of Staff may fix this") == (1 if hint else 0), error
    finally:
        await runtime.stop()


async def test_a_cli_updating_itself_while_chief_of_staff_runs_is_chosen_again(
    tmp_path, monkeypatch
):
    """The owner's CLI updates itself while Chief of Staff runs; when Copilot connects again it
    is probed again and chosen again: past this SDK, Copilot FALLBACK_CLI (and the owner told in
    one line); back to one it speaks, the owner's again, its kept refusal gone."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    installed = {"version": "1.0.112", "protocol": 3}
    starts: list[str] = []

    class Client:
        def __init__(self, connection, env):
            self.path = connection.path

        async def start(self):
            ran = "fallback" if self.path == FALLBACK_PATH else installed["version"]
            starts.append(ran)
            if self.path != FALLBACK_PATH and installed["protocol"] not in compat.SPOKEN:
                raise RuntimeError(refusal(installed["protocol"]))

        async def stop(self):
            return []

        async def get_status(self):
            return SimpleNamespace(version="1.0.112")

        def __getattr__(self, name):
            return getattr(harness.client, name)

    async def cli_version(command):
        return installed["version"]

    monkeypatch.setattr(backend_module, "CopilotClient", Client)
    monkeypatch.setattr(backend_module, "cli_version", cli_version)
    monkeypatch.setattr(backend_module, "fallback_runtime", lambda: FALLBACK_PATH)
    # What its package says, read again at each start.
    monkeypatch.setattr(compat, "cli_protocol", lambda command, version: installed["protocol"])
    runtime.backend_factory = lambda settings: backend_module.copilot_backend("git")
    refusals = harness.store.directory / backend_module.REFUSED_CLI
    try:
        await runtime.reconnect()
        assert runtime.ready() and runtime.backend.fallback is None  # type: ignore[union-attr]
        installed.update(version="1.0.130", protocol=5)  # It updated itself meanwhile.
        await runtime.reconnect()
        await settle(runtime)
        assert runtime.ready()
        assert runtime.status["warning"] == (
            "Your Copilot CLI (1.0.130) is newer than Chief of Staff supports; using Copilot "
            "1.0.112 for now."
        )
        assert backend_module.read_refusal(refusals)["key"]["version"] == "1.0.130"
        assert starts == ["1.0.112", "fallback"], "not started only to be refused"
        await runtime.reconnect()
        assert starts[-1:] == ["fallback"], "kept refused: straight to the fallback"
        installed.update(version="1.0.131", protocol=4)  # Again: one spoken through the adapter.
        await runtime.reconnect()
        assert runtime.ready() and runtime.backend.fallback is None  # type: ignore[union-attr]
        assert starts == ["1.0.112", "fallback", "fallback", "1.0.131"]
        assert not refusals.exists() and not runtime.status.get("warning")
    finally:
        await runtime.stop()


MISMATCHED = [
    ("protocol", refusal(5)),
    ("protocol", "SDK supports versions 3-3, but server does not report a protocol version."),
    ("unknown method", "Request session.resume failed: Unhandled method session.resume"),
    ("unknown method", "unknown method: session.fork"),
    ("unknown method", "JSON-RPC Error -32601: Method not found"),
    ("missing parameter", "extensionSdkPath is required when standalone extensions are requested"),
    ("missing parameter", "Invalid params: missing field `workspaceRoot`"),
    ("extensions", "session.resume failed: Failed to initialize standalone session extensions: x"),
    ("extensions", "Failed to initialize standalone session extensions: No extension launch "
                   "provider is registered for standalone extensions"),
    ("session format", "Legacy session import events are no longer supported; this session cannot "
                       "be resumed without losing imported legacy state"),
    ("session format", "unsupported checkpoint schema version"),
]  # fmt: skip


@pytest.mark.parametrize(("kind", "said"), MISMATCHED)
def test_a_newer_copilots_mismatch_errors_are_known_by_kind(kind, said):
    assert compat.mismatch(RuntimeError(said)) == kind


@pytest.mark.parametrize(
    "said",
    [
        "Session not found: 1234",
        "Invalid params: unknown field `x`",
        "rate limited: try again later",
        "Model 'gpt-x' is not available",
        "Cannot resume a session with a different MCP OAuth client identity.",
        "SDK supports versions 3-4",
    ],
)
def test_other_errors_are_the_sessions_own(said):
    assert compat.mismatch(said) == ""


def refused_with(harness, said: str, *, ids: tuple[str, ...] = (), creating: bool = False):
    """Copilot refusing to resume these sessions (and, `creating`, to create any) with `said`."""
    resume, create = harness.client.resume_session, harness.client.create_session

    async def resuming(session_id, **options):
        if session_id in ids:
            raise RuntimeError(f"JSON-RPC Error -32603: Request session.resume failed: {said}")
        return await resume(session_id, **options)

    async def refusing(**options):
        raise RuntimeError(f"JSON-RPC Error -32603: Request session.create failed: {said}")

    harness.client.resume_session = resuming
    if creating:
        harness.client.create_session = refusing
    return create


@pytest.mark.parametrize(("kind", "said"), [m for m in MISMATCHED if m[0] != "extensions"])
async def test_a_session_a_newer_copilot_cant_resume_goes_on_fresh(tmp_path, kind, said):
    """Any version mismatch resuming a session (not only its extensions: resume-compat's) is
    met as one: a fresh Copilot session goes on for it, its timeline saying so in one line."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    router = harness.router_id
    await runtime.detach(router)
    old = runtime.copilot_id(router)
    harness.store.delete(f"fresh:{old}")
    refused_with(harness, said, ids=(old,))
    try:
        fresh = await runtime.session_for(router)
        assert fresh.session_id != old and runtime.copilot_id(router) == fresh.session_id
        notices = [m["text"] for m in harness.store.messages(router) if m["kind"] == "notice"]
        assert CONTINUED_AFRESH in notices and CONTINUED_FRESH not in notices
        assert not [m for m in harness.store.messages(router) if m["kind"] == "error"]
    finally:
        await runtime.stop()


async def test_a_worker_no_session_of_this_copilot_opens_for_is_said_plainly(tmp_path):
    """Resumed and created alike refused for a version mismatch: the owner's message is kept,
    one plain line (no JSON-RPC) offers Start fresh, as for the extensions resume-compat met."""
    from test_progress import spawn

    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Retry the probe access")
    harness.session(worker).emit("session.idle")
    await settle(runtime)
    await runtime.detach(worker)
    old = runtime.copilot_id(worker)
    refused_with(harness, "Unhandled method session.resume", ids=(old,), creating=True)
    try:
        with pytest.raises(FreshStartError) as raised:
            await runtime.delivery.deliver(worker, "Yes, retry it", kind="owner", steer=True)
        said = str(raised.value)
        assert raised.value.fresh == worker and "JSON-RPC" not in said
        assert "Unhandled" not in said and "kept" in said
    finally:
        await runtime.stop()


def test_a_newer_copilots_events_are_taken_and_said_once(caplog):
    """A type this SDK does not know, a value it has no member for, a field it can't read: the
    event is taken (the value as it is; the last as an event of unknown type), never failing,
    and each said once in the log, at debug."""
    caplog.set_level(logging.DEBUG, logger="chiefofstaff.compat")
    compat._said.clear()
    base = {"id": "487eb139-0676-4770-8020-ef48129cc1d3", "timestamp": "2026-11-19T06:05:04Z"}
    new = session_event_from_dict({**base, "type": "session.hologram", "data": {"x": 1}})
    assert new.type == SessionEventType.UNKNOWN and new.raw_type == "session.hologram"
    session_event_from_dict({**base, "type": "session.hologram", "data": {"x": 2}})
    broken = session_event_from_dict({**base, "type": "session.idle", "data": None})
    broken_again = session_event_from_dict({**base, "type": "session.idle", "data": "x"})
    assert broken.type == SessionEventType.UNKNOWN and broken.raw_type == "session.idle"
    assert broken_again.data.raw == "x"  # type: ignore[union-attr]
    assert ShutdownType("teleport").value == "teleport"
    assert ShutdownType("teleport") is ShutdownType("teleport")
    said = [r.getMessage() for r in caplog.records if r.name == "chiefofstaff.compat"]
    assert len(said) == 3 and all(r.levelno == logging.DEBUG for r in caplog.records)
    assert "session.hologram" in said[0] and "session.idle" in said[1] and "teleport" in said[2]


# Copilot 1.0.117's ask before it launches an extension for a worker as it is created, as its
# session.event carries it (the names made up).
EXTENSION_LAUNCH = {
    "type": "permission.requested",
    "data": {
        "requestId": "0f2a7df2-c1f0-490e-b4ae-ff5c92fb53a3",
        "permissionRequest": {"kind": "extension-launch", "extensionName": "user:acme-notes"},
        "promptRequest": {"kind": "extension-launch", "extensionName": "user:acme-notes"},
        "assistedApprovalAssessment": {"status": "not-run", "reason": "inactive"},
        "permissionMode": "manual",
    },
    "id": "e7300717-3f86-4911-85ff-d610cbd89518",
    "timestamp": "2026-11-28T10:58:35.601Z",
    "parentId": "2d0aea0c-713b-424e-aa93-2cbbc810ac4b",
}


async def test_copilots_ask_to_launch_an_extension_is_answered(harness):
    """Copilot 1.0.117 asks before it launches an extension for a session (the owner's own or a
    plugin's, in its experimental mode; a worker's config discovery loads them), a kind of
    permission request this SDK does not read: the event was taken as one of unknown type,
    nothing answered it, and every worker's create waited for an answer until it timed out.
    Read now, Chief of Staff's permission handler decides it: a worker's extensions launch, as
    they did before 1.0.117."""
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Say ok")
    answered = []

    class Rpc:
        async def request(self, method, params, **kwargs):
            answered.append((method, params))
            return {"success": True}

    session = CopilotSession(worker, Rpc())
    session._register_permission_handler(runtime.events.on_permission)
    event = session_event_from_dict(
        {**EXTENSION_LAUNCH, "data": {**EXTENSION_LAUNCH["data"], "ownerSessionId": worker}}
    )
    assert event.type == SessionEventType.PERMISSION_REQUESTED
    assert event.data.permission_request.kind == "extension-launch"  # type: ignore[union-attr]
    session._dispatch_event(event)
    for _ in range(200):
        if answered:
            break
        await asyncio.sleep(0.01)
    assert answered == [(
        "session.permissions.handlePendingPermissionRequest",
        {"requestId": EXTENSION_LAUNCH["data"]["requestId"], "result": {"kind": "approve-once"},
         "sessionId": worker},
    )]  # fmt: skip
    await runtime.stop()


# A sub-agent's call of one of Chief of Staff's tools, as Copilot's session.event carries it: the
# owner's worker in 0.1.71, whose background agent (started to fix half of its bugs) reported its
# own result as done (its ids as they were; its text shortened).
HELPER_REPORT = {
    "type": "external_tool.requested",
    "data": {
        "requestId": "8f0c5c4e-3e0b-4b1e-9a43-2f6f3b9d1a07",
        "toolCallId": "toolu_01JETfx2T98YcE1XhH5Pbmi3",
        "toolName": "report",
        "arguments": {
            "status": "done",
            "summary": "All 10 bugs are fixed on branch fix-games-a (worktree …/fx-ga), in 3 "
            "commits. Nothing was changed outside my files.",
        },
    },
    "agentId": "13838675-de83-497b-9495-6cf3239d334c",
    "id": "5a3e2f50-7a51-4a4b-8f0e-1c3f5d2a9b61",
    "timestamp": "2026-12-14T03:40:07.000Z",
    "parentId": "0b6f1c2d-5e3a-4c8b-9d7e-2a1f4e6b8c90",
}


async def test_a_copilot_workers_helper_cannot_report_its_task(harness):
    """The owner's worker (0.1.71) started background agents to fix its bugs, and one of them
    called report(done) with its own result: taken as the worker's, it ended the task (for
    review, then accepted) while the worker went on merging. Copilot names the sub-agent that
    makes a call (agentId, the SDK's invocation.agent_id): its report is refused, it is told to
    give its result to its worker, and the task runs on. So is any tool that acts for the
    worker (a follow); one that only looks something up is answered. The worker's own report
    is taken as before."""
    runtime = await harness.connect()
    worker = await spawn(runtime, harness.router_id, "Fix the game bugs")
    task = runtime.tasks.current(worker)
    answered = []

    class Rpc:
        async def request(self, method, params, **kwargs):
            answered.append((method, params))
            return {"success": True}

    session = CopilotSession(worker, Rpc())
    session._register_tools(runtime.session_tools(harness.store.session(worker)))

    async def called(tool: str, arguments: dict, agent: str | None) -> dict:
        data = {"requestId": str(uuid4()), "sessionId": worker, "toolName": tool}
        event = {**HELPER_REPORT, "id": str(uuid4()), "agentId": agent}
        event["data"] = {**HELPER_REPORT["data"], **data, "arguments": arguments}
        before = len(answered)
        session._dispatch_event(session_event_from_dict(event))
        for _ in range(500):
            if len(answered) > before:
                break
            await asyncio.sleep(0.01)
        ((method, params),) = answered[before:]
        assert method == "session.tools.handlePendingToolCall"
        assert params["requestId"] == data["requestId"]
        return params["result"]

    helper = HELPER_REPORT["agentId"]
    said = await called("report", HELPER_REPORT["data"]["arguments"], helper)
    assert said["textResultForLlm"] == HELPER_REFUSED
    assert said["resultType"] == "failure"
    assert runtime.tasks.get(task["id"])["status"] == "running", "its task runs on"
    assert harness.store.session(worker)["status"] == "working"
    assert not [m for m in harness.store.messages(worker) if m["kind"] == "report"]
    said = await called("follow_thread", {"thread": "github:acme/games#24"}, helper)
    assert said["resultType"] == "failure" and "follow_thread" in said["textResultForLlm"]
    assert not harness.store.follows(worker), "the worker's follows are its own"
    said = await called("find_sessions", {"query": "game bugs"}, helper)
    assert said["resultType"] == "success", said
    # The worker's own report (no agentId): taken, as before.
    summary = "Merged both helpers' work: all 16 games pass. PR #24."
    said = await called("report", {"status": "done", "summary": summary}, None)
    assert said["resultType"] == "success", said
    assert runtime.tasks.get(task["id"])["status"] == "review"
    assert runtime.tasks.get(task["id"])["result"] == summary
    await runtime.stop()


MALLOC = "can't turn off malloc stack logging because it was not enabled."


def test_macos_malloc_notice_from_children_is_dropped_and_their_errors_kept(caplog):
    """The owner's terminal: a line of macOS's malloc (cf. copilot-cli#4375) each time a Python
    of an MCP server started, as the SDK logs each line of the Copilot runtime's stderr as a
    warning; Claude's stderr took it for its last words. Dropped, and only it: an error stays."""
    notice = f"python3(12345) MallocStackLogging: {MALLOC}"
    error = "Error: MCP server acme could not start: spawn uvx ENOENT"
    written = f"copilot(4242) MallocStackLogging: {MALLOC}\n{notice}\n{error}\n"
    process = subprocess.Popen(
        [sys.executable, "-c", f"import sys; sys.stderr.write({written!r})"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )  # fmt: skip
    caplog.set_level(logging.WARNING, logger="copilot._jsonrpc")
    client = JsonRpcClient(process)
    client._running = True  # As its thread reads the runtime's stderr once started.
    client._stderr_loop()
    process.wait()
    assert [r.getMessage() for r in caplog.records] == [f"[CLI] {error}"]
    # And in the error the SDK raises once the runtime ended, which the log shows (0.1.63:
    # "CLI process exited with code -15\nstderr: copilot(46627) MallocStackLogging: …").
    assert client._get_process_exit_error() == f"CLI process exited with code 0\nstderr: {error}"
    claude = SimpleNamespace(stderr=[], worker="w1")
    for line in (error, notice):
        ClaudeWorker.on_stderr(claude, line)  # type: ignore[arg-type]
    assert claude.stderr == [error]
    assert not backend_module.malloc_notice(f"python3(1) MallocStackLogging: {MALLOC} {error}")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
async def test_a_cli_ended_by_ctrl_c_leaves_no_traceback_and_one_that_crashed_does(caplog):
    """Launch bug bash (RS-4): Ctrl+C in the terminal reaches Copilot's CLI too (the same process
    group), so the requests Chief of Staff makes as it stops failed, and the SDK printed each
    one's traceback ("ProcessExitedError: CLI process exited with code -2"). Now none for a CLI
    ended by a signal; one that exits by itself keeps them."""
    caplog.set_level(logging.WARNING, logger="copilot._jsonrpc")

    async def asked_after(ending: str) -> list[str]:
        process = await asyncio.to_thread(
            subprocess.Popen, [sys.executable, "-c", ending],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        await asyncio.to_thread(process.wait)
        client = JsonRpcClient(process)
        client._loop = asyncio.get_running_loop()  # (No reader: its write finds the CLI ended.)
        caplog.clear()
        with pytest.raises(Exception, match="CLI process exited") as failed:
            await client.request("session.destroy", {"sessionId": "s1"})
        return [str(failed.value), *[r.getMessage() for r in caplog.records if r.exc_info]]

    interrupted = "import os, signal; signal.signal(signal.SIGINT, signal.SIG_DFL); "
    interrupted += "os.kill(os.getpid(), signal.SIGINT)"
    assert await asked_after(interrupted) == ["CLI process exited with code -2"]
    assert await asked_after("raise SystemExit(3)") == [
        "CLI process exited with code 3",
        "JsonRpcClient.request JSON-RPC request finished",
    ]


@needs_sh
async def test_a_tool_that_ends_as_its_session_is_let_go_leaves_no_traceback(
    tmp_path, monkeypatch, caplog
):
    """Chief of Staff stopped while the Router was in one of its tools: the tool ended as the
    session was let go of, its result went to a Copilot that held it no longer, and the terminal
    showed the SDK's traceback (JsonRpcError … "Session not found"). Nobody waits for it: not
    sent. With the real SDK and a stand-in CLI. A session Copilot lost by itself keeps its
    traceback, and so does one opened again."""
    caplog.set_level(logging.WARNING)
    log = tmp_path / "requests"
    monkeypatch.setenv("FAKE_COPILOT_REQUESTS", str(log))
    monkeypatch.setenv("FAKE_COPILOT_CALLS", "look")
    cli = fake_copilot(tmp_path / "bin" / "copilot", "1.0.112", 3)
    answering = "session.tools.handlePendingToolCall"

    async def ends(lets_go: bool, again: bool = False) -> list[str]:
        """The tracebacks a tool's end leaves, its session being let go of then or not."""
        log.write_text("")
        caplog.clear()
        running, end = asyncio.Event(), asyncio.Event()

        async def look(_):
            running.set()
            await end.wait()
            return ToolResult(text_result_for_llm="looked")

        options = {"tools": [Tool("look", "Looks.", look)], "working_directory": str(tmp_path),
                   "on_permission_request": lambda *_: None}  # fmt: skip
        backend = backend_module.copilot_backend(cli)
        await backend.start()
        try:
            session = await backend.create_session(session_id="s1", name="x", **options)
            if again:
                await session.disconnect()
                running.clear()
                session = await backend.resume_session("s1", **options)
            await asyncio.wait_for(running.wait(), 30)
            letting = asyncio.ensure_future(session.disconnect()) if lets_go else None
            for _ in range(500 if letting else 0):
                if requests_of(log, "session.detach"):
                    break
                await asyncio.sleep(0.01)
            end.set()
            for _ in range(500):
                if letting.done() if letting else requests_of(log, answering):
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)
            return [str(record.exc_info[1]) for record in caplog.records if record.exc_info]
        finally:
            await backend.stop()

    assert await ends(lets_go=True) == []
    assert not requests_of(log, answering)
    lost = f"Request {answering} failed with message: Session not found for sessionId: s1"
    monkeypatch.setenv("FAKE_COPILOT_REFUSE", json.dumps({answering: lost}))
    assert await ends(lets_go=False) == [f"JSON-RPC Error -32603: {lost}"]
    assert await ends(lets_go=False, again=True) == [f"JSON-RPC Error -32603: {lost}"]


# Copilot's answer when its catalog of models times out on a slow network (live, 0.1.65).
CATALOG_TIMED_OUT = (
    'Request models.list failed with message: GenericFailure, {"kind":"network","message":'
    '"Model catalog request timed out after 30000ms"}'
)
# And when it is signed out.
CATALOG_SIGNED_OUT = (
    "Request models.list failed with message: Not authenticated. Please authenticate first."
)
CATALOG_FAULT = "Request models.list failed with message: Unexpected token '<' in JSON"


@needs_sh
async def test_a_catalog_of_models_timed_out_leaves_no_traceback_and_a_fault_does(
    tmp_path, monkeypatch, caplog
):
    """Live, 0.1.65 (a slow network): Copilot's catalog of models timed out as Chief of Staff
    started, and the terminal showed the SDK's traceback for it (JsonRpcError … models.list …
    "kind":"network"). With the real SDK and a stand-in CLI: none for a failure of the
    network, nor for a Copilot that is signed out; one of another kind keeps it."""
    caplog.set_level(logging.WARNING)
    cli = fake_copilot(tmp_path / "bin" / "copilot", "1.0.112", 3)

    async def listed(refusal: str) -> list[str]:
        monkeypatch.setenv("FAKE_COPILOT_REFUSE", json.dumps({"models.list": refusal}))
        backend = backend_module.copilot_backend(cli)
        await backend.start()
        caplog.clear()
        try:
            with pytest.raises(Exception, match=r"models\.list failed"):
                await backend.list_models()
        finally:
            await backend.stop()
        return [record.getMessage() for record in caplog.records if record.exc_info]

    assert await listed(CATALOG_TIMED_OUT) == []
    assert await listed(CATALOG_SIGNED_OUT) == []
    assert await listed(CATALOG_FAULT) == ["JsonRpcClient.request JSON-RPC request finished"]


class Catalog(FakeClient):
    """Copilot's catalog of models, until `fails`: then a read fails as the SDK's does (its
    warning with the traceback, then raised)."""

    def __init__(self):
        super().__init__()
        self.fails: BaseException | None = None

    async def list_models(self):
        if self.fails is None:
            return await super().list_models()
        try:
            raise self.fails
        except Exception:
            said = {"method": "models.list", "request_id": "7", "status": "failed"}
            logging.getLogger("copilot._jsonrpc").warning(
                "JsonRpcClient.request JSON-RPC request finished", extra=said, exc_info=True
            )
            raise


def terminal(caplog) -> list[str]:
    """What reaches the terminal: warnings and above (no handler of Chief of Staff's own)."""
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


async def test_the_model_catalog_unread_for_the_network_is_a_line_once_and_the_last_list_stands(
    tmp_path, caplog
):
    """A failure of the network reading Copilot's catalog of models (it timed out, the
    connection went): one calm line, once for its reason, no traceback; the last list known
    stands. Nothing known yet, it says so plainly (the page's ask: answered quietly). Another
    failure is raised as before, its traceback kept."""
    from copilot._jsonrpc import JsonRpcError

    caplog.set_level(logging.DEBUG)
    client = Catalog()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        known = await runtime.available_models()
        assert known
        client.fails = JsonRpcError(-32603, CATALOG_TIMED_OUT)
        caplog.clear()
        for _ in range(3):
            runtime.models_cache = (0.0, runtime.models_cache[1])  # (Old: read again.)
            assert await runtime.available_models() == known
        assert terminal(caplog) == [
            "Copilot's models could not be listed (Model catalog request timed out after "
            "30000ms); the last list stands."
        ]
        assert not [record for record in caplog.records if record.exc_info]
        client.fails = ConnectionResetError("Copilot stopped answering.")
        caplog.clear()
        runtime.models_cache = (0.0, known)
        assert await runtime.available_models() == known
        assert terminal(caplog) == [
            "Copilot's models could not be listed (Copilot stopped answering.); the last list "
            "stands."
        ]
        # Read again, then failing for the first reason again: said again.
        client.fails = None
        runtime.models_cache = (0.0, known)
        assert await runtime.available_models() == known
        client.fails = JsonRpcError(-32603, CATALOG_TIMED_OUT)
        caplog.clear()
        runtime.models_cache = (0.0, known)
        await runtime.available_models()
        assert len(terminal(caplog)) == 1
        # Nothing known yet (as at a start): said plainly, raised for whoever asked.
        runtime.models_cache = (0.0, [])
        with pytest.raises(RuntimeError, match=r"^Copilot's models could not be listed: Model"):
            await runtime.available_models()
        assert not [record for record in caplog.records if record.exc_info]
        # A fault: raised as before, and the SDK's traceback stays.
        client.fails = JsonRpcError(-32603, CATALOG_FAULT)
        caplog.clear()
        with pytest.raises(JsonRpcError):
            await runtime.available_models()
        faults = [record.getMessage() for record in caplog.records if record.exc_info]
        assert faults == ["JsonRpcClient.request JSON-RPC request finished"]
    finally:
        await runtime.stop()


def runtimes(root: Path, versions: list[str]) -> int:
    """The SDK's cached Copilot runtimes of these versions (a file each); their bytes."""
    for index, version in enumerate(versions):
        bundle = root / version / "prebuilds" / "darwin-arm64"
        bundle.mkdir(parents=True)
        (bundle / "copilot-runtime").write_bytes(b"x" * (100 + index))
    return sum(100 + index for index in range(len(versions)))


def program(root: Path, version: str) -> Path:
    """A version's runtime as a program that runs (it waits)."""
    path = root / version / "prebuilds" / "darwin-arm64" / "copilot-runtime"
    path.write_text("#!/bin/sh\nsleep 30\n")
    path.chmod(0o755)
    return path


def left_there(root: Path) -> list[str]:
    return sorted(entry.name for entry in root.iterdir() if not entry.name.startswith("."))


async def test_only_old_runtimes_chief_of_staff_set_up_go(tmp_path, monkeypatch):
    """Launch bug bash (NU13; the owner's decision): each Copilot runtime set up in the SDK's
    cache (about 180 MB) stayed for good: 827 MB of four versions on the owner's machine. The
    cache is every SDK program's, though (code review of the first fix): only versions Chief of
    Staff set up itself (`ours`) go, once older than the one before its own; never the SDK's own
    default (another program, or its library in another program's process, runs it), one not
    Chief of Staff's, one a program runs, nor a newer one."""
    import copilot._cli_version as cli_version

    monkeypatch.setattr(backend_module, "FALLBACK_CLI", "1.0.112")
    monkeypatch.setattr(cli_version, "CLI_VERSION", "1.0.105")
    root = tmp_path / "cli"
    versions = ["1.0.103", "1.0.104", "1.0.105", "1.0.106", "1.0.107", "1.0.108", "1.0.112",
                "1.0.120"]  # fmt: skip
    runtimes(root, versions)
    (root / ".runtime-bundle-x1y2").mkdir()  # (The SDK's download under way.)
    (root / ".chiefofstaff-old-1.0.99").mkdir()  # (A deletion a stop cut short.)
    running = root / "1.0.104" / "prebuilds" / "darwin-arm64" / "copilot-runtime"
    table = {1: (0, "/sbin/launchd"), 4242: (1, f"{running} --headless --stdio")}
    monkeypatch.setattr(backend_module, "process_table", lambda: table)
    ours = {"1.0.103", "1.0.104", "1.0.105", "1.0.107", "1.0.108", "1.0.112"}  # (Not 1.0.106.)
    left = backend_module.tidy_runtimes(root, ours)
    assert left["deleted"] == ["1.0.103", "1.0.107"]
    assert left_there(root) == ["1.0.104", "1.0.105", "1.0.106", "1.0.108", "1.0.112", "1.0.120"]
    assert left["versions"] == left_there(root) and left["path"] == str(root)
    assert sorted(entry.name for entry in root.iterdir() if entry.name.startswith(".")) == [
        ".runtime-bundle-x1y2"
    ], "a cut-short deletion of its own goes; the SDK's download under way stays"
    assert left["size"] == sum(100 + versions.index(name) for name in left["versions"])
    assert backend_module.tidy_runtimes(None, ours) == {}
    assert backend_module.tidy_runtimes(root)["deleted"] == [], "none of its own: none goes"


@pytest.mark.skipif(sys.platform == "win32", reason="ps, and a shell script as the runtime")
async def test_no_runtime_goes_while_what_runs_cant_be_read(tmp_path, monkeypatch):
    """Code review of the first fix: `ps` missing (or failing) read as "nothing runs", so a
    running runtime was deleted. Now nothing goes then; and what runs is read again before each
    deletion (one that started meanwhile stays)."""
    import copilot._cli_version as cli_version

    monkeypatch.setattr(backend_module, "FALLBACK_CLI", "1.0.112")
    monkeypatch.setattr(cli_version, "CLI_VERSION", "1.0.100")
    root = tmp_path / "cli"
    runtimes(root, ["1.0.104", "1.0.105", "1.0.107", "1.0.108", "1.0.112"])
    ours = {"1.0.104", "1.0.105", "1.0.107", "1.0.108", "1.0.112"}
    runs = await asyncio.to_thread(subprocess.Popen, [str(program(root, "1.0.104"))])
    path = os.environ["PATH"]
    try:
        monkeypatch.setenv("PATH", str(tmp_path / "no-ps"))
        assert backend_module.process_table() == {}
        assert backend_module.tidy_runtimes(root, ours)["deleted"] == []
        assert left_there(root) == ["1.0.104", "1.0.105", "1.0.107", "1.0.108", "1.0.112"]
        monkeypatch.setenv("PATH", path)
        # Read again before each: 1.0.107 starts while 1.0.105 is deleted.
        real, reads = backend_module.process_table, []

        def table():
            reads.append(1)
            found = real()
            if len(reads) > 2:
                found[1] = (0, f"{root / '1.0.107' / 'prebuilds'} --headless")
            return found

        monkeypatch.setattr(backend_module, "process_table", table)
        left = backend_module.tidy_runtimes(root, ours)
        assert left["deleted"] == ["1.0.105"], "1.0.104 runs; 1.0.107 started meanwhile"
        assert left_there(root) == ["1.0.104", "1.0.107", "1.0.108", "1.0.112"]
    finally:
        runs.kill()
        await asyncio.to_thread(runs.wait)


async def test_chief_of_staff_records_its_own_runtime_and_tidies_once(tmp_path, monkeypatch):
    """Once its own runtime (FALLBACK_CLI) is set up in this process, Chief of Staff records it
    in its store as one it set up, deletes old ones it recorded (in the background, once a
    process), and Storage counts what is left."""
    from chiefofstaff import runtime as runtime_module

    monkeypatch.setattr(backend_module, "FALLBACK_CLI", "1.0.112")
    fresh = tmp_path / "cli"
    runtimes(fresh, ["1.0.106", "1.0.107", "1.0.108", "1.0.112"])
    monkeypatch.setattr(compat, "sdk_cache_root", lambda: fresh)
    monkeypatch.setattr(backend_module, "process_table", lambda: {1: (0, "/sbin/launchd")})
    monkeypatch.setattr(backend_module, "TIDY", True)
    monkeypatch.setattr(backend_module, "TIDYING", threading.Lock())
    monkeypatch.setattr(backend_module, "TIDIED", {})
    set_up: concurrent.futures.Future[str] = concurrent.futures.Future()
    monkeypatch.setattr(backend_module, "PROVISIONED", {"1.0.112": set_up})
    harness = Harness(tmp_path / "data")
    harness.store.set(runtime_module.COPILOT_RUNTIMES, json.dumps(["1.0.107"]))
    runtime = await harness.connect()
    try:
        tidying = asyncio.ensure_future(runtime.tidy_runtimes())
        await asyncio.sleep(0.1)
        assert not tidying.done() and left_there(fresh)[0] == "1.0.106", "not before it is set up"
        set_up.set_result(str(fresh / "1.0.112"))
        await tidying
        assert left_there(fresh) == ["1.0.106", "1.0.108", "1.0.112"]
        assert json.loads(harness.store.get(runtime_module.COPILOT_RUNTIMES) or "") == [
            "1.0.107", "1.0.112"
        ]  # fmt: skip
        assert backend_module.TIDIED["deleted"] == ["1.0.107"]
        assert runtime.storage.report()["runtimes"]["versions"] == ["1.0.106", "1.0.108", "1.0.112"]
        backend_module.TIDIED.clear()
        await runtime.tidy_runtimes()
        assert backend_module.TIDIED == {}, "once a process"
    finally:
        await runtime.stop()


# What libdispatch hands macOS's allocator when the kernel reports critical memory pressure
# (NOTE_MEMORYSTATUS_PRESSURE_CRITICAL): from then on, the child of each fork() of this process
# writes the notice on the stderr it inherited, before its own redirections.
MEMORY_PRESSURE = (
    "import ctypes, sys\n"
    "if sys.platform == 'darwin':\n"
    "    event = ctypes.CDLL(None).malloc_memory_event_handler\n"
    "    event.argtypes = [ctypes.c_ulong]\n"
    "    event(4)\n"
)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's allocator")
def test_after_memory_pressure_what_chief_of_staff_runs_puts_no_notice_in_its_terminal(tmp_path):
    """The owner's terminal (0.1.63, macOS 27): dozens of "python(81215) MallocStackLogging: …"
    lines right after "Application startup complete.", from no MCP server: once macOS had
    reported memory pressure to Chief of Staff, each command it ran (ps, git, gh, Copilot, a
    worker's supervisor) wrote one on its stderr as it started, `stderr=PIPE` or not. None now,
    and all else it says is there, in its order, in color as before (a terminal: a pty here)."""
    import pty

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    run = MEMORY_PRESSURE + "from chiefofstaff.cli import main\nsys.exit(main())\n"
    terminal, its_side = pty.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", run, "--demo", "--no-browser", "--port", str(port),
         "--data-dir", str(tmp_path / "data")],
        stdin=its_side, stdout=its_side, stderr=its_side, start_new_session=True,
        env={**os.environ, "CHIEFOFSTAFF_UPDATE_CHECK": "0"},
    )  # fmt: skip
    os.close(its_side)
    shown = b""

    def read(until: bytes, seconds: float) -> None:
        nonlocal shown
        deadline = time.monotonic() + seconds
        while until not in shown and time.monotonic() < deadline:
            if select.select([terminal], [], [], 0.2)[0]:
                try:
                    chunk = os.read(terminal, 65536)
                except OSError:  # (Every writer gone: EIO on macOS.)
                    return
                if not chunk:
                    return
                shown += chunk

    try:
        read(b"Application startup complete.", 60)
        read(b"\xff", 1)  # What it runs once started.
    finally:
        process.send_signal(signal.SIGINT)
        read(b"Finished server process", 30)
        if process.poll() is None:
            process.kill()
        process.wait(10)
        os.close(terminal)
    said = shown.decode(errors="replace").replace("\r\n", "\n")
    assert "MallocStackLogging" not in said
    assert said.index("Private launch URL") < said.index("Started server process"), said
    assert "\x1b[32mINFO\x1b[0m:     Application shutdown complete.\n" in said, said


needs_terminal_relay = pytest.mark.skipif(
    sys.platform != "darwin", reason="only macOS starts the terminal stderr relay"
)


@needs_terminal_relay
def test_the_terminals_relay_drops_only_the_notice_and_keeps_even_a_crashs_last_words():
    """Chief of Staff's stderr through stderr_relay: the notice of each child it starts as
    Chief of Staff starts them (ps, git: their output captured; a worker's supervisor, on asyncio;
    the SDK's Copilot runtime), and of a grandchild that inherits it, dropped; that grandchild's
    error, Chief of Staff's own log, and what it writes right before dying, kept, in order."""
    error = "Error: MCP server acme could not start: spawn uvx ENOENT"
    written = f"python3(12345) MallocStackLogging: {MALLOC}\n{error}\n"
    grandchild = f"import sys; sys.stderr.write({written!r})"
    child = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {grandchild!r}])"
    run = MEMORY_PRESSURE + (
        "import asyncio, logging, os, subprocess\n"
        "from chiefofstaff import stderr_relay\n"
        "stderr_relay.start()\n"
        "subprocess.run(['/bin/sh', '-c', ':'], capture_output=True, check=True)\n"
        "async def supervisor():\n"
        "    process = await asyncio.create_subprocess_exec(\n"
        "        '/bin/sh', '-c', ':', stdin=-1, stdout=-1, stderr=-1)\n"
        "    await process.communicate()\n"
        "asyncio.run(supervisor())\n"
        "subprocess.Popen(['/bin/sh', '-c', ':'], stdin=-1, stdout=-1, stderr=-1).communicate()\n"
        f"subprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
        "logging.getLogger('chiefofstaff').error('Copilot runtime failed to start')\n"
        "sys.stderr.flush()\n"
        "os.write(2, b'Fatal Python error: Segmentation fault\\n')\n"
        "os._exit(70)  # As a crash: nothing flushed, no exit handler.\n"
    )
    done = subprocess.run([sys.executable, "-c", run], capture_output=True, text=True, timeout=60)
    assert done.returncode == 70, done.stderr
    assert done.stderr.splitlines() == [
        error, "Copilot runtime failed to start", "Fatal Python error: Segmentation fault"
    ]  # fmt: skip


# A Chief of Staff (as its __main__ starts it, its stderr through the relay), and a child of it
# that writes on the stderr and stdout it inherits.
RELAYED = MEMORY_PRESSURE + (
    "import os, subprocess\nfrom chiefofstaff import stderr_relay\nstderr_relay.start()\n"
)
CHILD = (
    "import sys\nif sys.stdout:\n    sys.stdout.write('child out\\n')\n    sys.stdout.flush()\n"
    f'sys.stderr.write("python3(12345) MallocStackLogging: {MALLOC}\\nError: a child\\n")'
)
RUN_CHILD = (
    f"subprocess.run([sys.executable, '-c', {CHILD!r}], stdin=subprocess.DEVNULL, check=True)\n"
)


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS should start the terminal relay")
def test_off_macos_the_cli_leaves_its_stderr_and_its_childs_alone(tmp_path, monkeypatch, capfd):
    from chiefofstaff.cli import main

    # A spawn can fail silently: catch the attempt even on a runner that can't start a relay.
    monkeypatch.setattr(stderr_relay, "start", lambda: pytest.fail("unexpected terminal relay"))
    monkeypatch.setattr(sys, "argv", ["chiefofstaff", "--data-dir", str(tmp_path), "--port", "1"])
    with pytest.raises(SystemExit) as stopped:
        main()  # Port validation is after the platform gate, but starts no service.
    assert stopped.value.code == 2
    subprocess.run([sys.executable, "-c", CHILD], check=True)
    lines = capfd.readouterr().err.splitlines()
    assert lines[-3].endswith("error: Choose a port between 1024 and 65535.")
    assert lines[-2:] == [f"python3(12345) MallocStackLogging: {MALLOC}", "Error: a child"]


def output_until_closed(read: int, wait: float = 30) -> bytes:
    """All a pipe gives until every writer has closed it (at most `wait` seconds)."""
    got: list[bytes] = []

    def reading():
        with os.fdopen(read, "rb") as pipe:
            got.append(pipe.read())

    reader = threading.Thread(target=reading, daemon=True)
    reader.start()
    reader.join(wait)
    assert got, "its stderr never closed"
    return got[0]


@needs_terminal_relay
@pytest.mark.parametrize("closed", ["<&-", ">&-"], ids=["stdin", "stdout"])
def test_with_stdin_or_stdout_closed_what_chief_of_staff_says_on_stderr_still_shows(closed):
    """Started with its stdin closed (`chiefofstaff --demo <&-`: no stderr line at all) or its
    stdout: where stderr went was kept in the free descriptor 0 or 1, which the relay's own
    redirections took over, and every line, an error too, was lost without a word. Its relay
    needs neither: the notice is dropped there too."""
    run = RELAYED + "print('Copilot runtime failed to start', file=sys.stderr)\n" + RUN_CHILD
    done = subprocess.run(
        ["/bin/sh", "-c", f'exec "$0" -c "$1" {closed}', sys.executable, run],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert done.stderr.splitlines() == ["Copilot runtime failed to start", "Error: a child"]


@needs_terminal_relay
def test_a_write_its_terminal_refuses_for_a_while_loses_nothing_after_it():
    """Its terminal left non-blocking by another program (macOS's "Errno 35"), or read late:
    the relay's first refused write (EAGAIN) silenced all that came after it, a crash's
    traceback too. It waits until it can write, and goes on."""
    size = 200_000
    run = RELAYED + (
        f"print('x' * {size}, file=sys.stderr)\n"
        "print('Traceback (most recent call last): the line after it', file=sys.stderr)\n"
    )
    read, write = os.pipe()
    os.set_blocking(write, False)
    process = subprocess.Popen(
        [sys.executable, "-c", run],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=write,
    )  # fmt: skip
    os.close(write)
    time.sleep(1)  # Read late: the pipe is full meanwhile.
    said = output_until_closed(read).decode().splitlines()
    assert process.wait(30) == 0
    assert said == ["x" * size, "Traceback (most recent call last): the line after it"]


@needs_terminal_relay
def test_detached_into_a_log_with_2_1_its_lines_keep_their_order(tmp_path):
    """The owner's detached instance (`>> ~/.cache/chiefofstaff-8766.log 2>&1`), and a
    terminal: stdout straight there and stderr through the relay, a line on stderr came a hop
    late, after the stdout lines that followed it (the "Private launch URL" banner). Where they
    are one file, both go through it, in the order written; nothing lost but the notice."""
    log = tmp_path / "chiefofstaff-8766.log"
    log.write_text("an earlier run\n")
    lines = [f"{'stdout' if n % 2 else 'stderr'} {n}" for n in range(40)]
    run = (
        RELAYED
        + "".join(f"print({line!r}, file=sys.{line.split()[0]}, flush=True)\n" for line in lines)
        + RUN_CHILD
        + "print('Finished server process', file=sys.stderr)\n"
    )
    done = subprocess.run(
        ["/bin/sh", "-c", 'exec "$0" -c "$1" >> "$2" 2>&1', sys.executable, run, str(log)],
        timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, log.read_text()
    assert log.read_text().splitlines() == [
        "an earlier run", *lines, "child out", "Error: a child", "Finished server process"
    ]  # fmt: skip


@needs_terminal_relay
def test_when_the_relay_is_killed_chief_of_staff_writes_straight_there_again():
    """The relay killed while Chief of Staff runs: Chief of Staff neither hangs nor dies of the
    pipe nobody reads (SIGPIPE); what it and its children say next goes where it went."""
    run = (
        RELAYED
        + (
            "import signal\n"
            "print('before', file=sys.stderr)\n"
            "sys.stdin.readline()\n"
            "os.kill(stderr_relay.RELAY.pid, signal.SIGKILL)\n"
            "assert stderr_relay.RELAY.ended.wait(10)\n"
            "print('after', file=sys.stderr)\n"
        )
        + RUN_CHILD
    )
    process = subprocess.Popen(
        [sys.executable, "-c", run],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )  # fmt: skip
    assert process.stdin and process.stderr
    assert process.stderr.readline() == b"before\n"
    process.stdin.write(b"go\n")
    process.stdin.close()
    said = output_until_closed(process.stderr.fileno()).decode().splitlines()
    assert process.wait(30) == 0
    assert said[0] == "after" and said[-1] == "Error: a child", said


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX standard error")
def test_a_relay_whose_terminal_is_gone_says_so_and_reads_on():
    """Its terminal closed (EIO) or its reader gone (EPIPE): the relay tells Chief of Staff,
    which writes there itself again (Relay.watch), and reads on to the end, so that no child
    that shares the pipe is stopped by a write nobody reads."""
    source, writer = os.pipe()
    gone, target = os.pipe()
    status, told = os.pipe()
    os.close(gone)
    os.write(writer, b"Error: one\n")
    os.write(writer, b"Error: two\n")
    os.close(writer)
    stderr_relay.relay(source, target, told)  # Returns once every writer is gone.
    assert os.read(status, 1) == b"!"
    for descriptor in (source, target, status, told):
        os.close(descriptor)


def after_its_terminal_closed(log: Path, code: str, before: str = "") -> list[str]:
    """`code` run as a detached Chief of Staff runs (`nohup chiefofstaff >> log 2>&1 &` from
    Terminal: its stdin that terminal, its stdout and stderr the log, SIGHUP ignored), once its
    window has closed (the terminal's session leader, its shell, exits) and macOS has revoked that
    terminal: fd 0 stays open, but fstat() on it fails (EBADF). `before` runs before that. The
    log's lines once one says "DONE" (60 s at most: a loaded machine)."""
    import pty

    terminal, its_side = pty.openpty()
    name = os.ttyname(its_side)
    os.close(its_side)
    detached = (
        "import os, sys, time\n" + before + "print('started', flush=True)\n"
        "deadline = time.monotonic() + 20\n"
        "while time.monotonic() < deadline:\n"
        "    try:\n"
        "        os.fstat(0)\n"
        "    except OSError:\n"
        "        break\n"
        "    time.sleep(0.02)\n"
    ) + code
    shell = (
        "import fcntl, os, signal, subprocess, sys, termios, time\n"
        f"terminal = os.open({name!r}, os.O_RDWR)\n"
        "fcntl.ioctl(terminal, termios.TIOCSCTTY, 0)\n"
        "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
        f"log = open({str(log)!r}, 'ab')\n"
        f"subprocess.Popen([sys.executable, '-c', {detached!r}], stdin=terminal, stdout=log,"
        " stderr=log)\n"
        "deadline = time.monotonic() + 60\n"
        f"while b'started' not in open({str(log)!r}, 'rb').read():\n"
        "    assert time.monotonic() < deadline\n"
        "    time.sleep(0.02)\n"
    )
    log.write_text("")
    try:
        subprocess.run(
            [sys.executable, "-c", shell], start_new_session=True, check=True, timeout=120
        )
        deadline = time.monotonic() + 60
        while "DONE" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        os.close(terminal)
    return log.read_text().splitlines()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS revokes a closed window's terminal")
def test_a_detached_instance_whose_terminal_closed_still_starts_its_relay(tmp_path):
    """`nohup chiefofstaff >> log 2>&1 &` from Terminal, its window closed since: its stdin, that
    terminal, is revoked (open, but fstat() fails), and a new start's relay (an update's:
    restart_into) refused to start for that stdin, which it never uses: the notices came back."""
    code = (
        RELAYED.replace("stderr_relay.start()\n", "")
        + "print('relay:', stderr_relay.start() is not None, file=sys.stderr)\n"
        + RUN_CHILD
        + "print('DONE', file=sys.stderr)\n"
    )
    said = after_its_terminal_closed(tmp_path / "chiefofstaff-8766.log", code)
    assert said == ["started", "relay: True", "child out", "Error: a child", "DONE"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS revokes a closed window's terminal")
def test_an_update_starts_again_a_detached_instance_whose_terminal_closed(tmp_path):
    """The same instance updated in the app (restart_into): the new version that takes its place
    (execve) died as Python started ("Fatal Python error: init_sys_streams … Bad file
    descriptor"), on its stdin, that revoked terminal; nothing ran in its place. It starts, with
    /dev/null for that stdin, its relay on."""
    started = (
        "import sys\nfrom chiefofstaff import stderr_relay\n"
        "print('started again; relay:', stderr_relay.start() is not None, file=sys.stderr)\n"
        "print('DONE', file=sys.stderr)\n"
    )
    update = (
        "from pathlib import Path\n"
        "from chiefofstaff.__main__ import restart_into\n"
        "from chiefofstaff.updates import Launch\n"
        f"restart_into(Launch('uvx', 'uvx chiefofstaff', (sys.executable, '-c', {started!r})),"
        f" 'k' * 43, Path({str(tmp_path)!r}))\n"
    )
    relayed = "from chiefofstaff import stderr_relay\nstderr_relay.start()\n"
    said = after_its_terminal_closed(tmp_path / "chiefofstaff-8766.log", update, before=relayed)
    assert said == [
        "started", "Updating Chief of Staff and starting it again…", "started again; relay: True",
        "DONE",
    ]  # fmt: skip


async def test_a_sessions_history_with_an_event_it_cant_read_is_read(tmp_path):
    """A session's history (session.getMessages) failed whole for one event this SDK can't
    read: now that one is of unknown type, the others as they were."""
    from copilot.session import CopilotSession

    base = {"id": "487eb139-0676-4770-8020-ef48129cc1d3", "timestamp": "2026-11-19T06:05:04Z"}

    class Rpc:
        async def request(self, method, params):
            return {"events": [{**base, "type": "session.idle", "data": None},
                               {**base, "type": "session.idle", "data": {}}]}  # fmt: skip

    session = CopilotSession.__new__(CopilotSession)
    session._client = Rpc()  # type: ignore[attr-defined]
    session.session_id = "s1"
    events = await session.get_events()
    assert [event.type for event in events] == [
        SessionEventType.UNKNOWN,
        SessionEventType.SESSION_IDLE,
    ]
