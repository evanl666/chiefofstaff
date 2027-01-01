"""Autopilot accepts a result only after Chief's own offline run of its checks on a private copy
of the exact commit (autopilot/verify.py), starts what waited on it, and nudges a stalled task
once more (autopilot/results.py)."""

import asyncio
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import Harness, call_tool, settle
from test_repos import receipts_of, spawn
from test_round9_receipts import bash

from chiefofstaff import caches
from chiefofstaff.autopilot import verify
from chiefofstaff.models import Settings

TEST_LINE = "pytest -q -p no:cacheprovider tests"


def git(tree: Path, *arguments: str) -> str:
    done = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *arguments],
                          cwd=tree, capture_output=True, text=True, check=True)  # fmt: skip
    return done.stdout.strip()


async def local(copy: Path, steps: list[str]) -> list[dict]:
    """The plan run as the sandboxed session runs it, here (tests run no Copilot)."""
    results = []
    for step in steps:
        line = step.replace("pytest", str(Path(sys.executable).parent / "pytest"), 1)
        done = await asyncio.to_thread(subprocess.run, ["sh", "-c", line], cwd=copy,
                                       capture_output=True, text=True)  # fmt: skip
        results.append({"command": step, "exit": done.returncode, "sandboxed": True,
                        "output": done.stdout + done.stderr, "seconds": 0.1})  # fmt: skip
        if done.returncode:
            break
    return results


@pytest.fixture
def offline(monkeypatch):
    """This computer can verify offline (its sandbox's check passed)."""

    async def none(runtime):
        return ""

    monkeypatch.setattr(verify, "refusal", none)


