import json
import random
from types import SimpleNamespace

import pytest
from conftest import Harness, call_tool, settle

from chiefofstaff import receipts
from chiefofstaff.models import Settings


def command(text, code, kind=None):
    return {
        "command": text,
        "kind": receipts.kind(text) if kind is None else kind,
        "exit_code": code,
    }


def test_commands_are_recognized_by_what_they_do():
    assert receipts.kind("cd app && uv run pytest -q tests/") == "test"
    assert receipts.kind("npm run test -- --watch=false") == "test"
    assert receipts.kind("go test ./...") == "test"
    assert receipts.kind("uv run ruff check .") == "check"
    assert receipts.kind("cargo build --release") == "build"
    assert receipts.kind("git -c user.name=a commit -qm 'Fix'") == "commit"
    assert receipts.kind("git push origin HEAD") == "push"
    assert receipts.kind("gh pr create --fill") == "pr"
    assert receipts.kind("ls -la") == ""
    assert receipts.kind("python3 -m pytest -x && git commit -am 'Fix'") == "test"
    assert receipts.kind("FOO=1 npx --yes jest --ci") == "test"
    assert receipts.kind("./gradlew --offline test") == "test"
    assert receipts.kind("uv run --extra dev pytest -q") == "test"


def test_mentioning_a_tool_is_not_running_it():
    for text in [
        "pip install pytest",
        "npm install --save-dev jest",
        "grep -rn pytest .",
        "cat jest.config.js",
        "echo 'run pytest later'",
    ]:
        assert receipts.kind(text) == "", text
    assert receipts.kind('git commit -m "fix pytest flake"') == "commit"
    assert receipts.kind("git log --grep push | head") == ""


def test_exit_codes_come_from_copilots_output():
    assert receipts.exit_code("ok\n<shellId: 3 completed with exit code 2>", True) == 2
    assert receipts.exit_code("done\n<exited with exit code 0>", None) == 0
    assert receipts.exit_code("", False) == 1
    assert receipts.exit_code("", None) is None


def test_claims_are_checked_against_what_was_observed():
    fix = command("sed -i 's/>/>=/' app/orders.py", 0)
    clean = receipts.summarize(
        [command("uv run pytest -q", 1), fix, command("uv run pytest -q", 0)],
        {"checkouts": [{"files": 3, "insertions": 40, "deletions": 2, "commits": 1}]},
        "Fixed the bug. All tests pass.",
    )
    assert clean["tests"] == {
        "command": "uv run pytest -q",
        "exit_code": 0,
        "passed": True,
        "runs": 2,
        "failed_before": True,
        "running": False,
    }
    assert clean["changed"]["insertions"] == 40 and clean["flags"] == []

    unverified = receipts.summarize(
        [command("ls", 0)], {"checkouts": [{}]}, "Tests pass; fixed it.", said_changed=True
    )
    assert unverified["flags"] == [
        "Says tests pass, but no test run was observed.",
        "Says it made changes, but its checkouts have none.",
    ]
    failing = receipts.summarize([command("npm test", 1)], None, "Done.")
    assert failing["flags"] == ["The last test run failed (exit 1)."]
    red = receipts.summarize(
        [], {"prs": [{"label": "acme/app#7", "checks": "failing"}]}, "Opened the PR."
    )
    assert red["flags"] == ["Checks are failing on acme/app#7."]


def test_a_criterion_cites_the_command_it_names_not_the_line_around_it():
    """Bug bash 6 (N3): "verified" with `sed -i '' 's/return text…` (a chained edit, cut at
    200 characters) when the evidence named `uv run --with pytest pytest -q`."""
    line = (
        "sed -i '' 's/return text\\[: limit - 1\\] + \"...\"/return text[: limit - 1]/' "
        "textkit/__init__.py && uv run --with pytest pytest -q"
    )
    commands = [{"command": line, "kind": "test", "exit_code": 0, "ended_at": ""}]
    claims = [{"criterion": "Tests pass", "result": "met",
               "evidence": "`uv run --with pytest pytest -q`: 12 passed"}]  # fmt: skip
    [found] = receipts.criteria_results(["Tests pass"], claims, commands)
    assert found["state"] == "verified"
    assert found["command"] == "uv run --with pytest pytest -q"


def test_acceptance_criteria_count_only_what_was_seen():
    criteria = [
        "pytest tests/test_orders.py passes",
        "Submitting twice creates one order",
        "ruff passes",
        "Docs updated",
    ]
    claims = [
        {"criterion": "pytest tests/test_orders.py passes", "result": "met",
         "evidence": "`uv run pytest tests/test_orders.py`: 6 passed"},
        {"criterion": "Submitting twice creates one order", "result": "met",
         "evidence": "I reasoned through the handler"},
        {"criterion": "ruff passes", "result": "met", "evidence": "`ruff check .` is clean"},
    ]  # fmt: skip
    commands = [
        command("uv run pytest tests/test_orders.py", 1),
        command("sed -i 's/>/>=/' app/orders.py", 0),  # The fix.
        command("uv run pytest tests/test_orders.py", 0),
        command("ruff check .", 1),
    ]
    found = receipts.summarize(commands, {}, "Done.", criteria, claims)
    assert [item["state"] for item in found["criteria"]] == [
        "verified",  # The command it named was seen passing.
        "claimed",  # Nothing observed backs it.
        "contradicted",  # The command it named failed.
        "not_checked",  # Not reported.
    ]
    assert found["verdict"] == "failed"
    assert "Says “ruff passes” is met, but `ruff check .` failed (exit 1)." in found["flags"]
    assert found["tests"]["failed_before"], "red, then green"

    # Bug bash: `cat fin.txt g.txt` failed on g.txt (not there yet); fin.txt was fine.
    part = [
        {"criterion": "fin.txt exists", "result": "met", "evidence": "`cat fin.txt` showed fin"}
    ]
    found = receipts.summarize([command("cat fin.txt g.txt", 1)], {}, "Done.", ["fin.txt exists"],
                               part)  # fmt: skip
    assert found["criteria"][0]["state"] == "claimed" and not found["flags"]

    in_order = [{"criterion": "the test passes", "result": "met",
                 "evidence": "`uv run pytest tests/test_orders.py`"}]  # fmt: skip
    found = receipts.summarize(commands, {}, "Done.", criteria[:1], in_order)
    assert found["verdict"] == "verified", "matched in order when worded differently"
    # As real workers write it: the check they ran, cited with fewer options than they used.
    ran = [command("git --no-pager log --oneline -3 --all --decorate && cat hello.txt", 0)]
    cited = [{"criterion": "commit", "result": "met",
              "evidence": "`git log --oneline --all --decorate`: 6460933 Add hello"}]  # fmt: skip
    assert receipts.summarize(ran, {}, "", ["commit"], cited)["verdict"] == "verified"
    chain = [command("git log --oneline -2 && git diff --quiet main", 1)]
    logged = [{"criterion": "commit", "result": "met", "evidence": "`git log --oneline -2`"}]
    assert receipts.summarize(chain, {}, "", ["commit"], logged)["criteria"][0]["state"] == (
        "claimed"
    ), "a chain that failed later says nothing against its first part"
    diffed = [{"criterion": "commit", "result": "met", "evidence": "`git diff --quiet main`"}]
    assert receipts.summarize(chain, {}, "", ["commit"], diffed)["verdict"] == "failed"
    later = [command("pytest tests/test_tools.py", 1), command("ls", 0), command("pwd", 0)]
    tools = [{"criterion": "t", "result": "met", "evidence": "`pytest tests/test_tools.py` ok"}]
    assert receipts.summarize(later, {}, "", ["t"], tools)["verdict"] == "failed", (
        "ls and pwd are not in test_tools.py: only whole words name a command"
    )
    other = [{"criterion": "commit", "result": "met", "evidence": "`git status --short`"}]
    assert receipts.summarize(ran, {}, "", ["commit"], other)["verdict"] == "unverified", (
        "a command it did not run backs nothing"
    )
    stale = receipts.summarize([], {"stale": "Out of date: the code changed."}, "", [], [])
    assert stale["flags"][0] == "Out of date: the code changed." and stale["verdict"] == ""


