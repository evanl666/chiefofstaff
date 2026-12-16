"""Whether Claude is ready, and what a Claude turn says of its sign-in or billing
(ClaudeAgent.trouble), as 0.1.69 has them and 0.1.70 keeps them (the owner's decisions after QA's
RC7 and RC9): each glance, look or start says Claude's status as it returns, the last one
standing; a turn whose words name a key, a login or billing keeps them, said by each look of
Settings while Claude's backend runs; a look that finds Claude signed in clears the sign-in a
turn lost, never that. 0.1.73 (the owner's choice) keeps them until evidence Claude runs again,
not until it restarts only: a turn begun after them that its provider took; for a key's refusal
(not billing's), a sign-in from Chief of Staff whose own login ended well (unless its own
environment has the key), not a look meanwhile; another kind of account seen; a restart, or a
new build checked, as before. On that evidence Claude's status (the @ list's) drops at once what
it took from them, never what a look found itself; and a refusal of a turn begun before such a
sign-in, or another kind of account seen, says nothing of Claude's status as it comes.
Each test here but those marked "0.1.73" runs as it is against 0.1.69's own source and tests
(with this stand-in Claude, tests/fake_claude.py: AUTH_DELAY, refused.json), and passes there
too, as on 0.1.71's and 0.1.72's source."""

import asyncio
import json
import os
import signal
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest
from conftest import Harness
from test_claude_workers import PASSED, spawn_on
from test_roles import saved, until

from chiefofstaff import agents, agentsetup, backend_claude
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