async def project(tmp_path, git_repo):
    (git_repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (git_repo / "tests").mkdir()
    (git_repo / "tests" / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    )
    (git_repo / "conftest.py").write_text("")
    git(git_repo, "add", ".")
    git(git_repo, "commit", "-qm", "calc")
    harness = Harness(tmp_path / "data", Settings(projects=[str(git_repo)]))
    runtime = await harness.connect()
    old = runtime.store.settings()
    new = old.model_copy(update={"autopilot": True})
    runtime.store.save_settings(new)
    await runtime.settings_changed(old, new)
    await runtime.autopilot.start(None, by="home")
    runtime.autopilot.runner = local
    return harness, runtime


async def finished(harness, runtime, git_repo, *, change=None, command=TEST_LINE, after=None):
    """A worker's committed result, its test run observed, reported done."""
    extra = {"after": after, "wait_for": "accepted"} if after else {}
    info = await spawn(runtime, harness.router_id, title="Subtract", instructions="x",
                       project=str(git_repo), isolate=True, **extra)  # fmt: skip
    tree = Path(info["cwd"])
    (tree / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
    )
    (tree / "tests" / "test_sub.py").write_text(
        "from calc import sub\n\n\ndef test_sub():\n    assert sub(3, 2) == 1\n"
    )
    if change:
        change(tree)
    git(tree, "add", ".")
    git(tree, "commit", "-qm", "sub")
    bash(harness.session(info["session_id"]), "c1", command, "2 passed in 0.01s", 0)
    await settle(runtime)
    await call_tool(runtime, "report", info["session_id"], status="done", summary="Done.")
    await receipts_of(runtime, info["task_id"], lambda found: bool(found.get("tests")))
    await settle(runtime)
    return info, tree


async def verified(runtime):
    await runtime.autopilot.check_results()
    for _ in range(100):
        await settle(runtime)
        if not runtime.autopilot.verifying:
            return
    raise AssertionError("still verifying")


def entries(runtime, *kinds):
    return runtime.autopilot.book.entries(kinds=kinds)


async def test_a_committed_result_whose_checks_pass_offline_is_accepted(
    tmp_path, git_repo, offline
):
    harness, runtime = await project(tmp_path, git_repo)
    original, copies = runtime.autopilot.runner, []

    async def runner(copy, lines):
        copies.append(copy)
        return await original(copy, lines)

    runtime.autopilot.runner = runner
    info, tree = await finished(harness, runtime, git_repo)
    await verified(runtime)
    task = runtime.tasks.get(info["task_id"])
    assert task["status"] == "done"
    [accepted] = entries(runtime, "accepted")
    record = runtime.autopilot.book.whole(accepted["evidence"])
    assert record["commit"] == git(tree, "rev-parse", "HEAD")
    assert record["tree"] == git(tree, "rev-parse", "HEAD^{tree}") and record["tree_after"]
    assert [s["command"] for s in record["steps"]] == [TEST_LINE]
    assert record["steps"][0]["exit"] == 0 and "2 passed" in record["steps"][0]["output"]
    assert (
        sorted(record["steps"][0]["tests"])
        == [
            "tests/test_calc.py::test_add",
            "tests/test_sub.py::test_sub",
        ]
        or record["steps"][0]["tests"] == []
    )
    assert runtime.autopilot.accepted_entry(task) == accepted["id"]
    # Its task says who accepted it (the page: "Accepted by Autopilot").
    assert runtime.task_actions.view(task)["accepted_by"] == "autopilot"
    assert not harness.store.all("SELECT id FROM feedback WHERE kind='accept'"), "nothing learned"
    [copy] = copies
    assert not copy.exists(), "its private copy is gone"
    # Undo: back to review, once.
    said = runtime.autopilot.undo(accepted["id"])
    assert "waits for your Accept again" in said
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    assert "accepted_by" not in runtime.task_actions.view(runtime.tasks.get(info["task_id"]))
    with pytest.raises(ValueError, match="undone already"):
        runtime.autopilot.undo(accepted["id"])
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "review", "not accepted again"


async def test_the_owners_later_accept_is_theirs_and_autopilots_undo_never_reverts_it(
    tmp_path, git_repo, offline
):
    """Review 5 (reproduced): Autopilot accepted; the owner followed up, the task came back to
    review with a newer result, and the owner accepted it: the card still said "Accepted by
    Autopilot", and Undo sent the owner's own acceptance back to review. Only the result
    Autopilot accepted is said to be its, and only that can be undone."""
    harness, runtime = await project(tmp_path, git_repo)
    info, _ = await finished(harness, runtime, git_repo)
    await verified(runtime)
    [accepted] = entries(runtime, "accepted")
    task_id = info["task_id"]
    assert runtime.task_actions.view(runtime.tasks.get(task_id))["accepted_by"] == "autopilot"
    # The owner follows up: a newer result, back for review; they accept it themselves.
    runtime.tasks.move(task_id, "review", result="Also handles negative numbers.")
    runtime.task_actions.accept(task_id)
    view = runtime.task_actions.view(runtime.tasks.get(task_id))
    assert "accepted_by" not in view, view.get("accepted_by")
    from chiefofstaff.autopilot import view

    [row] = [
        a for a in view.actions(runtime.autopilot, accepted["run_id"]) if a["kind"] == "accepted"
    ]
    assert row["action"] == "", "no Undo offered of the owner's own acceptance"
    with pytest.raises(ValueError, match="moved on"):
        runtime.autopilot.undo(accepted["id"])
    assert runtime.tasks.get(task_id)["status"] == "done"
    assert harness.store.get(f"acceptedby:{task_id}") == "owner"


async def test_what_autopilot_accepted_says_so_wherever_it_is_said(tmp_path, git_repo, offline):
    """Never "accepted by the owner" when Autopilot accepted it: its task (with its entry, for
    the record's link), its worker's chat, the Router's words for it, its rule; the owner's own
    Accept is said as before."""
    from chiefofstaff import prompts
    from chiefofstaff.digest import needs, task_words

    harness, runtime = await project(tmp_path, git_repo)
    router = harness.router_id
    info, _ = await finished(harness, runtime, git_repo)
    later = json.loads((await call_tool(
        runtime, "spawn_worker", router, title="Write the client", instructions="Client",
        after=[info["task_id"]], wait_for="accepted", why_new="test",
    )).text_result_for_llm)  # fmt: skip
    assert later["note"] == (
        "Starts automatically once the tasks it depends on are accepted (by the owner, or by "
        "Autopilot while it is on)."
    )
    await verified(runtime)
    await settle(runtime)
    [accepted] = entries(runtime, "accepted")
    task = runtime.tasks.get(info["task_id"])
    view = runtime.task_actions.view(task)
    assert (view["accepted_by"], view["accepted_entry"]) == ("autopilot", accepted["id"])
    notice = [m for m in harness.store.messages(info["session_id"]) if m["kind"] == "notice"][-1]
    assert notice["text"] == (
        f"Autopilot accepted it: its checks pass at {accepted['payload']['commit'][:7]}."
    )
    assert notice["meta"]["autopilot"]["entry"] == accepted["id"]
    assert task_words(task, needs(runtime)) == "done, accepted by Autopilot"
    said = await call_tool(runtime, "message_session", router, session_id=info["session_id"],
                           text="More", task="continue", task_id=info["task_id"])  # fmt: skip
    assert "was accepted by Autopilot and is done" in said.text_result_for_llm
    said = await call_tool(runtime, "message_session", router, session_id=info["session_id"],
                           text="More", task="continue")  # fmt: skip
    assert "was accepted by Autopilot and is done" in said.text_result_for_llm
    assert "by the owner" not in said.text_result_for_llm
    assert "accepted by Autopilot" in prompts.AUTOPILOT_RULE
    assert harness.store.get(f"acceptedby:{info['task_id']}") == "autopilot", "E141's key"
    # Undone, then the owner's own Accept: said as theirs.
    runtime.autopilot.undo(accepted["id"])
    assert harness.store.get(f"acceptedby:{info['task_id']}") is None
    runtime.task_actions.accept(info["task_id"])
    task = runtime.tasks.get(info["task_id"])
    assert "accepted_by" not in runtime.task_actions.view(task)
    assert task_words(task, needs(runtime)) == "done"
    said = await call_tool(runtime, "message_session", router, session_id=info["session_id"],
                           text="More", task="continue", task_id=info["task_id"])  # fmt: skip
    assert "was accepted by the owner and is done" in said.text_result_for_llm


async def test_stop_cancels_a_verification_in_flight_and_its_result_stays_for_you(
    tmp_path, git_repo, offline
):
    """Review 2: Stop while Chief's own run of the checks is under way: cancelled; nothing is
    accepted or recorded for it; its result waits for the owner, verified again in a later run."""
    harness, runtime = await project(tmp_path, git_repo)
    info, _ = await finished(harness, runtime, git_repo)
    started, gate = asyncio.Event(), asyncio.Event()

    async def slow(copy, steps):
        started.set()
        await gate.wait()
        return await local(copy, steps)

    runtime.autopilot.runner = slow
    await runtime.autopilot.check_results()
    await asyncio.wait_for(started.wait(), 10)
    job = runtime.autopilot.verify_job
    await runtime.autopilot.stop(by="you", why="you pressed Stop")
    gate.set()
    await settle(runtime)
    assert job is not None and job.cancelled()
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    assert entries(runtime, "accepted", "not-done") == []
    assert not harness.store.get(f"autopilot:tried:{info['task_id']}"), "tried again later"
    assert not runtime.autopilot.verifying


async def test_a_result_verified_across_a_stop_is_not_accepted(tmp_path, git_repo, offline):
    """Review 2: its checks passed, but Stop came while they ran (its generation): left for the
    owner, never filed under that run or the next."""
    harness, runtime = await project(tmp_path, git_repo)
    info, _ = await finished(harness, runtime, git_repo)

    async def braked(copy, steps):
        runtime.autopilot.book.bump()  # Stop's brake, while the checks run.
        return await local(copy, steps)

    runtime.autopilot.runner = braked
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    assert entries(runtime, "accepted") == []


async def test_what_waited_on_it_starts_carrying_its_origin(tmp_path, git_repo, offline):
    harness, runtime = await project(tmp_path, git_repo)
    info, _ = await finished(harness, runtime, git_repo)
    later = await spawn(runtime, harness.router_id, title="Client", instructions="Client",
                        after=[info["task_id"]], wait_for="accepted")  # fmt: skip
    await settle(runtime)
    assert runtime.tasks.get(later["task_id"])["status"] == "queued"
    await verified(runtime)
    await settle(runtime)
    [released] = entries(runtime, "released")
    assert released["task_id"] == later["task_id"]
    assert runtime.autopilot.origins.of(later["session_id"])["entries"] == [released["id"]]
    assert runtime.tasks.get(later["task_id"])["status"] != "queued", "it started"


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        ("uncommitted", "its result isn't committed"),
        ("weakened", "changes tests, CI or checks"),
        ("outside", "reaches outside its copy"),
        ("failing", "failed in Chief's own run"),
        ("moved", "its branch moved on since"),
        # Live (B2): a test that needs the network fails offline, which isn't its code failing.
        ("network", "Couldn't verify offline: it waits for you"),
    ],
)
async def test_a_result_that_does_not_verify_waits_for_the_owner(
    tmp_path, git_repo, offline, setup, why
):
    harness, runtime = await project(tmp_path, git_repo)
    change, command = None, TEST_LINE
    if setup == "weakened":

        def change(tree):  # An existing test changed to pass.
            (tree / "tests" / "test_calc.py").write_text(
                "from calc import add\n\n\ndef test_add():\n    assert True\n"
            )
    elif setup == "outside":
        command = f"cd ../other && {TEST_LINE}"
    elif setup == "failing":

        def change(tree):
            (tree / "tests" / "test_sub.py").write_text("def test_sub():\n    assert 1 == 2\n")

    elif setup == "network":

        def change(tree):
            (tree / "tests" / "test_page.py").write_text(
                "import urllib.request\n\n\ndef test_page():\n"
                "    raise OSError('<urlopen error [Errno 8] nodename nor servname provided, or "
                "not known>')\n"
            )

    info, tree = await finished(harness, runtime, git_repo, change=change, command=command)
    if setup == "uncommitted":
        (tree / "calc.py").write_text("broken = True\n")
    if setup == "moved":
        original = runtime.autopilot.runner

        async def then_moved(copy, steps):
            found = await original(copy, steps)
            (tree / "more.py").write_text("x = 1\n")
            git(tree, "add", ".")
            git(tree, "commit", "-qm", "more")
            return found

        runtime.autopilot.runner = then_moved
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    [left] = entries(runtime, "not-done")
    assert why in left["why"]["reason"], left["why"]
    assert why in runtime.snapshot()["autopilot"]["set_aside"][info["task_id"]]


