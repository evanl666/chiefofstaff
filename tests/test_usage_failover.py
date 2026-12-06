"""Before a plan's limit (0.1.64): once an agent's plan is that much used (Settings → Agents &
models, 90% by default, or only at the limit), new work starts on the next agent ready, said
once on Home; running work stays where it is; an agent that gives no figures moves only at its
limit, as before. Stand-ins say their plans: Copilot's quota (Quota, below), Codex's rate limits
(tests/fake_codex.py, FAKE_CODEX_LIMITS), Claude's /usage and stream (tests/fake_claude.py,
FAKE_CLAUDE_USAGE, FAKE_CLAUDE_LIMIT); the harness's own Copilot says none."""

import asyncio
import gc
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeClient, Harness, settle
from copilot._jsonrpc import JsonRpcError
from test_agent_picker import limited
from test_agents import spawn_on
from test_claude_workers import PASSED, claude_worker
from test_roles import saved, until
from test_without_copilot import SignedOut

from chiefofstaff import agents, backend_claude, task_actions
from chiefofstaff.backend import NotStartedError, quota_usage
from chiefofstaff.processes import process_table
from chiefofstaff.runtime import PLANS_EVERY

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")


class Quota(FakeClient):
    """A Copilot that says its quota (account.getQuota, as CopilotBackend.quota gives it): its
    premium requests `used` percent until `resets_at` (None: this Copilot can't say); a read
    that `fails` raises it (timed out, Copilot reconnecting)."""

    def __init__(self, used: int | None = None, resets_at: int = 0):
        super().__init__()
        self.used = used
        self.resets_at = resets_at
        self.fails: BaseException | None = None
        self.reads = 0

    async def quota(self):
        self.reads += 1
        if self.fails is not None:
            raise self.fails
        if self.used is None:
            return None
        return [{"label": "premium requests", "used": self.used, "resets_at": self.resets_at}]


class Clock:
    """Chief of Staff's clock moved on (`ahead` seconds), its time and monotonic both."""

    def __init__(self, monkeypatch):
        self.ahead = 0.0
        monkeypatch.setattr("chiefofstaff.runtime.time", self)

    def time(self) -> float:
        return time.time() + self.ahead

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead

    def __getattr__(self, name):
        return getattr(time, name)


def notices(harness, session_id) -> list[str]:
    return [text for kind, text in harness.kinds(session_id) if kind == "notice"]


async def spawned(runtime, harness, title: str = "Fix it", **more) -> str:
    """A worker the Router starts, with its spawn_worker as it has it now."""
    made = await spawn_on(harness, runtime, title=title, instructions="Reply with: done", **more)
    return made["session_id"]


MOVED = "Copilot is at 95% of its premium requests; new work goes to Codex."


async def test_new_work_moves_on_once_copilots_plan_is_almost_used(tmp_path, codex_installed):
    client = Quota(used=95)
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    router = harness.router_id
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.read_plans(fresh=True)
        assert notices(harness, router).count(MOVED) == 1, "said once, as it crosses"
        assert runtime.new_workers_view()["now"] == "codex"
        worker = await spawned(runtime, harness)
        assert runtime.agent(worker) == "codex"
        assert notices(harness, worker)[0] == (
            "Started on Codex: Copilot is at 95% of its premium requests"
        )
        # The owner's choice stays theirs: on Copilot, however much of it is used.
        theirs = await spawned(runtime, harness, "Theirs", agent="copilot", owner_named=True)
        assert runtime.agent(theirs) == "copilot"
        again = await spawned(runtime, harness, "Again")
        await runtime.read_plans(fresh=True)
        assert runtime.agent(again) == "codex"
        assert notices(harness, router).count(MOVED) == 1, "not said again"
        # Under the point again (its plan reset): new work is Copilot's, as chosen.
        client.used = 3
        await runtime.read_plans(fresh=True)
        assert runtime.agent(await spawned(runtime, harness, "After")) == "copilot"
        assert runtime.agent(worker) == "codex", "running work stays where it is"
    finally:
        await runtime.stop()


async def test_codexs_rate_limits_move_new_work_to_copilot(tmp_path, codex_installed, monkeypatch):
    resets = int(time.time()) + 3600
    monkeypatch.setenv("FAKE_CODEX_LIMITS", json.dumps({"used": 92, "resets_at": resets}))
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        worker = await spawned(runtime, harness)
        assert runtime.agent(worker) == "copilot"
        until_then = agents.until_words(resets)
        said = f"Codex is at 92% of its 5-hour limit until {until_then}"
        assert notices(harness, worker)[0] == f"Started on Copilot: {said}"
        assert f"{said}; new work goes to Copilot." in notices(harness, harness.router_id)
        [codex] = [row for row in runtime.plans_view()["agents"] if row["name"] == "codex"]
        assert codex["usage"] == [{"label": "5-hour limit", "used": 92, "resets_at": resets}]
        assert codex["near"] and codex["moves_to"] == "Copilot"
    finally:
        await runtime.stop()


async def test_no_figures_or_off_moves_new_work_only_at_the_limit(tmp_path, codex_installed):
    """The harness's Copilot says no quota (an older Copilot): Usage says so, and new work stays
    on it until its limit; with the point set to only at the limit, a plan almost used keeps it
    too."""
    client = Quota(used=None)
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    router = harness.router_id
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.read_plans(fresh=True)
        assert client.reads == 1
        [copilot] = [row for row in runtime.plans_view()["agents"] if row["name"] == "copilot"]
        assert copilot["usage"] is None and not copilot["near"]
        assert "usage" not in runtime.agent_status("copilot")
        assert runtime.agent(await spawned(runtime, harness)) == "copilot"
        client.used = 97
        await saved(runtime, {"failover_at": 0})
        await runtime.read_plans(fresh=True)
        assert runtime.plans_view()["failover_at"] == 0
        assert runtime.agent(await spawned(runtime, harness, "Off")) == "copilot"
        assert not [line for line in notices(harness, router) if "new work goes to" in line]
    finally:
        await runtime.stop()


async def test_a_helpers_next_run_moves_on_unless_the_next_agent_is_held(tmp_path, codex_installed):
    """A helper's next run is new work: on the next agent ready while its own plan is almost
    used; never on one its kind's holds keep it off (a limit held until it resets: R2)."""
    harness = Harness(tmp_path / "data", client=Quota(used=96))
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.read_plans(fresh=True)
        assert await runtime.helper_agent("helpers") == "codex"
        runtime.hold_role("helpers", "codex", "Codex's 5-hour limit is used up", time.time() + 600,
                          "limit")  # fmt: skip
        assert await runtime.helper_agent("helpers") == "copilot", "held: where it runs"
    finally:
        await runtime.stop()


async def test_claudes_stream_says_how_much_is_used_and_new_work_moves_on(
    tmp_path, claude_on_path, monkeypatch
):
    resets = int(time.time()) + 7200
    info = {"status": "allowed_warning", "utilization": 0.93, "rateLimitType": "five_hour",
            "resetsAt": resets}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        assert runtime.plan_gauges("claude") == [
            {"label": "5-hour limit", "used": 93, "resets_at": resets}
        ]
        await saved(runtime, {"new_workers": "claude"})
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "copilot"
        assert runtime.agent(worker) == "claude", "running work stays where it is"
        await settle(runtime)
    finally:
        await runtime.stop()


def iso(at: float) -> str:
    """A time as Claude Code's /usage says it (ISO 8601, UTC)."""
    from datetime import UTC, datetime

    return datetime.fromtimestamp(at, tz=UTC).isoformat().replace("+00:00", "Z")


def claude_usage(monkeypatch, **windows: tuple[float, int]):
    """What the stand-in Claude's /usage says: each window's use (percent) and reset."""
    limits = {key: {"utilization": used, "resets_at": iso(at) if at else None}
              for key, (used, at) in windows.items()}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_USAGE", json.dumps({"rate_limits": limits}))


def usage_reads(log) -> list[dict]:
    """Each /usage read (get_usage) the stand-in Claude was asked for."""
    found = []
    for line in log.read_text().splitlines() if log.exists() else []:
        message = json.loads(line)
        request = message.get("request") or {}
        if message.get("type") == "control_request" and request.get("subtype") == "get_usage":
            found.append(request)
    return found


def sessions(runs) -> int:
    """How many processes of the stand-in Claude ran a session (not --version, nor auth)."""
    return sum("stream-json" in line for line in runs.read_text().splitlines())


def row_of(runtime, name: str) -> dict:
    return next(row for row in runtime.plans_view()["agents"] if row["name"] == name)