def test_git_and_gh_output_is_read():
    assert receipts.shortstat(" 3 files changed, 12 insertions(+), 1 deletion(-)") == {
        "files": 3,
        "insertions": 12,
        "deletions": 1,
    }
    assert receipts.shortstat(" 1 file changed, 2 deletions(-)")["deletions"] == 2
    assert receipts.checks_state([{"conclusion": "SUCCESS"}, {"state": "SUCCESS"}]) == "passing"
    assert (
        receipts.checks_state([{"conclusion": "SUCCESS"}, {"conclusion": "FAILURE"}]) == "failing"
    )
    assert receipts.checks_state([{"status": "IN_PROGRESS", "conclusion": ""}]) == "pending"
    assert receipts.checks_state([]) == "none"
    # An approval gate waits for a person: CI itself has passed.
    gated = [
        {"name": "build", "conclusion": "SUCCESS"},
        {"name": "Owner Approval", "status": "IN_PROGRESS", "conclusion": ""},
    ]
    assert receipts.checks_state(gated) == "passing"
    assert receipts.awaiting_approval(gated) == ["Owner Approval"]


def test_only_the_workers_own_word_counts_as_saying_tests_pass():
    assert receipts.says_tests_pass("Fixed it. All tests pass.")
    for report in (
        "Megha said all 33 checks passed.",
        "> all tests passed",
        "The log reads “tests pass” but it hangs.",
        "CI is green: all 33 checks passed.",
    ):
        assert not receipts.says_tests_pass(report), report


def test_what_a_report_cites_is_left_out_as_its_rule_reads_it_once():
    """0.1.72 RC5, RC4 QA's sweep: CITED read the rest of a line again from each quote no other
    closed, and the rest of a run of blank lines from each of them (a report's 30,000 “ or blank
    lines: seconds). uncited leaves out what CITED.sub did, each closing quote, line end and run
    of spaces looked for once."""
    pieces = ["“", "”", '"', "「", "」", "`", ">", "\n", " ", "\t", "x", "tests pass", "\r"]
    rnd = random.Random(5)  # noqa: S311  (seeded: the same texts in every run)
    for _ in range(20_000):
        text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 16)))
        assert receipts.uncited(text) == receipts.CITED.sub(" ", text), text


async def test_a_failing_test_run_piped_into_tail_is_seen_failing(harness):
    runtime = await harness.connect()
    result = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Fix", instructions="Fix", why_new="t"
    )
    worker = json.loads(result.text_result_for_llm)["session_id"]
    session = harness.session(worker)
    for call, output in [
        ("c1", "F.\n1 failed, 1 passed in 0.1s\n<exited with exit code 0>"),
        ("c2", "..\n2 passed in 0.1s\n<exited with exit code 0>"),
    ]:
        command = "uv run --with pytest pytest -q 2>&1 | tail -15"
        session.emit("tool.execution_start", tool_name="bash", arguments={"command": command},
                     tool_call_id=call)  # fmt: skip
        session.emit("tool.execution_complete", tool_call_id=call, success=True,
                     result=SimpleNamespace(content=output))  # fmt: skip
    await settle(runtime)
    codes = [row["exit_code"] for row in harness.store.all("SELECT exit_code FROM commands")]
    assert codes == [1, 0], "tail's exit code is not the tests'"


@pytest.mark.parametrize(
    ("output", "failed"),
    [
        ("F.\n1 failed, 2 passed in 0.10s", True),
        ("======= 2 passed, 1 error in 0.31s =======", True),
        ("retried 3 errors\nflaky 2 failed attempts recovered\n5 passed in 1.2s", False),
        ("4 passed, 1 xfailed in 0.2s", False),
        ("--- FAIL: TestX (0.00s)\nFAIL\tpkg\t0.1s", True),
        ("test result: FAILED. 1 passed; 1 failed", True),
        ("Tests:       0 failed, 4 passed, 4 total", False),
        (" Tests  1 failed | 3 passed (4)", True),
        ("  3 passing (20ms)\n  1 failing", True),
        ("FAILED tests/test_x.py::test_y - assert 1 == 2", True),
        ("FAILED (failures=1)", True),
        ("BUILD FAILED in 3s", True),
        ("ERROR Retry - giving up\nBUILD SUCCESSFUL in 2s", False),
        ("  1 failing upload\n    ✓ retries\n  5 passing", False),
        ("2 errors in 0.5s while retrying\n7 passed in 1.1s", False),
        ("test_x[1 failed] PASSED\n3 passed in 0.2s", False),
        # The new test failing before the fix, then every test passing after it, in one command.
        ("F\n1 failed in 0.05s\n......\n6 passed in 0.08s", False),
        ("......\n6 passed in 0.08s\nF\n1 failed, 5 passed in 0.1s", True),
    ],
)
def test_a_piped_test_run_is_read_by_its_summary(output, failed):
    assert receipts.masked_failure("run tests 2>&1 | tail -5", output) == failed
    assert not receipts.masked_failure("run tests", output), "unpiped: its exit code says"