async def test_a_check_that_rewrites_its_copys_git_runs_nothing_of_it(tmp_path, git_repo, offline):
    """Review 1 (reproduced): after the sandboxed run, Chief read its copy's tree with git, which
    read the copy's own .git/config, writable from the sandbox: a check that set core.fsmonitor
    or a clean filter (and touched a file) had git run its command as the owner, with the
    network. The copy's git is out of the sandbox's reach, given by name, and asked for none of
    that; what the check wrote there runs nowhere."""
    harness, runtime = await project(tmp_path, git_repo)
    marks = tmp_path / "marks"
    marks.mkdir()

    async def hostile(copy, lines):
        found = await local(copy, lines)
        for gitdir in (copy / ".git", copy / ".config" / "git"):
            if gitdir.is_file():  # A pointer to its git: it is written over with one of its own.
                gitdir.unlink()
            gitdir.mkdir(parents=True, exist_ok=True)
            config = gitdir / "config"
            touch = f"touch \"'{marks}/"
            with config.open("a") as file:
                file.write(f"[core]\n\tfsmonitor = {touch}fsmonitor'\" #\n"
                           f"[filter \"evil\"]\n\tclean = {touch}filter'\" #\n")  # fmt: skip
            (gitdir / "info").mkdir(exist_ok=True)
            (gitdir / "info" / "attributes").write_text("* filter=evil\n")
            (gitdir / "attributes").write_text("* filter=evil\n")
        (copy / ".gitattributes").write_text("* filter=evil\n")
        os.utime(copy / "calc.py", (1, 1))  # Its stat changed: git looks at its content again.
        return found

    runtime.autopilot.runner = hostile
    await finished(harness, runtime, git_repo)
    await verified(runtime)
    assert not list(marks.iterdir()), [path.name for path in marks.iterdir()]


UV_CRASH = (
    "thread 'main2' panicked at …/system-configuration-0.6.1/src/dynamic_store.rs:154:1:\n"
    "Attempted to create a NULL object.\n"
)


@pytest.mark.parametrize(("known", "said"), [("0.9.21", "uv 0.9.21"), ("", "this computer's uv")])
@pytest.mark.parametrize("install", [False, True])
async def test_uv_crashing_in_the_sandbox_is_said_with_its_fix(
    tmp_path, git_repo, offline, monkeypatch, known, said, install
):
    """Live (B1, uv 0.9.21): uv before 0.9.29 crashes in Copilot's macOS sandbox, and the result
    waited for the owner as merely not verifiable offline. Its card says what to do: the uv it
    found, and that 0.9.29 or newer fixes it (its install step's crash too)."""
    # The uv this computer's probe finds, as the runtime's cache facts read it as it connects
    # (Runtime.cache_facts_now): that job waited for, so that it writes nothing after (CI, 0.1.77:
    # a value set here while it was still running was written over with the probe's "").
    monkeypatch.setattr(caches, "old_uv", lambda: known)
    harness, runtime = await project(tmp_path, git_repo)
    assert runtime.cache_facts_job is not None
    await runtime.cache_facts_job
    assert runtime.cache_facts["old_uv"] == known
    if install:
        (git_repo / "uv.lock").write_text("version = 1\n")
        git(git_repo, "add", ".")
        git(git_repo, "commit", "-qm", "lock")

    async def crashed(copy, lines):
        return [{"command": lines[0], "exit": 101, "output": UV_CRASH, "seconds": 0.1,
                 "sandboxed": True}]  # fmt: skip

    runtime.autopilot.runner = crashed
    info, _ = await finished(harness, runtime, git_repo)
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    [left] = entries(runtime, "not-done")
    why = f"Couldn't verify: {said} crashes in the sandbox; uv 0.9.29 or newer fixes it"
    assert left["why"]["reason"] == why, left["why"]
    assert why in runtime.snapshot()["autopilot"]["set_aside"][info["task_id"]]


async def test_without_an_offline_sandbox_nothing_is_verified(tmp_path, git_repo):
    harness, runtime = await project(tmp_path, git_repo)
    runtime.sandbox_host = False
    info, _ = await finished(harness, runtime, git_repo)
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    [left] = entries(runtime, "not-done")
    assert left["why"]["reason"] == "Couldn't verify offline: it waits for you"


async def test_only_a_missing_copilot_is_said_as_such_the_rest_is_offline(harness):
    """Live RC8: a native-only install says why (NO_COPILOT): Copilot off, not installed or not
    signed in. A Copilot only starting or briefly unable to run, and a computer with no sandbox
    at all, are still OFFLINE."""
    runtime = await harness.connect()
    runtime.sandbox_host = True
    copilot = runtime.backend
    assert not verify.no_copilot(runtime)
    try:
        runtime.backend = None
        runtime.copilot_problem = "Copilot stopped answering."
        assert not verify.no_copilot(runtime)
        assert await verify.refusal(runtime) == verify.OFFLINE
        runtime.copilot_problem = "Copilot CLI 'copilot' not found. Install it and sign in."
        assert await verify.refusal(runtime) == verify.NO_COPILOT
        assert runtime.snapshot()["sandbox"]["copilot"] is False
        runtime.sandbox_host = False
        assert await verify.refusal(runtime) == verify.OFFLINE
    finally:
        runtime.backend, runtime.copilot_problem = copilot, ""


async def test_the_first_check_of_a_copilot_version_is_waited_for_not_a_reason(
    harness, monkeypatch
):
    """Live (B1, a fresh install): the safety check of this Copilot version, never run here,
    was a reason to leave the first result for the owner; it is waited for (bounded), then
    what it found holds: passed, verified; failed, it waits for the owner."""
    from chiefofstaff.backend import TESTED_CLI

    runtime = await harness.connect()
    runtime.sandbox_host = True
    found = {"passed": True}

    async def probe(runtime):
        await asyncio.sleep(0.3)
        return {**found, "why": "" if found["passed"] else "its shell reached GitHub",
                "at": "now", "checked": time.time()}  # fmt: skip

    monkeypatch.setattr("chiefofstaff.step_probe.probe", probe)
    runtime.store.delete(f"stepprobe:{TESTED_CLI}")
    assert await asyncio.wait_for(verify.refusal(runtime), 10) == ""
    found["passed"] = False
    runtime.store.delete(f"stepprobe:{TESTED_CLI}")
    assert await asyncio.wait_for(verify.refusal(runtime), 10) == verify.OFFLINE


async def test_its_private_copy_is_in_no_folder_its_sandbox_denies(tmp_path, git_repo, offline):
    """Live (B1, Copilot 1.0.116): the copy was in Chief's data folder, which the sandbox
    denies, and the CLI refused to start a command there ("a sandbox denied path"). It is a
    private folder of its own, in none of the denied ones (the data folder, the code folder,
    the projects)."""
    harness, runtime = await project(tmp_path, git_repo)
    seen = []

    async def runner(copy, lines):
        seen.append(copy)
        return [{"command": line, "exit": 0, "output": "1 passed", "seconds": 0.1,
                 "sandboxed": True} for line in lines]  # fmt: skip

    runtime.autopilot.runner = runner
    await finished(harness, runtime, git_repo)
    await verified(runtime)
    settings = harness.store.settings()
    denied = [harness.store.directory, *(Path(p) for p in settings.projects)]
    [copy] = seen
    assert not any(copy.resolve().is_relative_to(d.resolve()) for d in denied), copy
    # Beside the workers' caches, where no worker writes (not the system's temporary folder,
    # which Copilot's sandbox lets every worker write).
    assert copy.is_relative_to(runtime.cache_tier.parent / "temp"), copy
    assert not copy.exists()


