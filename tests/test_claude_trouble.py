"""What a Claude turn says of its sign-in or billing (ClaudeAgent.trouble), as 0.1.69 has it and
0.1.70 keeps it (the owner's decision after QA's RC7): kept by a turn whose words name a key, a
login or billing; said by each look of Settings while Claude's backend runs (until it restarts,
or a new build of it is checked); a look that finds Claude signed in clears the sign-in a turn
lost, never that. Each test here runs as it is against 0.1.69's own source and tests (with this
stand-in Claude, tests/fake_claude.py: refused.json), and passes there too."""

import json
import os
import sys
from pathlib import Path

import pytest
from conftest import Harness
from test_claude_workers import PASSED, spawn_on
from test_roles import saved, until

from chiefofstaff import agents, backend_claude
from chiefofstaff.roles import WORKER

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Claude workers need macOS/Linux")

# What Claude's provider refused a turn for: its HTTP status, Claude's kind of error and its words.
NO_CREDIT = {
    "status": 400,
    "error": "billing_error",
    "result": "Your credit balance is too low to access the Anthropic API. Please go to Plans & "
    "Billing to upgrade or purchase credits.",
}
INVALID_KEY = {
    "status": 401,
    "error": "authentication_failed",
    "result": "Invalid API key · Please run /login",
}
REVOKED = {
    "status": 401,
    "error": "authentication_failed",
    "result": "The access token has been revoked.",
}
NO_FUNDS = {
    "status": 400,
    "error": "billing_error",
    "result": "This billing account has no funds. Sign in again to manage your payment method.",
}