async def test_a_done_report_right_after_failing_tests_is_asked_to_look_again(harness):
    runtime = await harness.connect()
    result = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Fix", instructions="Fix", why_new="t"
    )
    worker = json.loads(result.text_result_for_llm)["session_id"]
    session = harness.session(worker)
    command = "uv run --with pytest pytest -q"
    session.emit("tool.execution_start", tool_name="bash", arguments={"command": command},
                 tool_call_id="c1")  # fmt: skip
    output = SimpleNamespace(content="F\n1 failed in 0.1s\n<exited with exit code 1>")
    session.emit("tool.execution_complete", tool_call_id="c1", success=True, result=output)
    await settle(runtime)
    early = await call_tool(runtime, "report", worker, status="done", summary="Fixed.")
    assert early.result_type == "failure" and "last test run failed" in early.text_result_for_llm
    again = await call_tool(
        runtime,
        "report",
        worker,
        status="done",
        summary="Fixed; the failure is the old flaky test.",
    )
    assert again.result_type == "success", "once: an expected failure is reported as such"


def test_a_check_that_failed_and_then_passed_has_passed():
    rerun = [
        {"name": "validate", "conclusion": "FAILURE", "completedAt": "2026-11-05T09:00:00Z"},
        {"name": "validate", "conclusion": "SUCCESS", "completedAt": "2026-11-05T09:20:00Z"},
        {"context": "ci/lint", "state": "SUCCESS", "startedAt": "2026-11-05T09:01:00Z"},
    ]
    assert receipts.checks_state(rerun) == "passing" and receipts.failing_checks(rerun) == []
    again = [
        *rerun,
        {"name": "validate", "conclusion": "FAILURE", "completedAt": "2026-11-05T10:00:00Z"},
    ]
    assert receipts.checks_state(again) == "failing"
    assert receipts.failing_checks(again) == ["validate"]


async def test_a_task_card_shows_its_prs_as_they_are_now(harness):
    runtime = await harness.connect()
    result = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Fix", instructions="Fix", why_new="t"
    )
    worker = json.loads(result.text_result_for_llm)["session_id"]
    url = "https://github.com/acme/app/pull/7"

    def pr(conclusion):
        rollup = [
            {"name": "validate", "conclusion": conclusion, "completedAt": "2026-11-05T09:00Z"}
        ]
        # Opened by the owner's account since the task began: its own PR, refreshed (one it
        # only mentions is not).
        mine = {"author": {"login": "me"}, "createdAt": "2999-01-01T00:00:00Z"}
        return json.dumps({"url": url, "state": "OPEN", "statusCheckRollup": rollup, **mine})

    harness.own_pull("acme/app", 7)
    harness.gh_replies[f"pr view {url}"] = pr("FAILURE")
    await call_tool(runtime, "report", worker, status="done", summary=f"Opened {url}")
    await settle(runtime)
    task = runtime.tasks.current(worker)
    found = runtime.task_actions.receipts(task)
    assert found["prs"][0]["checks"] == "failing" and found["prs"][0]["failing"] == ["validate"]
    assert found["prs"][0]["role"] == "created", "its failing checks are on its own chip"

    harness.gh_replies[f"pr view {url}"] = pr("SUCCESS")
    await runtime.task_actions.refresh_open_prs(every=3600)
    assert runtime.task_actions.receipts(task)["prs"][0]["checks"] == "failing", "not yet due"
    await runtime.task_actions.refresh_open_prs("acme/app#7", every=3600)
    fresh = runtime.task_actions.receipts(task)
    assert fresh["prs"][0]["checks"] == "passing" and not fresh["flags"], "something happened on it"

    harness.gh_replies[f"pr view {url}"] = pr("FAILURE")
    read = json.loads(
        (
            await call_tool(runtime, "read_session", harness.router_id, session_id=worker)
        ).text_result_for_llm
    )
    assert read["task"]["prs_now"][0]["checks"] == "failing", "the Router reads it as it is now"


async def test_the_router_reads_pr_status_from_github_now(harness):
    runtime = await harness.connect()
    rollup = [
        {"name": "validate", "conclusion": "FAILURE", "completedAt": "2026-11-05T09:00Z"},
        {"name": "validate", "conclusion": "SUCCESS", "completedAt": "2026-11-05T09:30Z"},
    ]
    harness.gh_replies["pr view https://github.com/acme/app/pull/7"] = json.dumps(
        {"title": "Fix", "url": "u", "state": "OPEN", "statusCheckRollup": rollup,
         "reviewDecision": "APPROVED", "mergeable": "MERGEABLE"}
    )  # fmt: skip
    result = await call_tool(
        runtime, "check_prs", harness.router_id,
        prs=["https://github.com/acme/app/pull/7", "github:acme/app#7"],
    )  # fmt: skip
    [pr] = json.loads(result.text_result_for_llm)["prs"]
    assert pr["checks"] == "passing" and pr["failing"] == [] and pr["review"] == "APPROVED"
    worker = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="W", instructions="w"
    )
    refused = await call_tool(
        runtime, "check_prs", json.loads(worker.text_result_for_llm)["session_id"], prs=["x"]
    )
    assert refused.result_type == "failure", "the Router's tool"


def run(session, call, command, output, success=True, **extra):
    session.emit("tool.execution_start", tool_name="bash", arguments={"command": command},
                 tool_call_id=call)  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id=call, success=success,
                 result=SimpleNamespace(content=output), **extra)  # fmt: skip


def read(session, call, shell, output, tool="read_bash"):
    session.emit("tool.execution_start", tool_name=tool, arguments={"shellId": shell},
                 tool_call_id=call)  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id=call, success=True,
                 result=SimpleNamespace(content=output))  # fmt: skip


async def worker_with_task(harness):
    runtime = await harness.connect()
    result = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Fix", instructions="Fix", why_new="t"
    )
    worker = json.loads(result.text_result_for_llm)["session_id"]
    return runtime, worker, harness.session(worker)


def observed_tests(runtime, worker):
    return runtime.task_actions.receipts(runtime.tasks.current(worker))["tests"]