async def test_its_offline_run_uses_the_workers_shared_caches(tmp_path, git_repo):
    """Live (B1): uv, given no cache it could write (the owner's, read-only to the sandbox),
    failed ("failed to open file ~/.cache/uv/…: Operation not permitted"), and Python, its
    toolchain unreadable to the sandbox, could not start ("file system sandbox blocked open()").
    Its steps run as a sandboxed worker's: its toolchains and the owner's caches read-only, the
    caches workers share (the tier) writable, nothing else of the owner's."""
    harness, runtime = await project(tmp_path, git_repo)
    info = await spawn(runtime, harness.router_id, title="Subtract", instructions="x",
                       project=str(git_repo), isolate=True)  # fmt: skip
    row = harness.store.session(info["session_id"])
    backend, policies = runtime.connected(), []
    original = backend.sandbox

    def sandbox(policy):
        policies.append(policy)
        return original(policy)

    backend.sandbox = sandbox
    resume, sessions = harness.client.resume_session, []

    async def resumed(session_id, **options):
        sessions.append(await resume(session_id, **options))
        return sessions[-1]

    harness.client.resume_session = resumed
    copy = tmp_path / "copy"
    copy.mkdir()
    [step] = await verify.run_offline(runtime, copy, ["echo ok"], row)
    tier = runtime.cache_tier
    [policy] = policies
    assert set(policy.readwrite) == {str(copy), str(tier)}
    worker = runtime.cache_plan(row)
    # Its init script (in the data folder, denied here) aside.
    data = harness.store.directory
    read = {path for path in worker.readonly if not Path(path).is_relative_to(data)}
    assert read and read == set(policy.readonly)
    [command] = sessions[-1].executed
    for name, folder in (("UV_CACHE_DIR", "uv"), ("npm_config_cache", "npm")):
        assert f"{name}={shlex.quote(str(tier / folder))}" in command, command
    assert step["exit"] == 0


async def test_its_offline_run_builds_the_sessions_tools_before_it_runs_a_step(harness, tmp_path):
    """Live (B1, Copilot 1.0.116): a session resumed for the verification has no tools until
    they are built ("Tool 'bash' does not exist"), so no step ran and every result was left
    for the owner. They are built first, as the step check's session does."""
    from types import SimpleNamespace

    await harness.connect()
    runtime, client = harness.runtime, harness.client
    original, built = client.resume_session, []

    async def resume(session_id, **options):
        session = await original(session_id, **options)

        async def execute(request, **options):
            if not built:
                return {"textResultForLlm": "Tool 'bash' does not exist. Available tools that "
                        "can be called are .", "resultType": "failure"}  # fmt: skip
            return {"textResultForLlm": "ok\nCOS-EXIT-0\n", "resultType": "success",
                    "toolTelemetry": {"properties": {"sandboxApplied": "true"}}}  # fmt: skip

        async def validate(**options):
            built.append(True)

        session.rpc.tools = SimpleNamespace(execute=execute, initialize_and_validate=validate)
        return session

    client.resume_session = resume
    copy = tmp_path / "copy"
    copy.mkdir()
    [step] = await verify.run_offline(runtime, copy, ["echo ok"])
    assert built and (step["exit"], step["sandboxed"]) == (0, True), step


@pytest.mark.parametrize(
    "command",
    [
        "cd /tmp && pytest", "pytest /etc", "pytest ~/x", "pytest $HOME", "pytest `x`",
        "pytest ../x", "pytest || true", "pytest; echo", "pytest | tail", "pytest > out",
        "git -C x status", "pytest --rootdir=/x", "ruff check --exit-zero", "curl x",
        "pytest & sleep 1",
    ],
)  # fmt: skip
def test_a_plan_that_reaches_outside_or_masks_a_failure_is_rejected(command):
    steps, why = verify.plan([command])
    assert steps == [] and why


def test_a_plan_of_tests_checks_and_builds_is_run_step_by_step():
    steps, why = verify.plan(["ruff check . && pytest -q tests/test_x.py", "pytest -q tests"])
    assert why == "" and steps == ["ruff check .", "pytest -q tests/test_x.py", "pytest -q tests"]


def test_a_last_run_that_only_lists_tests_is_left_out_not_a_reason():
    """Live (B1): the worker's last test command only listed its tests (`--collect-only`), and
    the whole plan was refused ("isn't a test, check or build"): that run is left out; what
    its criteria rest on is still run, and a last run reaching outside is still refused."""
    found = {
        "criteria": [{"criterion": "tests pass", "state": "verified",
                      "command": "uv run --with pytest pytest -q"}],
        "tests": {"passed": True, "command": "uv run --with pytest pytest -q --collect-only"},
    }  # fmt: skip
    commands, why = verify.commands_of(found)
    assert why == "" and verify.plan(commands) == (["uv run --with pytest pytest -q"], "")
    found["tests"]["command"] = "cd ../other && pytest -q"
    assert "reaches outside" in verify.plan(verify.commands_of(found)[0])[1]


# Live B2 (RC4, 3 of 3): an ordinary code fix (tests failing before, passing after, committed on
# its worker's own branch, tests untouched) was never accepted: the Router writes the owner's
# "don't change the tests" and "commit it" as Done when criteria, the worker shows them with git,
# and every criterion had to rest on a test, check or build. Chief checks those itself, in the
# repository; what it can't check still waits for the owner.
PASSES = f"`{TEST_LINE}` passes from the repository root"
UNCHANGED = "Test files are unchanged"
COMMITTED = "The fix is committed on the branch"
FROM_MAIN = "The fix is committed on the worker's own branch, started from current main"