async def test_claudes_usage_moves_new_work_on_before_its_limit(
    tmp_path, claude_on_path, monkeypatch
):
    """The owner's (0.1.69): Usage said of Claude "Doesn't say how much of its plan is used":
    Chief of Staff heard its figures only in a stream's rate_limit_event, near a limit. Claude
    Code's /usage says them (no model call): Plans now shows them, and new work moves on at 90%
    as for Codex, said once on Home."""
    resets = (int(time.time()) // 60 + 120) * 60  # (A minute's: its reset as Claude says it.)
    claude_usage(monkeypatch, five_hour=(93, resets), seven_day=(41.2, resets + 86400))
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        await saved(runtime, {"new_workers": "claude"})
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "copilot"
        said = f"Claude is at 93% of its 5-hour limit until {agents.until_words(resets)}"
        assert notices(harness, later)[0] == f"Started on Copilot: {said}"
        assert notices(harness, harness.router_id).count(f"{said}; new work goes to Copilot.") == 1
        claude = row_of(runtime, "claude")
        assert claude["usage"] == [
            {"label": "5-hour limit", "used": 93, "resets_at": resets},
            {"label": "weekly limit", "used": 41, "resets_at": resets + 86400},
        ]
        assert claude["near"] and claude["moves_to"] == "Copilot" and "note" not in claude
        assert runtime.agent(worker) == "claude", "running work stays where it is"
    finally:
        await runtime.stop()


async def test_usage_shows_a_models_own_weekly_limit_only_once_it_is_close(
    tmp_path, claude_on_path, monkeypatch
):
    """Usage shows Claude's 5-hour and weekly limits, and a model's own weekly one (Opus, Sonnet)
    only from 80%; where new work goes still weighs every one of them. Settings' meter for Claude
    (its tip, what a screen reader says: QA's B6) shows the same."""
    resets = int(time.time()) + 7200
    claude_usage(monkeypatch, five_hour=(20, resets), seven_day=(30, 0),
                 seven_day_opus=(85, 0), seven_day_sonnet=(12, 0))  # fmt: skip
    _, runtime, _, _ = await claude_worker(tmp_path)
    try:
        await runtime.read_plans("claude", fresh=True, start=True)
        assert [gauge["label"] for gauge in runtime.plan_gauges("claude") or []] == [
            "5-hour limit", "weekly limit", "weekly Opus limit", "weekly Sonnet limit",
        ]  # fmt: skip
        claude = row_of(runtime, "claude")
        shown = [("5-hour limit", 20), ("weekly limit", 30), ("weekly Opus limit", 85)]
        assert [(gauge["label"], gauge["used"]) for gauge in claude["usage"]] == shown
        meter = runtime.agent_status("claude").get("usage") or []
        assert [(gauge["label"], gauge["used"]) for gauge in meter] == shown
        assert not claude["near"]
        await saved(runtime, {"failover_at": 80})
        assert row_of(runtime, "claude")["near"], "its Opus limit, past 80%"
    finally:
        await runtime.stop()


# How Claude is signed in (its `auth status`), and what its row says of its plan then.
BILLED_OTHERWISE = {
    "api-key": ({"authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"},
                "Billed by API key: no plan limits."),
    "bedrock": ({"authMethod": "", "apiProvider": "bedrock"},
                "Billed by Amazon Bedrock: no plan limits."),
    "vertex": ({"authMethod": "", "apiProvider": "vertex"},
               "Billed by Google Cloud: no plan limits."),
}  # fmt: skip


@pytest.mark.parametrize(("auth", "note"), BILLED_OTHERWISE.values(), ids=BILLED_OTHERWISE.keys())
async def test_claude_billed_otherwise_says_it_has_no_plan_limits(
    tmp_path, claude_on_path, monkeypatch, auth, note
):
    """Claude on an API key, Bedrock or Vertex has no plan limits (its /usage says none are
    available): its row says why it shows none, in one line."""
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(auth))
    unavailable = {"subscription_type": None, "rate_limits_available": False, "rate_limits": None}
    monkeypatch.setenv("FAKE_CLAUDE_USAGE", json.dumps(unavailable))
    _, runtime, _, _ = await claude_worker(tmp_path)
    try:
        await runtime.read_plans("claude", fresh=True, start=True)
        claude = row_of(runtime, "claude")
        assert claude["usage"] is None and claude["note"] == note
        assert "note" not in row_of(runtime, "copilot")
    finally:
        await runtime.stop()


async def test_a_claude_without_usage_reads_keeps_its_streams_figures(
    tmp_path, claude_on_path, monkeypatch, caplog
):
    """A Claude whose /usage can't be read (an error naming get_usage, as a Claude without it
    answers) is asked once on that build, and says its plan as before: in a worker's stream,
    near a limit. Nothing more than a log line; no notice."""
    caplog.set_level(logging.DEBUG)
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE", "unsupported")
    resets = int(time.time()) + 7200
    info = {"status": "allowed_warning", "utilization": 0.93, "rateLimitType": "five_hour",
            "resetsAt": resets}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime, _, _ = await claude_worker(tmp_path)
    try:
        caplog.clear()
        for _ in range(3):
            await runtime.read_plans("claude", fresh=True, start=True)
        assert len(usage_reads(log)) == 1
        assert runtime.plan_gauges("claude") == [
            {"label": "5-hour limit", "used": 93, "resets_at": resets}
        ]
        assert not terminal(caplog), [record.getMessage() for record in terminal(caplog)]
        assert not [line for line in notices(harness, harness.router_id) if "usage" in line]
    finally:
        await runtime.stop()


@pytest.mark.parametrize("version", ["2.1.335", "2.1.322"])
async def test_a_plan_read_never_holds_up_a_claude_turn(
    tmp_path, claude_on_path, monkeypatch, version
):
    """A read takes its time (Claude asks for its account's usage): never a turn's. Where Claude
    says it can be (get_usage_detached_v1), the busy worker is read detached, its turn going on
    meanwhile; an earlier Claude's process in a turn isn't read at all (what follows a read
    waits for its answer there)."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    if version == "2.1.335":
        said = {"capabilities": ["get_usage_detached_v1"]}
        monkeypatch.setenv("FAKE_CLAUDE_INIT", json.dumps(said))
    monkeypatch.setenv("FAKE_CLAUDE_GATE_DELAY", "1")
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "4")
    claude_usage(monkeypatch, five_hour=(30, 0))
    harness, runtime, worker, _ = await claude_worker(tmp_path, instructions="Report done: one.")
    try:
        process = runtime.states.handle(worker).worker
        await runtime.owner_send(worker, "Reply with just: again")
        await until(lambda: not process.idle())
        reading = asyncio.ensure_future(runtime.read_plans("claude", fresh=True))
        await until(lambda: ("assistant", "again") in harness.kinds(worker), 30)
        if version == "2.1.335":
            assert not reading.done(), "its turn went on while it was read"
            assert usage_reads(log) == [
                {"subtype": "get_usage", "skip_behaviors": True, "detached": True}
            ]
            await reading
            assert runtime.plan_gauges("claude") == [
                {"label": "5-hour limit", "used": 30, "resets_at": 0}
            ]
        else:
            await reading
            assert usage_reads(log) == [], "not read in its turn"
    finally:
        await runtime.stop()


async def test_claudes_plan_is_read_by_a_process_started_for_it_at_most_each_few_minutes(
    tmp_path, claude_on_path, monkeypatch
):
    """With no process of Claude's running (its workers let go), Usage and new work read its
    plan with one started for it (no prompt: no model call), ended once read: at most each few
    minutes, read or not."""
    clock = Clock(monkeypatch)
    _, runs = claude_on_path
    claude_usage(monkeypatch, seven_day=(44, 0))
    _, runtime, _, _ = await claude_worker(tmp_path)
    try:
        await runtime.workers.release_idle(time.time() + 86400)
        await settle(runtime)
        claude, _ = runtime.connection("claude")
        assert claude and not [w for w in getattr(claude, "workers", {}).values() if w.alive()]
        started = sessions(runs)
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans(start=True)  # Usage open.
        assert sessions(runs) == started + 1
        assert runtime.plan_gauges("claude") == [
            {"label": "weekly limit", "used": 44, "resets_at": 0}
        ]
        await runtime.read_plans(start=True)
        await runtime.read_plans("claude", start=True)  # A new worker.
        assert sessions(runs) == started + 1, "read just now"
        clock.ahead += PLANS_EVERY + 1
        (Path(os.environ["FAKE_CLAUDE_HOME"]) / "usage.json").write_text("error: timed out")
        await runtime.read_plans(start=True)
        await runtime.read_plans("claude", start=True)
        assert sessions(runs) == started + 2, "tried once, read or not"
        assert runtime.plan_gauges("claude"), "the last reading stands"
    finally:
        await runtime.stop()


async def claude_alone(tmp_path, **more):
    """Chief of Staff with Claude on (and `more` of Agents & models) and nothing of Claude run
    since it started: its plan read by a process started for that alone (plan_read_alone)."""
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"claude": {"enabled": True}, **more})
    assert runtime.connection("claude")[0] is None, "nothing of Claude runs"
    return harness, runtime


# What Claude Code's /usage says billed otherwise than by a plan (an API key, Bedrock, Vertex).
NO_PLAN_SAID = {"subscription_type": None, "rate_limits_available": False, "rate_limits": None}


def updated(command: str):
    """The stand-in Claude Code updated: another build of it (its file changed)."""
    path = Path(command)
    path.write_text(path.read_text() + "# Updated.\n")


def usage_said(resets: float, **windows: int | None):
    """What any process of the stand-in Claude's /usage says from now on (usage.json): each
    window's use (None: not known, as just after a start), resetting at `resets`."""
    limits = {key: {"utilization": used, "resets_at": iso(resets) if used is not None else None}
              for key, used in windows.items()}  # fmt: skip
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "usage.json").write_text(json.dumps({"rate_limits": limits}))