async def signed_in_from_settings(runtime):
    """Claude signed in again from Settings (its console sign-in: a key of its own), done."""
    await runtime.setups.sign_in("claude", "console")
    await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
    (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve").write_text("ok")
    await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
    assert runtime.setups.view()["claude"]["state"] == "done"


async def stopped(runtime):
    """Chief of Staff stopped, and any sign-in's login a test began ended with it, whatever the
    test came to: one that failed before its owner approved left `claude auth login` waiting
    for hours (QA's RC1-2 case, on code without its fix)."""
    for run in list(runtime.setups.runs.values()):
        if run.process is not None and run.process.returncode is None:
            with suppress(Exception):
                await run.end()
    await runtime.stop()


def ended(process) -> bool:
    """Whether a process Chief of Staff started has ended (its exit seen)."""
    return process is None or process.returncode is not None


def alive(pid: int) -> bool:
    """Whether a process runs still (by its id: one Chief of Staff no longer holds too)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# A `claude auth login` that keeps waiting whatever it is asked (SIGTERM, SIGHUP, SIGINT) and
# doesn't end with whoever started it, as a real one waiting on its local port may: only a kill
# ends it. It writes its process id where STUBBORN_LOGIN_PID says.
STUBBORN = """
import os, signal, time
for kind in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
    signal.signal(kind, signal.SIG_IGN)
open(os.environ["STUBBORN_LOGIN_PID"], "w").write(str(os.getpid()))
print("Opening browser to sign in...", flush=True)
print("If the browser didn't open, visit: https://claude.ai/oauth/authorize?code=true", flush=True)
while True:
    time.sleep(0.2)
"""


def stubborn_login(tmp_path, monkeypatch) -> Path:
    """`claude auth login` as STUBBORN, the rest of `claude` as the stand-in (claude_on_path's):
    where its process id is written."""
    folder = tmp_path / "fake-claude"
    body = folder / "stubborn_login.py"
    body.write_text(STUBBORN)
    written = tmp_path / "login.pid"
    monkeypatch.setenv("STUBBORN_LOGIN_PID", str(written))
    (folder / "claude").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "auth" ] && [ "$2" = "login" ]; then\n'
        f'  exec "{sys.executable}" "{body}" "$@"\n'
        "fi\n"
        f'exec "{sys.executable}" "{folder / "stand-in" / "claude"}" "$@"\n'
    )
    return written


def taken(written: Path) -> int:
    """The process id a stubborn login wrote (its file gone, for the next one's)."""
    pid = int(written.read_text())
    written.unlink()
    return pid


async def login_started(written: Path) -> int:
    """The process id a stubborn login wrote, once it has."""
    await until(lambda: written.exists() and written.read_text(), 10)
    return taken(written)


def page_of(runtime, monkeypatch) -> dict[str, str]:
    """A page open on Chief of Staff (the @ list reads its state's statuses): Claude's status as
    its state last said it, read again at each "state" event."""
    page = {"claude": status(runtime)}
    publish = runtime.bus.publish

    def heard(kind: str, data=None):
        publish(kind, data)
        if kind == "state":
            said = {row["name"]: row for row in runtime.agents_status()}
            page["claude"] = said["claude"]["status"]

    monkeypatch.setattr(runtime.bus, "publish", heard)
    return page


async def turn_over(runtime, session: str):
    """Its worker's turn ended, as Claude said it (ClaudeWorker.end_turn)."""

    def over() -> bool:
        handle = runtime.states.handle(session)
        return not (handle and handle.worker.turn)

    await until(over, 30)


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
        await stopped(runtime)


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
        await stopped(runtime)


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
        await stopped(runtime)


@pytest.mark.parametrize(
    ("said", "then"), [(INVALID_KEY, agents.SIGN_IN), (NO_CREDIT, agents.READY)],
    ids=["invalid-key", "no-credit"],
)  # fmt: skip
async def test_a_turn_that_runs_after_a_refusal_clears_it(
    tmp_path, claude_on_path, monkeypatch, said, then
):
    """QA's RC7-2: its provider refused Claude's key (or credit), then took it again, and
    another worker on Claude ran a turn (the owner's message): @Claude opened its sign-in, as
    the refusal left Claude's status, until the @ list's next look. 0.1.73: that turn, begun
    after the refusal, is evidence Claude runs again: Settings says Ready (0.1.69 and 0.1.70
    said the refusal again, until Claude restarted), and so do Claude's status and the page at
    once, no look needed (0.1.69 and 0.1.70: Sign-in needed until one)."""
    _, runs = claude_on_path
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        other = await worker(harness, runtime, "Other")
        await until(lambda: harness.store.session(other)["status"] == "done", 30)
        await refused(harness, runtime, said)
        assert (await settings(runtime))[1] == said["result"]
        assert status(runtime) == then
        refusing(None)
        page, asked = page_of(runtime, monkeypatch), auth_reads(runs)
        await runtime.owner_send(other, "Reply with just: Amber")
        await until(lambda: ("assistant", "Amber") in harness.kinds(other), 30)
        await turn_over(runtime, other)
        assert (status(runtime), page["claude"]) == (agents.READY, agents.READY)
        assert auth_reads(runs) == asked, "no look of Claude's since"
        assert await settings(runtime) == (agents.READY, "")
        assert await picker(runtime) == agents.READY
    finally:
        await stopped(runtime)


async def test_a_turn_begun_before_a_refusal_leaves_claudes_status_as_it_was(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC7-2: a turn begun before its provider refused Claude's key, ended after (an
    older one that finished later), says nothing of that refusal: Claude still says Sign-in
    needed, and the page isn't told otherwise; one begun after it says Claude runs (0.1.73)."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        began = time.time()
        await refused(harness, runtime, INVALID_KEY)
        claude, _ = runtime.connection("claude")
        page = page_of(runtime, monkeypatch)
        claude.turn_ran(began)  # The older turn's end.
        assert (status(runtime), page["claude"]) == (agents.SIGN_IN, agents.SIGN_IN)
        assert claude.trouble == INVALID_KEY["result"]
        claude.turn_ran(time.time())
        assert (status(runtime), page["claude"]) == (agents.READY, agents.READY)
    finally:
        await stopped(runtime)


async def test_a_glance_that_found_claude_signed_out_stands_after_a_turn_runs(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.73: a turn that runs after a refusal takes away what Claude's status took from that
    refusal, never what a look found itself: signed out (its own `auth status`), Claude still
    says Sign-in needed."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        other = await worker(harness, runtime, "Other")
        await until(lambda: harness.store.session(other)["status"] == "done", 30)
        await refused(harness, runtime, INVALID_KEY)
        refusing(None)
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        assert await picker(runtime) == agents.SIGN_IN  # Its look found it signed out.
        await runtime.owner_send(other, "Reply with just: Amber")
        await until(lambda: ("assistant", "Amber") in harness.kinds(other), 30)
        await turn_over(runtime, other)
        claude, _ = runtime.connection("claude")
        assert claude.trouble == ""
        assert status(runtime) == agents.SIGN_IN
    finally:
        await stopped(runtime)


def test_only_a_turn_begun_after_a_refusal_says_claude_runs_again():
    """QA's RC7-2: a turn begun before its provider's refusal was said, ended after it (an
    older one that finished later), says nothing of it; one begun after it does (0.1.73)."""
    claude = backend_claude.ClaudeAgent("claude")
    began = time.time()
    claude.turn_failed({"result": INVALID_KEY["result"], "api_error_status": 401}, began)
    assert claude.trouble == INVALID_KEY["result"]
    claude.turn_ran(began)  # Begun with the refused one: older than its refusal.
    assert claude.trouble == INVALID_KEY["result"]
    claude.turn_ran(time.time() + 1)
    assert claude.trouble == ""


@pytest.mark.parametrize("key_here", [False, True], ids=["its-own-key", "key-in-environment"])
async def test_a_sign_in_from_settings_clears_a_refusal_of_its_key(
    tmp_path, claude_on_path, monkeypatch, key_here
):
    """0.1.73: its provider refused Claude's key (Sign-in needed); signed in again from
    Settings, Claude says Ready there too (0.1.69 and 0.1.70 said the refusal until Claude
    restarted). Not where Chief of Staff's own environment has ANTHROPIC_API_KEY: Claude's
    workers use that key whatever its sign-in, and the refusal stands."""
    if key_here:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-chiefofstaff-test-not-a-key")
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, INVALID_KEY)
        assert status(runtime) == agents.SIGN_IN
        page = page_of(runtime, monkeypatch)
        await signed_in_from_settings(runtime)
        assert (status(runtime), page["claude"]) == (agents.READY, agents.READY)
        stands = (agents.SIGN_IN, INVALID_KEY["result"]) if key_here else (agents.READY, "")
        assert await settings(runtime) == stands
    finally:
        await stopped(runtime)


async def test_a_look_while_the_turn_that_runs_again_runs_goes_with_its_trouble(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.73, QA's 0.1.71 RC1-1: its provider refused Claude's key, then took it again; the
    owner sent a worker a message (a turn begun after the refusal) and, while it ran, opened
    Settings, whose look said the backend's refusal again, later than that turn began. The turn
    ran: what that look put in Claude's status came from that refusal, and goes with it, so the
    @ list and Settings' open row say Ready at once."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        other = await worker(harness, runtime, "Other")
        await until(lambda: harness.store.session(other)["status"] == "done", 30)
        await refused(harness, runtime, INVALID_KEY)
        refusing(None)
        page = page_of(runtime, monkeypatch)
        await runtime.owner_send(
            other, "Run the shell command `sleep 3`\nThen reply with just: Amber"
        )
        claude, _ = runtime.connection("claude")
        await until(lambda: any(found.turn for found in claude.workers.values()), 30)
        assert await settings(runtime) == (agents.SIGN_IN, INVALID_KEY["result"])  # Meanwhile.
        await until(lambda: ("assistant", "Amber") in harness.kinds(other), 30)
        await turn_over(runtime, other)
        assert (status(runtime), page["claude"]) == (agents.READY, agents.READY)
    finally:
        await stopped(runtime)


async def test_a_sign_in_again_waits_for_the_owner_in_the_browser(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.73, QA's 0.1.71 RC1-2: its provider refused Claude's key, its CLI still signed in
    on it (`auth status` is local), and the owner signed in again from Settings, slower than a
    look's 1.5 s: that look found the old sign-in and ended the run done, its login was stopped
    10 s later, and the refusal stood. A sign-in again ends as its login does: under way until the
    owner approves, then done, the refusal past. On a real Claude Code (the owner's check,
    2026-12-12, its expired credentials on disk), `claude auth login` opened the browser, waited
    for the approval, and exited by itself after it, as this stand-in does."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, INVALID_KEY)
        refusing(None)
        await runtime.setups.sign_in("claude", "console")
        await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
        await asyncio.sleep(3.0)  # The owner, in the browser.
        assert runtime.setups.view()["claude"]["state"] == "running"
        (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve").write_text("ok")
        await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
        assert runtime.setups.view()["claude"]["state"] == "done"
        assert await settings(runtime) == (agents.READY, "")
    finally:
        await stopped(runtime)


async def test_a_failed_sign_in_again_leaves_the_refusal(tmp_path, claude_on_path, monkeypatch):
    """0.1.73, QA's 0.1.71 RC1-3: its provider refused Claude's key, and still does; the
    owner's sign-in again from Settings failed at once ("Login failed"), its CLI still signed in
    on the old key: the run said done, Settings and the @ list Ready, and the next task failed.
    A failed login clears nothing: the run failed, in its words, and Claude still says Sign-in
    needed."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, INVALID_KEY)
        await runtime.setups.sign_in("claude", "console")
        await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
        (Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve").write_text("access_denied")
        await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
        run = runtime.setups.view()["claude"]
        assert (run["state"], run.get("error")) == ("failed", "Login failed: access_denied")
        assert status(runtime) == agents.SIGN_IN
        assert await settings(runtime) == (agents.SIGN_IN, INVALID_KEY["result"])
    finally:
        await stopped(runtime)


async def test_a_first_sign_in_is_done_once_claude_says_it_is_signed_in(
    tmp_path, claude_on_path, monkeypatch
):
    """A first sign-in (Claude signed out, nothing of it refused) ends as before 0.1.73: done
    once a look finds Claude signed in, its login not waited for."""
    _, runtime = await on_a_key(tmp_path, monkeypatch)
    approve = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "approve"
    try:
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        assert await picker(runtime) == agents.SIGN_IN
        await runtime.setups.sign_in("claude", "console")
        await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
        monkeypatch.delenv("FAKE_CLAUDE_SIGNED_OUT")  # Signed in, its login still waiting.
        await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
        assert runtime.setups.view()["claude"]["state"] == "done"
        assert not approve.exists() and status(runtime) == agents.READY
        approve.write_text("ok")  # (Its login, waiting all along, ends.)
        login = runtime.setups.runs["claude"].process
        await until(lambda: ended(login), 30)
    finally:
        await stopped(runtime)


@pytest.mark.parametrize("over", [True, False], ids=["done-by-a-look", "under-way"])
async def test_chief_of_staff_stopping_ends_a_sign_ins_login(
    tmp_path, claude_on_path, monkeypatch, over
):
    """A sign-in's login never outlives Chief of Staff: one under way (a sign-in again, waiting
    for the owner), or (0.1.73) one whose run a look already said done (a first sign-in), its
    login still waiting for an approval that won't come, given END_SECONDS to end by itself
    (0.1.73's first tests left stand-in `claude auth login`s running for hours)."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    login, stopping = None, False
    try:
        if over:
            monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
            assert await picker(runtime) == agents.SIGN_IN
        else:
            await refused(harness, runtime, INVALID_KEY)
        await runtime.setups.sign_in("claude", "console")
        await until(lambda: runtime.setups.view()["claude"].get("url"), 30)
        login = runtime.setups.runs["claude"].process
        if over:
            monkeypatch.delenv("FAKE_CLAUDE_SIGNED_OUT")
            await until(lambda: runtime.setups.view()["claude"]["state"] == "done", 30)
        assert not ended(login), "its login waits for the owner"
        stopping = True
        await runtime.stop()
        await until(lambda: ended(login), 10)
    finally:
        if login is not None and not ended(login):
            with suppress(ProcessLookupError):
                os.killpg(login.pid, signal.SIGKILL)  # (Never left behind, however it went.)
        if not stopping:
            await stopped(runtime)


async def test_a_sign_in_that_takes_too_long_ends_its_login(tmp_path, claude_on_path, monkeypatch):
    """0.1.73: a sign-in again the owner never finishes fails, as taking too long, clearing
    nothing, and its login, still waiting, is ended rather than left behind."""
    monkeypatch.setattr(agentsetup, "RUN_SECONDS", 0.5)
    monkeypatch.setattr(agentsetup, "POLL_SECONDS", 0.1)
    monkeypatch.setattr(agentsetup, "END_SECONDS", 0.5)
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, INVALID_KEY)
        await runtime.setups.sign_in("claude", "console")
        login = runtime.setups.runs["claude"].process
        await until(lambda: runtime.setups.view()["claude"]["state"] != "running", 30)
        assert runtime.setups.view()["claude"].get("error") == "It took too long: try again."
        await until(lambda: ended(login), 10)
        assert await settings(runtime) == (agents.SIGN_IN, INVALID_KEY["result"])
    finally:
        await stopped(runtime)


async def test_a_refusal_of_a_turn_begun_before_a_sign_in_again_says_nothing_of_it(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.73, QA's SI1-1: its provider refused Claude's key; a worker's turn began, its request
    refused late (the old key's answer); meanwhile the owner opened Settings (Sign-in needed)
    and signed in again (done: Ready). That refusal landed, and Claude said Sign-in needed again
    until a turn ran. Begun before the sign-in again, it says nothing of it, as one begun before
    another kind of account was seen says nothing of that (RC7-3): Claude's status, the page and
    Settings stay Ready."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, INVALID_KEY)
        refusing(INVALID_KEY | {"delay": 8.0})  # (Kept: this test begins no other turn.)
        late = await worker(harness, runtime, "Refused late")
        claude, _ = runtime.connection("claude")
        await until(lambda: any(found.turn for found in claude.workers.values()), 30)
        page = page_of(runtime, monkeypatch)
        assert await settings(runtime) == (agents.SIGN_IN, INVALID_KEY["result"])
        await signed_in_from_settings(runtime)
        assert harness.store.session(late)["status"] != "failed", "its refusal comes later"
        assert (status(runtime), page["claude"]) == (agents.READY, agents.READY)
        await until(lambda: harness.store.session(late)["status"] == "failed", 30)
        assert (status(runtime), page["claude"]) == (agents.READY, agents.READY)
        assert await settings(runtime) == (agents.READY, "")
    finally:
        await stopped(runtime)


async def test_a_replaced_sign_ins_login_ends_with_chief_of_staff(
    tmp_path, claude_on_path, monkeypatch
):
    """0.1.73, QA's SI1-2: a first sign-in done by a look, its login still waiting out
    END_SECONDS, then another sign-in begun in its place, then Chief of Staff stopped within
    those seconds: the first login was left running (its stop knew only the newest run). With
    logins that keep waiting whatever they are asked, and don't end with their parent (as a
    real one on its local port may), both end."""
    written = stubborn_login(tmp_path, monkeypatch)
    _, runtime = await on_a_key(tmp_path, monkeypatch)
    first = second = 0
    stopping = False
    try:
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        assert await picker(runtime) == agents.SIGN_IN
        await runtime.setups.sign_in("claude", "console")
        first = await login_started(written)
        monkeypatch.delenv("FAKE_CLAUDE_SIGNED_OUT")
        await until(lambda: runtime.setups.view()["claude"]["state"] == "done", 30)
        await runtime.setups.sign_in("claude", "browser", confirm=True)  # (Within END_SECONDS.)
        second = await login_started(written)
        stopping = True
        await runtime.stop()
        with suppress(AssertionError):
            await until(lambda: not alive(first) and not alive(second), 20)
        assert {"first": alive(first), "second": alive(second)} == {
            "first": False,
            "second": False,
        }, "a login left running"
    finally:
        for pid in (first, second):
            if pid and alive(pid):
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)  # (Never left behind, however it went.)
        if not stopping:
            await stopped(runtime)


@pytest.mark.parametrize("said", [NO_CREDIT, INVALID_KEY], ids=["no-credit", "invalid-key"])
async def test_another_kind_of_account_seen_clears_a_refusal(
    tmp_path, claude_on_path, monkeypatch, said
):
    """0.1.73: its provider refused a turn on Claude's key, then Claude was signed in on its
    Claude plan (in a terminal, say) and the @ list's look saw it: the key's refusal says
    nothing of the plan, and Settings says Ready (0.1.69 and 0.1.70 said the refusal until
    Claude restarted)."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        await refused(harness, runtime, said)
        refusing(None)
        assert (await settings(runtime))[1] == said["result"]
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps({"authMethod": "claude.ai"}))
        assert await picker(runtime) == agents.READY
        assert await settings(runtime) == (agents.READY, "")
    finally:
        await stopped(runtime)


async def test_a_key_refused_late_after_another_account_was_seen_goes_with_the_next_look(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC7-3: a turn on Claude's key was refused, its answer late: meanwhile Claude was
    signed in on its Claude plan, and a look saw it. The @ list's next look finds the plan:
    Ready, picked. 0.1.73: a turn begun before the plan was seen says nothing of it, so Settings
    says Ready too (0.1.69 and 0.1.70 said the key's refusal of the plan, until Claude
    restarted), nor does Claude's status as that answer comes, as for a turn begun before the
    owner signed Claude in again (QA's SI1-1); it said Sign-in needed until the next look
    before."""
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        refusing(INVALID_KEY | {"delay": 3.0})
        session = await worker(harness, runtime, "Refused late")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH", json.dumps({"authMethod": "claude.ai"}))
        assert await picker(runtime) == agents.READY
        assert harness.store.session(session)["status"] != "failed", "seen before its answer"
        await until(lambda: harness.store.session(session)["status"] == "failed", 30)
        assert status(runtime) == agents.READY
        assert await settings(runtime) == (agents.READY, "")
        assert await picker(runtime) == agents.READY
        assert runtime.agent_status("claude")["pays"] == "Uses your Claude plan"
    finally:
        await stopped(runtime)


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
        await stopped(runtime)


@pytest.mark.parametrize("returns", ["older-first", "newer-first"])
async def test_a_failed_start_and_a_look_say_claudes_status_as_they_return(
    tmp_path, claude_on_path, monkeypatch, returns
):
    """QA's RC5-1: work named for Claude while it was signed out, its start's `auth status`
    slow; meanwhile Claude was signed in on its key, and Settings looked. The work is refused
    (its start found Claude signed out); Claude's status is what returned last: the failure,
    then Settings' look, Ready on the key; Settings' look, then the failure, Sign-in needed."""
    _, runs = claude_on_path
    _, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        older, newer = (1.0, 2.0) if returns == "older-first" else (3.0, 0.1)
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", str(older))
        asked = auth_reads(runs)
        work = asyncio.ensure_future(runtime.new_worker_agent("claude", False))  # @Claude.
        await until(lambda: auth_reads(runs) > asked, 30)  # Its start read it signed out.
        monkeypatch.delenv("FAKE_CLAUDE_SIGNED_OUT")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", str(newer))
        look = asyncio.ensure_future(runtime.look_for_agent("claude"))  # Settings, signed in.
        ended: list[str] = []
        work.add_done_callback(lambda _: ended.append("work"))
        look.add_done_callback(lambda _: ended.append("look"))
        await asyncio.wait({work, look})
        assert ended == (["work", "look"] if returns == "older-first" else ["look", "work"])
        with pytest.raises(ValueError, match="Not signed in"):
            work.result()
        assert look.result()["status"] == agents.READY
        then = agents.READY if returns == "older-first" else agents.SIGN_IN
        assert status(runtime) == then
        if then == agents.READY:
            assert runtime.agent_status("claude")["pays"] == "Uses your Anthropic API key"
    finally:
        await stopped(runtime)


async def test_a_look_that_found_claude_signed_out_stands_until_a_newer_one_returns(
    tmp_path, claude_on_path, monkeypatch
):
    """QA's RC9-1: Settings looked while Claude was signed out (its `auth status` slow);
    Claude was signed in on its key meanwhile, that sign-in's own look began, and work started
    Claude, whose first turn its provider refused for credit. Settings' look then returned,
    signed out (Sign-in needed), and the sign-in's look last, signed in: Ready on the key."""
    _, runs = claude_on_path
    harness, runtime = await on_a_key(tmp_path, monkeypatch)
    try:
        monkeypatch.setenv("FAKE_CLAUDE_SIGNED_OUT", "1")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", "5.0")
        asked = auth_reads(runs)
        look = asyncio.ensure_future(runtime.look_for_agent("claude"))
        await until(lambda: auth_reads(runs) > asked, 30)  # Settings' look, signed out.
        monkeypatch.delenv("FAKE_CLAUDE_SIGNED_OUT")
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", "5.6")
        asked = auth_reads(runs)
        glance = asyncio.ensure_future(runtime.glance_agent("claude"))
        await until(lambda: auth_reads(runs) > asked, 30)  # The sign-in's look, signed in.
        monkeypatch.setenv("FAKE_CLAUDE_AUTH_DELAY", "0")
        await refused(harness, runtime, NO_CREDIT)  # Claude started for work, refused credit.
        refusing(None)
        assert not look.done(), "Settings' look returns after the work"
        assert (await look)["problem"].startswith("Not signed in")
        assert status(runtime) == agents.SIGN_IN
        await glance
        assert status(runtime) == agents.READY
        assert runtime.agent_status("claude")["pays"] == "Uses your Anthropic API key"
    finally:
        await stopped(runtime)
