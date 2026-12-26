"""0.1.80, r80-shutdown-hang: the owner's Chief of Staff (0.1.78, then 0.1.79) never exited on
SIGTERM. Its listener closed ("Shutting down", "Waiting for application shutdown."), then the
Slack watcher logged "Slack watcher failed: Slack MCP call slack_search_public_and_private failed:
ClosedResourceError" and nothing more: the stop's cancel had reached it inside Slack's MCP client,
whose session teardown (mcp over anyio) turned it into ClosedResourceError; SlackMcp.call said that
as a SlackError, the watcher's loop took it for a failed poll and went on, and SlackSource.stop()
waited for that loop with no deadline. Runtime.stop() never reached Copilot's processes, which
stayed alive; a second SIGTERM did nothing; SIGKILL ended it. A stop is bounded now, end to end."""

import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import anyio
import pytest
from conftest import FakeSlackMcp, FakeTokens
from test_send import free_port
from test_slack_source import FakeHost

from chiefofstaff import __main__ as main_module
from chiefofstaff import runtime as runtime_module
from chiefofstaff.models import Settings
from chiefofstaff.processes import process_table
from chiefofstaff.sources.slack import SEARCH_TOOL, SlackError, SlackMcp, SlackSource
from chiefofstaff.store import Store


class TornDown:
    """A session of Slack's MCP client as it is at a stop: the cancel arrives while mcp's task
    group tears the session down, and comes out as anyio's ClosedResourceError (the owner's log:
    "Error parsing JSON response … ClosedResourceError"; tests/r80 probes: 12 of 150 cancels)."""

    def __init__(self):
        self.started = asyncio.Event()

    async def call_tool(self, name, arguments):
        self.started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise anyio.ClosedResourceError from None


async def test_a_cancel_slacks_mcp_client_turns_into_an_error_is_still_a_cancel():
    mcp = SlackMcp(lambda: "xoxp-test", url="http://127.0.0.1:9/mcp", api="")
    session = TornDown()

    @asynccontextmanager
    async def connect():
        yield session

    mcp.connect = connect  # type: ignore[method-assign]
    task = asyncio.create_task(mcp.call(SEARCH_TOOL, {"query": "to:me"}))
    await asyncio.wait_for(session.started.wait(), 5)
    task.cancel()
    await asyncio.wait({task}, timeout=5)
    assert task.done() and task.cancelled(), task.done() and task.exception()


class LosesTheCancel(FakeSlackMcp):
    """Slack as the owner's watcher met it at the stop: its search, cut short by the stop's
    cancel, came back as v0.1.79's SlackMcp.call said it (the log's last line)."""

    def __init__(self):
        super().__init__()
        self.searching = asyncio.Event()
        self.losing = True

    async def call(self, name, arguments):
        if name == SEARCH_TOOL and self.losing:
            self.calls.append((name, arguments))
            self.searching.set()
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                if not self.losing:
                    raise
                raise SlackError(
                    "Slack MCP call slack_search_public_and_private failed: ClosedResourceError"
                ) from None
        return await super().call(name, arguments)


async def test_a_stop_ends_the_slack_watcher_whatever_its_client_raises(tmp_path):
    store = Store(tmp_path / "data")
    store.save_settings(Settings(slack_enabled=True))
    store.set("slack_cursor", str(time.time()))  # (Its polls search at once.)
    mcp = LosesTheCancel()
    slack = SlackSource(store, FakeHost(store), tokens=FakeTokens(), mcp=mcp)
    await slack.start()
    await asyncio.wait_for(mcp.searching.wait(), 10)
    stopper = asyncio.ensure_future(slack.stop())
    try:
        done, _ = await asyncio.wait({stopper}, timeout=5)
        assert stopper in done, "the stop waits for a watcher that went on as after a failed poll"
        assert slack.job and slack.job.done()
        asked = len(mcp.calls)
        await asyncio.sleep(1.5)
        assert len(mcp.calls) == asked, "nothing is asked of Slack once it stopped"
    finally:
        mcp.losing = False
        if slack.job:
            slack.job.cancel()
            await asyncio.wait({slack.job, stopper}, timeout=5)


class Stuck:
    """What never ends when told to, until released: each cancel is taken for something else."""

    def __init__(self):
        self.released = asyncio.Event()
        self.entered = 0

    async def __call__(self, *args, **kwargs):
        self.entered += 1
        while not self.released.is_set():
            with suppress(asyncio.CancelledError):
                await self.released.wait()


class StuckSource:
    def __init__(self, stuck: Stuck):
        self.stop = stuck

    async def start(self):
        pass