@pytest.mark.parametrize("before", ["read-alone", "a-workers-stream"])
async def test_claude_billed_otherwise_now_keeps_no_figure_of_its_plan_before(
    tmp_path, claude_on_path, monkeypatch, before
):
    """QA (0.1.70 RC1, B1): Claude's plan read at 94%, then Claude billed by an API key (its
    /usage says no plan's limits are available): the 94% stood (one read with no process of
    Claude's, or a worker's stream's), new work went to Copilot and its line blamed a plan Claude
    no longer had. A read saying none leaves no figure of a plan standing: Claude moves on only
    at its limit, and its row says why it has none."""
    clock = Clock(monkeypatch)
    resets = int(time.time()) + 7200
    if before == "read-alone":
        claude_usage(monkeypatch, five_hour=(94, resets))
        harness, runtime = await claude_alone(tmp_path)
        await runtime.read_plans(start=True)  # Usage open.
    else:
        info = {"status": "allowed_warning", "utilization": 0.94, "rateLimitType": "five_hour",
                "resetsAt": resets}  # fmt: skip
        monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
        harness, runtime, _, _ = await claude_worker(tmp_path)
        monkeypatch.delenv("FAKE_CLAUDE_LIMIT")
        assert agents.live_limit(harness.store, "claude")["used"] == 94
    try:
        await saved(runtime, {"new_workers": "claude"})
        assert row_of(runtime, "claude")["near"]
        auth, note = BILLED_OTHERWISE["api-key"]
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(auth))
        (Path(os.environ["FAKE_CLAUDE_HOME"]) / "usage.json").write_text(json.dumps(NO_PLAN_SAID))
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans(start=True)  # Usage open again, five minutes on.
        claude = row_of(runtime, "claude")
        assert claude["usage"] is None and not claude["near"], claude
        if before == "read-alone":
            assert claude["note"] == note
        assert "used" not in agents.live_limit(harness.store, "claude")
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "claude"
        assert not [line for line in notices(harness, later) if line.startswith("Started on")]
    finally:
        await runtime.stop()


async def test_a_limit_a_read_doesnt_say_keeps_its_last_figure_until_its_reset(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC1, B2): Claude's weekly limit read at 95%, then a read that didn't know it
    (null, as /usage may say just after a start): the 95% was forgotten, and new work went to
    Claude until a read said it again. A limit a read doesn't say keeps its last figure until its
    reset, also beside what a process of Claude's own read since."""
    clock = Clock(monkeypatch)
    resets = (int(time.time()) // 60 + 120) * 60
    usage_said(resets, five_hour=20, seven_day=95)
    harness, runtime = await claude_alone(tmp_path, new_workers="claude")
    try:
        await runtime.read_plans(start=True)  # Usage open.
        usage_said(resets, five_hour=21, seven_day=None)
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans(start=True)
        assert [(g["label"], g["used"]) for g in runtime.plan_gauges("claude") or []] == [
            ("5-hour limit", 21), ("weekly limit", 95),
        ]  # fmt: skip
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "copilot"
        # A worker on Claude (named): a read by Claude's own processes knows its 5-hour limit only.
        usage_said(resets, five_hour=22, seven_day=None)
        named = await spawned(runtime, harness, "Named", agent="claude")
        assert runtime.agent(named) == "claude"
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans(start=True)
        assert [(g["label"], g["used"]) for g in runtime.plan_gauges("claude") or []] == [
            ("5-hour limit", 22), ("weekly limit", 95),
        ]  # fmt: skip
        third = await spawned(runtime, harness, "Third")
        assert runtime.agent(third) == "copilot"
        clock.ahead = resets + 1 - time.time()  # Reset since: not known now.
        assert runtime.plan_gauges("claude") is None
    finally:
        await runtime.stop()


async def test_usage_and_new_work_share_a_plan_read_under_way(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC1, B3): Claude's plan being read (by a process started for it, a few
    seconds), a second Usage got no figures, and new work started on Claude at 95%: each saw that
    a read was tried just now and went on without it. They wait for that one read."""

    async def check(self, folder):  # Its version's check, passed (at once).
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "5")
    _, runs = claude_on_path
    usage_said(time.time() + 7200, five_hour=95, seven_day=29)
    _, runtime = await claude_alone(tmp_path, new_workers="claude")
    try:

        async def usage_opened() -> dict:
            await runtime.read_plans(start=True)
            return row_of(runtime, "claude")

        first = asyncio.ensure_future(usage_opened())
        await until(lambda: usage_reads(log), 30)  # Asked, its answer on its way.
        second = asyncio.ensure_future(usage_opened())  # Usage in another tab.
        chosen, said = await runtime.new_worker_agent("", False)  # (Claude started for it.)
        assert (chosen, said.partition(" of ")[0]) == (
            "copilot", "Started on Copilot: Claude is at 95%",
        ), said  # fmt: skip
        for row in [await first, await second]:
            assert [gauge["used"] for gauge in row["usage"] or []] == [95, 29], row
        assert (sessions(runs), len(usage_reads(log))) == (1, 1), "one read"
    finally:
        await runtime.stop()


async def test_new_work_waits_for_a_plan_read_only_so_long(tmp_path, claude_on_path, monkeypatch):
    """A read that takes long (Claude slow to answer) holds new work only so long (PLAN_WAIT):
    it starts as what is known says, and the read, going on, is for the next and Home."""
    monkeypatch.setattr("chiefofstaff.runtime.PLAN_WAIT", 0.5, raising=False)
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "4")
    usage_said(time.time() + 7200, five_hour=95)
    harness, runtime = await claude_alone(tmp_path, new_workers="claude")
    try:
        assert (await runtime.new_worker_agent("", False))[0] == "claude", "not held for it"
        await until(lambda: runtime.plan_gauges("claude") is not None, 30)
        assert (await runtime.new_worker_agent("", False))[0] == "copilot"
        said = [line for line in notices(harness, harness.router_id) if "new work goes" in line]
        assert len(said) == 1 and said[0].endswith("; new work goes to Copilot."), said
    finally:
        await runtime.stop()


async def test_a_plan_read_never_holds_up_the_next_message_to_an_earlier_claude(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC1, B4): an earlier Claude (2.1.317 to 2.1.331, no get_usage_detached_v1)
    holds what is sent after a /usage read until its answer: a worker at rest, read so, held the
    owner's next message for the read (3 s in QA's). Its plan is read by a process started for
    that alone, never by a worker's."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "4")
    claude_usage(monkeypatch, five_hour=(30, 0))
    harness, runtime, worker, _ = await claude_worker(tmp_path)
    try:
        process = runtime.states.handle(worker).worker
        assert process.idle() and not process.detaches()
        reading = asyncio.ensure_future(runtime.read_plans("claude", fresh=True, start=True))
        await until(lambda: usage_reads(log), 30)
        await runtime.owner_send(worker, "Reply with just: Pine")
        await until(lambda: ("assistant", "Pine") in harness.kinds(worker), 30)
        assert not reading.done(), "its answer waited for the read"
        await reading
        assert runtime.plan_gauges("claude") == [
            {"label": "5-hour limit", "used": 30, "resets_at": 0}
        ]
    finally:
        await runtime.stop()


async def test_a_claude_without_usage_reads_isnt_started_for_them_again_until_updated(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC1, B5): a Claude without /usage reads (an error naming get_usage) was asked
    again by a process started for it every five minutes: what it said went with that process.
    Kept by its build, nothing is started to ask that build again; a new build is asked."""
    clock = Clock(monkeypatch)
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE", "unsupported")
    command, runs = claude_on_path
    _, runtime = await claude_alone(tmp_path)
    try:
        await runtime.read_plans(start=True)  # Usage open.
        assert (sessions(runs), len(usage_reads(log))) == (1, 1)
        await runtime.read_plans(start=True)  # Again at once,
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans(start=True)  # and five minutes on.
        assert (sessions(runs), len(usage_reads(log))) == (1, 1), "not asked again on that build"
        assert runtime.plan_gauges("claude") is None
        updated(command)
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans(start=True)
        assert (sessions(runs), len(usage_reads(log))) == (2, 2), "a new build is asked"
    finally:
        await runtime.stop()


def test_a_models_own_limits_show_while_no_other_figure_of_its_plan_is_known():
    """The owner's choice (0.1.70, QA's B6): a model's own weekly limits (Opus, Sonnet) show
    beside Claude's 5-hour and weekly ones only from 80%; while neither of those is known (a read
    that said only a model's own), those it says show rather than none."""
    opus = {"label": "weekly Opus limit", "used": 34, "resets_at": 0}
    sonnet = {"label": "weekly Sonnet limit", "used": 26, "resets_at": 0}
    assert agents.shown_usage([opus, sonnet]) == [opus, sonnet]
    weekly = {"label": "weekly limit", "used": 31, "resets_at": 0}
    assert agents.shown_usage([weekly, opus, sonnet]) == [weekly]