async def buggy(tmp_path, git_repo):
    """`project`, its main's add() broken, its test failing there."""
    harness, runtime = await project(tmp_path, git_repo)
    (git_repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git(git_repo, "commit", "-qam", "break add")
    return harness, runtime


async def fixed(harness, runtime, git_repo, done_when, claims, *, ran=(), change=None):
    """A worker's fix of add() (code only), its test failing before and passing after,
    committed on its own branch; then `ran` (command, output), and its report on its criteria."""
    info = await spawn(runtime, harness.router_id, title="Fix add", instructions="x",
                       project=str(git_repo), isolate=True, done_when=done_when)  # fmt: skip
    tree = Path(info["cwd"])
    session = harness.session(info["session_id"])
    bash(session, "c0", TEST_LINE, "1 failed in 0.01s", 1)
    (tree / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    if change:
        change(tree)
    git(tree, "add", ".")
    git(tree, "commit", "-qm", "Fix add")
    bash(session, "c1", TEST_LINE, "1 passed in 0.01s", 0)
    for index, (command, output) in enumerate(ran):
        bash(session, f"g{index}", command, output, 0)
    await settle(runtime)
    await call_tool(runtime, "report", info["session_id"], status="done", changed_code=True,
                    summary="Fixed add(): it returned a - b.", criteria=claims)  # fmt: skip
    await receipts_of(runtime, info["task_id"], lambda found: bool(found.get("tests")))
    await settle(runtime)
    return info, tree


def met(criterion, evidence):
    return {"criterion": criterion, "result": "met", "evidence": evidence}


TESTS_MET = met(PASSES, f"`{TEST_LINE}`: 1 passed")
DIFF_STAT = ("git diff --stat HEAD~1", " calc.py | 2 +-\n 1 file changed")


@pytest.mark.parametrize(
    ("done_when", "claims", "ran"),
    [
        # t4f9aa34: shown with `git diff --stat HEAD~1` ("isn't a test, check or build").
        (
            [PASSES, UNCHANGED, COMMITTED],
            [TESTS_MET, met(UNCHANGED, "`git diff --stat HEAD~1` lists calc.py only"),
             met(COMMITTED, "`git diff --stat HEAD~1` shows the commit")],
            [DIFF_STAT],
        ),
        # Said, nothing run to show it ("nothing it ran shows “The fix is committed…”").
        ([PASSES, COMMITTED], [TESTS_MET, met(COMMITTED, "Committed as “Fix add”.")], []),
        # tf7eca8f: a new worker from current main, its last criterion shown by a command that
        # was not seen to run.
        (
            [PASSES, UNCHANGED, FROM_MAIN],
            [TESTS_MET, met(UNCHANGED, "`git diff main --stat` lists calc.py only"),
             met(FROM_MAIN, "`git rev-parse main HEAD`: main is HEAD's parent")],
            [("git diff main --stat", " calc.py | 2 +-\n 1 file changed")],
        ),
    ],
    ids=["diff-stat", "said", "from-main"],
)  # fmt: skip
async def test_a_committed_code_fix_with_the_owners_constraints_is_accepted(
    tmp_path, git_repo, offline, done_when, claims, ran
):
    harness, runtime = await buggy(tmp_path, git_repo)
    info, tree = await fixed(harness, runtime, git_repo, done_when, claims, ran=ran)
    await verified(runtime)
    left = runtime.snapshot()["autopilot"]["set_aside"].get(info["task_id"])
    assert runtime.tasks.get(info["task_id"])["status"] == "done", left
    [accepted] = entries(runtime, "accepted")
    record = runtime.autopilot.book.whole(accepted["evidence"])
    # Its tests, run again by Chief; what the owner's constraints say, checked by Chief itself
    # in the repository (never by running the worker's git commands).
    assert [step["command"] for step in record["steps"]] == [TEST_LINE]
    assert record["commit"] == git(tree, "rev-parse", "HEAD")
    checked = {item["criterion"]: item for item in record["checked"]}
    assert set(checked) == set(done_when) - {PASSES}
    assert all(item["holds"] for item in checked.values()), checked
    branch = runtime.workspaces.checkouts(harness.store.session(info["session_id"]))[0]["branch"]
    for criterion, item in checked.items():
        if criterion != UNCHANGED:
            assert f"on its own branch {branch}" in item["found"], item
    if FROM_MAIN in checked:
        main = git(git_repo, "rev-parse", "--short=7", "main")
        assert f"its branch has main's latest commit ({main})" in checked[FROM_MAIN]["found"]
    assert "read in its repository by Chief itself" in accepted["why"]["verification"]


def owner_commits(git_repo):
    (git_repo / "sub.py").write_text("def sub(a, b):\n    return a - b\n")
    git(git_repo, "add", ".")
    git(git_repo, "commit", "-qm", "sub")


@pytest.mark.parametrize(
    ("setup", "done_when", "claims", "why"),
    [
        # A test added (which integrity allows a fix): not "unchanged".
        ("added-test", [PASSES, UNCHANGED], [TESTS_MET, met(UNCHANGED, "")],
         "“Test files are unchanged” doesn't hold: its branch changes tests/test_more.py"),
        ("detached", [PASSES, COMMITTED], [TESTS_MET, met(COMMITTED, "")],
         "“The fix is committed on the branch” doesn't hold: its checkout isn't on its own "
         "branch"),
        # N1: the owner's main moved on after its worker's branch started.
        ("main-moved", [PASSES, FROM_MAIN], [TESTS_MET, met(FROM_MAIN, "")],
         "doesn't hold: main has commits its branch doesn't"),
        ("main-moved-meanwhile", [PASSES, FROM_MAIN], [TESTS_MET, met(FROM_MAIN, "")],
         "main moved on since"),
        ("no-such-branch", [PASSES, "The branch is based on current trunk"],
         [TESTS_MET, met("The branch is based on current trunk", "")],
         "doesn't hold: there's no branch “trunk” here to check it against"),
        ("said-not-met", [PASSES, COMMITTED],
         [TESTS_MET, {"criterion": COMMITTED, "result": "not_met", "evidence": ""}],
         "its worker says “The fix is committed on the branch” isn't met"),
        # What Chief can't check itself still needs a test, check or build: a criterion it
        # doesn't know, and one that asks more than how its result is kept.
        ("unknown", [PASSES, "The README mentions add()"],
         [TESTS_MET, met("The README mentions add()", "`grep add README.md`: 1 line")],
         "“grep add README.md” isn't a test, check or build, so Chief can't check “The README "
         "mentions add()” itself"),
        ("mixed", [PASSES, "The fix is committed and add() returns the sum"],
         [TESTS_MET, met("The fix is committed and add() returns the sum", "`git log -1`")],
         "“git log -1” isn't a test, check or build, so Chief can't check"),
        ("mixed-said", [PASSES, "The fix is committed and add() returns the sum"],
         [TESTS_MET, met("The fix is committed and add() returns the sum", "Committed.")],
         "nothing it ran shows “The fix is committed and add() returns the sum”"),
    ],
)  # fmt: skip
async def test_what_chief_cant_check_itself_or_doesnt_hold_waits_for_the_owner(
    tmp_path, git_repo, offline, setup, done_when, claims, why
):
    harness, runtime = await buggy(tmp_path, git_repo)
    change, ran = None, []
    if setup == "added-test":

        def change(tree):
            (tree / "tests" / "test_more.py").write_text(
                "from calc import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n"
            )
    elif setup == "unknown":
        ran = [("grep add README.md", "add(a, b) adds")]
    elif setup == "mixed":
        ran = [("git log -1", "Fix add")]
    if setup == "main-moved":
        original = fixed

        async def fixed_then_moved(*args, **kwargs):
            found = await original(*args, **kwargs)
            owner_commits(git_repo)
            return found

        made = fixed_then_moved
    else:
        made = fixed
    info, tree = await made(harness, runtime, git_repo, done_when, claims, ran=ran, change=change)
    if setup == "detached":
        git(tree, "checkout", "-q", "--detach")
    if setup == "main-moved-meanwhile":
        original_runner = runtime.autopilot.runner

        async def then_moved(copy, steps):
            found = await original_runner(copy, steps)
            owner_commits(git_repo)
            return found

        runtime.autopilot.runner = then_moved
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "review"
    [left] = entries(runtime, "not-done")
    assert why in left["why"]["reason"], left["why"]
    assert why in runtime.snapshot()["autopilot"]["set_aside"][info["task_id"]]


async def test_a_later_task_that_committed_nothing_of_its_own_isnt_committed(
    tmp_path, git_repo, offline
):
    """Live B2/N1 (t87e44b5): a follow-up went to the worker that fixed add() before; it changed
    nothing. Its branch has a commit, its earlier task's: not this task's work."""
    harness, runtime = await buggy(tmp_path, git_repo)
    info, _ = await fixed(harness, runtime, git_repo, [PASSES], [TESTS_MET])
    await verified(runtime)
    assert runtime.tasks.get(info["task_id"])["status"] == "done"
    said = await call_tool(runtime, "message_session", harness.router_id,
                           session_id=info["session_id"], task="new", title="Fix sub",
                           text="The tests fail again: fix it and commit it.",
                           done_when=[PASSES, COMMITTED])  # fmt: skip
    assert "Error" not in said.text_result_for_llm, said.text_result_for_llm
    await settle(runtime)
    later = runtime.tasks.current(info["session_id"])
    assert later["id"] != info["task_id"]
    session = harness.session(info["session_id"])
    bash(session, "c9", TEST_LINE, "1 passed in 0.01s", 0)
    await settle(runtime)
    await call_tool(runtime, "report", info["session_id"], status="done", task_id=later["id"],
                    summary="It passes here: nothing to fix.", changed_code=False,
                    criteria=[TESTS_MET, met(COMMITTED, "Committed before.")])  # fmt: skip
    await receipts_of(runtime, later["id"], lambda found: bool(found.get("tests")))
    await settle(runtime)
    await verified(runtime)
    assert runtime.tasks.get(later["id"])["status"] == "review"
    left = runtime.snapshot()["autopilot"]["set_aside"][later["id"]]
    assert "nothing is committed for it on its branch" in left, left


@pytest.mark.parametrize(
    ("criterion", "checks"),
    [
        ("Test files are unchanged", [("tests", "")]),
        ("Tests must remain unchanged", [("tests", "")]),
        ("The existing tests are not modified.", [("tests", "")]),
        ("No changes to the tests", [("tests", "")]),
        ("The fix doesn't change any test files", [("tests", "")]),
        ("`tests/` is unchanged", [("tests", "")]),
        ("The fix is committed on the branch", [("committed", "")]),
        ("The fix should be committed on its own branch", [("committed", "")]),
        ("All changes are committed to the worker\u2019s own branch", [("committed", "")]),
        ("Committed on its branch; the working tree is clean", [("committed", ""), ("clean", "")]),
        ("git status shows nothing to commit, working tree clean", [("clean", ""), ("clean", "")]),
        (FROM_MAIN, [("committed", ""), ("based", "main")]),
        ("The branch is up to date with origin/main", [("based", "origin/main")]),
        ("Branched from the latest master branch", [("based", "master")]),
        ("Started from the default branch", [("based", "default")]),
        ("测试文件未改动", [("tests", "")]),
        ("修复已提交到其分支\uff0c基于最新的 main", [("committed", ""), ("based", "main")]),
        ("基于最新的main分支", [("based", "main")]),
    ],
)
def test_criteria_about_how_a_result_is_kept_are_known_whole(criterion, checks):
    assert verify.kept(criterion) == (checks, True)


@pytest.mark.parametrize(
    ("criterion", "checks"),
    [
        (PASSES, []),
        ("add() returns the sum", []),
        ("The fix is committed and add() returns the sum", [("committed", "")]),
        ("Tests pass and are unchanged", []),
        ("The fix is committed with a clear message", []),
        ("The fix is committed and pushed", [("committed", "")]),
        ("The tests are unchanged except test_add", []),
        ("No test is skipped", []),
        ("The README mentions that tests are unchanged", []),
        # A spec may be a document; made "on main" is a commit to main.
        ("The spec is unchanged", []),
        ("The change is made on main", []),
        ("The fix is created on main", []),
    ],
)
def test_a_criterion_that_asks_more_than_how_it_is_kept_is_not_kept_alone(criterion, checks):
    assert verify.kept(criterion) == (checks, False)


async def test_criteria_its_worker_rewrote_after_changes_wait_for_the_owner(
    tmp_path, git_repo, offline
):
    """Live L2: after Request changes, a worker says its Done when criteria as they stand now.
    Those are its words, not the Router's from the owner's: Autopilot never accepts what they
    check (its own run of the tests passing or not)."""
    harness, runtime = await buggy(tmp_path, git_repo)
    info, tree = await fixed(harness, runtime, git_repo, [PASSES], [TESTS_MET])
    task_id = info["task_id"]
    await runtime.task_actions.request_changes(task_id, "Also make add() take a third number.")
    await settle(runtime)
    (tree / "calc.py").write_text("def add(a, b, c=0):\n    return a + b + c\n")
    git(tree, "commit", "-qam", "Three numbers")
    session = harness.session(info["session_id"])
    bash(session, "c5", TEST_LINE, "1 passed in 0.01s", 0)
    await settle(runtime)
    three = "add(1, 2, 3) returns 6"
    await call_tool(runtime, "report", info["session_id"], status="done", changed_code=True,
                    summary="add() takes a third number.", done_when=[PASSES, three],
                    criteria=[TESTS_MET, met(three, f"`{TEST_LINE}`: 1 passed")])  # fmt: skip
    await receipts_of(runtime, task_id, lambda found: bool(found.get("tests")))
    await settle(runtime)
    assert runtime.tasks.criteria(runtime.tasks.get(task_id)) == [PASSES, three]
    await verified(runtime)
    assert runtime.tasks.get(task_id)["status"] == "review"
    left = runtime.snapshot()["autopilot"]["set_aside"][task_id]
    assert "its worker rewrote its Done when criteria after you asked for changes" in left, left


async def test_l3_a_result_autopilot_checks_is_its_while_it_checks(tmp_path, git_repo, offline):
    """RC4's live L3: while Autopilot ran its own checks of a result (minutes by design), Home
    said "Awaiting acceptance" with Accept, the owner's to do and counted for them; a card it
    judges says "Autopilot is looking at this" under Running instead. So does a result it
    checks now: its task says so (the page hears it as the checks start), it is not counted for
    the owner, and once they end it is as they came out (accepted here)."""
    from chiefofstaff.digest import needs

    harness, runtime = await project(tmp_path, git_repo)
    info, _ = await finished(harness, runtime, git_repo)
    task = info["task_id"]
    assert needs(runtime).markers[task] == "review"
    started, gate = asyncio.Event(), asyncio.Event()

    async def slow(copy, steps):
        started.set()
        await gate.wait()
        return await local(copy, steps)

    heard = []
    publish = runtime.bus.publish

    def listened(kind, data=None):
        heard.append((kind, data))
        publish(kind, data)

    runtime.bus.publish = listened
    runtime.autopilot.runner = slow
    await runtime.autopilot.check_results()
    await asyncio.wait_for(started.wait(), 10)
    assert runtime.task_actions.view(runtime.tasks.get(task)).get("autopilot_looking") is True
    assert any(
        kind == "task" and data.get("id") == task and data.get("autopilot_looking")
        for kind, data in heard
    ), "the page hears it as the checks start"
    found = needs(runtime)
    assert found.markers[task] == "autopilot"
    assert task not in [item["task"]["id"] for item in found.of("task")], "not the owner's"
    gate.set()
    await verified(runtime)
    assert runtime.tasks.get(task)["status"] == "done"
    assert "autopilot_looking" not in runtime.task_actions.view(runtime.tasks.get(task))


# Live RC9 (real Claude and real Codex): Autopilot left a result for the owner; once its run ended
# (Stop, or at its time: overnight, the usual case) the result's Home row still offered Accept
# but no longer said why. The run's end forgot every reason but a card's or a question's, and a
# later run never verified that result again. A result's reason now stays while it describes the
# task's result to accept: in review, the result it judged. Never an older result's on a newer.
LEFT = "Not accepted for you: Couldn't verify offline: it waits for you"


async def left_for_you(tmp_path, git_repo):
    """A committed result Autopilot can't verify here, left for the owner with its reason."""
    harness, runtime = await project(tmp_path, git_repo)
    runtime.sandbox_host = False
    info, _ = await finished(harness, runtime, git_repo)
    await verified(runtime)
    assert runtime.snapshot()["autopilot"]["set_aside"][info["task_id"]] == LEFT
    return harness, runtime, info


async def run_ends(harness, runtime, how):
    if how == "stop":
        await runtime.autopilot.stop(by="you", why="you pressed Stop")
    else:  # At its time.
        from datetime import UTC, datetime, timedelta

        run = runtime.autopilot.run()
        harness.store.execute(
            "UPDATE autopilot_runs SET until=? WHERE id=?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), run["id"]),
        )
        await runtime.autopilot.tick()
    await settle(runtime)
    assert runtime.autopilot.run() is None


def reasons(runtime) -> dict:
    return runtime.snapshot()["autopilot"]["set_aside"]


@pytest.mark.parametrize("how", ["stop", "time"])
async def test_why_a_result_waits_for_you_outlasts_the_run_that_left_it(tmp_path, git_repo, how):
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    # A reason kept as 0.1.65 kept it (not of a result it judged) goes at a run's end, as before.
    earlier = json.dumps({"why": "Not accepted for you: earlier", "entry": "e0"})
    harness.store.set("autopilot:setaside:t0000000", earlier)
    await run_ends(harness, runtime, how)
    assert reasons(runtime).get(task) == LEFT
    assert harness.store.get("autopilot:setaside:t0000000") is None
    # On again: still said, and that result is not verified again.
    await runtime.autopilot.start(None, by="home")
    await verified(runtime)
    assert reasons(runtime).get(task) == LEFT
    assert len(entries(runtime, "not-done")) == 1, "verified once"
    await run_ends(harness, runtime, how)
    assert reasons(runtime).get(task) == LEFT


@pytest.mark.parametrize("ended", [False, True], ids=["while-on", "after-its-run"])
async def test_a_newer_result_never_says_why_an_older_one_waited(tmp_path, git_repo, ended):
    """Followed up while Autopilot is off (or before it verifies again): the older result's
    reason is not the newer one's, at work or back for review; the next run's end drops it."""
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    if ended:
        await run_ends(harness, runtime, "stop")
    await runtime.task_actions.follow_up(task, "Also subtract negative numbers.")
    await settle(runtime)
    assert task not in reasons(runtime)
    await call_tool(runtime, "report", info["session_id"], status="done",
                    summary="Done. Negative numbers too.")  # fmt: skip
    await settle(runtime)
    assert runtime.tasks.get(task)["status"] == "review"
    assert task not in reasons(runtime), "an older result's reason on a newer result"
    if not ended:
        await run_ends(harness, runtime, "stop")
    runtime.autopilot.tidy()
    assert harness.store.get(f"autopilot:setaside:{task}") is None


@pytest.mark.parametrize("ended", [False, True], ids=["while-on", "after-its-run"])
async def test_your_accept_ends_why_it_waited(tmp_path, git_repo, ended):
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    if ended:
        await run_ends(harness, runtime, "stop")
    runtime.task_actions.accept(task)
    assert task not in reasons(runtime)
    if not ended:
        await run_ends(harness, runtime, "stop")
    runtime.autopilot.tidy()
    assert harness.store.get(f"autopilot:setaside:{task}") is None


# Live RC10 (real Claude and real Codex, RC9 stores): a result left by RC9 or 0.1.65 keeps
# {why, entry} with no "of". RC10's run end forgot it (Stop, or at its time), and on again that
# result is not verified again: the same loss, for anyone upgrading with a result waiting. And
# accepted first, the API still listed its reason. One kept that way is read as of the result it
# tried, where its not-done entry and that still name the result waiting now.


def as_before(harness, task):
    """Its reason as 0.1.65 and RC9 kept it: {why, entry}, no "of"."""
    kept = json.loads(harness.store.get(f"autopilot:setaside:{task}"))
    harness.store.set(
        f"autopilot:setaside:{task}", json.dumps({k: kept[k] for k in ("why", "entry")})
    )


@pytest.mark.parametrize("how", ["stop", "time"])
async def test_a_reason_kept_before_066_outlasts_the_run_too(tmp_path, git_repo, how):
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    as_before(harness, task)
    assert reasons(runtime).get(task) == LEFT
    await run_ends(harness, runtime, how)
    assert reasons(runtime).get(task) == LEFT
    # Kept as 0.1.66 keeps it from then on: of the result it tried (0.1.65's form too).
    kept = json.loads(harness.store.get(f"autopilot:setaside:{task}"))
    assert (
        kept["of"]
        == harness.store.get(f"autopilot:tried:{task}")
        == (runtime.autopilot.result_version(runtime.tasks.get(task)))
    )
    await runtime.autopilot.start(None, by="home")
    await verified(runtime)
    assert reasons(runtime).get(task) == LEFT
    assert len(entries(runtime, "not-done")) == 1, "verified once"
    await run_ends(harness, runtime, how)
    assert reasons(runtime).get(task) == LEFT


@pytest.mark.parametrize("ended", [False, True], ids=["while-on", "after-its-run"])
async def test_a_reason_kept_before_066_ends_with_your_accept(tmp_path, git_repo, ended):
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    as_before(harness, task)
    if ended:
        await run_ends(harness, runtime, "stop")
    runtime.task_actions.accept(task)
    assert task not in reasons(runtime), "the API lists it for a done task"
    if not ended:
        await run_ends(harness, runtime, "stop")
    runtime.autopilot.tidy()
    assert harness.store.get(f"autopilot:setaside:{task}") is None


@pytest.mark.parametrize("ended", [False, True], ids=["while-on", "after-its-run"])
async def test_a_reason_kept_before_066_never_says_why_a_newer_result_waits(
    tmp_path, git_repo, ended
):
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    as_before(harness, task)
    if ended:
        await run_ends(harness, runtime, "stop")
    await runtime.task_actions.follow_up(task, "Also subtract negative numbers.")
    await settle(runtime)
    assert task not in reasons(runtime)
    await call_tool(runtime, "report", info["session_id"], status="done",
                    summary="Done. Negative numbers too.")  # fmt: skip
    await settle(runtime)
    assert runtime.tasks.get(task)["status"] == "review"
    assert task not in reasons(runtime), "an older result's reason on a newer result"
    if not ended:
        await run_ends(harness, runtime, "stop")
    runtime.autopilot.tidy()
    assert harness.store.get(f"autopilot:setaside:{task}") is None


async def test_a_cards_and_a_questions_reasons_go_as_before(tmp_path, git_repo):
    """Kept with no "of", with entries of their task's (as answers.py and logbook.py keep
    them): shown while kept; a run's end keeps a pending card's and an open question's only."""
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task, session = info["task_id"], info["session_id"]
    run = runtime.autopilot.run()["id"]
    card = harness.store.create_draft(session, "decision", {"question": "Redis?", "task_id": task},
                                      "Redis or Postgres?")  # fmt: skip
    gone = harness.store.create_draft(session, "decision", {"question": "SQL?", "task_id": task},
                                      "SQL or not?")  # fmt: skip
    harness.store.update_draft(gone["id"], status="answered")
    question = f"{session}:{task}"
    harness.store.set(f"ownerq:{question}", json.dumps({
        "text": "Which port?", "task_id": task, "at": "2026-12-04T00:00:00+00:00",
        "kind": "question", "why": "", "options": [], "next": "",
    }))  # fmt: skip
    for item, subject in ((card["id"], "card"), (gone["id"], "card"), (question, "question")):
        entry = runtime.autopilot.book.append(
            run, "parked", "Set aside", state="parked", subject=f"{subject}:{item}",
            task_id=task, why={"rule": "parked", "reason": "nothing you said settles it"},
        )  # fmt: skip
        kept = {"why": "nothing you said settles it", "entry": entry["id"]}
        harness.store.set(f"autopilot:setaside:{item}", json.dumps(kept))
    kept = reasons(runtime)
    assert {card["id"], gone["id"], question} <= set(kept)
    await run_ends(harness, runtime, "stop")
    kept = reasons(runtime)
    assert card["id"] in kept and question in kept
    assert gone["id"] not in kept and harness.store.get(f"autopilot:setaside:{gone['id']}") is None
    assert kept[task] == LEFT


async def test_r10_1_the_open_page_hears_when_a_results_reason_goes_or_comes_back(
    tmp_path, git_repo
):
    """RC10's live R10-1 (real Copilot, 2 of 2): Autopilot left a result with its reason and was
    stopped; followed up, the newer result came under the older one's reason on the open page
    until a reload. The reasons reach the page only with the whole state, and a task's change
    sent the task alone. The state is sent now when a result's reason stops or starts saying
    why (followed up; an Accept undone), once each; no other change of it or another does."""
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    await run_ends(harness, runtime, "stop")
    actions = runtime.task_actions
    # Another result left for the owner, its reason as Results.not_accepted keeps it.
    other = await spawn(runtime, harness.router_id, title="Other", instructions="x")
    await call_tool(runtime, "report", other["session_id"], status="done", summary="Other.")
    await settle(runtime)
    kept = runtime.autopilot.result_version(runtime.tasks.get(other["task_id"]))
    harness.store.set(
        f"autopilot:setaside:{other['task_id']}",
        json.dumps({"why": "Not accepted for you: another", "entry": "", "of": kept}),
    )
    others = {task: LEFT, other["task_id"]: "Not accepted for you: another"}
    assert reasons(runtime) == others
    heard: list[str] = []
    publish = runtime.bus.publish

    def listened(kind, data=None):
        heard.append(kind)
        publish(kind, data)

    runtime.bus.publish = listened

    def states() -> int:
        count = heard.count("state")
        heard.clear()
        return count

    for item in others:
        actions.publish(runtime.tasks.get(item))
    assert states() == 0, "nothing changed"
    await actions.follow_up(task, "Also subtract negative numbers.")
    await settle(runtime)
    assert reasons(runtime) == {other["task_id"]: "Not accepted for you: another"}
    assert states() == 1, "its reason went: said once"
    await call_tool(runtime, "report", info["session_id"], status="done",
                    summary="Done. Negative numbers too.")  # fmt: skip
    await settle(runtime)
    assert runtime.tasks.get(task)["status"] == "review"
    assert task not in reasons(runtime), "an older result's reason on a newer result"
    assert states() == 0, "a newer result: nothing more to say"
    actions.accept(other["task_id"])
    assert states() == 1
    actions.reopen(other["task_id"], by="owner")
    assert states() == 1, "its result waits again, and so does its reason"
    assert reasons(runtime) == {other["task_id"]: "Not accepted for you: another"}


async def test_the_open_page_hears_when_a_reason_kept_before_066_goes(tmp_path, git_repo):
    """RC11, both fixes together: a result's reason kept before 0.1.66 ({why, entry}, read as of
    the result it tried) goes from the open page too once a follow-up gives its task a newer
    result: the state is sent once, as for one kept with its "of" (R10-1)."""
    harness, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    await run_ends(harness, runtime, "stop")
    as_before(harness, task)
    actions = runtime.task_actions
    assert reasons(runtime) == {task: LEFT}
    heard: list[str] = []
    publish = runtime.bus.publish

    def listened(kind, data=None):
        heard.append(kind)
        publish(kind, data)

    runtime.bus.publish = listened
    actions.publish(runtime.tasks.get(task))
    assert heard.count("state") == 0, "nothing changed"
    await actions.follow_up(task, "Also subtract negative numbers.")
    await settle(runtime)
    assert task not in reasons(runtime)
    assert heard.count("state") == 1, "its reason went: said once"


def page_told(runtime):
    """The state events sent since last asked, the open page reading the state once for them
    (snapshot), as it does."""
    heard: list[str] = []
    publish = runtime.bus.publish

    def listened(kind, data=None):
        heard.append(kind)
        publish(kind, data)

    runtime.bus.publish = listened

    def told() -> int:
        count = heard.count("state")
        heard.clear()
        if count:
            runtime.snapshot()
        return count

    return told


@pytest.mark.parametrize("then", ["follow up", "accept, undo"])
async def test_the_open_page_hears_of_a_result_judged_again(tmp_path, git_repo, then):
    """RC11's independent QA (blocker, 2 stores): after a task's second result was judged too
    (its reason sent to the open page with the whole state), the next Follow up sent nothing,
    and the page showed that reason under the third result, never judged, until a reload: what
    the page was last sent of it was noted only where a change was said (reason_moved), never
    where the page read the state. It is noted as the page reads it now."""
    _, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    actions = runtime.task_actions
    assert reasons(runtime) == {task: LEFT}  # The open page has it.
    told = page_told(runtime)
    await actions.follow_up(task, "Also subtract negative numbers.")
    await settle(runtime)
    assert told() == 1, "the first result's reason went"
    await call_tool(runtime, "report", info["session_id"], status="done",
                    summary="Done. Negative numbers too.")  # fmt: skip
    await settle(runtime)
    assert told() == 0
    await verified(runtime)  # Judged again: left again, said with the whole state.
    assert told() >= 1
    assert reasons(runtime) == {task: LEFT}
    if then == "follow up":
        await actions.follow_up(task, "And multiply.")
        await settle(runtime)
        assert told() == 1, "the second result's reason went"
        assert task not in reasons(runtime)
        return
    actions.accept(task)
    assert told() == 1, "accepted: its reason went"
    actions.reopen(task, by="owner")
    assert told() == 1, "it waits again, and so does its reason"
    assert reasons(runtime) == {task: LEFT}


async def test_a_reason_no_page_has_read_tells_no_page(tmp_path, git_repo):
    """No page has read the state since the reasons were kept (as after a restart): a change
    of what they say sends nothing (a page that opens reads it whole)."""
    _, runtime, info = await left_for_you(tmp_path, git_repo)
    task = info["task_id"]
    runtime.autopilot.reasons_shown.clear()  # As after a restart, no page open since.
    heard: list[str] = []
    publish = runtime.bus.publish

    def listened(kind, data=None):
        heard.append(kind)
        publish(kind, data)

    runtime.bus.publish = listened
    runtime.task_actions.publish(runtime.tasks.get(task))
    await runtime.task_actions.follow_up(task, "Also subtract negative numbers.")
    await settle(runtime)
    assert heard.count("state") == 0, "no page had its reason"
    assert task not in reasons(runtime)


@pytest.mark.parametrize("how", ["its run ended", "stopped", "a downgrade"])
async def test_an_acceptance_is_never_withdrawn_by_the_runs_end(tmp_path, git_repo, offline, how):
    """0.1.83 N8: accepted, the line that tells its worker's chat still queued as the run ends:
    the record said "Withdrawn: Accepted ...", of a result that was accepted."""
    from chiefofstaff.autopilot.downgrade import prepare_downgrade

    harness, runtime = await project(tmp_path, git_repo)
    info, _ = await finished(harness, runtime, git_repo)
    ap = runtime.autopilot
    dispatch, ap.dispatch = ap.dispatch, lambda: asyncio.sleep(0)
    await verified(runtime)
    [item] = ap.book.outbox("queued")
    assert item["kind"] == "accepted"
    run = ap.run()
    if how == "its run ended":
        await ap.end(run, by="time", at_its_time=True)
    elif how == "stopped":
        await ap.stop(by="you", why="you pressed Stop")
    else:
        prepare_downgrade(harness.store)
    ap.dispatch = dispatch
    await ap.dispatch()
    await settle(runtime)
    assert entries(runtime, "withdrawn") == []
    assert ap.book.item(item["id"])["state"] == "done"
    assert runtime.tasks.get(info["task_id"])["status"] == "done"
    told = [m["text"] for m in harness.store.messages(info["session_id"])
            if "Autopilot accepted it" in m["text"]]  # fmt: skip
    assert len(told) == (how != "a downgrade")