async def test_a_long_test_run_gets_its_result_when_it_ends(harness):
    runtime, worker, session = await worker_with_task(harness)
    published = []
    publish = runtime.task_actions.publish
    runtime.task_actions.publish = lambda task: (published.append(task["id"]), publish(task))
    still = "collected 900 items\n....\n<command with shellId: 4 is still running after 30 " \
        "seconds. The command is still running. Use stop_bash to stop it.>"  # fmt: skip
    run(session, "c1", "uv run pytest tests/", still)
    await settle(runtime)
    found = observed_tests(runtime, worker)
    assert found["running"] and found["passed"] is None, "running: no result yet, not a pass"
    assert published, "the card shows it running"
    read(session, "r1", "4", "....F\nFAILED tests/a.py::t\n1 failed, 899 passed in 80.1s\n"
         "<shellId: 4 completed with exit code 1>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is False

    run(session, "c2", "uv run pytest tests/ 2>&1 | tail -3",
        "<command started in background with shellId: 5>")  # fmt: skip
    ended = SimpleNamespace(type="shell_completed", shell_id="5", exit_code=0)
    event = SimpleNamespace(type=SimpleNamespace(value="system.notification"),
                            data=SimpleNamespace(content="ended", kind=ended))  # fmt: skip
    for handler in session.handlers:
        handler(event)
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is True, "Copilot's notice that it ended"
    read(session, "r2", "5", "F\n1 failed, 899 passed in 80.1s\n<shellId: 5 completed with "
         "exit code 0>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is False, "tail's 0; its output says it failed"

    run(session, "c3", "uv run pytest tests/", "<command with shellId: 6 is still running "
        "after 30 seconds.>")  # fmt: skip
    read(session, "s1", "6", "<shellId: 6 stopped>", tool="stop_bash")
    await settle(runtime)
    found = observed_tests(runtime, worker)
    assert not found["running"] and found["passed"] is False, "stopped: no result of its own"


async def test_a_command_that_never_ran_is_no_failed_test_run(harness):
    runtime, worker, session = await worker_with_task(harness)
    run(session, "c1", "uv run pytest -q", "\n2 passed in 0.1s\n<shellId: 1 completed with "
        "exit code 0>")  # fmt: skip
    blocked = SimpleNamespace(message="Command not executed. The 'pkill' command is not allowed.")
    run(session, "c2", "pkill -f server; uv run pytest -q", "", success=False, error=blocked)
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is True
    assert "test run failed" not in json.dumps(
        runtime.task_actions.receipts(runtime.tasks.current(worker))["flags"]
    )


async def test_the_tests_pass_when_a_later_part_of_the_line_fails(harness):
    runtime, worker, session = await worker_with_task(harness)
    run(session, "c1", "uv run pytest -q && git push", "......\n6 passed in 0.2s\n! [rejected] "
        "main -> main (fetch first)\n<shellId: 1 completed with exit code 1>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is True
    run(session, "c2", "uv run pytest -q && git push", "F.\n1 failed, 1 passed in 0.2s\n"
        "<shellId: 2 completed with exit code 1>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is False


async def test_tests_that_fail_before_other_commands_on_the_line_failed(harness):
    runtime, worker, session = await worker_with_task(harness)
    run(session, "c1", "uv run pytest -q local_fail; rm -rf .venv uv.lock; git status --short",
        "F\n1 failed in 0.05s\n?? notes.txt\n<shellId: 1 completed with exit code 0>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is False


async def test_a_test_run_is_known_by_its_runners_summary(harness):
    runtime, worker, session = await worker_with_task(harness)
    run(session, "c1", "cd model && ./scripts/run_unit_tests.sh", "....\n2 failed, 40 passed in "
        "9.1s\n<shellId: 1 completed with exit code 1>")  # fmt: skip
    run(session, "c2", "cat /tmp/old-run.log", "....\n42 passed in 9.1s\n<shellId: 2 "
        "completed with exit code 0>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["passed"] is False, "an old log is not a run"
    run(session, "c3", "conda run -n torch python -m unittest discover", "......\nRan 6 tests "
        "in 0.4s\n\nOK\n<shellId: 3 completed with exit code 0>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker) | {"runs": 0} == observed_tests(runtime, worker) | {
        "runs": 0, "passed": True, "command": "conda run -n torch python -m unittest discover"
    }  # fmt: skip
    assert receipts.kind("bash -lc 'cd svc && pytest -q'") == "test"
    assert receipts.kind("ligradle :ads-model:test") == "test"
    assert receipts.kind("pixi run pytest") == "test"


async def test_the_prs_checks_passing_after_a_local_failure_say_so(harness):
    runtime, worker, session = await worker_with_task(harness)
    run(session, "c1", "uv run pytest -q", "F\n1 failed in 0.1s\n<shellId: 1 completed with "
        "exit code 1>")  # fmt: skip
    await settle(runtime)
    url = "https://github.com/acme/app/pull/7"
    rollup = [{"name": "tests", "conclusion": "SUCCESS", "completedAt": "2099-01-01T00:00:00Z"}]
    harness.gh_replies[f"pr view {url}"] = json.dumps(
        {"url": url, "state": "OPEN", "statusCheckRollup": rollup}
    )
    for _ in range(2):  # Asked once to look at the failed run first.
        await call_tool(runtime, "report", worker, status="done", summary=f"Opened {url}.")
    await settle(runtime)
    found = runtime.task_actions.receipts(runtime.tasks.current(worker))
    assert found["tests"]["ci_passing"] == ["acme/app#7"]
    assert found["flags"] == [
        "The last local test run failed (exit 1), but the checks on acme/app#7 pass now."
    ]


def test_ci_that_started_before_the_local_failure_is_not_newer():
    failed = [{"command": "pytest -q", "kind": "test", "exit_code": 1,
               "ended_at": "2026-11-05T10:02:00+00:00"}]  # fmt: skip
    rollup = [{"name": "ci", "conclusion": "SUCCESS", "startedAt": "2026-11-05T10:00:00Z",
               "completedAt": "2026-11-05T10:06:00Z"}]  # fmt: skip
    pr = {"label": "acme/app#7", "checks": "passing", "state": "OPEN",
          "checks_started": receipts.checks_started(rollup)}  # fmt: skip
    found = receipts.summarize(failed, {"prs": [pr]}, "Done.")
    assert found["tests"]["ci_passing"] == [], "CI ran the code pushed before the failure"
    pr["checks_started"] = "2026-11-05T10:05:00Z"
    assert receipts.summarize(failed, {"prs": [pr]}, "Done.")["tests"]["ci_passing"] == [
        "acme/app#7"
    ]


async def test_a_reconnect_ends_the_commands_left_running(harness):
    runtime, worker, session = await worker_with_task(harness)
    run(session, "c1", "uv run pytest tests/", "<command with shellId: 4 is still running "
        "after 30 seconds.>")  # fmt: skip
    await settle(runtime)
    assert observed_tests(runtime, worker)["running"]
    await runtime.reconnect()
    await settle(runtime)
    assert observed_tests(runtime, worker) is None, "no result, and not running"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("# run the suite\npytest -q", "test"),
        ("cd svc  # the service\nuv run pytest -q", "test"),
        ("pytest \\\n  -q tests/", "test"),
        ("cat > notes.md <<'EOF'\npytest -q\nEOF", ""),
        ("python - <<EOF\nimport os\nEOF\nruff check .", "check"),
        ("make -C services/api test", "test"),
        ("mvn -B -pl core clean test", "test"),
        ("./gradlew -p app clean :core:test", "test"),
        ("pnpm -r test", "test"),
        ("yarn workspace web test", "test"),
        ("npm -w pkg run test:unit", "test"),
        ("npm install test-utils", ""),
    ],
)
def test_command_kinds_across_lines_and_runners(command, expected):
    assert receipts.kind(command) == expected


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("TAP version 13\nok 1 - adds\nnot ok 2 - subtracts\n1..2\n# pass 1\n# fail 1", "failed"),
        ("TAP version 13\nok 1 - adds\nok 2 - subtracts\n1..2\n# pass 2\n# fail 0", "passed"),
        ("ok  \tgithub.com/acme/app\t0.012s", "passed"),
        ("Tests:       1 skipped, 5 passed, 6 total", "passed"),
        ("Tests:       1 skipped, 1 failed, 4 passed, 6 total", "failed"),
        ("  5 passing (20ms)", "passed"),
        ("  5 passing (20ms)\n  1 failing", "failed"),
        ("[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 1", "passed"),
        ("[ERROR] Tests run: 12, Failures: 2, Errors: 0, Skipped: 0", "failed"),
        ("[ERROR] Tests run: 12, Failures: 0, Errors: 1, Skipped: 0", "failed"),
    ],
)
def test_runner_summaries(output, expected):
    assert receipts.last_summary(output) == expected


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        ("All tests pass.", True),
        ("Tests do not pass yet: two fail on the new schema.", False),
        ("The tests never passed on this branch.", False),
        ("Tests pass locally; CI is still running.", True),
        ("Tests pass on CI.", False),
        ("CI checks are green.", False),
    ],
)
def test_what_a_report_says_about_tests(report, expected):
    assert receipts.says_tests_pass(report) is expected