async def test_a_limits_reset_is_its_nearest_minute_and_gone_once_passed(
    tmp_path, claude_on_path, monkeypatch
):
    """The real-Claude lane (0.1.70 RC1, B9): /usage says a reset a fraction of a second before
    its minute (23:29:59.83), shown a minute early (3:29 PM, Claude's own: 3:30pm). Its nearest
    minute; gone once that has passed."""
    clock = Clock(monkeypatch)
    minute = (int(time.time()) // 60 + 120) * 60
    claude_usage(monkeypatch, five_hour=(16, minute - 0.171105))
    _, runtime = await claude_alone(tmp_path)
    try:
        await runtime.read_plans(start=True)
        assert row_of(runtime, "claude")["usage"] == [
            {"label": "5-hour limit", "used": 16, "resets_at": minute}
        ]
        clock.ahead = minute + 1 - time.time()
        assert runtime.plan_gauges("claude") is None, "reset: not known now"
    finally:
        await runtime.stop()


def refusals(harness) -> dict[str, dict]:
    """The owner's cards of work an agent could not start (agent_refused_card), by key."""
    return {key: json.loads(raw) for key, raw in harness.store.items("agentrefusal:").items()}


@pytest.mark.parametrize("seen", ["usage-read", "sign-in-seen"])
async def test_a_used_up_plan_holds_nothing_once_claude_is_billed_otherwise(
    tmp_path, claude_on_path, monkeypatch, seen
):
    """QA (0.1.70 RC2, RC2-1): Claude's 5-hour limit used up (a worker's stream said so: rejected,
    100%), then Chief of Staff restarted with Claude billed by an API key: its /usage said no
    plan and its row said so, yet new work went to Copilot and work named for Claude was refused
    until the old reset. Its /usage saying no plan, or its sign-in seen billed otherwise, ends
    the plan's hold: its reset no longer waited for, what it held goes on."""
    resets = (int(time.time()) // 60 + 120) * 60
    info = {"status": "rejected", "utilization": 1.0, "rateLimitType": "five_hour",
            "resetsAt": resets}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime, _, _ = await claude_worker(tmp_path)
    try:
        await saved(runtime, {"new_workers": "claude"})
        held = await spawn_on(harness, runtime, title="Named", instructions="Reply: done",
                              agent="claude")  # fmt: skip
        assert held.error.startswith("Not started: Claude's 5-hour limit is used up"), held
    finally:
        await runtime.stop()
    monkeypatch.delenv("FAKE_CLAUDE_LIMIT")
    auth, note = BILLED_OTHERWISE["api-key"]
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(auth))
    (Path(os.environ["FAKE_CLAUDE_HOME"]) / "usage.json").write_text(json.dumps(NO_PLAN_SAID))
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        runtime.arm_limit("claude")  # (As its start does: Runtime.start.)
        waiting = runtime.limit_waits["claude"]  # Its reset, waited for again.
        assert runtime.limit_held("claude") and len(refusals(harness)) == 1
        if seen == "usage-read":
            await runtime.read_plans(start=True)  # Usage open.
            assert row_of(runtime, "claude")["note"] == note
        else:
            await runtime.glance_agent("claude")  # The page focused, say.
        assert runtime.limit_held("claude") == ""
        await until(waiting.done)
        assert waiting.cancelled() and "claude" not in runtime.limit_waits
        await until(lambda: [card.get("resuming") for card in refusals(harness).values()] != [None])
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "claude"
        named = await spawned(runtime, harness, "Named again", agent="claude")
        assert runtime.agent(named) == "claude"
    finally:
        await runtime.stop()


@pytest.mark.parametrize(("streamed", "read", "goes_to"), [(81, 96, "copilot"), (94, 12, "claude")],
                         ids=["rises", "falls"])  # fmt: skip
async def test_a_newer_reading_of_a_limit_wins_over_a_streams_kept_from_before_a_restart(
    tmp_path, claude_on_path, monkeypatch, streamed, read, goes_to
):
    """QA (0.1.70 RC2, RC2-2): a worker's stream said Claude's 5-hour limit at 81%; restarted,
    Chief of Staff read 96% for that limit from Claude's /usage, kept it, yet showed 81% and
    started new work on Claude (and the other way: 94% kept, 12% read, new work to Copilot). The
    stream's reading kept was taken for the newer as found first. Each kept with when it was read,
    the newer reading of a limit wins."""
    resets = (int(time.time()) // 60 + 120) * 60
    info = {"status": "allowed_warning", "utilization": streamed / 100,
            "rateLimitType": "five_hour", "resetsAt": resets}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    _, runtime, _, _ = await claude_worker(tmp_path)
    await runtime.stop()
    monkeypatch.delenv("FAKE_CLAUDE_LIMIT")
    claude_usage(monkeypatch, five_hour=(read, resets))
    _, runtime = await claude_alone(tmp_path, new_workers="claude")
    try:
        await runtime.read_plans(start=True)  # Usage open: its /usage, read now.
        assert row_of(runtime, "claude")["usage"] == [
            {"label": "5-hour limit", "used": read, "resets_at": resets}
        ]
        assert (await runtime.new_worker_agent("", False))[0] == goes_to
    finally:
        await runtime.stop()


async def test_a_streams_reading_kept_with_no_time_is_older_than_any_read_since(
    tmp_path, claude_on_path, monkeypatch
):
    """A stream's reading kept before Chief of Staff kept when it was read (0.1.70 RC2 and
    earlier) is older than any reading since."""
    resets = (int(time.time()) // 60 + 120) * 60
    harness = Harness(tmp_path / "data")
    kept = {"status": "allowed_warning", "window": "five_hour", "resets_at": resets, "used": 81}
    harness.store.set("agentlimit:claude", json.dumps(kept))
    runtime = await harness.connect()
    claude_usage(monkeypatch, five_hour=(96, resets))
    try:
        await saved(runtime, {"claude": {"enabled": True}})
        assert [gauge["used"] for gauge in runtime.plan_gauges("claude") or []] == [81]
        await runtime.read_plans(start=True)
        assert [gauge["used"] for gauge in runtime.plan_gauges("claude") or []] == [96]
    finally:
        await runtime.stop()


class SlowQuota(Quota):
    """A Copilot whose quota read takes `seconds`."""

    def __init__(self, used: int, seconds: float):
        super().__init__(used)
        self.seconds = seconds

    async def quota(self):
        await asyncio.sleep(self.seconds)
        return await super().quota()


async def test_new_work_waits_for_plans_so_long_in_all(tmp_path, claude_on_path, monkeypatch):
    """QA (0.1.70 RC2, RC2-3): new work for Copilot (94%, its quota read in 7 s) moved on to
    Claude (its /usage read in 7 s more): 14.6 s before the worker started, each read waited
    for up to 10 s on its own. The wait (PLAN_WAIT) is one for the whole placement."""

    async def check(self, folder):  # Its version's check, passed (at once).
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    monkeypatch.setattr("chiefofstaff.runtime.PLAN_WAIT", 3.0)
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "2.5")
    claude_usage(monkeypatch, five_hour=(12, 0))
    client = SlowQuota(used=94, seconds=2.5)
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        await saved(runtime, {"claude": {"enabled": True}})  # Copilot's new work, Claude next.
        await runtime.connect_agent("claude")  # Both ready, as QA's.
        began = time.monotonic()
        chosen, said = await runtime.new_worker_agent("", False)
        took = time.monotonic() - began
        assert chosen == "claude" and said.startswith("Started on Claude: Copilot is at 94%"), said
        assert client.reads == 1 and "claude" in runtime.plans_reading, "both read meanwhile"
        assert took < 4.5, f"{took:.1f} s for its plans"
        await until(lambda: runtime.plan_gauges("claude") is not None, 30)  # Read on, after.
        assert len(usage_reads(log)) == 1
    finally:
        await runtime.stop()


async def test_a_claude_without_usage_reads_found_running_isnt_asked_again_after_a_restart(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC2, RC2-4): a running Claude found its build has no /usage reads, and kept
    that only while it ran: restarted, a process was started to ask that build again. Kept by
    its build however it was found."""
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE", "unsupported")
    _, runs = claude_on_path
    harness, runtime, _, _ = await claude_worker(tmp_path)
    try:
        await runtime.read_plans("claude", fresh=True, start=True)  # Usage open.
        assert len(usage_reads(log)) == 1
        assert harness.store.get("agentnousage:claude"), "kept by its build"
    finally:
        await runtime.stop()
    started = sessions(runs)
    _, runtime = await claude_alone(tmp_path)
    try:
        await runtime.read_plans(start=True)  # Usage open, restarted.
        assert (sessions(runs), len(usage_reads(log))) == (started, 1), "not asked again"
    finally:
        await runtime.stop()


async def test_a_sign_in_seen_billed_otherwise_ends_a_running_claudes_hold(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC3, RC3-1): Claude's 5-hour limit used up (its stream: rejected), its backend
    running on; then billed by an API key, as Claude's sign-in said (a glance: the page focused,
    say). The limit kept went, but not the running backend's: new work went to Copilot, work
    named for Claude was held, and what it held stayed so after /usage said no plan. Seen billed
    otherwise, by any way, nothing of the plan holds: what it held goes on as at its reset."""
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0.2)
    resets = (int(time.time()) // 60 + 120) * 60
    info = {"status": "rejected", "rateLimitType": "five_hour", "utilization": 1.0,
            "resetsAt": resets}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime = await claude_alone(tmp_path)
    try:
        _, paused, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        assert harness.store.get(f"goonat:{paused}") == str(resets), "to go on at its reset"
        await saved(runtime, {"new_workers": "claude"})
        held = await spawn_on(harness, runtime, title="Named", instructions="Reply: done",
                              agent="claude")  # fmt: skip
        assert held.error.startswith("Not started: Claude's 5-hour limit is used up"), held
        monkeypatch.delenv("FAKE_CLAUDE_LIMIT")
        await runtime.workers.release_idle(time.time() + 86400)  # (Its backend runs on.)
        auth, note = BILLED_OTHERWISE["api-key"]
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(auth))
        await runtime.glance_agent("claude")  # Seen billed by a key.
        assert runtime.limit_held("claude") == ""
        claude = row_of(runtime, "claude")
        assert claude["usage"] is None and claude["note"] == note, claude
        await until(lambda: [card.get("resuming") for card in refusals(harness).values()] != [None])
        await until(lambda: runtime.tasks.get(paused)["status"] != "waiting", 30)
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "claude"
        named = await spawned(runtime, harness, "Named again", agent="claude")
        assert runtime.agent(named) == "claude"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("change", ["plan-to-key", "key-to-plan"])
async def test_a_usage_answer_begun_before_a_billing_change_doesnt_undo_it(
    tmp_path, claude_on_path, monkeypatch, change
):
    """QA (0.1.70 RC3, RC3-2): a /usage answer on its way as Claude's billing changed undid
    the change: one begun on the plan (96%) put the plan back after the key was seen, so new
    work went to Copilot; one begun on the key (no plan) wiped a newer stream's 96%, so new work
    went to Claude. What says how Claude is billed is taken with when it was said: older than
    the newest, it stands for nothing."""
    monkeypatch.setattr("chiefofstaff.runtime.PLAN_WAIT", 1.0)
    monkeypatch.setenv("FAKE_CLAUDE_INIT", json.dumps({"capabilities": ["get_usage_detached_v1"]}))
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    auth, note = BILLED_OTHERWISE["api-key"]
    if change == "key-to-plan":
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(auth))
    harness, runtime, _, _ = await claude_worker(tmp_path)
    resets = (int(time.time()) // 60 + 120) * 60
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    if change == "plan-to-key":
        usage_said(resets, five_hour=96)
    else:
        (home / "usage.json").write_text(json.dumps(NO_PLAN_SAID))
    try:
        await saved(runtime, {"new_workers": "claude"})
        (home / "usage-held").write_text("")
        reading = asyncio.ensure_future(runtime.read_plans("claude", fresh=True))  # The tick's.
        await until(lambda: usage_reads(log), 30)  # Asked: its answer on its way, held.
        if change == "plan-to-key":
            monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(auth))
            await runtime.glance_agent("claude")  # Billed by a key, seen.
        else:
            monkeypatch.delenv("FAKE_CLAUDE_AUTH")
            await runtime.glance_agent("claude")  # On a plan, seen.
            info = {"status": "allowed_warning", "utilization": 0.96, "rateLimitType": "five_hour",
                    "resetsAt": resets}  # fmt: skip
            monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
            await spawned(runtime, harness, "Fresh", agent="claude")  # Its stream: 96% now.
            await until(lambda: runtime.plan_gauges("claude"), 30)
        assert not reading.done(), "the answer begun before is on its way still"
        (home / "usage-held").unlink()
        await reading
        (home / "usage.json").write_text("error: Request timed out")  # (The next read fails.)
        claude = row_of(runtime, "claude")
        if change == "plan-to-key":
            assert claude["usage"] is None and claude["note"] == note, claude
            assert (await runtime.new_worker_agent("", False))[0] == "claude"
        else:
            assert [gauge["used"] for gauge in claude["usage"] or []] == [96], claude
            assert "note" not in claude
            assert (await runtime.new_worker_agent("", False))[0] == "copilot"
    finally:
        await runtime.stop()