def command_of(pid: int) -> str:
    return process_table()[pid][1]


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX `sleep` as Copilot's process")
async def test_the_stop_ends_copilots_processes_by_its_deadline_whatever_hangs(
    harness, monkeypatch
):
    """A source whose stop never ends (as the Slack watcher's did), a GitHub watcher that never
    ends when cancelled while a gh call of it runs, and a Copilot that never answers its stop:
    Runtime.stop() still ends within its deadline, Copilot's processes and the gh call ended."""
    monkeypatch.setattr(runtime_module, "STOP_SECONDS", 4.0, raising=False)
    monkeypatch.setattr(runtime_module, "STOP_STEP_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(runtime_module, "STOP_AGENTS_SECONDS", 1.0, raising=False)
    runtime = await harness.connect()
    stuck = Stuck()
    runtime.sources.append(StuckSource(stuck))
    github = runtime.github
    if github.job:
        github.job.cancel()
        await asyncio.gather(github.job, return_exceptions=True)
    job = github.job = asyncio.ensure_future(stuck())
    copilot = await asyncio.create_subprocess_exec("sleep", "300")  # (Copilot's process.)
    call = await asyncio.create_subprocess_exec("sleep", "300")  # (A gh call under way.)
    github.running.add(call)
    try:
        for _ in range(50):  # (Seen in the process table once it runs.)
            if copilot.pid in process_table():
                break
            await asyncio.sleep(0.05)
        tree = {copilot.pid: command_of(copilot.pid)}
        harness.client.processes = lambda: tree  # type: ignore[method-assign]
        never = Stuck()
        harness.client.stop = never  # type: ignore[method-assign]
        stopper = asyncio.ensure_future(runtime.stop())
        try:
            done, _ = await asyncio.wait({stopper}, timeout=12)
            assert stopper in done, "the stop waits for what never ends"
            await asyncio.wait_for(copilot.wait(), 5)  # (Copilot's process ended.)
            await asyncio.wait_for(call.wait(), 5)  # (So did the gh call's.)
        finally:
            stuck.released.set()
            never.released.set()
            await asyncio.wait({stopper, job}, timeout=10)
    finally:
        for process in (copilot, call):
            if process.returncode is None:
                process.kill()
                await process.wait()


# Real processes: `chiefofstaff --demo` (no account) on a port of its own, stopped by SIGTERM; a
# sitecustomize puts in what hangs. A stop cut off ends with FORCED_EXIT, never 0 (T-1).
FORCED_EXIT = getattr(main_module, "FORCED_EXIT", "a status that is not 0")
LOSES = """
import asyncio, os
from chiefofstaff import demo
from chiefofstaff.sources.slack import SlackError
lost = []

async def list_tools(self):
    # Slack's MCP client, its session open (the watcher's first call), as it was at the owner's
    # stop: the stop's cancel comes back as an error, once.
    with open(os.environ["COS_TEST_MARK"], "w") as mark:
        mark.write("in Slack's client")
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        if lost:
            raise
        lost.append(1)
        raise SlackError("Slack MCP call list_tools failed: ClosedResourceError") from None

demo.DemoSlackMcp.list_tools = list_tools
"""
# A part of Chief of Staff whose stop takes each cancel for something else, for ever.
SWALLOWS = """
import asyncio, os
from chiefofstaff import habits

async def stop(self):
    with open(os.environ["COS_TEST_MARK"], "w") as mark:
        mark.write("stopping")
    while True:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass

habits.Habits.stop = stop
"""

# A part whose stop blocks Chief of Staff's own loop: no deadline of its stop can run.
BLOCKS = """
import os, time
from chiefofstaff import habits

async def stop(self):
    with open(os.environ["COS_TEST_MARK"], "w") as mark:
        mark.write("stopping")
    time.sleep(600)

habits.Habits.stop = stop
"""


class Demo:
    """A demo Chief of Staff with a sitecustomize; its output read as it comes."""

    def __init__(self, tmp_path: Path, site: str, **env: str):
        folder = tmp_path / "site"
        folder.mkdir()
        (folder / "sitecustomize.py").write_text(site)
        scratch = tmp_path / "tmp"
        scratch.mkdir()
        self.mark = tmp_path / "mark"
        self.lines: list[str] = []
        self.process = subprocess.Popen(
            [sys.executable, "-m", "chiefofstaff", "--demo", "--no-browser", "--port",
             str(free_port())],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env={**os.environ, "PYTHONPATH": str(folder), "TMPDIR": str(scratch),
                 "CHIEFOFSTAFF_UPDATE_CHECK": "0", "COS_TEST_MARK": str(self.mark), **env},
        )  # fmt: skip
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        assert self.process.stdout
        for line in self.process.stdout:
            self.lines.append(line.rstrip())

    def wait_for(self, check, seconds: float, what: str):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.1)
        raise AssertionError(f"{what} not within {seconds:g} s: {self.lines[-20:]}")

    def started(self):
        self.wait_for(lambda: any("Application startup complete" in x for x in self.lines), 60,
                      "started")  # fmt: skip

    def ended_within(self, seconds: float) -> bool:
        try:
            self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            return False
        return True

    def end(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_sigterm_ends_chief_of_staff_whose_slack_watcher_lost_the_stops_cancel(tmp_path):
    """The owner's stop (0.1.78, 0.1.79): SIGTERM while the Slack watcher is in Slack's client,
    which turns the cancel into an error. It exits, as a stop with nothing in the way does."""
    demo = Demo(tmp_path, LOSES)
    try:
        demo.started()
        demo.wait_for(demo.mark.exists, 60, "the Slack watcher in Slack's client")
        demo.process.send_signal(signal.SIGTERM)
        assert demo.ended_within(30), f"still running 30 s after SIGTERM: {demo.lines[-12:]}"
        # (uvicorn ends a stop by SIGTERM by raising it again, once the stop is over.)
        assert demo.process.returncode in (0, -signal.SIGTERM), demo.lines[-20:]
    finally:
        demo.end()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_stop_that_never_ends_is_cut_off_at_its_deadline(tmp_path):
    """A part whose stop never ends, whatever is done to it: Chief of Staff still exits soon
    after its stop's deadline, and says what it cut off."""
    demo = Demo(tmp_path, SWALLOWS, CHIEFOFSTAFF_STOP_SECONDS="4", CHIEFOFSTAFF_EXIT_GRACE="4")
    try:
        demo.started()
        demo.process.send_signal(signal.SIGTERM)
        assert demo.ended_within(40), f"still running 40 s after SIGTERM: {demo.lines[-12:]}"
        said = "\n".join(demo.lines)
        assert demo.mark.exists() and "habits" in said, said[-1500:]
    finally:
        demo.end()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_stop_that_blocks_its_own_loop_is_ended_by_its_exit_watch_not_with_0(tmp_path):
    """A stop its own deadlines can't end (a part's stop blocks Chief of Staff's loop): its exit
    watch ends it once they and EXIT_GRACE are past, says why, and exits with FORCED_EXIT, never
    0 (T-1: a forced end said "all well")."""
    demo = Demo(tmp_path, BLOCKS, CHIEFOFSTAFF_STOP_SECONDS="2", CHIEFOFSTAFF_STOP_AGENTS="2",
                CHIEFOFSTAFF_EXIT_GRACE="2")  # fmt: skip
    try:
        demo.started()
        demo.process.send_signal(signal.SIGTERM)
        demo.wait_for(demo.mark.exists, 30, "its stop under way")
        assert demo.ended_within(30), f"still running 30 s after SIGTERM: {demo.lines[-12:]}"
        said = "\n".join(demo.lines)
        assert demo.process.returncode == FORCED_EXIT, (demo.process.returncode, said[-800:])
        assert "Chief of Staff is ending now (its stop took longer than 6 s)" in said, said[-800:]
    finally:
        demo.end()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_second_sigterm_ends_a_stop_at_once(tmp_path):
    """Its stop not over (a part that never ends; the deadline far off): a second SIGTERM ends
    Chief of Staff at once, as the owner's did not (only SIGKILL did)."""
    demo = Demo(tmp_path, SWALLOWS, CHIEFOFSTAFF_STOP_SECONDS="300", CHIEFOFSTAFF_EXIT_GRACE="300")
    try:
        demo.started()
        demo.process.send_signal(signal.SIGTERM)
        demo.wait_for(demo.mark.exists, 30, "its stop under way")
        assert not demo.ended_within(2), "(still stopping: the second SIGTERM is what ends it)"
        demo.process.send_signal(signal.SIGTERM)
        assert demo.ended_within(15), f"still running after a second SIGTERM: {demo.lines[-12:]}"
        said = "\n".join(demo.lines)
        assert demo.process.returncode == FORCED_EXIT, (demo.process.returncode, said[-800:])
        assert "Chief of Staff is ending now (asked again)" in said, said[-800:]
    finally:
        demo.end()


# T-1 (0.1.80 RC1, server QA and CI run 51877506091): test_web's Ctrl+C test builds a real Server
# and calls handle_exit, which armed the stop's exit watch in pytest's own process; 45 s later it
# ended that process's children and exited 0: every later test skipped, no summary, a green run.
# Its deadlines made short here (the watch at about 0.9 s), in a process of the test's own.
EMBEDDED = """
import asyncio, signal, sys
from pathlib import Path

import uvicorn

from chiefofstaff import __main__ as main_module
from chiefofstaff.bus import Bus
from chiefofstaff.store import Store


async def main():
    store, bus = Store(Path(sys.argv[1])), Bus()
    bus.bind(asyncio.get_running_loop())
    server = main_module.Server(uvicorn.Config(app=None), bus, store)
    if sys.argv[2] == "cli":
        server.cli = True  # (As main() sets it: the chiefofstaff command's own process.)
    server.handle_exit(signal.SIGINT, None)  # (As test_web's Ctrl+C test, or a Ctrl+C.)
    if sys.argv[2] == "cli":
        server.stop_done()  # (As main() once its server's run returned: the stop is over.)
    await asyncio.sleep(4)
    print("still here", main_module.armed_exit_watches(), flush=True)


asyncio.run(main())
"""
SHORT = {"CHIEFOFSTAFF_STOP_SECONDS": "0.3", "CHIEFOFSTAFF_STOP_AGENTS": "0.3",
         "CHIEFOFSTAFF_EXIT_GRACE": "0.3"}  # fmt: skip


def embedded(tmp_path: Path, mode: str) -> subprocess.CompletedProcess:
    script = tmp_path / "embedded.py"
    script.write_text(EMBEDDED)
    (tmp_path / "data").mkdir()
    return subprocess.run(
        [sys.executable, str(script), str(tmp_path / "data"), mode],
        capture_output=True, text=True, timeout=60, env={**os.environ, **SHORT},
    )  # fmt: skip


def test_a_stop_of_chief_of_staff_run_embedded_never_ends_its_process(tmp_path):
    """A Server stopped where it was not started by the chiefofstaff command (test_web's Ctrl+C
    test, a TestClient): no exit watch; its process goes on (T-1: it ended with status 0)."""
    done = embedded(tmp_path, "embedded")
    assert done.returncode == 0 and "still here []" in done.stdout, (
        done.returncode,
        done.stdout,
        done.stderr[-800:],
    )


def test_a_stop_that_ended_cancels_its_exit_watch(tmp_path):
    """In the chiefofstaff command's process, a stop that ended (its server's run returned)
    cancels the watch at once: nothing ends the process after it."""
    done = embedded(tmp_path, "cli")
    assert done.returncode == 0 and "still here []" in done.stdout, (
        done.returncode,
        done.stdout,
        done.stderr[-800:],
    )


def test_a_stop_to_update_past_its_deadline_ends_what_runs_and_starts_again_updated(
    tmp_path, monkeypatch
):
    """The in-app Update and restart (Runtime.update_now: Server.restart) stops as a SIGTERM
    does: one whose stop runs past its deadline ends what still runs of Chief of Staff (but its
    stderr relay) and starts again updated, as after a stop that ended (restart_into); none once
    main() is past the server and restarting itself."""
    from chiefofstaff.updates import Launch

    ended, restarted = [], []
    me = os.getpid()
    table = {me: (1, "python -m chiefofstaff"), 4001: (me, "copilot --headless"),
             4002: (4001, "copilot-native"), 4003: (me, "stderr_relay.py")}  # fmt: skip
    monkeypatch.setattr(main_module, "process_table", lambda: table)
    monkeypatch.setattr(main_module, "end_processes", lambda tree, wait: ended.append(tree))
    monkeypatch.setattr(main_module.stderr_relay, "RELAY", type("R", (), {"pid": 4003})())

    def restart(launch, token, directory):
        restarted.append((launch, token, directory))
        raise SystemExit("restarted")

    monkeypatch.setattr(main_module, "restart_into", restart)
    server = main_module.Server.__new__(main_module.Server)
    server.launch = Launch("uvx", "uvx chiefofstaff", ("uvx", "chiefofstaff"))
    server.token, server.directory = "k" * 43, tmp_path
    server.exiting, server.past, server.cli = threading.Lock(), False, True
    with pytest.raises(SystemExit, match="restarted"):
        server.exit_now("its stop took longer than 45 s")
    assert ended == [{4001: "copilot --headless", 4002: "copilot-native"}]
    assert restarted == [(server.launch, "k" * 43, tmp_path)]
    ended.clear()
    restarted.clear()
    server.exiting, server.past = threading.Lock(), True  # (main() restarts it itself.)
    server.exit_now("asked again")
    assert not ended and not restarted
