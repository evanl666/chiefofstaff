"""Before a plan's limit (0.1.64): once an agent's plan is that much used (Settings → Agents &
models, 90% by default, or only at the limit), new work starts on the next agent ready, said
once on Home; running work stays where it is; an agent that gives no figures moves only at its
limit, as before. Stand-ins say their plans: Copilot's quota (Quota, below), Codex's rate limits
(tests/fake_codex.py, FAKE_CODEX_LIMITS), Claude's stream (tests/fake_claude.py,
FAKE_CLAUDE_LIMIT); the harness's own Copilot says none."""

import json
import sys
import time

import pytest
from conftest import FakeClient, Harness, settle
from test_agents import spawn_on
from test_claude_workers import claude_worker
from test_roles import saved

from chiefofstaff import agents
from chiefofstaff.backend import quota_usage

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Other agents need macOS/Linux")


class Quota(FakeClient):
    """A Copilot that says its quota (account.getQuota, as CopilotBackend.quota gives it): its
    premium requests `used` percent (None: this Copilot can't say)."""

    def __init__(self, used: int | None = None):
        super().__init__()
        self.used = used
        self.reads = 0

    async def quota(self):
        self.reads += 1
        if self.used is None:
            raise RuntimeError("Unhandled method account.getQuota")
        return [{"label": "premium requests", "used": self.used, "resets_at": 0}]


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
        until_then = agents.reset_words(resets)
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
    [found] = quota_usage({"chat": chat, "premium_interactions": premium}, now)
    assert found == {"label": "premium requests", "used": 41, "resets_at": 1798761600}
    # A reset said at or before now (as Copilot 1.0.112 said it) is not known.
    past = premium | {"resetDate": "2020-01-01T00:00:00Z"}
    assert quota_usage({"premium_interactions": past}, now)[0]["resets_at"] == 0
    unlimited = premium | {"isUnlimitedEntitlement": True}
    assert quota_usage({"premium_interactions": unlimited}, now) == []
    assert quota_usage({"chat": chat}, now) == []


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