async def test_new_work_waits_so_long_in_all_for_a_read_it_joined_and_tries_again(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC3, RC3-3): new work joined a read of Claude's plan under way (the tick's),
    which failed after 7 s; it tried again, read 96% 7 s later, and the worker started after
    14 s: each wait had PLAN_WAIT of its own. One deadline for all of a placement's waits."""
    monkeypatch.setattr("chiefofstaff.runtime.PLAN_WAIT", 3.0)
    monkeypatch.setenv("FAKE_CLAUDE_INIT", json.dumps({"capabilities": ["get_usage_detached_v1"]}))
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "2.5")
    _, runtime, _, _ = await claude_worker(tmp_path)
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    (home / "usage.json").write_text("error: Request timed out")  # The read under way fails,
    try:
        await saved(runtime, {"new_workers": "claude"})
        tick = asyncio.ensure_future(runtime.read_plans("claude", fresh=True))
        await until(lambda: usage_reads(log), 30)
        usage_said(time.time() + 7200, five_hour=96)  # and the one tried again reads 96%.
        began = time.monotonic()
        await runtime.new_worker_agent("", False)
        took = time.monotonic() - began
        assert took < 3.8, f"{took:.1f} s for its plan"
        await tick
        await until(lambda: runtime.plan_gauges("claude"), 30)  # Read on, after.
    finally:
        await runtime.stop()


@pytest.mark.parametrize("change", ["billed-by-a-key", "signed-out", "started-on-a-key"])
async def test_a_reads_own_sign_in_never_replaces_one_seen_since(
    tmp_path, claude_on_path, monkeypatch, change
):
    """QA (0.1.70 RC4, RC4-1): Claude's plan read by a process started for it (Usage), slow to
    answer; meanwhile Claude was billed by an API key (or signed out), as Settings saw. The
    read's own sign-in, read as it began, then put the plan back as who pays at Send (or Claude
    Ready, signed out). What a read saw of its sign-in, older than what a glance, a look or a
    start saw since, stands for nothing."""

    async def check(self, folder):  # Its version's check, passed (at once).
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    usage_said(time.time() + 7200, five_hour=30)
    _, runtime = await claude_alone(tmp_path)
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    try:
        assert runtime.agent_status("claude").get("pays") == "Uses your Claude plan"
        (home / "usage-held").write_text("")
        reading = asyncio.ensure_future(runtime.read_plans(start=True))  # Usage open.
        await until(lambda: usage_reads(log), 30)  # Its reader asked, on the plan: held.
        if change == "signed-out":
            monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
            seen = {"status": agents.SIGN_IN}
        else:
            monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(BILLED_OTHERWISE["api-key"][0]))
            seen = {"pays": "Uses your Anthropic API key"}
        if change == "started-on-a-key":
            await runtime.connect_agent("claude")  # New work, say: Claude started for it.
        else:
            await runtime.look_for_agent("claude")  # Settings → Agents & models, another tab.
        status = runtime.agent_status("claude")
        assert {key: status.get(key) for key in seen} == seen, status
        (home / "usage-held").unlink()
        await reading
        status = runtime.agent_status("claude")
        assert {key: status.get(key) for key in seen} == seen, status
    finally:
        await runtime.stop()


def auth_reads(runs) -> int:
    """How many times the stand-in Claude was asked how it is signed in (`auth status`)."""
    lines = runs.read_text().splitlines() if runs.exists() else []
    return sum(json.loads(line)[:2] == ["auth", "status"] for line in lines)


@pytest.mark.parametrize("returns", ["older-first", "newer-first"])
@pytest.mark.parametrize("failed", ["its-start", "a-glance-as-it-runs"])
async def test_what_failed_before_claude_was_seen_signed_in_never_hides_it(
    tmp_path, claude_on_path, monkeypatch, failed, returns
):
    """QA (0.1.70 RC5, RC5-1): work named for Claude, signed out: its start read it signed out,
    and said so 0.75 s later. The owner had signed in on an API key meanwhile, and Settings
    (another tab) read that after the start's read, returning after the start's failure, which
    was dated by when it returned: newer than Settings' look, which counted for nothing. Settings
    said "signed in with an API key" and Sign-in needed, and @Claude opened its sign-in. What
    failed is as old as the look it is from (when that began), as a look that found Claude
    signed in is: Claude ends Ready, on the key, whichever returns first; the work goes where
    the newest look says (refused while that one said signed out, else on Claude). The same for
    the glance before work goes to a Claude seen signed out as it runs (looked_again)."""

    async def check(self, folder):  # Its version's check, passed (at once).
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    _, runs = claude_on_path
    _, runtime = await claude_alone(tmp_path)
    try:
        if failed == "a-glance-as-it-runs":
            await runtime.connect_agent("claude")
            monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
            with pytest.raises(RuntimeError, match="Not signed in"):
                await runtime.glance_agent("claude")  # Seen signed out as it runs.
        older, newer = (1.0, 2.0) if returns == "older-first" else (3.0, 0.1)
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", str(older))
        asked = auth_reads(runs)
        work = asyncio.ensure_future(runtime.new_worker_agent("claude", False))  # @Claude.
        await until(lambda: auth_reads(runs) > asked, 30)  # Read signed out: said later.
        monkeypatch.delenv("FAKE_CLAUDE_SIGNED_OUT")  # Signed in on an API key, then seen:
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(BILLED_OTHERWISE["api-key"][0]))
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", str(newer))
        look = asyncio.ensure_future(
            runtime.look_for_agent("claude")  # Settings → Agents & models, another tab;
            if failed == "its-start"
            else runtime.glance_agent("claude")  # a glance (a sign-in from the page, done).
        )
        ended: list[str] = []
        work.add_done_callback(lambda _: ended.append("work"))
        look.add_done_callback(lambda _: ended.append("look"))
        await asyncio.wait({work, look})
        assert ended == (["work", "look"] if returns == "older-first" else ["look", "work"])
        status = runtime.agent_status("claude")
        assert (status["status"], status.get("pays")) == (
            agents.READY,
            "Uses your Anthropic API key",
        ), status
        if failed == "its-start":
            assert look.result()["status"] == agents.READY, look.result()  # What Settings said.
        if returns == "older-first":
            with pytest.raises(ValueError, match=r"Not signed in|Not logged in"):
                work.result()  # It really was signed out as that work came.
        else:
            assert work.result() == ("claude", "")  # Signed in since: it runs on Claude.
    finally:
        await runtime.stop()