CHANGED_NOTHING = "Says it made changes, but its checkouts have none."


@pytest.mark.parametrize(
    ("said", "checkouts", "flagged"),
    [
        (True, [{}], True),
        (False, [{}], False),
        (None, [{}], False),
        (True, [{"files": 1, "insertions": 3, "commits": 1}], False),
        (True, [], False),  # No checkout to look at.
    ],
)
def test_a_change_is_claimed_by_the_workers_word_not_its_prose(said, checkouts, flagged):
    """Bug bashes 5 and 6: prose ("I believe the mode was removed in v3", "fixed by Bob", a
    reply's rewording) was read as a claim to have changed code. Only what its worker said
    (changed_code) is held against its checkouts."""
    found = receipts.summarize(
        [], {"checkouts": checkouts}, "I fixed the null check.", said_changed=said
    )
    assert (CHANGED_NOTHING in found["flags"]) is flagged, found["flags"]


@pytest.mark.parametrize(("said", "flagged"), [(True, True), (False, False), (None, False)])
async def test_what_a_report_says_it_changed_reaches_its_receipts(
    tmp_path, git_repo, said, flagged
):
    harness = Harness(tmp_path / "data", Settings(projects=[str(git_repo)]))
    runtime = await harness.connect()
    result = await call_tool(runtime, "spawn_worker", harness.router_id, title="Fix the parser",
                             instructions="Fix it", project=str(git_repo), isolate=True,
                             why_new="t")  # fmt: skip
    worker = json.loads(result.text_result_for_llm)["session_id"]
    said_so = {} if said is None else {"changed_code": said}
    await call_tool(runtime, "report", worker, status="done", summary="Fixed the parser.",
                    **said_so)  # fmt: skip
    await settle(runtime)
    found = runtime.task_actions.receipts(runtime.tasks.current(worker))
    assert found["changed"]["files"] == 0 and found["version"], found
    assert (CHANGED_NOTHING in found["flags"]) is flagged, found["flags"]


def test_a_check_not_finished_yet_is_not_the_oldest_run():
    rollup = [
        {"name": "tests", "conclusion": "FAILURE", "startedAt": "2026-01-01T00:00:00Z",
         "completedAt": "2026-01-01T00:05:00Z"},
        {"name": "tests", "status": "IN_PROGRESS", "startedAt": "2026-01-01T01:00:00Z",
         "completedAt": "0001-01-01T00:00:00Z"},
    ]  # fmt: skip
    assert receipts.checks_state(rollup) == "pending", "the rerun is the latest"
    done = [{**rollup[1], "conclusion": "SUCCESS", "completedAt": "0001-01-01T00:00:00Z"}]
    assert receipts.checks_started(done) == "2026-01-01T01:00:00Z"


def test_a_receipt_shows_the_test_run_of_a_compound_command():
    """Bug bash: the tests chip's tooltip showed the heredoc that wrote a file before them."""
    from chiefofstaff.receipts import shown_command

    line = "cat >> kit.py <<'EOF'\ndef x(): pass\nEOF\ncd /w/app && uv run pytest -q 2>&1 | tail -3"
    assert shown_command(line, "test") == "cd /w/app && uv run pytest -q"
    assert shown_command("ruff check . && pytest -k 'a or b'", "test") == "pytest -k 'a or b'"


def test_a_search_that_finds_nothing_backs_a_claim_that_nothing_remains():
    """Bug bash 4: `grep -rn hello .` exiting 1 ("no match") marked "no hello remains" Not met."""
    from chiefofstaff.receipts import criteria_results

    grep = {"command": "grep -rn hello . --exclude-dir=.git", "exit_code": 1, "kind": ""}
    gone = {"criterion": "No `hello` remains", "result": "met",
            "evidence": "`grep -rn hello . --exclude-dir=.git` found nothing"}  # fmt: skip
    [result] = criteria_results(["No `hello` remains"], [gone], [grep])
    assert result["state"] == "verified", result
    there = {"criterion": "greet() exists", "result": "met",
             "evidence": "`grep -rn hello . --exclude-dir=.git`"}  # fmt: skip
    [result] = criteria_results(["greet() exists"], [there], [grep])
    assert result["state"] == "claimed", "exit 1 does not show it is there"
    broken = {**grep, "exit_code": 2}
    [result] = criteria_results(["No `hello` remains"], [gone], [broken])
    assert result["state"] == "contradicted", "2 is grep's error"