def refusing(said: dict | None):
    """Claude's provider refusing each request from now on, as `said` (None: taking them)."""
    home = Path(os.environ["FAKE_CLAUDE_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    if said is None:
        (home / "refused.json").unlink(missing_ok=True)
    else:
        (home / "refused.json").write_text(json.dumps(said))


async def on_a_key(tmp_path, monkeypatch):
    """Chief of Staff with Claude on, signed in on an API key (its check passed at once); a look
    of Claude's stands no time, so the @ list looks again each time it opens."""

    async def check(self, folder):
        return dict(PASSED)

    monkeypatch.setattr(backend_claude.ClaudeAgent, "check", check)
    key = {"authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"}
    monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps(key))
    for name in ("STATUS_SECONDS", "UNREADY_SECONDS"):
        monkeypatch.setattr(f"chiefofstaff.runtime.{name}", 0.0)
    harness = Harness(tmp_path / "data")
    runtime = await harness.connect()
    await saved(runtime, {"claude": {"enabled": True}})
    return harness, runtime


async def worker(harness, runtime, title: str, reply: str = "Teal") -> str:
    """A worker the Router starts on Claude (named for it)."""
    made = await spawn_on(
        harness, runtime, title=title, instructions=f"Reply with just: {reply}", agent="claude"
    )
    return made["session_id"]


async def refused(harness, runtime, said: dict) -> str:
    """A worker on Claude whose turn its provider refused, as `said`: failed."""
    refusing(said)
    session = await worker(harness, runtime, "Refused")
    await until(lambda: harness.store.session(session)["status"] == "failed", 30)
    return session


def status(runtime) -> str:
    """Claude's status as the @ list has it: "ready" is picked; "signin" opens its sign-in."""
    return runtime.agent_status("claude")["status"]


async def picker(runtime) -> str:
    """The @ list opened (POST /api/agents/status: Claude looked at again): its status."""
    return {row["name"]: row for row in await runtime.refresh_agent_status()}["claude"]["status"]


def auth_reads(runs) -> int:
    """How many times the stand-in Claude was asked how it is signed in (`auth status`)."""
    lines = runs.read_text().splitlines() if runs.exists() else []
    return sum(json.loads(line)[:2] == ["auth", "status"] for line in lines)


async def settings(runtime) -> tuple[str, str]:
    """Claude's row in Settings → Agents & models (a look of its own): its status and problem."""
    row = await runtime.look_for_agent("claude")
    return row["status"], row["problem"]


@pytest.mark.parametrize(
    ("said", "then"), [(NO_CREDIT, agents.READY), (INVALID_KEY, agents.SIGN_IN)],
    ids=["no-credit", "invalid-key"],
)  # fmt: skip
async def test_a_look_never_clears_what_a_turn_said(
    tmp_path, claude_on_path, monkeypatch, said, then
):
    """QA's RC6-1: its provider refused a turn (no credit; a key it does not take), and nothing
    changed. The @ list's look finds Claude signed in on its key all the same, and is picked;
    Settings, looking, says what the turn said again (Can't run here; Sign-in needed)."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, said)
        assert (await settings(runtime))[1] == said["result"]
        assert await picker(runtime) == agents.READY
        assert await settings(runtime) == (then, said["result"])
        assert status(runtime) == then
    finally:
        await runtime.stop()


async def test_a_refusal_in_words_of_no_key_nor_billing_is_not_kept(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC7-1: a 401 (`authentication_failed`) whose words name no key, no login and no
    billing ("The access token has been revoked."): nothing of it is kept, nor said: Ready."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, REVOKED)
        assert status(runtime) == agents.READY
        assert await settings(runtime) == (agents.READY, "")
        assert await picker(runtime) == agents.READY
    finally:
        await runtime.stop()


async def test_a_sign_in_from_settings_leaves_what_a_turn_said_of_billing(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC7-1: its provider refused a turn for billing, in words that say to sign in again
    (Sign-in needed); signed in again from Settings, on the same kind of account: Ready, until
    Settings looks and says what that turn said again."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, NO_FUNDS)
        assert status(runtime) == agents.SIGN_IN
        await runtime.setups.sign_in("claude", "console")
        await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
        (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve").write_text("ok")
        await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
        assert runtime.setups.view()["claude"]["state"] == "done"
        assert status(runtime) == agents.READY
        assert await settings(runtime) == (agents.SIGN_IN, NO_FUNDS["result"])
    finally:
        await runtime.stop()


async def test_a_turn_that_runs_after_a_refused_key_leaves_claude_signed_out_until_a_look(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC7-2: its provider refused Claude's key, then took it again, and another worker on
    Claude ran a turn (the owner's message): Claude still says Sign-in needed (@Claude opens its
    sign-in), and Settings what that turn said; the @ list's next look finds it signed in."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        other = await worker(harness, runtime, "Other")
        await until(lambda: harness.store.session(other)["status"] == "done", 30)
        await refused(harness, runtime, INVALID_KEY)
        refusing(None)
        await runtime.owner_send(other, "Reply with just: Amber")
        await until(lambda: ("assistant", "Amber") in harness.kinds(other), 30)
        assert status(runtime) == agents.SIGN_IN
        assert await settings(runtime) == (agents.SIGN_IN, INVALID_KEY["result"])
        assert await picker(runtime) == agents.READY
    finally:
        await runtime.stop()


async def test_a_key_refused_late_after_another_account_was_seen_goes_with_the_next_look(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC7-3: a turn on Claude's key was refused, its answer late: meanwhile Claude was
    signed in on its Claude plan, and a look saw it. That answer, as it came, said Sign-in
    needed; the @ list's next look finds the plan: Ready, picked."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        refusing(INVALID_KEY | {"delay": 3.0})
        session = await worker(harness, runtime, "Refused late")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps({"authMethod": "claude.ai"}))
        assert await picker(runtime) == agents.READY
        assert harness.store.session(session)["status"] != "failed", "seen before its answer"
        await until(lambda: harness.store.session(session)["status"] == "failed", 30)
        assert status(runtime) == agents.SIGN_IN
        assert await picker(runtime) == agents.READY
        assert runtime.agent_status("claude")["pays"] == "Uses your Claude plan"
    finally:
        await runtime.stop()


async def test_work_saved_for_a_sign_in_goes_once_signed_in_as_settings_says_a_turns_trouble(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC8-1: a turn's key was refused, Claude was signed out, and work named for Claude
    was saved for once signed in. Signed in again from Settings, its look found it signed in,
    slowly; meanwhile Settings looked, and said the turn's refusal again, as Claude's backend
    keeps it. RC8 took that for a newer look than the sign-in's, which counted for nothing: the
    work waited for the next look. It goes on by itself, once, as Claude is seen signed in."""
    monkeypatch.setattr("chiefofstaff.runtime.RESUME_SECONDS", 0.2)
    _, runs = claude_on_path
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, INVALID_KEY)
        refusing(None)
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        title = "Willow standing order"
        await spawn_on(harness, runtime, title=title, instructions="Reply with just: Willow",
                       agent="claude")  # fmt: skip
        assert harness.store.items("agentrefusal:"), "saved for once signed in"
        await runtime.setups.sign_in("claude", "console")
        await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", "1.5")
        asked = auth_reads(runs)
        (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve").write_text("ok")
        await until(lambda: auth_reads(runs) > asked, 30)  # Its look of the sign-in, under way:
        assert (await settings(runtime))[1] == INVALID_KEY["result"]  # Settings, meanwhile.
        await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
        assert runtime.setups.view()["claude"]["state"] == "done"

        def started() -> list[dict]:
            return [row for row in harness.store.open_sessions(WORKER) if row["title"] == title]

        await until(lambda: not harness.store.items("agentrefusal:") and started(), 30)
        (made,) = started()
        await until(lambda: harness.store.session(made["id"])["status"] == "done", 30)
    finally:
        await runtime.stop()