# What Claude's provider refused a turn for (QA's RC6-1): its HTTP status, Claude's kind of error
# and words, as 2.1.335 says them (tests/fake_claude.py: refused.json).
REFUSED = {
    "no-credit": {
        "status": 400,
        "error": "billing_error",
        "result": "Your credit balance is too low to access the Anthropic API. Please go to Plans "
        "& Billing to upgrade or purchase credits.",
    },
    "invalid-key": {
        "status": 401,
        "error": "authentication_failed",
        "result": "Invalid API key · Please run /login",
    },
}


def refusing(refused: str):
    """Claude's provider refusing each request from now on, as REFUSED says (refused.json)."""
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "refused.json").write_text(json.dumps(REFUSED[refused]))


async def refused_a_turn(runtime, harness, refused: str):
    """Claude on an API key, its provider refusing (REFUSED): a worker's turn refused."""
    refusing(refused)
    await spawned(runtime, harness, "Refused", agent="claude")
    await until(lambda: getattr(runtime.connection("claude")[0], "trouble", ""), 30)


@pytest.mark.parametrize("refused", REFUSED)
async def test_what_claudes_provider_refused_stands_until_a_turn_runs(
    tmp_path, claude_on_path, monkeypatch, refused
):
    """QA (0.1.70 RC6, RC6-1): on an API key, a worker's turn was refused (no credit, 400; or
    the key, 401), and Settings said so. Nothing changed, and the @ list's look found Claude
    signed in, as on a key it still is: RC6 took that for the refusal past. Settings said
    Ready, its billing words gone, and @Claude was picked and sent, to the same refusal. A look
    proves no request runs: what the provider refused stands, said in Settings, and a key it
    refused is Sign-in needed (@Claude: Pick to sign in); its credit is Settings' to say, as in
    0.1.69. Once a turn begun since runs, it is past."""

    async def check(self, folder):  # Its version's check, passed (at once).
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(BILLED_OTHERWISE["api-key"][0]))
    for name in ("STATUS_SECONDS", "UNREADY_SECONDS"):  # (Its last look is past at once.)
        monkeypatch.setattr(f"chiefofstaff.runtime.{name}", 0.0)
    harness, runtime = await claude_alone(tmp_path)
    said = REFUSED[refused]["result"]
    held = agents.SIGN_IN if refused == "invalid-key" else agents.READY
    try:
        await refused_a_turn(runtime, harness, refused)
        assert (await runtime.look_for_agent("claude"))["problem"] == said  # Settings says so.
        # The @ list opened (POST /api/agents/status): its own look finds Claude signed in.
        picker = {row["name"]: row for row in await runtime.refresh_agent_status()}
        assert picker["claude"]["status"] == held, picker["claude"]
        row = await runtime.look_for_agent("claude")  # Settings again.
        assert row["problem"] == said, row
        assert runtime.agent_status("claude")["status"] == held
        (Path(os.environ["FAKE_CLAUDE_HOME"]) / "refused.json").unlink()  # Credit, a key: taken.
        worker = await spawned(runtime, harness, "Again", agent="claude")
        await until(lambda: harness.store.session(worker)["status"] == "done", 30)
        row = await runtime.look_for_agent("claude")
        assert (row["status"], row["problem"]) == (agents.READY, ""), row
        assert runtime.agent_status("claude")["pays"] == "Uses your Anthropic API key"
    finally:
        await runtime.stop()


@pytest.mark.parametrize("how", ["signed-in-again-from-settings", "another-kind-of-account"])
async def test_a_key_claudes_provider_refused_is_past_once_signed_in_anew(
    tmp_path, claude_on_path, monkeypatch, how
):
    """Its provider refused Claude's key (QA's RC6-1): Sign-in needed, whatever a look finds,
    until a turn runs; or a new credential, seen for sure: Claude signed in again from Settings
    (its own login, run there and done), or signed in as another kind of account."""

    async def check(self, folder):  # Its version's check, passed (at once).
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(BILLED_OTHERWISE["api-key"][0]))
    harness, runtime = await claude_alone(tmp_path)
    try:
        await refused_a_turn(runtime, harness, "invalid-key")
        assert runtime.agent_status("claude")["status"] == agents.SIGN_IN
        if how == "another-kind-of-account":
            monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps({"authMethod": "claude.ai"}))
            await runtime.glance_agent("claude")
        else:
            await runtime.setups.sign_in("claude", "console")
            await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
            (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve").write_text("ok")
            await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
            assert runtime.setups.view()["claude"]["state"] == "done"
        row = await runtime.look_for_agent("claude")
        assert (row["status"], row["problem"]) == (agents.READY, ""), row
    finally:
        await runtime.stop()


async def test_work_a_billing_change_lets_go_on_says_why_not_a_reset(
    tmp_path, claude_on_path, monkeypatch
):
    """QA (0.1.70 RC4, RC4-2): billed by an API key now, the work Claude's used-up plan held
    went on, once, rightly at once; but Handled for you and the Router said it went on "once
    its limit reset", two hours before that. It says why: how Claude is billed now. A reset
    keeps its words (test_agent_setup's test_work_held_for_a_limit_goes_on_by_itself…)."""
    monkeypatch.setattr(task_actions, "GO_ON_MARGIN", 0.2)
    monkeypatch.setattr("chiefofstaff.runtime.RESUME_SECONDS", 0.2)
    resets = (int(time.time()) // 60 + 120) * 60
    info = {"status": "rejected", "rateLimitType": "five_hour", "utilization": 1.0,
            "resetsAt": resets}  # fmt: skip
    monkeypatch.setenv("FAKE_CLAUDE_LIMIT", json.dumps(info))
    harness, runtime = await claude_alone(tmp_path)
    try:
        _, paused, _ = await limited(harness, runtime, "claude", "Hit the usage limit")
        await saved(runtime, {"new_workers": "claude"})
        held = await spawn_on(harness, runtime, title="Count the rows", instructions="Reply: 4",
                              agent="claude")  # fmt: skip
        assert held.error.startswith("Not started: Claude's 5-hour limit is used up"), held
        (card,) = [m for m in harness.store.messages(harness.router_id)
                   if m["meta"].get("agent_refused")]  # fmt: skip
        monkeypatch.delenv("FAKE_CLAUDE_LIMIT")
        await runtime.workers.release_idle(time.time() + 86400)
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(BILLED_OTHERWISE["api-key"][0]))
        await runtime.glance_agent("claude")  # Billed by a key now, seen.
        await until(lambda: len(harness.store.all("SELECT id FROM handled")) == 2, 30)
        because = "Claude is billed by your API key now"
        said = sorted(row["text"] for row in harness.store.all("SELECT text FROM handled"))
        assert said == [f"Started “Count the rows”: {because}", f"“Fix it” went on: {because}"]
        resumed = harness.store.message(card["id"])["meta"]["resumed"]
        assert resumed == f"Resumed, as {because}"
        router = [text for _, text in harness.kinds(harness.router_id)]
        assert [text for text in router if "resumed" in text.lower()], router
        assert not [text for text in router if "limit reset" in text], router
        assert runtime.tasks.get(paused)["status"] != "waiting"
    finally:
        await runtime.stop()


def readers(tmp_path) -> dict[int, str]:
    """This test's stand-in Claude session processes running now (a /usage reader among them),
    by their command lines as the process table lists them."""
    return {
        pid: command
        for pid, (_, command) in process_table().items()
        if str(tmp_path) in command and "stream-json" in command
    }


@pytest.mark.parametrize("running", [False, True], ids=["nothing-of-claude-runs", "claude-runs"])
def test_a_plan_read_under_way_ends_with_chief_of_staff_and_its_reader_too(
    tmp_path, claude_on_path, monkeypatch, running
):
    """A plan's read goes on after what waited for it (PLAN_WAIT): one under way as Chief of
    Staff stops ends with it, and so does the process started for it (a reader of Claude's
    /usage, slow to answer), waited for: none outlives Chief of Staff, and nothing of it is
    left to the end of its event loop."""
    unraisable: list = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)
    monkeypatch.setattr("chiefofstaff.runtime.PLAN_WAIT", 0.5)
    log = tmp_path / "claude-log.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_USAGE_DELAY", "60")
    claude_usage(monkeypatch, five_hour=(30, 0))

    async def stopped_mid_read() -> dict[int, str]:
        _, runtime = await claude_alone(tmp_path, new_workers="claude")
        try:
            if running:  # New work: Claude started for it, its plan read by a reader of its own.
                assert (await runtime.new_worker_agent("", False))[0] == "claude"
            else:  # Usage: nothing of Claude runs, its plan read by a reader started alone.
                await runtime.read_plans(start=True, wait=0.5)
                assert runtime.connection("claude")[0] is None
            await until(lambda: usage_reads(log), 30)  # Asked: its answer comes in a minute.
            assert readers(tmp_path), "its reader runs"
        finally:
            await runtime.stop()
        assert all(task.done() for task in runtime.plans_reading.values())
        return readers(tmp_path)

    assert asyncio.run(stopped_mid_read()) == {}, "no reader outlives Chief of Staff"
    gc.collect()
    assert not unraisable, [str(said.exc_value) for said in unraisable]