def test_a_check_github_never_started_is_ci_that_did_not_run():
    """Owner report 0.1.58: jobs GitHub refused to start (the account's Actions minutes used
    up) were "Checks are failing", for a worker to fix."""
    job = "https://github.com/acme/app/actions/runs/45746310947/job/"
    refused = {
        "name": "e2e",
        "conclusion": "FAILURE",
        "detailsUrl": f"{job}139663115446",
        "startedAt": "2026-11-26T03:02:17Z",
        "completedAt": "2026-11-26T03:02:19Z",
    }
    ran = {
        "name": "lint",
        "conclusion": "FAILURE",
        "detailsUrl": f"{job}139663115447",
        "startedAt": "2026-11-26T03:02:17Z",
        "completedAt": "2026-11-26T03:09:19Z",
    }
    skipped = {"name": "tested", "conclusion": "SKIPPED", "startedAt": "2026-11-26T03:02:18Z"}
    assert receipts.check_run_id(refused) == 139663115446, "the job, not its workflow run"
    assert receipts.failed_at_once(refused) and not receipts.failed_at_once(ran)
    billing = "The job was not started because recent account payments have failed or your "
    billing += "spending limit needs to be increased."
    assert receipts.not_run_why([billing]) == "GitHub Actions minutes are used up"
    assert receipts.not_run_why(["Your account is locked."]) == "the account is locked"
    assert receipts.not_run_why(["Process completed with exit code 1."]) == ""
    marked = {**refused, "not_run": "GitHub Actions minutes are used up"}
    assert receipts.checks_state([marked, skipped]) == "not_run"
    assert receipts.failing_checks([marked, skipped]) == []
    assert receipts.not_run_checks([marked, skipped]) == (
        ["e2e"],
        "GitHub Actions minutes are used up",
    )
    assert receipts.checks_state([marked, ran]) == "failing", "a check that ran and failed"
    assert receipts.failing_checks([marked, ran]) == ["lint"]
    pr = {"label": "acme/app#15", "state": "OPEN", "checks": "not_run",
          "not_run_why": "GitHub Actions minutes are used up"}  # fmt: skip
    found = receipts.summarize([], {"prs": [pr]}, "")
    assert found["notes"] == ["CI didn't run on app#15: GitHub Actions minutes are used up"]
    assert not found["flags"]


def ran(text, code, at, kind=None):
    """A command that ran at minute `at` (its start; it ended half a minute later)."""
    return command(text, code, kind) | {
        "started_at": f"2026-11-27T20:{at:02d}:00+00:00",
        "ended_at": f"2026-11-27T20:{at:02d}:30+00:00",
    }


def minute(at):
    return f"2026-11-27T20:{at:02d}:10+00:00"


CHANGED = {"checkouts": [{"files": 1, "insertions": 2, "deletions": 1, "commits": 0}]}


def test_a_failing_test_made_to_pass_is_the_same_tests_with_a_change_in_between():
    """QA 0.1.61 T3: "✗→✓ tests" (a failing test made to pass) after a failing run of another
    test command, with nothing changed (live: `python3 -m unittest tests.test_missing_module`
    failed to import, then `python3 -m unittest discover -s tests` passed, 0 files changed)."""
    nothing = {"checkouts": [{"files": 0, "insertions": 0, "deletions": 0, "commits": 0}]}
    found = receipts.summarize(
        [ran("python3 -m unittest tests.test_missing_module", 1, 20),
         ran("python3 -m unittest discover -s tests", 0, 22)],
        nothing, "All tests pass.",
    )  # fmt: skip
    assert found["tests"]["passed"] is True and found["tests"]["failed_before"] is False

    def made_to_pass(commands, edits=(), evidence=CHANGED):
        found = receipts.summarize(commands, evidence, "Fixed.", edits=list(edits))
        return found["tests"]["failed_before"]

    failing, passing = (
        ran("uv run pytest -q tests/test_calc.py", 1, 20),
        ran("uv run pytest -q", 0, 25),
    )
    assert made_to_pass([failing, passing], edits=[minute(22)]), "fixed, then the whole suite"
    assert not made_to_pass([failing, passing]), "run again with nothing changed: flaky"
    assert not made_to_pass([failing, passing], edits=[minute(18)]), "changed before it failed"
    assert made_to_pass([failing, ran("sed -i 's/-/+/' calc.py", 0, 22), passing])
    assert made_to_pass([failing, ran("printf 'x' > calc.py && uv run pytest -q", 0, 25)])
    assert not made_to_pass([failing, ran("git status && git diff", 0, 22), passing])
    suite, some = ran("uv run pytest -q", 1, 20), ran("uv run pytest -q tests/a.py", 0, 25)
    assert not made_to_pass([suite, some], edits=[minute(22)]), "fewer tests than failed"
    unchanged = {"checkouts": [{"files": 0, "commits": 0, "uncommitted": 0}]}
    assert not made_to_pass([failing, passing], [minute(22)], unchanged), "its checkouts: none"


def test_a_pass_before_the_last_edit_of_the_code_says_so():
    """A test run that passed, and code edited after it: it passed on other code than what is
    delivered. An edit of notes after it, or a commit, is no change of the code."""
    tests = [ran("uv run pytest -q", 0, 20)]
    found = receipts.summarize(tests, CHANGED, "Tests pass.", edits=[minute(23)])
    assert found["tests"]["passed"] is True and found["tests"]["before_edit"] is True
    again = receipts.summarize([*tests, ran("uv run pytest -q", 0, 24)], CHANGED, "Tests pass.",
                               edits=[minute(23)])  # fmt: skip
    assert "before_edit" not in again["tests"], "run again after it"
    for after in ("echo 'Done.' >> NOTES.md", "git add -A && git commit -qm 'Fix calc'"):
        later = receipts.summarize([*tests, ran(after, 0, 23)], CHANGED, "Tests pass.")
        assert "before_edit" not in later["tests"], after
    rewritten = receipts.summarize([*tests, ran("sed -i 's/a/b/' calc.py", 0, 23)], CHANGED, "")
    assert rewritten["tests"]["before_edit"] is True


def test_verified_needs_the_tests_a_criterion_speaks_of_run_on_the_code_as_it_is():
    """Sibling overclaims: "Verified" by a run of only some of the tests (the one file, or a
    pattern of them, for `pytest` or "all tests pass"), or by a run before the code changed."""

    def state(criterion, evidence, commands, edits=()):
        claim = {"criterion": criterion, "result": "met", "evidence": evidence}
        [found] = receipts.summarize(commands, CHANGED, "Done.", [criterion], [claim],
                                     edits=list(edits))["criteria"]  # fmt: skip
        return found["state"], found.get("partial", False), found.get("before_edit", False)

    one = [ran("uv run pytest tests/test_one.py -q", 0, 20)]
    assert state("Login works", "`uv run pytest -q` passes", one) == ("claimed", True, False)
    pattern = [ran("pytest -k login -q", 0, 20)]
    assert state("Login works", "`pytest -q`: 12 passed", pattern) == ("claimed", True, False)
    assert state("All tests pass", "`uv run pytest tests/test_one.py -q`", one) == (
        "claimed", True, False,
    )  # fmt: skip
    assert state("Orders are idempotent", "`uv run pytest tests/test_one.py`", one) == (
        "verified", False, False,
    )  # fmt: skip
    whole = [ran("uv run pytest -q", 0, 20)]
    assert state("All tests pass", "`uv run pytest -q` passes", whole) == ("verified", False, False)
    assert (
        state("All tests pass", "`pytest tests/`", [ran("pytest tests/", 0, 20)])[0] == "verified"
    )
    assert state("All tests pass", "`uv run pytest -q`", whole, [minute(23)]) == (
        "claimed", False, True,
    )  # fmt: skip


