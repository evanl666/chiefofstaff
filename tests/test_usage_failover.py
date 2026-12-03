"""Before a plan's limit (0.1.64): once an agent's plan is that much used (Settings → Agents &
models, 90% by default, or only at the limit), new work starts on the next agent ready, said
once on Home; running work stays where it is; an agent that gives no figures moves only at its
limit, as before. Stand-ins say their plans: Copilot's quota (Quota, below), Codex's rate limits
(tests/fake_codex.py, FAKE_CODEX_LIMITS), Claude's stream (tests/fake_claude.py,
FAKE_CLAUDE_LIMIT); the harness's own Copilot says none."""

import json
import logging
import sys
import time
from typing import Any

import pytest
from conftest import FakeClient, Harness, settle
from copilot._jsonrpc import JsonRpcError
from test_agents import spawn_on
from test_claude_workers import claude_worker
from test_roles import saved
from test_without_copilot import SignedOut

from chiefofstaff import agents
from chiefofstaff.backend import NotStartedError, quota_usage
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
    """RS-2, the other agents: Codex signed out, Claude Code (whose plan only its runs say):
    reading their plans for Usage and new work, ticks after, puts nothing in the terminal."""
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