def test_the_point_is_one_of_a_few_or_only_at_the_limit(tmp_path):
    harness = Harness(tmp_path / "data")
    store = harness.store
    assert agents.failover_at(store) == 90
    # Chosen with Copilot alone (nothing else of agents saved yet): kept.
    assert agents.save(store, agents.planned(store, {"failover_at": 85}))
    assert agents.failover_at(store) == 85
    for wrong in (70, 100, True, "90"):
        with pytest.raises(ValueError, match="New work moves to the next agent at"):
            agents.planned(store, {"failover_at": wrong})


def test_copilots_quota_is_its_premium_requests_with_a_reset_only_ahead():
    now = 1_790_000_000
    premium = {"entitlementRequests": 1000, "usedRequests": 413, "remainingPercentage": 58.7,
               "isUnlimitedEntitlement": False, "resetDate": "2027-01-01T00:00:00Z"}  # fmt: skip
    chat = {"isUnlimitedEntitlement": True, "remainingPercentage": 100.0}
    assert quota_usage({"chat": chat, "premium_interactions": premium}, now) == [
        {"label": "premium requests", "used": 41, "resets_at": 1798761600}
    ]
    # A reset said at or before now (as Copilot 1.0.112 said it) is not known.
    past = premium | {"resetDate": "2020-01-01T00:00:00Z"}
    assert quota_usage({"premium_interactions": past}, now) == [
        {"label": "premium requests", "used": 41, "resets_at": 0}
    ]
    unlimited = premium | {"isUnlimitedEntitlement": True}
    assert quota_usage({"premium_interactions": unlimited}, now) == []


async def test_copilot_keeps_the_billing_unit_from_the_same_quota_read():
    from types import SimpleNamespace

    from copilot.generated.rpc import AccountGetQuotaResult

    from chiefofstaff.backend import CopilotBackend

    reads = []
    premium = {
        "entitlementRequests": 1000,
        "usedRequests": 270,
        "remainingPercentage": 73.0,
        "isUnlimitedEntitlement": False,
        "overage": 0.0,
        "overageAllowedWithExhaustedQuota": False,
        "usageAllowedWithExhaustedQuota": False,
        "resetDate": "2020-01-01T00:00:00Z",
        "tokenBasedBilling": True,
    }

    async def request(method, params, **kwargs):
        reads.append(method)
        return {"quotaSnapshots": {"premium_interactions": premium}}

    async def get_quota(params, **kwargs):
        return AccountGetQuotaResult.from_dict(await request("account.getQuota", {}, **kwargs))

    client: Any = SimpleNamespace(
        _client=SimpleNamespace(request=request),
        rpc=SimpleNamespace(account=SimpleNamespace(get_quota=get_quota)),
    )
    backend = CopilotBackend(client)
    assert await backend.quota() == [{"label": "AI credits", "used": 27, "resets_at": 0}]
    del premium["tokenBasedBilling"]
    assert await backend.quota() == [{"label": "premium requests", "used": 27, "resets_at": 0}]
    assert reads == ["account.getQuota", "account.getQuota"]


async def test_an_agent_that_cant_run_shows_no_plan_from_before(
    tmp_path, codex_installed, monkeypatch
):
    """Found by the gate (ui_edges agents_states): Codex's plan read while it was signed in, then
    signed out: its row's status carried that reading, and the page drew a meter on a row that
    says Sign in. Its status says the plan only while it can work (ready, or at its limit)."""
    monkeypatch.setenv("FAKE_CODEX_LIMITS", json.dumps({"used": 42}))
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.look_for_agent("codex")
        assert runtime.agent_status("codex")["usage"][0]["used"] == 42
        runtime.sign_in_lost("codex", "Not logged in: run codex login")
        status = runtime.agent_status("codex")
        assert status["status"] == agents.SIGN_IN and "usage" not in status, status
    finally:
        await runtime.stop()


async def test_a_failed_quota_read_keeps_copilots_last_reading_until_it_resets(
    tmp_path, codex_installed, monkeypatch
):
    """Found in review: one quota read that failed (timed out, Copilot reconnecting, a 502)
    wiped the reading before it, for five minutes: new work went back to Copilot at 95%, Usage
    said Copilot doesn't say, and the next good read said the Home notice again. A failed read
    keeps the last one until its reset."""
    clock = Clock(monkeypatch)
    resets = int(time.time()) + 3600
    client = Quota(used=95, resets_at=resets)
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    router = harness.router_id
    moved = f"Copilot is at 95% of its premium requests until {agents.until_words(resets)}; "
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.read_plans()
        assert notices(harness, router).count(f"{moved}new work goes to Codex.") == 1
        for failure in (TimeoutError(), NotStartedError("Copilot is not running"),
                        RuntimeError("502 Bad Gateway")):  # fmt: skip
            client.fails = failure
            reads = client.reads
            clock.ahead += PLANS_EVERY + 1
            await runtime.read_plans()
            assert client.reads == reads + 1, "read again, and failed"
            assert runtime.new_workers_view()["now"] == "codex", failure
            [copilot] = [row for row in runtime.plans_view()["agents"] if row["name"] == "copilot"]
            assert (
                copilot["usage"] == [{"label": "premium requests", "used": 95, "resets_at": resets}]
                and copilot["near"]
            ), failure
            assert runtime.store.get("nearlimit:copilot"), "what was said stands"
        client.fails = None
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans()
        assert notices(harness, router).count(f"{moved}new work goes to Codex.") == 1, "once"
        client.used = 4
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans()
        assert runtime.store.get("nearlimit:copilot") is None, "under the point again"
        assert notices(harness, router).count(f"{moved}new work goes to Codex.") == 1
    finally:
        await runtime.stop()


async def test_copilots_reading_past_its_reset_isnt_known_rather_than_no_limit(
    tmp_path, codex_installed, monkeypatch
):
    """Found in review: once its only limit's reset passed, Copilot's reading showed as "No
    limit on premium requests in your plan". It isn't known until a read says it: new work
    goes where chosen, Usage says Copilot doesn't say, and the notice said stands."""
    clock = Clock(monkeypatch)
    client = Quota(used=95, resets_at=int(time.time()) + 100)
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}})
        await runtime.read_plans()
        assert runtime.new_workers_view()["now"] == "codex"
        clock.ahead += 101
        await runtime.read_plans()
        assert client.reads == 1, "read a minute ago: not again yet"
        [copilot] = [row for row in runtime.plans_view()["agents"] if row["name"] == "copilot"]
        assert copilot["usage"] is None and not copilot["unlimited"], copilot
        assert "usage" not in runtime.agent_status("copilot")
        assert runtime.new_workers_view()["now"] == "copilot"
        assert runtime.store.get("nearlimit:copilot"), "said once for that window still"
    finally:
        await runtime.stop()


async def test_a_tick_with_no_codex_running_leaves_new_work_to_read_codexs_plan(
    tmp_path, codex_installed, monkeypatch
):
    """Found in review: the minute's tick marked Codex's plan read while no Codex process ran
    to read it (the usual case once its workers are let go), so the next new worker didn't read
    it and started on a Codex at 95% that it last heard at 60%. Only a read that happened counts;
    new work reads it with a process started for it (no model call), at most each few minutes."""
    clock = Clock(monkeypatch)
    resets = int(time.time()) + 3 * 3600
    monkeypatch.setenv("FAKE_CODEX_LIMITS", json.dumps({"used": 60, "resets_at": resets}))
    log = tmp_path / "codex-log"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    _, runs = codex_installed
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        first = await spawned(runtime, harness)
        assert runtime.agent(first) == "codex"
        await settle(runtime)
        await runtime.workers.release_idle(time.time() + 86400)
        await settle(runtime)
        codex, _ = runtime.connection("codex")
        processes = getattr(codex, "workers", {}).values()
        assert codex and not [process for process in processes if process.alive()]
        monkeypatch.setenv("FAKE_CODEX_LIMITS", json.dumps({"used": 95, "resets_at": resets}))
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans()  # The watch loop's tick: nothing runs to read it.
        later = await spawned(runtime, harness, "Later")
        assert runtime.agent(later) == "copilot"
        said = f"Codex is at 95% of its 5-hour limit until {agents.until_words(resets)}"
        assert notices(harness, later)[0] == f"Started on Copilot: {said}"
        # Read just now: the next one starts no process to read it again.
        started = len(runs.read_text().splitlines())
        assert runtime.agent(await spawned(runtime, harness, "Again")) == "copilot"
        assert len(runs.read_text().splitlines()) == started
        # Its read: a process of its own that asked for its rate limits, and ran no turn.
        methods = [json.loads(line)["method"] for line in log.read_text().splitlines()]
        read = methods[len(methods) - 1 - methods[::-1].index("initialize") :]
        assert "account/rateLimits/read" in read, read
        assert not {"thread/start", "turn/start"} & set(read), read
    finally:
        await runtime.stop()


async def test_new_work_tries_codexs_plan_at_most_each_few_minutes_when_it_cant_be_read(
    tmp_path, codex_installed, monkeypatch
):
    """A Codex whose plan can't be read (signed in with a key; its read failing) starts no
    process per new worker to try: one try each few minutes."""
    from chiefofstaff.backend_codex import CodexAgent

    clock = Clock(monkeypatch)
    tries = []

    async def read_limits(self, start: bool = False) -> bool:
        tries.append(start)
        return False

    monkeypatch.setattr(CodexAgent, "read_limits", read_limits)
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}, "new_workers": "codex"})
        for title in ("One", "Two"):
            assert runtime.agent(await spawned(runtime, harness, title)) == "codex"
        assert tries.count(True) == 1, tries
        clock.ahead += PLANS_EVERY + 1
        assert runtime.agent(await spawned(runtime, harness, "Three")) == "codex"
        assert tries.count(True) == 2, tries
    finally:
        await runtime.stop()