def test_a_run_with_its_output_redirected_is_the_whole_run_it_quotes():
    """Live Autopilot B1 on 0.1.61 (reproduced): `python3 -m unittest -v 2>&1 | tail -5`
    backing "`python3 -m unittest -v` passes" was a partial run: the redirection's words were
    read as tests it picked. A redirection runs no test: the run is the one quoted, whole."""

    def state(criterion, evidence, command):
        claim = {"criterion": criterion, "result": "met", "evidence": evidence}
        [found] = receipts.summarize([ran(command, 0, 20)], CHANGED, "Done.", [criterion],
                                     [claim])["criteria"]  # fmt: skip
        return found["state"], found.get("partial", False)

    for command in (
        "python3 -m unittest -v 2>&1 | tail -5",
        "uv run pytest -q > out.txt 2>&1",
        "cd /w/app && uv run pytest -q 2>&1 | tail -3",
    ):
        quoted = "python3 -m unittest -v" if "unittest" in command else "uv run pytest -q"
        assert state(f"`{quoted}` passes", f"`{quoted}` ran 2 tests, OK", command) == (
            "verified", False,
        ), command  # fmt: skip
    assert receipts.test_runs("cd svc && uv run pytest -q 2>&1 | tail -5; git status") == [
        "pytest -q"
    ]
    one = "uv run pytest tests/test_one.py -q 2>&1 | tail -3"
    assert state("All tests pass", "`uv run pytest -q`", one) == ("claimed", True), "still part"


def edit(session, call, path):
    session.emit("tool.execution_start", tool_name="edit", arguments={"path": path},
                 tool_call_id=call)  # fmt: skip
    session.emit("tool.execution_complete", tool_call_id=call, success=True,
                 result=SimpleNamespace(content=f"Edited {path}"))  # fmt: skip


async def test_its_workers_edits_tell_a_fix_from_a_rerun_and_a_pass_from_a_stale_one(harness):
    """QA 0.1.61 T3 and its siblings, through a worker's own steps: the same tests failing,
    then passing after its edit of code, were made to pass; with only its notes edited, they
    were run again; an edit of code after they passed makes that pass one on other code."""
    runtime, worker, session = await worker_with_task(harness)
    failed, passed = "F\n1 failed in 0.1s\n<exited with exit code 1>", "1 passed in 0.1s"
    run(session, "c1", "uv run pytest -q tests/test_calc.py", failed)
    edit(session, "e1", "/w/calc/NOTES.md")
    run(session, "c2", "uv run pytest -q tests/test_calc.py", passed)
    await settle(runtime)
    assert observed_tests(runtime, worker)["failed_before"] is False, "notes are no fix"
    run(session, "c3", "uv run pytest -q tests/test_calc.py", failed)
    edit(session, "e2", "/w/calc/calc.py")
    run(session, "c4", "uv run pytest -q", passed)
    await settle(runtime)
    tests = observed_tests(runtime, worker)
    assert tests["failed_before"] is True and "before_edit" not in tests
    edit(session, "e3", "/w/calc/CHANGELOG.md")
    await settle(runtime)
    assert "before_edit" not in observed_tests(runtime, worker)
    edit(session, "e4", "/w/calc/calc.py")
    await settle(runtime)
    assert observed_tests(runtime, worker)["before_edit"] is True


def test_checkouts_read_before_a_fix_say_nothing_of_it():
    """Live E14 (r61): a failing result's checkouts, read at its report (no change), then the
    fix in its follow-up and the tests passing: the card still had that reading, and said the
    tests were run again with nothing changed. A reading after them counts (T3)."""
    commands = [ran("uv run pytest -q subtract", 1, 20), ran("uv run pytest -q subtract", 0, 25)]
    unchanged = {"checkouts": [{"files": 0, "commits": 0, "uncommitted": 0}]}

    def made_to_pass(read_at):
        evidence = unchanged | {"at": f"2026-11-27T20:{read_at:02d}:40+00:00"}
        found = receipts.summarize(commands, evidence, "Fixed.", edits=[minute(23)])
        return found["tests"]["failed_before"]

    assert made_to_pass(21), "read before the fix: the edit in between counts"
    assert not made_to_pass(26), "read after the passing run: no change of its own"


def copilot(tool, arguments, **extra):
    return [(tool, arguments, extra)]


def codex(path, added=False):
    """A file change as Codex reports it, as its session hands it on (backend_codex)."""
    from chiefofstaff import backend_codex

    session = backend_codex.CodexSession(backend_codex.CodexBackend("codex"), "own", {})
    seen = []
    session.on(seen.append)
    change = {"path": path, "kind": {"type": "add" if added else "update"}}
    session.item_started({"type": "fileChange", "id": "i1", "changes": [change]}, "own")
    return [(e.data.tool_name, e.data.arguments, {}) for e in seen
            if e.type.value == "tool.execution_start"]  # fmt: skip


def claude(tool, arguments):
    """One of Claude's tool calls, as its session hands it on (backend_claude.event_tool)."""
    from chiefofstaff.backend_claude import event_tool

    return [(*event_tool(tool, arguments), {})]


CALC = "/w/calc/calc.py"
PATCH = "*** Begin Patch\n*** Update File: calc.py\n@@\n-    return b - a\n+    return a - b\n"
EDITS = {
    "copilot edit": lambda: copilot("edit", {"path": CALC}),
    "copilot create": lambda: copilot("create", {"path": CALC, "file_text": "x"}),
    "copilot str_replace_editor": lambda: copilot(
        "str_replace_editor", {"command": "str_replace", "path": CALC}
    ),
    "copilot write_file": lambda: copilot("write_file", {"file_path": CALC}),
    "apply_patch": lambda: copilot("apply_patch", {"input": PATCH}),
    "a sub-agent's edit": lambda: copilot("edit", {"path": CALC}, parent_tool_call_id="task-1"),
    "codex file change": lambda: codex(CALC),
    "codex new file": lambda: codex(CALC, added=True),
    "claude Edit": lambda: claude("Edit", {"file_path": CALC}),
    "claude MultiEdit": lambda: claude("MultiEdit", {"file_path": CALC, "edits": []}),
    "claude Write": lambda: claude("Write", {"file_path": CALC, "content": "x"}),
    "claude NotebookEdit": lambda: claude("NotebookEdit", {"notebook_path": "/w/calc/a.ipynb"}),
    "shell sed -i": lambda: copilot("bash", {"command": "sed -i 's/b - a/a - b/' calc.py"}),
    "shell heredoc script": lambda: copilot(
        "bash", {"command": "python3 - <<'EOF'\nopen('calc.py', 'w').write('x')\nEOF"}
    ),
    "shell redirect": lambda: copilot("bash", {"command": "printf 'x' > calc.py"}),
    "shell formatter": lambda: copilot("bash", {"command": "ruff format calc.py"}),
}