def test_copilot_says_no_limit_only_for_an_unlimited_plan():
    """Found in review: no premium requests said (a plan with chat only) showed as "No limit
    on premium requests in your plan". Unlimited only when Copilot says so; a plan with chat
    requests only and a limit on them says those; else it doesn't say."""
    now = 1_790_000_000
    chat = {"entitlementRequests": 50, "usedRequests": 50, "remainingPercentage": 0.0,
            "isUnlimitedEntitlement": False, "resetDate": "2027-01-01T00:00:00Z"}  # fmt: skip
    assert quota_usage({"chat": chat}, now) == [
        {"label": "chat requests", "used": 100, "resets_at": 1798761600}
    ]
    unmeasured = chat | {"entitlementRequests": 0, "usedRequests": 0}
    assert quota_usage({"chat": unmeasured}, now) is None
    assert quota_usage({"chat": chat | {"isUnlimitedEntitlement": True}}, now) is None
    assert quota_usage({}, now) is None
    premium = {"isUnlimitedEntitlement": False, "remainingPercentage": None}
    assert quota_usage({"premium_interactions": premium, "chat": chat}, now) is None
    unlimited = premium | {"isUnlimitedEntitlement": True}
    assert quota_usage({"premium_interactions": unlimited, "chat": chat}, now) == []


async def test_copilots_quota_read_says_when_this_copilot_cant_say_and_raises_else():
    """account.getQuota unknown to this Copilot (an older CLI): it can't say (None). Any other
    failure is raised: the reading before it stands (read_plans)."""
    from types import SimpleNamespace

    from chiefofstaff.backend import CopilotBackend

    class UnhandledError(Exception):
        code = -32601  # (The SDK's JSON-RPC error: method not found.)

    def copilot(failure: BaseException) -> CopilotBackend:
        async def get_quota(*_, **__):
            raise failure

        account = SimpleNamespace(get_quota=get_quota)
        client: Any = SimpleNamespace(rpc=SimpleNamespace(account=account))
        return CopilotBackend(client)

    for unknown in (UnhandledError("Method not found"), RuntimeError("Unhandled method x.y")):
        assert await copilot(unknown).quota() is None
    for failure in (TimeoutError(), NotStartedError("Copilot is not running"), OSError("reset")):
        with pytest.raises(type(failure)):
            await copilot(failure).quota()


class SaysQuota(SignedOut):
    """A Copilot CLI that says its quota once signed in, as the SDK reads it: a request that
    fails (signed out, `fails`) is logged by the SDK as a warning with its traceback
    (copilot._jsonrpc's request timing), then raised."""

    def __init__(self, signed_in: bool = False):
        super().__init__(signed_in)
        self.fails: BaseException | None = None
        self.reads = 0

    async def quota(self):
        self.reads += 1
        failure = self.fails or (
            None
            if self.signed_in
            else JsonRpcError(-32603, "Request account.getQuota failed with message: Not "
                              "authenticated. Please authenticate first.")
        )  # fmt: skip
        if failure is None:
            return [{"label": "premium requests", "used": 95, "resets_at": 0}]
        try:
            raise failure
        except Exception:
            said = {"method": "account.getQuota", "request_id": "7", "status": "failed"}
            logging.getLogger("copilot._jsonrpc").warning(
                "JsonRpcClient.request JSON-RPC request finished", extra=said, exc_info=True
            )
            raise


def terminal(caplog) -> list[logging.LogRecord]:
    """What reaches the terminal: warnings and above (no handler of Chief of Staff's own)."""
    return [record for record in caplog.records if record.levelno >= logging.WARNING]


async def test_signed_out_copilots_plan_isnt_read_and_the_terminal_stays_quiet(
    tmp_path, monkeypatch, caplog
):
    """Found in the launch bug bash (RS-2): Copilot signed out (or its token bad), the terminal
    showed the SDK's traceback for each quota read, every five minutes. Signed out, its plan
    isn't read (Copilot's row says why); signed in again, it is."""
    caplog.set_level(logging.DEBUG)
    clock = Clock(monkeypatch)
    harness = Harness(tmp_path / "data")
    await (await harness.connect()).stop()
    client = SaysQuota()
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        assert runtime.status["error"] == "Copilot is not signed in."
        caplog.clear()
        for _ in range(5):  # Twenty-five minutes of the minute's tick.
            clock.ahead += PLANS_EVERY + 1
            await runtime.read_plans()
        assert client.reads == 0
        assert not terminal(caplog), [record.getMessage() for record in terminal(caplog)]
        assert not [record for record in caplog.records if record.exc_info]
        client.signed_in = True
        await runtime.recover_now()
        await settle(runtime)
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans()
        assert client.reads == 1 and runtime.plan_gauges("copilot")
    finally:
        await runtime.stop()


async def test_a_quota_read_that_fails_is_said_once_in_a_line_for_its_reason(
    tmp_path, monkeypatch, caplog
):
    """RS-2: a read that fails while Copilot runs (its token gone bad since, the network down,
    timed out) is one line, no traceback, said once for its reason (not each five minutes);
    the reading before stands. Read again, a later failure is said again."""
    caplog.set_level(logging.DEBUG)
    clock = Clock(monkeypatch)
    client = SaysQuota(signed_in=True)
    harness = Harness(tmp_path / "data", client=client)
    runtime = await harness.connect()
    try:
        await runtime.read_plans()
        assert runtime.near_limit("copilot")
        failures = [
            JsonRpcError(-32603, "Request account.getQuota failed with message: Not "
                         "authenticated. Please authenticate first."),
            TimeoutError(),
            OSError("Network is unreachable"),
        ]  # fmt: skip
        said = []
        for failure in failures:
            caplog.clear()
            client.fails = failure
            for _ in range(3):
                clock.ahead += PLANS_EVERY + 1
                await runtime.read_plans()
                assert runtime.near_limit("copilot"), "the reading before stands"
            assert not [record for record in caplog.records if record.exc_info]
            lines = [record.getMessage() for record in terminal(caplog)]
            assert len(lines) == 1 and "\n" not in lines[0], lines
            said.append(lines[0])
        assert said == [
            "Copilot's plan could not be read (Not authenticated. Please authenticate first.); "
            "its last reading stands.",
            "Copilot's plan could not be read (it timed out); its last reading stands.",
            "Copilot's plan could not be read (Network is unreachable); its last reading stands.",
        ]
        client.fails = None
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans()
        caplog.clear()
        client.fails = TimeoutError()
        clock.ahead += PLANS_EVERY + 1
        await runtime.read_plans()
        assert [record.getMessage() for record in terminal(caplog)] == [said[1]]
    finally:
        await runtime.stop()


async def test_codex_and_claude_plan_reads_say_nothing_in_the_terminal(
    tmp_path, codex_installed, claude_on_path, monkeypatch, caplog
):
    """RS-2, the other agents: Codex signed out, Claude Code (its /usage not knowing its plan
    yet, read by a process started for it): reading their plans for Usage and new work, ticks
    after, puts nothing in the terminal."""
    caplog.set_level(logging.DEBUG)
    clock = Clock(monkeypatch)
    monkeypatch.setenv("FAKE_CODEX_SIGNED_OUT", "1")
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    try:
        await saved(runtime, {"codex": {"enabled": True}, "claude": {"enabled": True}})
        caplog.clear()
        for _ in range(3):
            clock.ahead += PLANS_EVERY + 1
            await runtime.read_plans(start=True)  # Usage open.
            await runtime.read_plans("codex", start=True)  # A new worker.
            await runtime.read_plans()  # The tick.
        assert runtime.plan_gauges("codex") is None and runtime.plan_gauges("claude") is None
        assert not [record for record in caplog.records if record.exc_info]
        assert not terminal(caplog), [record.getMessage() for record in terminal(caplog)]
    finally:
        await runtime.stop()


def test_a_near_limit_notice_kept_in_the_chat_never_says_tomorrow():
    """Bug bash SET-04: the near-limit notice stays in Home's chat, and "until tomorrow 12:30
    AM" read wrong once midnight passed (Usage, drawn as it opens, said "resets 12:30 AM"). Its
    reset by its time alone within a day, by its weekday after."""
    from datetime import datetime

    from chiefofstaff.runtime import Runtime

    def local(at: str) -> float:  # In this computer's time zone.
        return datetime.fromisoformat(at).timestamp()

    night, soon = local("2026-12-01T23:57"), local("2026-12-02T00:30")
    assert agents.reset_words(soon, night) == "tomorrow 12:30 AM"  # (Usage's, drawn as it opens)
    assert agents.until_words(soon, night) == "12:30 AM"
    morning = local("2026-12-01T10:00")
    assert agents.until_words(local("2026-12-02T23:58"), morning) == "Wed 11:58 PM"
    assert agents.until_words(local("2026-12-01T14:00"), morning) == "2:00 PM"
    tomorrow = local(time.strftime("%Y-%m-%dT00:00")) + 24 * 3600 + 30 * 60
    said = Runtime.near_words("codex", {"used": 92, "label": "5-hour limit", "resets_at": tomorrow})
    assert said == f"Codex is at 92% of its 5-hour limit until {agents.until_words(tomorrow)}"
    assert "tomorrow" not in said