@pytest.mark.parametrize("how", list(EDITS))
async def test_a_fix_is_seen_however_its_worker_edits(harness, how):
    """Each way Copilot, Codex and Claude workers change a file (their edit tools, a patch, a
    sub-agent, the shell) is a change between a failing run and a passing one: ✗→✓."""
    runtime, worker, session = await worker_with_task(harness)
    run(
        session, "c1", "uv run pytest -q subtract", "F\n1 failed in 0.1s\n<exited with exit code 1>"
    )
    for index, (tool, arguments, extra) in enumerate(EDITS[how]()):
        call = f"e{index}"
        session.emit("tool.execution_start", tool_name=tool, arguments=arguments,
                     tool_call_id=call, **extra)  # fmt: skip
        done = SimpleNamespace(content="done\n<exited with exit code 0>")
        session.emit("tool.execution_complete", tool_call_id=call, success=True, result=done,
                     **extra)  # fmt: skip
    run(session, "c2", "uv run pytest -q subtract", "1 passed in 0.1s\n<exited with exit code 0>")
    await settle(runtime)
    assert observed_tests(runtime, worker)["failed_before"] is True, how


async def test_a_look_at_a_file_is_no_edit(harness):
    """str_replace_editor's view (and Claude's Read) writes nothing: no fix in between."""
    runtime, worker, session = await worker_with_task(harness)
    run(
        session, "c1", "uv run pytest -q subtract", "F\n1 failed in 0.1s\n<exited with exit code 1>"
    )
    for call, (tool, arguments, _) in enumerate(
        copilot("str_replace_editor", {"command": "view", "path": CALC})
        + claude("Read", {"file_path": CALC})
    ):
        session.emit("tool.execution_start", tool_name=tool, arguments=arguments,
                     tool_call_id=f"v{call}")  # fmt: skip
    run(session, "c2", "uv run pytest -q subtract", "1 passed in 0.1s\n<exited with exit code 0>")
    await settle(runtime)
    assert observed_tests(runtime, worker)["failed_before"] is False


# Copilot's own words for a command a message steered into the turn moved to the background, and
# for reading it there (CLI 1.0.118; 0.1.66 RC4 live QA B3, C20 run 2).
MOVED = (
    "<command with shellId: 1 moved to background by the user. You will be automatically "
    "notified when it completes. The user has already seen a UI confirmation — do NOT respond to "
    "them about this and do NOT call any more tools for this command. Wait for the user's next "
    "instruction.>"
)
MOVED_READ = (
    "<command with shellId: 1 is running in the background after the user moved it off the main "
    "turn. Respond to the user now and stop calling tools for this command — you will be "
    "notified when it completes.>"
)


async def test_a_command_a_message_moved_to_the_background_runs_on_until_it_ends(harness):
    """0.1.66 RC4 live QA B3: the owner wrote to a worker in `sleep 80; … | wc -w`; Copilot moved
    the command to the background, and its receipt said it had ended at once, exit 0 (the store of
    that run: ended 16 s after it began, its output Copilot's line). It runs on until Copilot
    says it ended, or reading its shell shows it."""
    assert receipts.running_shell(MOVED) == "1"
    assert receipts.running_shell(MOVED_READ) == "1"
    # Moved there while the worker waited for it (what its report waits for, not one it started
    # in the background itself, nor one past its wait).
    assert receipts.moved(MOVED) and receipts.moved(MOVED_READ)
    assert not receipts.moved("<command with shellId: 4 is still running after 30 seconds.>")
    assert not receipts.moved("<command started in background with shellId: 5>")
    runtime, _, session = await worker_with_task(harness)
    count = "sleep 80; echo 'the quick brown fox jumps over the lazy dog' | wc -w"
    run(session, "c1", count, MOVED)
    read(session, "r1", "1", MOVED_READ)
    await settle(runtime)
    ran = harness.store.one("SELECT * FROM commands WHERE call_id='c1'")
    assert ran["ended_at"] is None and ran["exit_code"] is None, "not ended: it runs on"
    assert ran["shell"] == "1"
    ended = SimpleNamespace(type="shell_completed", shell_id="1", exit_code=0)
    event = SimpleNamespace(type=SimpleNamespace(value="system.notification"),
                            data=SimpleNamespace(content="ended", kind=ended))  # fmt: skip
    for handler in session.handlers:
        handler(event)
    read(session, "r2", "1", "       9\n<shellId: 1 completed with exit code 0>")
    await settle(runtime)
    ran = harness.store.one("SELECT * FROM commands WHERE call_id='c1'")
    assert ran["ended_at"] and ran["exit_code"] == 0


@pytest.mark.parametrize("seed", range(3))
def test_the_words_of_a_command_are_shlexs(seed):
    """0.1.73 RC3 QA, RC3-2: receipts.tokens read a worker's command line, as each command
    starts, with shlex, which adds to a word a character at a time (copying it): one word of
    200,000 characters held the app's loop 0.32 s, of 450,000 1.5 s. shlex_words reads as
    shlex.shlex(text, posix=True, punctuation_chars=True) with whitespace_split does: the same
    words, or the same error, on random texts of quotes, escapes, comments and separators."""
    import shlex

    def shlexs(text):
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            return list(lexer)
        except ValueError as error:
            return str(error)

    def ours(text):
        try:
            return receipts.shlex_words(text)
        except ValueError as error:
            return str(error)

    chance = random.Random(seed)  # noqa: S311  (a fixed sample, not a secret)
    letters = [
        *"ab \t\r\n'\"\\;&|()<>#=-.é\f\v\x00", "git", "  ", "\\\n", "\u2028", "\xa0", "''", '""',
        "\\'", '\\"', "&&", "||", ";;", "#x\n", "$(", "`",
    ]  # fmt: skip
    for _ in range(30_000):
        text = "".join(chance.choices(letters, k=chance.randint(0, 24)))
        assert ours(text) == shlexs(text), repr(text)
