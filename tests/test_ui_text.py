"""The UI's text helpers (static/text.js), run with node: links in reports and on chips."""

# ruff: noqa: RUF001  (Chinese punctuation is what these tests are about)

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parent.parent / "src" / "chiefofstaff" / "static"
# Just enough of a browser for the modules to load.
STUBS = """
const store = {};
globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
  removeItem: (k) => { delete store[k]; } };
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {} });
globalThis.document = { addEventListener() {}, querySelector() { return null; },
  querySelectorAll() { return []; }, getElementById() { return null; },
  documentElement: { dataset: {} }, body: { classList: { toggle() {}, add() {}, remove() {} } } };
"""


def run_js(body: str, *flags: str):
    """Run `body` (an async function body that returns a JSON-able value) against text.js, with
    these flags of node's."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = (
        STUBS
        + f"const t = await import({json.dumps((STATIC / 'text.js').as_uri())});\n"
        + f"const s = await import({json.dumps((STATIC / 'state.js').as_uri())});\n"
        + f"const result = await (async () => {{ {body} }})();\n"
        + "console.log(JSON.stringify(result)); process.exit(0);\n"
    )
    done = subprocess.run(
        [node, *flags, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_command_named_in_a_line_shows_as_code_and_loses_none_of_its_own_backticks():
    """HC36-I3: "While you were away" showed a command's backticks as they are. In pairs, what
    they hold is code; a command with backticks of its own (`echo `date``) stays as written."""
    lines = [
        "`gh pr close 9` for “Ship”: only you can allow that",
        "Allowed once for “Ship”: `gh label delete x` · `gh label delete`: deleting a label",
        "Accepted “Fix the login test”: its checks pass",
        "`echo `date`` for “Ship”: only you can allow that",
        '`x="`date`"` for “Ship”: only you can allow that',
        "`a `b` c` for “Ship”",
        "`a`b`c` for “Ship”",
        "one ` alone",
    ]
    found = run_js(f"return {json.dumps(lines)}.map((line) => t.codeParts(line));")
    assert found[:3] == [
        ["", "gh pr close 9", " for “Ship”: only you can allow that"],
        ["Allowed once for “Ship”: ", "gh label delete x", " · ", "gh label delete",
         ": deleting a label"],
        ["Accepted “Fix the login test”: its checks pass"],
    ]  # fmt: skip
    assert found[3:] == [[line] for line in lines[3:]]


def test_an_agent_typed_in_one_go_is_picked_but_never_a_workers_name():
    """QA U8 (0.1.61): "@claude compare two date libraries" typed in one go, never picked from
    @'s list, went as text with no agent. Typed so (start, middle, before punctuation, any case,
    Chinese after it), it is picked; two are a Compare; never the start of a worker's name, an
    address or a longer word."""
    found = run_js(
        f"""
        const m = await import({json.dumps((STATIC / "mention.js").as_uri())});
        s.state.snapshot = {{ sessions: [
          {{ id: "w1", role: "worker", title: "Codex migration", status: "idle" }},
          {{ id: "w2", role: "worker", title: "Fix the CI", display_title: "Claude prompt review",
             status: "idle" }},
          {{ id: "w3", role: "worker", title: "Codex retry", status: "done", closed_at: "x" }},
        ] }};
        return [
          "@claude compare two date libraries", "@CODEX, rename the flag",
          "Compare two date libraries @Claude please", "@copilot: list the open PRs",
          "Port the parser to Rust on @codex.", "@claude，比较两个日期库", "@claude比较两个日期库",
          "@codex @claude compare the parsers", "@claude @claude twice", "@Codex migration: rerun",
          "@codex migr the jobs", "@codex compare the jobs", "@Claude prompt review again",
          "@codex retry it", "Mail me@claude.ai or see @claude.ai's docs",
          "Ask @codexbot and @claude-team", "@claude\\ndo it",
        ].map((text) => m.typedAgents(text));
        """
    )
    assert found == [
        ["claude"], ["codex"], ["claude"], ["copilot"], ["codex"], ["claude"], ["claude"],
        ["codex", "claude"], ["claude"], [], [], ["codex"], [], ["codex"], [], [], ["claude"],
    ]  # fmt: skip


def test_a_url_ends_where_the_sentence_goes_on():
    cases = {
        "#1068 https://github.com/o/ranking-model/pull/1068：head `5e8adc1b`": (
            "https://github.com/o/ranking-model/pull/1068"
        ),
        "见 https://github.com/o/r/pull/79”。": "https://github.com/o/r/pull/79",
        "https://github.com/o/r/pull/3608（叠在": "https://github.com/o/r/pull/3608",
        "**https://github.com/evanl666/chiefofstaff**：公开": "https://github.com/evanl666/chiefofstaff",
        "see https://x.com/a/b.": "https://x.com/a/b",
        "(https://x.com/q?a=1&b=2)": "https://x.com/q?a=1&b=2",
    }
    found = run_js(f"return Object.keys({json.dumps(cases)}).map((text) => t.findUrls(text)[0]);")
    assert found == list(cases.values())
    html = run_js("return t.markdown('Opened https://github.com/o/r/pull/1068：head 5e8adc1b');")
    assert 'href="https://github.com/o/r/pull/1068"' in html


def test_links_say_what_they_are():
    kinds = run_js(
        """
        s.state.snapshot = { pr_titles: { "o/r#72": "Schedule weekly embeddings" } };
        return [
          "https://github.com/o/r/pull/72",
          "https://shs-ltx1.grid.example.com/history/application_1700000000000_0042/jobs/",
          "https://flyte.example.com/console/projects/p/domains/d/executions/abc123",
          "https://airflow.example.com/dags/daily_export/grid",
        ].map((url) => [t.linkKind(url).label, t.linkKind(url).title].filter(Boolean).join(" · "))
          .concat([t.markdown("See https://github.com/o/r/pull/72.")]);
        """
    )
    assert kinds[0] == "r#72 · Schedule weekly embeddings"
    assert kinds[1] == "Spark · application_1700000000000_0042"
    assert kinds[2] == "Flyte · abc123"
    assert kinds[3] == "Airflow · daily_export"
    assert "r#72 · Schedule weekly embeddings</a>." in kinds[4]


def test_links_in_angle_brackets_and_with_slack_ampersands():
    html = run_js(
        "return ["
        "t.markdown('See <https://x.com/a?b=1&c=2|the doc> and <https://y.com/z>.'),"
        "t.markdown('Run https://x.com/q?a=1&amp;b=2 now'),"
        "t.findUrls('https://x.com/q?a=1&amp;b=2')[0]];"
    )
    assert 'href="https://x.com/a?b=1&amp;c=2"' in html[0] and ">the doc</a>" in html[0]
    assert 'href="https://y.com/z"' in html[0] and "&gt;" not in html[0].split("y.com/z")[1][:3]
    assert 'href="https://x.com/q?a=1&amp;b=2"' in html[1], "one & in the link, not &amp;"
    assert html[2] == "https://x.com/q?a=1&b=2"


def test_fences_with_any_info_string_and_first_lines_keep_numbers():
    found = run_js(
        "return [t.markdown('```c#\\nvar x = 1;\\n```'), t.markdown('```shell title=x\\nls\\n```'),"
        "t.firstLine('3 tests failed in auth'), t.firstLine('1. Fixed the bug'),"
        "t.firstLine('## Results\\nfix_login works')];"
    )
    assert "<pre" in found[0] and "c#" not in found[0].split("<pre")[1][:40]
    assert "<pre" in found[1]
    assert found[2:] == ["3 tests failed in auth", "Fixed the bug", "Results"]


def board(tasks: list, workers: list, **options):
    """Where each task is on the board (board.js): its section and marker, each section's rows
    (task ids, in order), the reasons, the sidebar's place per worker and the workers at work
    with no row of a task in Running."""
    return run_js(
        f"const b = await import({json.dumps((STATIC / 'board.js').as_uri())});\n"
        f"const workers = new Map({json.dumps(workers)}.map((w) => [w.id, w]));\n"
        f"const options = {json.dumps(options)};\n"
        "options.onCards = new Set(options.onCards || []);\n"
        f"const found = b.boardOf({json.dumps(tasks)}, workers, "
        "{ now: Date.parse('2026-11-07T12:00:00Z'), stallHours: 4, ...options });\n"
        "return { phases: Object.fromEntries([...found.phases].map(([id, p]) =>"
        " [id, [p.section, p.marker].filter(Boolean).join('/')])),"
        " sections: Object.fromEntries(Object.entries(found.sections).map(([k, v]) =>"
        " [k, v.map((t) => t.id)])),"
        " sidebar: Object.fromEntries([...workers.keys()].map((id) => [id, b.workerSection("
        "found.phases, " + json.dumps(tasks) + ".filter((t) => t.session_id === id))])),"
        " whys: Object.fromEntries([...found.phases].map(([id, p]) => [id, p.why])),"
        " followUps: b.followingUp([...workers.values()], " + json.dumps(tasks) + ","
        " new Set(found.sections.running.map((t) => t.session_id))).map((w) => w.id) };"
    )


def task(task_id, session, status="running", at="2026-11-07T11:50:00Z", **extra):
    return {"id": task_id, "session_id": session, "status": status, "title": task_id,
            "created_at": at, "updated_at": at, "active_at": at, **extra}  # fmt: skip


CHANGED = {"changed": {"files": 2, "insertions": 5, "deletions": 1}}


def test_the_board_places_each_task_by_where_it_stands():
    workers = [
        {"id": "w1", "status": "working", "turn_task": "a", "task": {"task_id": "b", "title": "b"}},
        {"id": "w2", "status": "idle", "task": {"task_id": "d"}},
        {"id": "w3", "status": "idle"},
        {"id": "w4", "status": "working", "turn_task": "r"},
    ]
    tasks = [
        task("a", "w1", started=True),  # Its worker's turn is on it.
        task("b", "w1", started=False),  # Same worker, not taken up yet: waits its turn.
        task("p", "w1", started=True),  # Taken up and left for "a": paused, not up next.
        # Same worker, its own check-back: waiting on that, not on its turn.
        task("k", "w1", check_back={"at": "2026-11-07T13:00:00Z", "what": "the run"}),
        task("q", "w1", "waiting"),
        task("c", "w2", check_back={"at": "2026-11-07T13:00:00Z", "what": "the Flyte run"}),
        task("d", "w2", watching=["github:o/r#7"]),
        task("e", "w3", at="2026-11-07T06:00:00Z"),  # 6h quiet, waits on nothing.
        task("f", "w3", "review"),  # A report that only informs: accepted all the same.
        task("v", "w3", "review", receipts=CHANGED),  # Changed code: to accept.
        task("r", "w4", "review", follow_up=True),  # The owner asked more; its worker is at it.
        task("g", "w3", "done", ended_at="2026-11-07T10:00:00Z"),
        task("s", "w3", "done", set_aside=True),  # Cancelled after it finished: not accepted.
        task("h", "w2", "done", watching=["github:o/r#8"]),  # Delivered, still followed.
        task("n", "w2", "done", news={"at": "2026-11-07T11:55:00Z", "text": "merged"}),
        task("x", "w2", "failed"),
        task("y", "w2", check_back={"at": "2026-11-07T11:00:00Z", "what": "x", "attempts": 3}),
    ]
    found = board(tasks, workers)
    assert found["phases"] == {
        "a": "running", "b": "monitoring/turn", "p": "monitoring/paused",
        "k": "monitoring/check-back",
        "q": "needs/question", "c": "monitoring/check-back", "d": "monitoring/watching",
        "e": "monitoring/overdue", "f": "needs/review", "v": "needs/review",
        "r": "running/following", "g": "finished/done", "s": "finished/set-aside",
        "h": "monitoring/delivered",
        "n": "needs/update", "x": "needs/failed", "y": "needs/check-failed",
    }  # fmt: skip
    # A row per task in each place (not a box per worker), each task in one place.
    sections = found["sections"]
    assert set(sections) == {"needs", "running", "monitoring", "finished"}
    assert sorted(sections["running"]) == ["a", "r"]
    assert sorted(sections["needs"]) == ["f", "n", "q", "v", "x", "y"]
    assert sorted(sections["finished"]) == ["g", "s"]
    placed = [task_id for ids in sections.values() for task_id in ids]
    assert sorted(placed) == sorted(t["id"] for t in tasks), "each task in one place"
    assert found["sidebar"] == {"w1": "needs", "w2": "needs", "w3": "needs", "w4": "running"}
    assert found["whys"]["b"] == "Up next: its worker is on “a” now"
    assert found["whys"]["p"] == "Paused: its worker is on “a” now"


def test_a_stale_turn_on_a_reported_task_does_not_hide_the_one_at_work():
    """D2/D3: its turn was last named for A (a note about it, say), A was reported; the worker
    is at work on B. B runs; A is a result, not "following up"; no follow-up card."""
    workers = [{"id": "w1", "status": "working", "turn_task": "a", "task": {"task_id": "b"}}]
    tasks = [
        task("a", "w1", "review", receipts=CHANGED, started=True),
        task("b", "w1", started=True),
    ]
    found = board(tasks, workers)
    assert found["phases"] == {"a": "needs/review", "b": "running"}
    assert found["followUps"] == []
    # Accepted since: still B at work, and no card for the worker beside it.
    tasks[0] = task("a", "w1", "done", started=True)
    found = board(tasks, workers)
    assert found["phases"] == {"a": "finished/done", "b": "running"}
    assert found["followUps"] == []
    # The owner did ask about A since: following up on it, B up next... or paused.
    tasks[0] = task("a", "w1", "review", receipts=CHANGED, started=True, follow_up=True)
    found = board(tasks, workers)
    assert found["phases"] == {"a": "running/following", "b": "monitoring/paused"}


def test_a_worker_at_work_with_nothing_open_gets_a_card_of_its_own():
    workers = [
        {"id": "w1", "status": "working", "turn_task": ""},  # News on a finished task's PR.
        {"id": "w2", "status": "working", "turn_task": ""},  # A running task: shown there.
        {"id": "w3", "status": "idle"},
    ]
    tasks = [task("a", "w1", "done"), task("b", "w2", check_back={"at": "x", "what": "y"})]
    tasks.append(task("c", "w3", "done"))
    found = board(tasks, workers)
    assert found["phases"]["b"] == "running", "its worker is at work: on its only open task"
    assert found["followUps"] == ["w1"]


def test_live_work_on_a_finished_tasks_chat_stays_under_running():
    """0.1.80, the owner's ("这个worker还在跑 但是不在running里面"): its task done, they wrote
    "go on" in its worker's chat, and it went on: building a release, then its turn over with
    the build still running in the background. Home said "Nothing running", the task under
    Recently finished as Done. Their words about finished work leave it finished (owner_send);
    the work they asked for is under Running while it is at it, and while a command it left
    running goes on; once that ends, its row is back where it was."""
    asked = [task("t", "w1", "done", follow_up=True)]

    def worker(**fields):
        return [{"id": "w1", "status": "idle", "turn_task": "t", **fields}]

    assert board(asked, worker(status="working"))["phases"] == {"t": "running/following"}
    found = board(asked, worker(background=True))
    assert found["phases"] == {"t": "running/background"}
    assert found["whys"]["t"] == "Waiting for background process"
    assert found["sections"]["running"] == ["t"] and found["sidebar"] == {"w1": "running"}
    assert found["followUps"] == [], "its task's row, not one of its worker's beside it"
    # Its command ended (or there was none: only a chat): back under Recently finished.
    assert board(asked, worker())["phases"] == {"t": "finished/done"}
    # A result still to accept, asked more about: the same.
    review = [task("r", "w1", "review", receipts=CHANGED, follow_up=True)]
    held = [{"id": "w1", "status": "idle", "turn_task": "r", "background": True}]
    assert board(review, held)["phases"] == {"r": "running/background"}
    # Nothing asked of it since it finished: its row stays where it is.
    assert board([task("t", "w1", "done")], worker(background=True))["phases"] == {
        "t": "finished/done"
    }
    # Between tasks (news on its PR woke it), its turn over with a command still running: at
    # work all the same, its own row under Running; that command done, none.
    done = [task("a", "w2", "done")]
    left = [{"id": "w2", "status": "idle", "turn_task": "", "background": True}]
    assert board(done, left)["followUps"] == ["w2"]
    assert board(done, [{"id": "w2", "status": "idle", "turn_task": ""}])["followUps"] == []


def test_a_task_on_a_card_or_quiet_briefly_stays_put():
    workers = [{"id": "w1", "status": "idle"}]
    tasks = [
        task("a", "w1", at="2026-11-07T10:00:00Z"),
        task("r", "w1", "review", receipts=CHANGED),
    ]
    found = board(tasks, workers, onCards=["r"])
    assert found["phases"]["a"] == "monitoring/idle", "2h quiet: says it waits on nothing"
    assert found["phases"]["r"] == "review", "on its card, not again: a result to accept there"
    assert found["sections"]["needs"] == []
    assert board(tasks, workers, stallHours=1)["phases"]["a"] == "monitoring/overdue"


def test_news_on_a_result_with_a_draft_card_shows_on_that_card():
    """W3: its worker answered a follow-up with news while a draft for it waits: the news shows
    as an Update on that card (the task's card goes in it), not hidden and not twice."""
    workers = [{"id": "w1", "status": "idle"}]
    news = {"at": "2026-11-07T11:55:00Z", "text": "Answered: the flag is on"}
    tasks = [
        task("r", "w1", "review", receipts=CHANGED, news=news),
        task("p", "w1", "review"),  # A report that only informs, with a reply drafted.
    ]
    found = board(tasks, workers, onCards=["r", "p"])
    # Still a result to accept (QA round 10); its news shows in it (newsBlock, from task.news).
    assert found["phases"] == {"r": "review", "p": "review"}, "a report waits for Accept too"
    assert found["sections"]["needs"] == [], "on the draft's card only"


def test_a_question_about_its_own_draft_is_decided_on_that_card():
    """Bug bash 6 (T6): "approve the draft, or hold it" showed as a Question card beside the
    draft's card: two cards for one decision."""
    workers = [{"id": "w1", "status": "idle"}]
    tasks = [
        task("q", "w1", "waiting", question_draft="d1"),
        task("o", "w1", "waiting"),  # Another question: under Needs you as it was.
    ]
    found = board(tasks, workers, onCards=["q"])
    assert found["phases"] == {"q": "", "o": "needs/question"}
    assert found["sections"]["needs"] == ["o"]


def test_a_follow_up_behind_another_task_is_up_next_not_waiting_on_its_pr():
    """L5: the owner followed up on finished A (it follows PR #59) while its worker runs B: A
    waits its turn after B, not on its PR. The worker's current task may say A already: its
    turn is what counts."""
    workers = [{"id": "w1", "status": "working", "turn_task": "b", "task": {"task_id": "a"}}]
    tasks = [
        task("a", "w1", result="Opened #59", started=True, watching=["github:o/app#59"]),
        task("b", "w1", started=True, at="2026-11-07T11:40:00Z"),
    ]
    found = board(tasks, workers)
    assert found["phases"] == {"a": "monitoring/turn", "b": "running"}
    assert found["whys"]["a"] == "Up next: following up after “b”"


def test_no_answer_to_a_nudge_brings_a_stalled_task_to_the_owner():
    workers = [{"id": "w1", "status": "idle"}]
    quiet = "2026-11-07T06:00:00Z"
    asked = task("a", "w1", at=quiet, nudged_at="2026-11-07T10:30:00Z")
    just = task("b", "w1", at=quiet, nudged_at="2026-11-07T11:30:00Z")
    found = board([asked, just], workers)
    assert found["phases"] == {"a": "needs/stalled", "b": "monitoring/overdue"}


def test_recently_finished_is_newest_first_across_workers():
    def ended(task_id, session, hour):
        return task(task_id, session, "done", ended_at=f"2026-11-07T{hour:02d}:00:00Z")

    workers = [{"id": "w1", "status": "idle"}, {"id": "w2", "status": "idle"}]
    # A busy worker's old results do not hide another's newer ones; a row each.
    tasks = [ended(f"a{h}", "w1", h) for h in range(1, 6)] + [ended("b9", "w2", 9)]
    tasks += [ended("b10", "w2", 10), ended("a11", "w1", 11)]
    found = board(tasks, workers)
    assert found["sections"]["finished"] == ["a11", "b10", "b9", "a5", "a4", "a3", "a2", "a1"]


def test_monitoring_is_one_list_and_a_quiet_one_stays_monitored():
    """QA E12/E16/E18: Monitoring is one list (no "delivered" and "reviewed" groups); an
    accepted task still waiting on others stays there however quiet ("No updates for 26h"),
    not with the finished ones; someone else's PR the owner reviewed is no obligation of theirs:
    finished (news there comes as an update); one PR a worker follows for two tasks is one
    row; overdue comes first."""
    workers = [{"id": "w1", "status": "idle"}, {"id": "w2", "status": "idle"}]
    day_ago = "2026-11-06T10:00:00Z"
    awaiting = {"prs": [{"label": "o/r#3", "own": True, "state": "OPEN", "awaiting": ["lead"]}]}
    tasks = [
        task("own", "w1", "done", at="2026-11-07T11:40:00Z", watching=["github:o/r#1"],
             watch_kind="own", watch_changed_at="2026-11-07T11:30:00Z"),
        task("rev", "w2", "done", watching=["github:o/r#2"], watch_kind="reviewed"),
        # Not accepted yet: under Needs you, whatever it follows.
        task("old", "w2", "review", at="2026-11-07T08:00:00Z", watching=["github:o/r#2"],
             watch_kind="reviewed"),
        task("quiet", "w1", "done", at="2026-11-07T10:00:00Z", watching=["github:o/r#3"],
             watch_kind="own", watch_changed_at=day_ago, receipts=awaiting),
        # The same PR for the same worker (split off, say): the newer one has the row.
        task("split", "w1", "done", at="2026-11-07T09:00:00Z", watching=["github:o/r#3"],
             watch_kind="own", watch_changed_at=day_ago),
        task("news", "w1", "done", watching=["github:o/r#4"], watch_changed_at=day_ago,
             news={"at": "2026-11-07T11:00:00Z", "text": "merged"}),
        task("wait", "w1", watching=["github:o/r#5"], at="2026-11-07T11:58:00Z"),
        task("late", "w2", at="2026-11-07T06:00:00Z"),
    ]  # fmt: skip
    found = board(tasks, workers)
    assert found["phases"] == {
        "own": "monitoring/delivered", "rev": "finished/reviewed", "old": "needs/review",
        "quiet": "monitoring/delivered", "split": "finished/still-following",
        "news": "needs/update", "wait": "monitoring/watching", "late": "monitoring/overdue",
    }  # fmt: skip
    assert found["sections"]["monitoring"] == ["late", "wait", "own", "quiet"]
    assert found["whys"]["quiet"] == "Waiting for approval · No updates for 26h"
    assert found["whys"]["own"] == "Following o/r#1", "quiet for less than an hour: not said"
    assert found["whys"]["split"] == "Still following, for “quiet”"
    assert found["sidebar"] == {"w1": "needs", "w2": "needs"}


def test_monitoring_follows_the_servers_obligations():
    """QA E16/E18: what a task waits on is the server's `monitoring` when it has it: an empty
    list is nothing to wait on (finished), whatever it still follows; one there is monitored,
    said by what it waits for."""
    workers = [{"id": "w1", "status": "idle"}]
    pr = {"key": "github:o/r#9", "kind": "pr", "label": "o/r#9",
          "url": "https://github.com/o/r/pull/9", "waiting_for": "CI",
          "last_check": "2026-11-07T11:55:00Z", "next_check": "2026-11-07T12:10:00Z",
          "trigger": "CI finishing wakes it", "changed_at": "2026-11-07T09:00:00Z"}  # fmt: skip
    tasks = [
        task("ci", "w1", "done", monitoring=[pr]),
        # Followed, but the server says it waits on nothing of the owner's.
        task("none", "w1", "done", watching=["github:o/r#8"], watch_kind="own", monitoring=[]),
        # A check-back is said apart: what it waits for is its PR (one it waits on alone, that).
        task("back", "w1", "done", monitoring=[
            {**pr, "key": "checkback:back", "kind": "check_back", "waiting_for": "the rerun"},
            {**pr, "key": "github:o/r#10", "waiting_for": "review", "changed_at": None}]),
        task("alone", "w1", "done", monitoring=[
            {**pr, "key": "checkback:alone", "kind": "check_back", "waiting_for": "the rerun",
             "changed_at": None}]),
        # Open and following a PR for itself: it waits on it, whatever the server counts.
        task("open", "w1", "running", started=True, watching=["github:o/r#5"], monitoring=[]),
        # Running, its worker idle: waiting on a flow it started.
        task("flow", "w1", "running", started=True, monitoring=[{
            "key": "flow:abc", "kind": "flow", "label": "Nightly", "url": "", "waiting_for":
            "the nightly run", "last_check": None, "next_check": None, "trigger": "",
            "changed_at": None}]),
    ]  # fmt: skip
    found = board(tasks, workers)
    assert found["phases"] == {
        "ci": "monitoring/delivered", "none": "finished/done", "flow": "monitoring/watching",
        "open": "monitoring/watching", "back": "monitoring/delivered",
        "alone": "monitoring/delivered",
    }  # fmt: skip
    assert found["whys"]["back"] == "Waiting for review"
    assert found["whys"]["alone"] == "Waiting for the rerun"
    assert found["whys"]["open"] == "Following o/r#5"
    assert found["whys"]["ci"] == "Waiting for CI · No updates for 3h"
    assert found["whys"]["flow"] == "Waiting for the nightly run"


def test_every_result_waits_for_accept_and_is_never_finished_before_it():
    """QA E1/E2: a report that only informs went to Recently finished on its own, with a Done
    button; every result is under Needs you as "Awaiting acceptance" until Accept, then it is
    finished (or monitored while it still waits on others). Cancelled or set aside is over,
    never done."""
    workers = [{"id": "w1", "status": "idle"}]
    tasks = [
        task("report", "w1", "review", result="The flag is on in prod."),
        task("asked", "w1", "review", review_required=True, attention="acceptance",
             attention_why="You asked to see it first"),
        task("accepted", "w1", "done", result="The flag is on in prod."),
        task("cancelled", "w1", "cancelled", result="Cancelled by you."),
        task("aside", "w1", "done", set_aside=True, watching=["github:o/r#1"]),
    ]  # fmt: skip
    found = board(tasks, workers)
    assert found["phases"] == {
        "report": "needs/review", "asked": "needs/review", "accepted": "finished/done",
        "cancelled": "finished/cancelled", "aside": "finished/set-aside",
    }  # fmt: skip
    assert found["whys"]["asked"] == "You asked to see it first"
    words = tasks_js(
        "const phase = (section, marker) => ({ section, marker, why: '' });\n"
        "const b = await import('" + (STATIC / "board.js").as_uri() + "');\n"
        "return [b.statusWord(phase('needs', 'review')), b.statusWord(phase('running', '')),"
        " b.statusWord(phase('finished', 'cancelled')),"
        " b.statusWord(phase('finished', 'set-aside')),"
        " k.finishedWords({ status: 'done', set_aside: true, result: 'Wrote it.' },"
        " phase('finished', 'set-aside')),"
        " k.finishedWords({ status: 'done', result: '' }, phase('finished', 'done'))];"
    )
    assert words == ["Awaiting acceptance", "Running", "Cancelled", "Set aside",
                     "Set aside, not accepted: Wrote it.", "Accepted"]  # fmt: skip


def test_running_is_a_row_per_task_and_a_background_process_is_said():
    """QA E16/E19/E20, E13: Running has a row per task (two workers, two rows; not a box per
    worker), in the order they came, not by their latest step; a worker whose turn is over
    while a command it left running goes on is waiting for that process, not idle."""
    workers = [
        {"id": "w1", "status": "working", "turn_task": "a"},
        {"id": "w2", "status": "idle", "background": True, "turn_task": "b"},
        {"id": "w3", "status": "working", "turn_task": "c"},
    ]
    tasks = [
        task("a", "w1", started=True, at="2026-11-07T11:00:00Z"),
        task("b", "w2", started=True, at="2026-11-07T11:30:00Z"),
        task("c", "w3", started=True, at="2026-11-07T11:58:00Z"),
        # Another task of a worker whose process runs: not what that process is for.
        task("d", "w2", started=True, at="2026-11-07T11:20:00Z"),
    ]
    tasks[0]["updated_at"] = "2026-11-07T11:59:00Z"  # Its latest step: it does not move up.
    found = board(tasks, workers)
    assert found["phases"] == {
        "a": "running", "b": "running/background", "c": "running", "d": "monitoring/idle",
    }  # fmt: skip
    assert found["sections"]["running"] == ["c", "b", "a"]
    assert found["whys"]["b"] == "Waiting for background process"


def test_a_delivered_task_is_placed_by_where_its_own_pr_stands():
    """E12: with its PR's CI failing, changes requested or ready to merge, a delivered task
    stayed in Monitoring as "Delivered" while Artifacts said otherwise: both use prStatus now."""
    workers = [{"id": "w1", "status": "idle"}]

    def own(number, **pr):
        label = f"o/r#{number}"
        prs = [{"label": label, "own": True, "state": "OPEN", **pr}]
        return task(f"t{number}", "w1", "done", watching=[f"github:{label}"], watch_kind="own",
                    watch_changed_at="2026-11-07T11:00:00Z", receipts={"prs": prs})  # fmt: skip

    tasks = [
        own(1, checks="failing", failing=["lint"]),
        own(2, review="CHANGES_REQUESTED", checks="failing"),
        own(3, checks="passing", merge_state="CLEAN"),
        own(4, checks="pending"),
        own(5, checks="failing", draft=True),  # A draft: not done yet, whatever its CI says.
        # Someone else's PR it reviewed: what the author does about it is theirs (finished).
        task(
            "t6",
            "w1",
            "done",
            watching=["github:o/r#6"],
            watch_kind="reviewed",
            receipts={
                "prs": [{"label": "o/r#6", "reviewed": True, "state": "OPEN", "checks": "failing"}]
            },
        ),
    ]
    found = board(tasks, workers)
    assert found["phases"] == {
        "t1": "needs/pr-failing", "t2": "needs/pr-changes", "t3": "monitoring/mergeable",
        "t4": "monitoring/delivered", "t5": "monitoring/delivered", "t6": "finished/reviewed",
    }  # fmt: skip
    assert found["whys"]["t1"] == "CI failing on r#1 (lint)"
    assert found["whys"]["t2"] == "Changes requested on r#2"
    assert found["whys"]["t3"] == "Ready to merge: r#3"
    assert found["whys"]["t4"] == "Waiting for CI · No updates for 1h"
    assert found["whys"]["t5"] == "Waiting for review · No updates for 1h"
    assert sorted(found["sections"]["monitoring"]) == ["t3", "t4", "t5"]
    # Its status in Artifacts is the same word.
    words = run_js(
        f"const a = await import({json.dumps((STATIC / 'board.js').as_uri())});\n"
        f"return {json.dumps([t['receipts']['prs'][0] for t in tasks[:3]])}"
        ".map((pr) => a.prStatus(pr)[0]);"
    )
    assert words == ["CI failing", "changes requested", "ready to merge"]


def test_a_report_the_router_wants_looked_at_and_a_task_after_a_stopped_one():
    """E10: review_required is a result to review, report or not. #4: a task its worker has not
    taken up, behind one the owner stopped, is up next after Go on, not "nothing to wait on"."""
    workers = [{"id": "w1", "status": "idle"}]
    tasks = [
        task("mock", "w1", "review", review_required=True),
        task("s", "w1", "waiting", stopped="you"),
        task("next", "w1", started=False),
    ]
    found = board(tasks, workers)
    assert found["phases"] == {
        "mock": "needs/review",
        "s": "needs/stopped",
        "next": "monitoring/turn",
    }
    assert found["whys"]["next"] == "Up next: after you say Go on to “s”"


def test_urls_keep_their_underscores_and_parentheses_and_bad_escapes_do_not_break():
    found = run_js(
        """
        return [
          t.findUrls("see https://en.wikipedia.org/wiki/Foo_(bar) now")[0],
          t.findUrls("(https://x.com/a/b_)")[0],
          t.findUrls("path https://x.com/run_ ok")[0],
          t.findUrls("[doc](https://x.com/a_(b)).")[0],
          t.linkKind("https://example.com/report%zz").label,
          t.markdown("[x](https://x.com/a_(b))"),
          t.markdown("bad https://example.com/report%zz link"),
        ];
        """
    )
    assert found[:4] == [
        "https://en.wikipedia.org/wiki/Foo_(bar)",
        "https://x.com/a/b_",
        "https://x.com/run_",
        "https://x.com/a_(b)",
    ]
    assert found[4] == "example.com · report%zz"
    assert 'href="https://x.com/a_(b)"' in found[5]
    assert 'href="https://example.com/report%zz"' in found[6]


def test_links_have_a_role_on_a_card():
    roles = run_js(
        """
        const urls = [
          "https://github.com/o/r/pull/7",
          "https://docs.google.com/document/d/abc123/edit",
          "https://docs.google.com/",
          "https://flyte.example.com/console/projects/p/domains/d/executions/abc123",
          "https://flyte.example.com/console/projects/p/domains/d/executions/abc123/logs",
          "https://shs.example.com/history/application_1700000000000_0042/jobs/",
          "https://box-rdev-1.example.com/admin/airflow/dags/daily_export/grid",
          "https://box-rdev-1.example.com/debug",
          "https://github.com/o/r/actions/runs/12",
          "https://github.com/o/r/issues/3",
        ];
        return urls.map((url) => t.linkKind(url).role);
        """
    )
    assert roles == [
        "pr", "output", "reference", "run", "diagnostic", "diagnostic", "run", "diagnostic",
        "diagnostic", "reference",
    ]  # fmt: skip


def test_artifacts_in_one_list_with_where_each_stands():
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'artifacts.js').as_uri())});\n"
        + """
        s.state.snapshot = { pr_titles: {} };
        const pr = (n, extra) => ({ label: `acme/app#${n}`, url: `https://github.com/acme/app/pull/${n}`,
          state: "OPEN", checks: "passing", at: "2026-11-07T11:00:00Z", ...extra });
        const sheet = "https://docs.google.com/spreadsheets/d/1SheetABC_x/edit";
        const tasks = [
          { id: "t1", status: "running", title: "Run the ICP flow",
            updated_at: "2026-11-07T11:30:00Z",
            receipts: { prs: [pr(1, { own: true, checks: "failing" }), pr(2, { own: false }),
              pr(4, { role: "referenced" }),
              pr(5, { role: "reviewed", at: "2026-11-07T11:25:00Z" })] },
            artifacts: [
              { url: "https://flyte.example.com/console/projects/p/domains/d/executions/abc",
                name: "ICP flow", status: "running", at: "2026-11-07T11:20:00Z" },
              { url: sheet, name: "Weekly sheet", status: "draft", at: "2026-11-07T11:00:00Z" },
              // Not deliverables: a mockup file, a plain link, a CI run.
              { url: "file:///work/mock5.html", path: "/work/mock5.html", name: "mock5.html",
                status: "draft", at: "2026-11-07T11:00:00Z" },
              { url: "https://example.com/dash", name: "Dashboard", status: "live",
                at: "2026-11-07T11:00:00Z" },
              { url: "https://github.com/acme/app/actions/runs/77", name: "CI", status: "failed",
                at: "2026-11-07T11:00:00Z" },
            ],
            files: [{ path: "/work/out.csv", name: "out.csv", size: 2048 }],
            // A doc an earlier report said it made (the latest does not repeat it), named as
            // that report linked it, the same document again with a query; one it only
            // mentions, docs.google.com itself, a Spark application under the run, links in
            // code and one cut short.
            links: ["https://docs.google.com/document/d/1DocMadeEarly/edit"],
            made_links: ["https://docs.google.com/document/d/1DocMadeEarly/edit"],
            link_names: { "https://docs.google.com/document/d/1DocMadeEarly/edit": "Early doc" },
            progress: "Doc: https://docs.google.com/document/d/1DocMadeEarly/edit?usp=sharing "
              + "see [the spec](https://docs.google.com/document/d/1OnlyMentioned/edit) and "
              + "https://docs.google.com/ "
              + "Spark https://shs.example.com/history/application_1700000000000_0042/jobs/\\n"
              + "`[x](https://docs.google.com/document/d/1InCodeDoc/edit)` "
              + "https://docs.google.com/document/d/1CutShort… "
              + "```\\nhttps://not-a-link.example.com/x\\n```" },
          { id: "t2", status: "done", title: "Review #2", updated_at: "2026-11-07T10:00:00Z",
            receipts: { prs: [pr(2, { own: true, state: "MERGED" }),
              pr(3, { draft: true, own: true })] },
            artifacts: [{ url: sheet + "?usp=sharing", name: "Weekly sheet", status: "final",
              at: "2026-11-07T11:10:00Z" }],
            // Given to it to work from: not its output.
            given_links: ["https://docs.google.com/document/d/1GivenDocC"],
            result: "Read https://docs.google.com/document/d/1GivenDocC/edit?usp=sharing",
            goal: "See https://docs.google.com/document/d/1GivenDocC" },
          // A report that only informs: accepted all the same.
          { id: "t3", status: "review", title: "Explain the flow",
            updated_at: "2026-11-07T09:00:00Z",
            result: "Wrote [the plan](https://docs.google.com/document/d/1PlanDoc/edit) and "
              + "https://docs.google.com/spreadsheets/d/1NumbersSheet/edit",
            made_links: ["https://docs.google.com/document/d/1PlanDoc/edit?usp=sharing",
              "https://docs.google.com/spreadsheets/d/1NumbersSheet/edit"] },
        ];
        const phases = new Map([["t3", { section: "needs", marker: "review" }]]);
        return a.collectArtifacts(tasks, phases)
          .map((i) => [i.kind, i.role, i.name, i.status, i.tone, i.task.id]);
        """
    )
    assert found == [
        ["PR", "created", "app#1", "CI failing", "bad", "t1"],
        ["Doc", "", "the plan", "to accept", "wait", "t3"],
        ["Doc", "", "Sheet", "to accept", "wait", "t3"],
        ["Doc", "", "Early doc", "in progress", "active", "t1"],
        ["PR", "reviewed", "app#5", "in review", "active", "t1"],
        ["Flow", "", "ICP flow", "running", "active", "t1"],
        ["PR", "created", "app#3", "draft", "active", "t2"],
        ["Doc", "", "Weekly sheet", "final", "good", "t2"],
        ["PR", "created", "app#2", "merged", "good", "t2"],
    ], (
        "PRs it made, changed or reviewed, docs and flows only (no file, link, log or CI run); "
        "worst first, then newest; one row per document, the newer word on it"
    )


def test_a_pr_is_ready_to_merge_when_github_would_merge_it():
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'artifacts.js').as_uri())});\n"
        """
        const pr = (extra) => a.prStatus({ state: "OPEN", checks: "passing", ...extra });
        return [
          pr({ merge_state: "CLEAN" }), pr({ merge_state: "CLEAN", review: "CHANGES_REQUESTED" }),
          pr({ merge_state: "CLEAN", checks: "pending" }),
          pr({ merge_state: "HAS_HOOKS", review: "APPROVED" }),
          pr({ merge_state: "BLOCKED", review: "APPROVED" }), pr({}),
          pr({ merge_state: "CLEAN", draft: true }),
        ].map(([word]) => word);
        """
    )
    assert found == ["ready to merge", "changes requested", "CI running", "ready to merge",
                     "approved", "in review", "draft"]  # fmt: skip


def test_what_a_task_made_is_what_it_declared_or_says_it_made():
    """E1/E9: a link is its output when its worker declared it or a report says it made it;
    what it only mentions, docs.google.com itself and links in code are not. A document is
    named as its worker or a report named it, else by its kind: never by its id."""
    found = run_js(
        """
        const doc = (id) => `https://docs.google.com/document/d/${id}/edit`;
        const links = t.taskLinks({
          title: "Eval SLM", goal: "",
          artifacts: [{ url: doc("1Declared"), name: "", status: "draft" },
            { url: "file:///work/scratch/mock5.html", path: "/work/scratch/mock5.html",
              name: "mock5.html", status: "draft" }],
          files: [{ path: "/work/scratch/notes.md", name: "notes.md", size: 2048 },
            { path: "/work/scratch/mock5.html", name: "mock5.html", size: 10 }],
          made_links: [doc("1SPkOjC0abc") + "?usp=sharing"],
          given_links: [doc("1Given")],
          result: "Made [qwen3_8b SFT 11-05](" + doc("1SPkOjC0abc") + "), read " + doc("1Given")
            + ", see [the bug report](" + doc("1Mentioned") + ") and https://docs.google.com/ "
            + "`" + doc("1InCode") + "` https://flyte.example.com/console/projects/p/domains/d/executions/run1",
        });
        return links.map((l) => [l.found.kind, l.role, t.linkName(l), l.path]);
        """
    )
    assert found == [
        ["doc", "output", "Google Doc", ""],
        ["file", "output", "mock5.html", "/work/scratch/mock5.html"],
        ["doc", "output", "qwen3_8b SFT 11-05", ""],
        ["doc", "reference", "Google Doc", ""],
        ["doc", "reference", "the bug report", ""],
        ["link", "reference", "docs.google.com", ""],
        ["run", "run", "Flyte · run1", ""],
        ["file", "output", "notes.md", "/work/scratch/notes.md"],
    ]


def test_slack_ids_read_as_names():
    found = run_js(
        """
        s.state.snapshot = { slack_names: { U0OWNER1: "Evan", D0BOB0001: "Bob", C0ENG: "eng" } };
        return [
          t.slackText("Channel: <#C0DEPLOYS> (deploys) | From: <@U0BOB001> (Bob) | "
            + "ts: 1712345678.000100\\nText: hi <@U0OWNER1>"),
          t.slackText("DM <#D0BOB0001> ts: 1712345700.000400 <#C0ENG|eng> (see above) <@U0NOBODY>"),
          t.threadLabel("slack:D0BOB0001"), t.threadLabel("slack:C0ENG:1712345678.000100"),
          t.threadLabel("slack:D0UNKNOWN"),
        ];
        """
    )
    assert found == [
        "Channel: #deploys | From: @Bob\nText: hi @Evan",
        "DM with Bob #eng (see above) @U0NOBODY",
        "Slack DM with Bob", "Slack thread in #eng", "Slack DM",
    ]  # fmt: skip


def test_what_a_slack_session_writes_reads_without_ids_and_stamps():
    found = run_js(
        """
        s.state.snapshot = { slack_names: { D0ALICE01: "DM with Alice", U0ALICE1: "Alice Chen",
          U0OWNER1: "you", C0ENG: "eng" } };
        return [
          t.slackText('Slack event (DM with Alice Chen, thread slack:D0ALICE01:1794141072.949527)'
            + ': "hey <@U0OWNER1>, ping <@U0BOB001>" (ts 1794141072.949527). Please look.'),
          t.slackText("Alice Chen (DM D0ALICE01, ts 1794141072.949527) asked her and Bob "
            + "(U0BOB001). Alice Chen (U0ALICE1) and Alice (U0ALICE1) in C0ENG."),
          t.slackText("https://acme.slack.com/archives/D0ALICE01/p1794141072949527 (UTF16LE) "
            + "W3C U2 C0FFEE1 parts 1794141072.949527"),
        ];
        """
    )
    assert found == [
        'Slack event (DM with Alice Chen, thread in DM with Alice): "hey @you, ping @U0BOB001". '
        "Please look.",
        "Alice Chen (DM with Alice) asked her and Bob. Alice Chen and Alice (@Alice Chen) in #eng.",
        "https://acme.slack.com/archives/D0ALICE01/p1794141072949527 (UTF16LE) W3C U2 C0FFEE1 "
        "parts 1794141072.949527",
    ], "links, words and ids no name is known for stay"


def test_a_status_in_words_has_its_tone_negations_too():
    tones = run_js(
        f"const a = await import({json.dumps((STATIC / 'artifacts.js').as_uri())});\n"
        """
        return ["no errors", "0 failures", "error-free", "incomplete", "not ready",
          "unpublished", "partially complete", "ready for review", "cancelled", "aborted",
          "failed", "succeeded", "running", "final", "paused", "awaiting approval",
          "timed out after 2h", "Timed_out", "fails on CI", "crash", "OOM killed", "not failed",
          "did not fail", "failed: not found", "0 errors, 2 failures", "no errors; 3 tests failed",
          "Not failed yet, still running", "didn't fail", "no errors but 2 warnings"]
          .map((s) => [s, a.toneOf(s)]);
        """
    )
    assert dict(tones) == {
        "no errors": "good", "0 failures": "good", "error-free": "good",
        "incomplete": "active", "not ready": "active", "unpublished": "active",
        "partially complete": "active", "ready for review": "wait", "cancelled": "muted",
        "aborted": "muted", "failed": "bad", "succeeded": "good", "running": "active",
        "final": "good", "paused": "active", "awaiting approval": "wait",
        "timed out after 2h": "bad", "Timed_out": "bad", "fails on CI": "bad", "crash": "bad",
        "OOM killed": "bad", "not failed": "good", "did not fail": "good",
        "failed: not found": "bad", "0 errors, 2 failures": "bad",
        "no errors; 3 tests failed": "bad", "Not failed yet, still running": "active",
        "didn't fail": "good", "no errors but 2 warnings": "neutral",
    }  # fmt: skip


def test_a_line_of_marks_alone_reads_as_0_1_71_read_it():
    """0.1.72 RC2 QA, R2-4: a line on a card kept the mark after a line of marks alone ("## \n\n#
    Title" read "# Title"; an empty quote, an empty item), and a link's text with a "[" lost it:
    RC2 read each line's mark once by a rule of its own, not as 0.1.71's did. Each is again as
    0.1.71 read it, each line still read once."""
    found = run_js(
        """
        return ["## \\n\\n# Title", "> \\n\\n> quoted", "1)\\n\\n\\n2) two", "[a[b](https://x)",
                "- \\n- item", "|---|---|\\n\\n|---|---|\\nText", "#######\\n# x",
                "| a | b |\\r\\n|---|---|\\r\\n| 1 | 2 |"].map(t.plainText);
        """
    )
    assert found == ["Title", "quoted", "two", "a[b", "item", "Text", "#######\nx",
                     "a · b\r\n1 · 2"]  # fmt: skip


def test_lines_keep_code_and_underscores_as_the_message_shows_them():
    """Bug bash #18-#21: a card's line said "init.py" for `__init__.py`; images showed as "!";
    a bare link took the "'s" after it; two Google docs had the same label."""
    found = run_js(
        """
        return {
          first: t.firstLine("**Fixed** `__init__.py` and __init__.py"),
          plain: t.plainText("Edit `__init__.py`, format_money; **bold** ![chart](https://x.com/a.png)"),
          image: t.markdown("![chart](https://x.com/a.png)"),
          apostrophe: t.markdown("see https://x.com/abc's page"),
          urls: t.findUrls("it's https://x.com/a'b here"),
          keys: [
            t.linkKey("https://docs.google.com/document/d/ABCDEFGH123/edit?usp=sharing"),
            t.linkKey("https://docs.google.com/document/d/ABCDEFGH123/view#h"),
            t.linkKey("https://www.X.com/a/b/?q=1#f"),
            t.linkKey("https://airflow.example.com/graph?dag_id=a&utm_source=x"),
            t.linkKey("https://airflow.example.com/graph?dag_id=b"),
            t.linkKey("https://acme.cloud.databricks.com/?o=1#job/2/run/3"),
            t.linkKey("https://acme.cloud.databricks.com/?o=1#job/2/run/4"),
          ],
          flyte: t.linkKind("https://example.com/console/projects/p/domains/d/executions/abc123"),
          docs: [
            t.linkKind("https://docs.google.com/document/d/ABCDEFGH123/edit"),
            t.linkKind("https://docs.google.com/document/d/ZYXWVUT9876/edit"),
          ].map((found) => [found.label, found.id]),
        };
        """
    )
    assert found["first"] == "Fixed __init__.py and __init__.py"
    assert found["plain"] == "Edit __init__.py, format_money; bold chart"
    assert ">\U0001f5bc chart</a>" in found["image"] and "<img" not in found["image"]
    assert (
        'href="https://x.com/abc"' in found["apostrophe"]
        and "</a>&#39;s page" in found["apostrophe"]
    )
    assert found["urls"] == ["https://x.com/a"]
    assert found["keys"][0] == found["keys"][1] == "gdoc:ABCDEFGH123"
    assert found["keys"][2] == "x.com/a/b?q=1", "what tells it apart stays; a place in it not"
    assert found["keys"][3] == "airflow.example.com/graph?dag_id=a" != found["keys"][4]
    assert found["keys"][5] != found["keys"][6]
    assert found["flyte"]["label"] == "Flyte · abc123" and found["flyte"]["role"] == "run"
    # Named by what they are; their ids tell them apart (linkKey) and are on hover.
    assert found["docs"] == [["Google Doc", "ABCDEFGH123"], ["Google Doc", "ZYXWVUT9876"]]


def test_a_stopped_task_waits_for_the_owner():
    found = board(
        [task("s", "w1", "waiting", stopped="owner"), task("o", "w1", started=True)],
        [{"id": "w1", "status": "working", "turn_task": "o"}],
    )
    assert found["phases"] == {"s": "needs/stopped", "o": "running"}


def test_a_link_it_was_given_is_not_its_output_and_cut_or_generic_links_say_nothing():
    """G8b: a link the task was given stays a reference though a report says it made it
    (declared, or a file it wrote, it is output). G9b: a link cut with "..." is no link. G10b:
    "here", "this doc", "链接" are not a doc's name: it is named by its kind."""
    found = run_js(
        """
        const doc = (id) => `https://docs.google.com/document/d/${id}/edit`;
        const links = t.taskLinks({
          title: "Summarize the spec", goal: "",
          given_links: [doc("1GivenSpec"), doc("1GivenDeclared")],
          made_links: [doc("1GivenSpec"), doc("1OwnDoc")],
          artifacts: [{ url: doc("1GivenDeclared"), name: "", status: "final" }],
          result: "Wrote [here](" + doc("1OwnDoc") + "), from [this doc](" + doc("1GivenSpec")
            + ") and [链接](" + doc("1GivenDeclared") + "). See "
            + "https://docs.google.com/document/d/1CutShort... "
            + "and https://docs.google.com/document/d/1CutUni…",
        });
        return links.map((l) => [l.key, l.role, t.linkName(l)]);
        """
    )
    assert found == [
        ["gdoc:1GivenDeclared", "output", "Google Doc"],
        ["gdoc:1OwnDoc", "output", "Google Doc"],
        ["gdoc:1GivenSpec", "reference", "Google Doc"],
    ]


def test_a_line_keeps_what_follows_a_link_and_a_notice_keeps_its_whole_title():
    """H10: "#44 (https://…/pull/44) is open" kept its ")"; U7: a title with " · " in it is
    the title's, not where the notice's aside starts. U16b: a file too large to count is said
    so, not "+0 −0"."""
    found = run_js(
        """
        return {
          gist: [
            t.gist("Opened #44 (https://github.com/o/cos-approve-test/pull/44) is open."),
            t.gist("Doc: https://docs.google.com/document/d/abc/edit. Done (see https://x.com/a/b)."),
          ],
          heads: [
            t.headOf("Started “Benchmark words() · textkit” · new because the owner asked"),
            t.headOf("New task “Fix A · B” for “Worker · two”"),
            t.headOf("Told “Fix it”"),
          ],
          changes: [
            t.changesText({ files: 1, insertions: 0, deletions: 0, large: 1 }),
            t.changesText({ files: 3, insertions: 5, deletions: 1, large: 2 }),
            t.changesText({ files: 2, insertions: 5, deletions: 1 }),
          ],
          others: [t.notCountedText({ files: 1, not_counted: 2 }), t.notCountedText({ files: 1 })],
        };
        """
    )
    assert found["gist"] == [
        "Opened #44 (cos-approve-test#44) is open.",
        "Doc: docs.google.com… Done (see x.com…).",
    ]
    assert found["heads"] == [
        "Started “Benchmark words() · textkit”",
        "New task “Fix A · B” for “Worker · two”",
        "Told “Fix it”",
    ]
    assert found["changes"] == [
        "1 large new file",
        "+5 −1 in 1 file · 2 large new files",
        "+5 −1 in 2 files",
    ]
    assert found["others"] == ["not counted: 2 files", ""]


def test_changes_requested_wins_over_failing_ci():
    """H9: one word for a PR everywhere: changes requested before CI failing."""
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'artifacts.js').as_uri())});\n"
        """
        return [
          a.prStatus({ state: "OPEN", checks: "failing", review: "CHANGES_REQUESTED" }),
          a.prStatus({ state: "OPEN", checks: "failing", review: "" }),
        ];
        """
    )
    assert found == [["changes requested", "bad"], ["CI failing", "bad"]]


def test_queued_rows_in_start_order_and_a_follow_up_is_up_next():
    """L6: queued rows in the order they start (the oldest first), after the rest. L7: a
    finished task the owner followed up on runs again at once, but its worker is on another
    task: it is up next, not paused."""
    workers = [
        {"id": "w1", "status": "working", "turn_task": "on"},
        {"id": "w2", "status": "queued"},
    ]
    tasks = [
        task("on", "w1", started=True),
        task("again", "w1", started=True, result="Fixed it.", at="2026-11-07T11:40:00Z"),
        task("left", "w1", started=True, at="2026-11-07T11:30:00Z"),
        task("q2", "w2", "queued", at="2026-11-07T11:55:00Z"),
        task("q1", "w2", "queued", at="2026-11-07T11:10:00Z"),
        task("q3", "w2", "queued", at="2026-11-07T11:58:00Z"),
    ]
    tasks[4]["updated_at"] = "2026-11-07T11:59:00Z"  # Updated last, created first.
    found = board(tasks, workers)
    assert found["phases"]["again"] == "monitoring/turn"
    assert found["whys"]["again"] == "Up next: following up after “on”"
    assert found["phases"]["left"] == "monitoring/paused"
    assert found["sections"]["monitoring"] == ["again", "left", "q1", "q2", "q3"]


def tasks_js(body: str):
    """Run `body` against tasks.js (`k`), text.js (`t`) and state.js (`s`)."""
    return run_js(f"const k = await import({json.dumps((STATIC / 'tasks.js').as_uri())});\n{body}")


def test_slack_conversations_it_follows_are_named_once():
    """L6/A7: a worker following two DMs showed "Watching a Slack thread" twice, and a DM with a
    thread in it read "a Slack thread; a Slack thread": each by its name, once."""
    found = tasks_js(
        """
        s.state.snapshot = { slack_names: { D0BOB0001: "Bob", D0ANN0001: "Ann",
          C0DEPLOYS: "deploys" } };
        const keys = ["slack:D0BOB0001:1712345678.000100", "slack:D0BOB0001", "slack:D0ANN0001",
          "slack:C0DEPLOYS:1712345600.000100", "slack:C0DEPLOYS:1712345700.000100",
          "github:o/app#7", "slack:D0NONAME1"];
        return k.followedOnce(keys).map(k.threadWords);
        """
    )
    assert found == ["DM with Bob", "DM with Ann", "a thread in #deploys", "app#7", "a Slack DM"]


def test_artifact_filters_combine_without_guessing_ownership_or_ticket_status():
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'artifacts.js').as_uri())});\n"
        """
        s.state.snapshot = { artifacts_hidden: [], pr_titles: {} };
        const pr = (n, fields) => ({ kind: 'pr', url: `https://github.com/acme/ui/pull/${n}`,
          title: `PR ${n}`, status: 'in review', role: 'reviewed', ...fields });
        const task = (id, when, ...deliverables) => ({ id, title: id, status: 'done',
          updated_at: when, deliverables });
        const tasks = [task('A', '2026-11-30',
          pr(1, {ownership: 'mine', role: 'created'}),
          pr(2, {ownership: 'other', labels: ['old']}),
          pr(3, {ownership: 'other'}), pr(4, {}), pr(5, {role: 'created', labels:['old']}),
          {kind: 'ticket', url: 'https://acme.atlassian.net/browse/UI-6', title: 'UI-6'}),
          task('B', '2026-12-01', pr(2, {role: 'modified', ownership: 'other',
            reviewed_by_me: true, labels: ['accessibility']}),
            pr(5, {role: 'modified', ownership: 'mine', status: 'merged', labels: []}))];
        const keys = (filter) => a.artifactItems(tasks, () => {}, new Map(), filter)
          .rows.map(row => row.key).sort();
        const items = a.collectArtifacts(tasks);
        const ticket = items.find(row => row.kind === 'Ticket');
        return [keys({kind: 'PR', status: 'in review', owner: 'reviewed'}),
          keys({owner: 'other'}), keys({owner: 'unknown'}),
          keys({kind: 'Ticket', status: 'unknown'}),
          items.find(row => row.key === 'pr:acme/ui#2').labels, ticket.status,
          keys({owner: 'mine', status: 'merged'}),
          items.find(row => row.key === 'pr:acme/ui#5').labels];
        """
    )
    assert found == [
        ["art:pr:acme/ui#2:0"],
        ["art:pr:acme/ui#2:0", "art:pr:acme/ui#3:0"],
        ["art:pr:acme/ui#4:0"],
        ["art:acme.atlassian.net/browse/UI-6:0"],
        ["accessibility"],
        "",
        ["art:pr:acme/ui#5:0"],
        [],
    ]


def test_artifacts_are_the_deliverables_the_server_names():
    """QA E17/E25/E26: Artifacts and a card's chips are a task's `deliverables`: its PRs with
    their part in it (created, modified, reviewed; never one it only referenced), the docs it
    wrote and the flows it ran, each by its title; a PR two tasks share is the one that made
    it; a set-aside task's doc reads so, not "delivered"."""
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'artifacts.js').as_uri())});\n"
        """
        s.state.snapshot = { pr_titles: {} };
        const url = (n) => `https://github.com/o/app/pull/${n}`;
        const doc = "https://docs.google.com/document/d/1SetAsideDoc/edit";
        const receipt = { label: "o/app#7", url: url(7), state: "OPEN", checks: "passing",
          review: "APPROVED", own: true, at: "2026-11-07T11:00:00Z" };
        const tasks = [
          { id: "t1", status: "done", title: "Fix it", updated_at: "2026-11-07T11:30:00Z",
            receipts: { prs: [receipt] },
            deliverables: [
              { kind: "pr", url: url(7), title: "Fix the exporter", role: "created" },
              { kind: "pr", url: url(8), title: "Their PR", role: "referenced" },
              // Named as the server names it (its number first): not "app#9 · app#9 · …".
              { kind: "pr", url: url(9), title: "app#9 · Bob's PR", role: "reviewed",
                status: "approved" },
              { kind: "flow", url: "https://airflow.example.com/dags/nightly/grid",
                title: "Nightly export", status: "succeeded", at: "2026-11-07T11:10:00Z" },
              { kind: "file", url: "file:///work/mock.html", title: "mock.html" },
              { kind: "link", url: "https://example.com/x", title: "A link" },
            ] },
          // Pushed to the PR t1 opened: t1's row (it made it).
          { id: "t2", status: "review", title: "Push a fix", updated_at: "2026-11-07T11:40:00Z",
            deliverables: [{ kind: "pr", url: url(7), title: "Fix the exporter",
              role: "modified" }] },
          { id: "t3", status: "done", set_aside: true, title: "Not wanted",
            updated_at: "2026-11-07T11:05:00Z",
            deliverables: [{ kind: "doc", url: doc, title: "The plan" }] },
        ];
        return a.collectArtifacts(tasks, new Map())
          .map((i) => [i.kind, i.role, i.name, i.status, i.tone, i.task.id]);
        """
    )
    assert found == [
        ["PR", "reviewed", "app#9 · Bob's PR", "approved", "good", "t1"],
        ["Flow", "", "Nightly export", "succeeded", "good", "t1"],
        ["PR", "created", "app#7 · Fix the exporter", "approved", "good", "t1"],
        ["Doc", "", "The plan", "set aside", "muted", "t3"],
    ]


def test_the_diff_reads_names_git_quotes_and_says_large_new_files():
    """S8: a name git quotes ("it's \\"quoted\\" ü") read as the quoted pair in the diff's
    header. S9: a new file too large to show was missing from the diff: said with its size."""
    found = run_js(
        f"const d = await import({json.dumps((STATIC / 'diff.js').as_uri())});\n"
        r"""
        const quoted = '"b/docs/it\'s \\"quoted\\" (draft) \\303\\274.md"';
        const diff = [
          `diff --git ${quoted.replace('"b/', '"a/')} ${quoted}`,
          "new file mode 100644", "--- /dev/null",
          `+++ ${quoted}`, "@@ -0,0 +1 @@", "+hi",
          'diff --git a/tab\there.txt "b/tab\\there.txt"', "deleted file mode 100644",
          "diff --git a/plain name.txt b/plain name.txt", "--- a/plain name.txt",
          "+++ b/plain name.txt", "@@ -1 +1 @@", "-a", "+b",
          'diff --git a/old.md "b/new \\"one\\".md"', "rename from old.md",
          'rename to "new \\"one\\".md"',
        ].join("\n");
        return [d.parseDiff(diff).map((f) => [f.name, f.note, f.added, f.removed]),
          d.largeWords({ name: "data/huge.bin", size: 21 * 1024 * 1024 }),
          d.largeWords({ name: "x.csv", size: 300 * 1024 })];
        """
    )
    assert found[0] == [
        ['docs/it\'s "quoted" (draft) ü.md', "", 1, 0],
        ["tab\there.txt", "Deleted", 0, 0],
        ["plain name.txt", "", 1, 1],
        ['new "one".md', "Renamed from old.md", 0, 0],
    ]
    assert found[1:] == ["New file, 21 MB, not shown", "New file, 300 KB, not shown"]


def test_a_connection_card_names_the_app_that_needs_it():
    """A Claude Code or Codex worker's card says the account is to be connected for that app,
    and, connected but still failing, sends the owner to that app, never to Copilot CLI."""
    found = run_js(
        f"const d = await import({json.dumps((STATIC / 'drafts.js').as_uri())});\n"
        "const t = (app, still_failing) => d.connectionWords({ server: 'glean', source: 'Glean', "
        "app, still_failing });\n"
        "return [t('', false), t('', true), t('Claude Code', false), t('Claude Code', true)];"
    )
    copilot, copilot_failing, claude, claude_failing = found
    assert copilot["body"] == "glean needs you to connect Glean"
    assert copilot_failing["body"] == "glean still can't use Glean from Chief of Staff"
    assert "in Copilot CLI in your terminal" in copilot_failing["note"]
    assert claude["body"] == "glean needs you to connect Glean for Claude Code"
    assert not claude["note"] and claude["button"] == "I've done it"
    assert claude_failing["body"] == "glean still can't use Glean for Claude Code"
    assert "in Claude Code in your terminal" in claude_failing["note"]
    assert "Copilot" not in claude_failing["note"] and claude_failing["button"] == "Try again"


def test_a_draft_on_the_owners_own_pr_is_a_reply_not_a_review():
    """S16: comments answering the reviewer on the owner's own PR read "Review of …#58"."""
    found = run_js(
        f"const d = await import({json.dumps((STATIC / 'drafts.js').as_uri())});\n"
        "return [d.reviewWords({ own: true }), d.reviewWords({ own: false })];"
    )
    assert found[0] == {"label": "Reply on ", "open": "Reply…", "send": "Send reply"}
    assert found[1]["label"] == "Review of " and found[1]["open"] == "Review…"


def test_what_cancelling_came_to_and_a_cancelled_line_said_once():
    """A2: cancelling a task that had finished sets it aside: the toast says so, not "Task
    cancelled.". A6: "Cancelled: Cancelled by you." said "Cancelled" twice."""
    found = tasks_js(
        """
        const cancelled = (progress) => k.finishedWords(
          { status: "cancelled", result: "", progress }, { section: "finished" });
        return [k.cancelledWords({ status: "done", set_aside: true }),
          k.cancelledWords({ status: "cancelled" }),
          cancelled("Cancelled by you."), cancelled("The bucket is gone."), cancelled("")];
        """
    )
    assert found == [
        "It had finished: set aside, its result is kept.",
        "Task cancelled.",
        "Cancelled by you.",
        "Cancelled: The bucket is gone.",
        "Cancelled",
    ]


def test_an_unreadable_follow_says_why():
    """E11: "Can't read app#72" whatever the reason; it reads the PR when only its CI checks
    could not be read, and no access is not GitHub being slow. QA E10: by the server's kind,
    with its sentence for the owner; GitHub slow or its rate limit passes by itself (Retry),
    no access or not found does not (stop following)."""
    found = tasks_js(
        "const key = 'github:acme/app#72';\n"
        "const kinds = [{kind: 'access', step: 'pull request', error: 'HTTP 404'},"
        " {kind: 'access', step: 'CI checks', error: 'HTTP 403'},"
        " {kind: 'transient', step: 'reviews', error: 'GitHub request timed out.'}, {},"
        " {kind: 'permission', error: 'Your accounts cannot see acme/app.'},"
        " {kind: 'not_found', error: 'acme/app#72 is gone.'},"
        " {kind: 'rate_limited', error: 'Too many requests.', retry_at: '2026-11-07T12:30:00Z'},"
        " {kind: 'permission', step: 'CI checks', error: 'Its checks are private.'}];\n"
        "return [kinds.map((why) => k.failingWords(key, why)[0]),"
        " k.failingWords(key, kinds[4])[1], k.failingWords(key, kinds[6])[1].includes('Too many'),"
        " kinds.map((why) => k.PASSING.has(why.kind)), k.failingWords(key, kinds[7])[1]];"
    )
    assert found[0] == [
        "No access to app#72", "Can't read app#72's CI checks",
        "GitHub not answering for app#72", "Can't read app#72", "No access to app#72",
        "app#72 not found", "GitHub's rate limit for app#72", "Can't read app#72's CI checks",
    ]  # fmt: skip
    assert found[1].endswith("Your accounts cannot see acme/app."), "the server's own words"
    assert "GitHub said" not in found[1]
    assert found[2]
    assert found[3] == [False, False, True, False, False, False, True, False]
    assert found[4].endswith(" Its checks are private."), "the server's words, not GitHub's"


def test_one_row_for_a_followed_pr_keeps_the_task_that_needs_you():
    """Bug bash 7 (R2, R4): a newer task of the same worker following the same PR pushed the
    "Changes requested" one to the finished; a PR that could not be read lately took its task
    off Home (placed as if it followed nothing)."""
    workers = [{"id": "w1", "status": "idle"}]
    prs = [{"label": "o/r#9", "own": True, "state": "OPEN", "review": "CHANGES_REQUESTED"}]
    tasks = [
        task("older", "w1", "done", at="2026-11-07T08:00:00Z", watching=["github:o/r#9"],
             watch_changed_at="2026-11-07T11:00:00Z", receipts={"prs": prs}),
        task("newer", "w1", "done", at="2026-11-07T11:30:00Z", watching=["github:o/r#9"],
             watch_changed_at="2026-11-07T11:00:00Z"),
        task("unread", "w1", "done", watch_unreadable=["github:o/r#5"],
             watch_changed_at="2026-11-07T11:00:00Z",
             receipts={"prs": [{"label": "o/r#5", "own": True, "state": "OPEN",
                                "checks": "failing"}]}),
    ]  # fmt: skip
    found = board(tasks, workers)
    assert found["phases"]["older"] == "needs/pr-changes"
    assert found["phases"]["newer"] == "finished/still-following"
    assert found["phases"]["unread"] == "needs/pr-failing"


def test_python_and_the_page_say_where_a_pr_stands_the_same_way():
    """Bug bash 7 (R1): Home placed a task by its PR, the Router and the daily summary did not:
    one rule, in both."""
    from chiefofstaff.task_actions import pr_status

    prs = [
        {"state": "MERGED"}, {"state": "CLOSED"}, {"state": "OPEN", "draft": True},
        {"state": "OPEN", "review": "CHANGES_REQUESTED", "checks": "failing"},
        {"state": "OPEN", "checks": "failing"}, {"state": "OPEN", "awaiting": ["lead"]},
        {"state": "OPEN", "checks": "pending"}, {"state": "OPEN", "merge_state": "CLEAN"},
        {"state": "OPEN", "review": "APPROVED", "merge_state": "BEHIND"}, {"state": "OPEN"},
    ]  # fmt: skip
    page = run_js(
        f"const b = await import({json.dumps((STATIC / 'board.js').as_uri())});\n"
        f"return {json.dumps(prs)}.map((pr) => b.prStatus(pr)[0]);"
    )
    assert page == [pr_status(pr) for pr in prs]


def test_a_result_to_accept_with_news_or_its_pr_to_fix_is_still_awaiting_acceptance():
    """QA round 10: a review task with news, or whose own PR has changes requested, showed as
    "Update" or "Changes requested", with no Request changes and Accept hidden."""
    workers = [{"id": "w1", "status": "idle"}]
    news = {"at": "2026-11-07T11:55:00Z", "text": "CI passes now"}
    label = "o/r#1"
    prs = [{"label": label, "own": True, "state": "OPEN", "review": "CHANGES_REQUESTED"}]
    tasks = [
        task("n", "w1", "review", news=news),
        task("p", "w1", "review", watching=[f"github:{label}"], watch_kind="own",
             receipts={"prs": prs}),
        task("d", "w1", "done", news=news),
    ]  # fmt: skip
    found = board(tasks, workers)
    assert found["phases"] == {"n": "needs/review", "p": "needs/review", "d": "needs/update"}
    assert found["whys"]["n"] == "News: CI passes now"
    assert found["whys"]["p"] == "Changes requested on r#1"


def test_a_monitored_task_checked_a_moment_ago_says_just_now():
    """QA round 10 review: "checked just ago"."""
    words = run_js(
        f"const k = await import({json.dumps((STATIC / 'tasks.js').as_uri())});\n"
        "const at = (minutes) => new Date(Date.now() + minutes * 60000).toISOString();\n"
        "const row = (last) => ({ id: 't', status: 'done', monitoring: [{ key: 'github:o/app#7',"
        " kind: 'pr', label: 'o/app#7', url: '', waiting_for: 'approval', last_check: last,"
        " next_check: at(10.5), trigger: 'A review', changed_at: at(-60) }] });\n"
        "return [k.monitorBits(row(at(0))).checks, k.monitorBits(row(at(-5))).checks];"
    )
    assert words == ["checked just now · next in 10 min", "checked 5 min ago · next in 10 min"]


def test_a_rows_delivery_line_follows_the_owners_message_only():
    """QA round 10 review: the time was taken after the request (a slow one left "Sending…"
    for ten minutes), a Router message took the row's place, and "Handled" never showed."""
    found = run_js(
        f"const k = await import({json.dumps((STATIC / 'tasks.js').as_uri())});\n"
        f"const s = await import({json.dumps((STATIC / 'state.js').as_uri())});\n"
        "const task = { id: 't1', session_id: 'w1' };\n"
        "const at = Date.now();\n"
        "k.noteSent(task, at);\n"
        "const out = [k.sentState(task)];\n"
        "const msg = (id, kind, delivery, ms) => s.noteDelivery({ id, kind, delivery,"
        " session_id: 'w1', created_at: new Date(at + ms).toISOString() });\n"
        "msg(5, 'owner', 'received', 7000);  // Stored 7 s into a slow request.\n"
        "out.push(k.sentState(task));\n"
        "msg(6, 'router', 'sent', 8000);\n"
        "out.push(k.sentState(task));\n"
        "msg(5, 'owner', 'processed', 7000);\n"
        "out.push(k.sentState(task), k.sentState(task, Date.now() + 61000));\n"
        "return out;"
    )
    assert found == ["sending", "received", "received", "processed", ""]
    gone = run_js(
        f"const k = await import({json.dumps((STATIC / 'tasks.js').as_uri())});\n"
        "const task = { id: 't2', session_id: 'w2' };\n"
        "k.noteSent(task, Date.now());  // Nothing sent after all (a Go on clicked twice).\n"
        "return [k.sentState(task), k.sentState(task, Date.now() + 31000)];"
    )
    assert gone == ["sending", ""]


def test_one_row_for_a_followed_pr_is_on_the_task_the_pr_is():
    """QA E17: two accepted tasks of a worker follow one PR: its row was on the one updated
    last, which only names it, and the task that made it (or reviewed it) was with the
    finished ones."""
    workers = [{"id": "w1", "status": "idle"}, {"id": "w2", "status": "idle"}]

    def prs(label, role):
        return {"prs": [{"label": label, "role": role, "state": "OPEN"}]}

    tasks = [
        task("maker", "w1", "done", at="2026-11-07T08:00:00Z", watching=["github:o/r#7"],
             receipts=prs("o/r#7", "created")),
        task("namer", "w1", "done", at="2026-11-07T11:00:00Z", watching=["github:o/r#7"],
             receipts=prs("o/r#7", "referenced")),
        task("reviewer", "w2", "done", at="2026-11-07T08:00:00Z", watching=["github:o/r#8"],
             receipts=prs("o/r#8", "reviewed")),
        task("mention", "w2", "done", at="2026-11-07T11:00:00Z", watching=["github:o/r#8"]),
    ]  # fmt: skip
    found = board(tasks, workers)
    assert found["phases"] == {
        "maker": "monitoring/delivered", "namer": "finished/still-following",
        "reviewer": "monitoring/delivered", "mention": "finished/still-following",
    }  # fmt: skip
    assert found["whys"]["namer"] == "Still following, for \u201cmaker\u201d"


# Just enough of a DOM for tasks.js to draw a part of a row (el in dom.js).
FAKE_DOM = """
document.createElement = (tag) => ({ tag, children: [], attributes: {}, className: "",
  textContent: "", setAttribute(key, value) { this.attributes[key] = value; },
  addEventListener() {}, append(...nodes) { this.children.push(...nodes); } });
"""


def test_a_reused_worker_is_never_named_on_a_row_by_its_first_task():
    """QA E32: a worker started for "Old task", then given "New task" (its name now), was
    "Worker Old task" on that row: named by the first thing it was asked, long done. It is the
    task's worker chat then; a worker on another task is named for that one."""
    found = tasks_js(
        FAKE_DOM
        + """
        const reused = { id: "w1", title: "Old task", display_title: "New task" };
        const ref = (session, title) => {
          const node = k.workerRef(session, title, "t1");
          return [node.children.map((part) => part.textContent).join(""),
            node.attributes["data-tip"]];
        };
        return [ref(reused, "New task"), ref(reused, "Earlier task"),
          ref({ id: "w2", title: "Old task", display_title: "" }, "New task")];
        """
    )
    assert found == [
        ["Workerchat", "Open its worker's chat at this task"],
        ["WorkerNew task", "Open its worker's chat at this task\nWorker: \u201cNew task\u201d"],
        ["Workerchat", "Open its worker's chat at this task"],
    ]


def test_earlier_reports_are_kept_and_a_row_says_the_latest():
    """QA E34: a newer report on a task is its result; the ones before it are kept
    (`earlier_results`, newest first), each with when it was said; one without words is
    left out, a time that is none is not said. A row's latest line is the newest result, and
    a task that failed after a retry says why, not the result from before it."""
    found = tasks_js(
        """
        const task = { id: "t1", status: "done", result: "Cache at 96 MB.", progress: "",
          earlier_results: [{ at: "2026-11-09T10:00:00Z", text: "Cache at **64 MB**." },
            { at: "not a time", text: "Cache at 48 MB." }, { at: "2026-11-08T10:00:00Z",
            text: "  " }, null, { at: "2026-11-07T10:00:00Z" }] };
        const failed = { id: "t2", status: "failed", result: "Exported 10k rows.",
          progress: "The bucket is gone." };
        return [k.earlierResults(task), k.earlierResults({ id: "t3" }),
          k.earlierResults({ id: "t4", earlier_results: "Cache at 32 MB." }),
          k.rowLatest(task, null, { section: "monitoring", marker: "delivered" }).text,
          k.rowLatest(failed, null, { section: "needs", marker: "failed" }).text];
        """
    )
    assert found[0] == [
        {"at": "2026-11-09T10:00:00Z", "text": "Cache at **64 MB**."},
        {"at": "", "text": "Cache at 48 MB."},
    ]
    assert found[1:3] == [[], []]
    assert found[3:] == ["Cache at 96 MB.", "The bucket is gone."]


def test_a_cards_latest_progress_and_the_updates_before_it():
    """E115: a card's latest progress is what its task says it is at now, dated by the report
    that said it; the progress reports the server keeps from before fold under it. A task from
    before keeps its latest words; one whose progress went (it went on from a question) or is
    not a report (a decision) shows every kept report as earlier."""
    found = tasks_js(
        """
        const updates = Array.from({ length: 5 }, (_, i) => ({
          at: `2026-11-19T10:0${i}:00Z`, text: `Update ${i + 1}.`
        })).reverse();
        const now = (task) => k.progressNow({ updated_at: "2026-11-19T11:00:00Z", ...task });
        return [
          now({ progress: "Update 5.", progress_updates: [...updates, { text: " " }, null] }),
          now({ progress: "Old update.", updated_at: "2026-11-18T09:00:00Z" }),
          now({ progress: "", progress_updates: updates.slice(0, 2) }),
          now({ progress: "Going on with your decision.", progress_updates: updates.slice(0, 1) }),
        ];
        """
    )
    assert found[0]["latest"] == {"text": "Update 5.", "at": "2026-11-19T10:04:00Z"}
    assert [item["text"] for item in found[0]["earlier"]] == [
        "Update 4.",
        "Update 3.",
        "Update 2.",
        "Update 1.",
    ]
    assert found[1] == {
        "latest": {"text": "Old update.", "at": "2026-11-18T09:00:00Z"},
        "earlier": [],
    }
    assert found[2]["latest"] is None
    assert [item["text"] for item in found[2]["earlier"]] == ["Update 5.", "Update 4."]
    assert found[3]["latest"] == {
        "text": "Going on with your decision.",
        "at": "2026-11-19T11:00:00Z",
    }
    assert [item["text"] for item in found[3]["earlier"]] == ["Update 5."]


def other_looks(cases: dict) -> dict:
    """How the sidebar draws each of the owner's other Copilot sessions (sidebar.js otherLook):
    `cases` maps a name to (open, status or None, why)."""
    return run_js(
        f"const b = await import({json.dumps((STATIC / 'sidebar.js').as_uri())});\n"
        "const modified = new Date(Date.now() - 3 * 3600e3).toISOString();\n"
        f"return Object.fromEntries(Object.entries({json.dumps(cases)}).map(([name, [open,"
        " status, why]]) => [name, b.otherLook({ summary: 'Fix the login test', cwd: '/w/app',"
        " open, modified, why }, status)]));"
    )


def status(key: str, elapsed: float | None, words: str = "", before: bool = False) -> dict:
    return {"key": key, "elapsed": elapsed, "since": None, "before": before, "words": words}


def test_where_an_other_session_stands_is_in_its_row_dot_word_tooltip_and_name():
    looks = other_looks({
        "asks": [True, status("asks", 725, "Main or release?"), ""],
        "your_turn": [True, status("your_turn", 30, "Done."), ""],
        "working": [True, status("working", 200, "bash make test"), ""],
        "before": [True, status("working", 200, "", before=True), ""],
        "no_progress": [True, status("no_progress", 2400, "bash make build"), ""],
        "idle": [True, status("idle", 7300, "Tidied."), ""],
        "finished": [False, status("finished", 10900, "Drafted it."), ""],
        "stopped": [False, status("stopped", None, "Stopped by you"), ""],
        "unknown key": [True, status("thinking", 10), "Not caught up with its log yet."],
        "no status": [True, None, "Not caught up with its log yet."],
        "closed": [False, None, ""],
    })  # fmt: skip
    drawn = {name: (look["dot"], look["sub"], look["dotTitle"]) for name, look in looks.items()}
    assert drawn == {
        "asks": ("dot waiting", "12m", "Asks you, for 12 minutes"),
        "your_turn": ("dot waiting", "now", "Your turn, for less than a minute"),
        "working": ("dot open busy", "open", "Working, for 3 minutes"),
        "before": ("dot open busy", "open", "Working, for at least 3 minutes"),
        "no_progress": ("dot stalled", "40m", "No progress for 40 minutes"),
        "idle": ("dot open", "open", "Idle, for 2 hours"),
        "finished": ("dot done", "3h", "Finished, 3 hours ago"),
        "stopped": ("dot", "3h", "Stopped"),
        "unknown key": ("dot open", "open", "Open in a terminal right now (shown read-only)"),
        "no status": ("dot open", "open", "Open in a terminal right now (shown read-only)"),
        "closed": ("dot", "3h", "Not open anywhere"),
    }  # fmt: skip
    assert looks["asks"]["name"] == "Fix the login test, asks you, for 12 minutes"
    assert looks["no_progress"]["name"] == "Fix the login test, no progress for 40 minutes"
    assert looks["asks"]["title"] == "Asks you, for 12 minutes\nMain or release?\n/w/app"
    assert looks["no_progress"]["title"].splitlines()[1:] == [
        "bash make build",
        "A slow step, a hang or a prompt in its terminal look the same from its log.",
        "/w/app",
    ]
    # Without a status, as before the setting, and why in its tooltip.
    assert looks["no status"]["title"] == (
        "Open in a terminal now · /w/app\nNot caught up with its log yet."
    )
    assert looks["closed"]["title"] == "/w/app" and looks["closed"]["name"] == ""


def test_five_other_sessions_at_rest_those_waiting_first():
    found = run_js(
        f"const b = await import({json.dumps((STATIC / 'sidebar.js').as_uri())});\n"
        "const items = 'abcdefgh'.split('').map((id) => ({ id }));\n"
        "const statuses = { b: ['working', 50], c: ['asks', 10], d: ['no_progress', 900],"
        " e: ['your_turn', 40], f: ['idle', 9000], g: ['working', 300] };\n"
        "const of = (id) => statuses[id] && { key: statuses[id][0], elapsed: statuses[id][1] };\n"
        "const ids = ([rest, more]) => [rest.map((i) => i.id).join(''),"
        " more.map((i) => i.id).join('')];\n"
        "return [ids(b.restingOthers(items, of)), ids(b.restingOthers(items, of, ['h'])),"
        " ids(b.restingOthers(items, of, ['f'], 3)), ids(b.restingOthers(items.slice(0, 4), of)),"
        " ids(b.restingOthers(items, of, ['h', 'a'])),"
        " ids(b.restingOthers(items, of, ['b', 'h']))];"
    )
    assert found == [
        # Waiting (the longest first), no progress, at work (the longest first); then the
        # list's order; the rest folded in the list's order.
        ["ecdgb", "afh"],
        ["ecdgh", "abf"],  # The one shown is always at rest.
        ["ecf", "abdgh"],
        ["cdba", ""],
        ["ecdah", "bfg"],  # And the one the keyboard is on: each takes the room of the last.
        ["ecdbh", "afg"],  # One at work kept at rest keeps its place; the next goes.
    ]


# Just enough of the DOM for the sidebar's rows (dom.js el, relations.js glyph): elements with
# their class, text, attributes and children.
DOM = """
class Element {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attributes = {};
    this.className = ""; this.own = ""; }
  set textContent(value) { this.own = String(value); this.children = []; }
  get textContent() { return this.own + this.children.map((child) => child.textContent).join(""); }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key] ?? null; }
  append(...nodes) { for (const node of nodes) this.children.push(typeof node === "string"
    ? { textContent: node, children: [] } : node); }
  addEventListener() {}
  get classes() { return this.className.split(" ").filter(Boolean); }
  find(name) { for (const child of this.children) { if (child.classes?.includes(name)) return child;
    const found = child.find?.(name); if (found) return found; } return null; }
}
document.createElement = (tag) => new Element(tag);
document.createElementNS = (space, tag) => new Element(tag);
"""


def sidebar_rows(workers: list, where: dict, now: str, others: list | None = None) -> list:
    """The sidebar's worker rows (sidebar.js workerNodes) as words: each row's classes, name,
    ⑂'s and Compare's tooltips, its note and its tooltip; the fold's rows under it."""
    return run_js(
        DOM + f"const b = await import({json.dumps((STATIC / 'sidebar.js').as_uri())});\n"
        f"s.state.snapshot = {{ sessions: {json.dumps(workers + (others or []))}, closed: [] }};\n"
        f"const where = new Map(Object.entries({json.dumps(where)}));\n"
        f"const now = Date.parse({json.dumps(now)});\n"
        f"const nodes = b.workerNodes({json.dumps(workers)}, where, now);\n"
        "const row = (node) => ({ id: node.attributes['data-id'], classes: node.classes,"
        " label: node.find('label')?.textContent, fork: node.find('fork-mark')?.attributes.title"
        " || '', compare: node.find('compare-mark')?.attributes.title || '',"
        " sub: node.find('sub')?.textContent"
        " || '', subTip: node.find('sub')?.attributes.title || '', title: node.attributes.title,"
        " kids: node.children.map((child) => child.classes?.join('.') || '') });\n"
        "return nodes.map((node) => node.tagName === 'DETAILS' ? { fold: node.children[0]"
        ".textContent, rows: node.children.slice(1).map(row) } : row(node));"
    )


def worker(id_: str, title: str, at: str, **extra) -> dict:
    return {"id": id_, "role": "worker", "title": title, "display_title": title,
            "created_at": f"2026-11-24T{at}:00Z", "status": "idle", **extra}  # fmt: skip


def test_the_sidebar_lists_workers_only_in_one_flat_list_by_status():
    """The owner's choice (QA E143, E146, E147): workers only, no groups. Needs you, Running,
    Monitoring, the newest first, the rest folded under Nothing open; a second worker is a row
    like any other (⑂ after its name, never indented under the one it came from), and so is
    each side of a Compare (named by its work, a small ⇄ saying the other side)."""
    group = {"id": "g1", "title": "Speed up the importer", "agents": ["copilot", "codex"]}
    busy = {"id": "a", "title": "Old name", "busy": True}
    brief = {"id": "b", "title": "Build model releases", "brief": True}
    workers = [
        worker("a", "Raise unique reach vs baseline", "09:00"),
        worker("b", "Build model releases", "09:05"),
        worker("c", "Count companies using source X", "09:10", fork_of=busy),
        worker("d", "Speed up the importer", "09:20", compare=group),
        worker("e", "Speed up the importer", "09:21", agent="codex", compare=group),
        worker("f", "Answer a teammate", "09:30"),
        worker("g", "Old export", "08:00", fork_of={"id": "f", "title": "Answer a teammate"}),
        worker("h", "Summarise the logs", "08:30", fork_of=brief),
    ]
    where = {
        "a": {"dot": "watching", "sub": "checks back", "text": "Monitoring",
              "back": {"at": "2026-11-24T15:28:00Z", "what": "the training runs"}},
        "b": {"dot": "working", "sub": "", "text": "Running"},
        "c": {"dot": "watching", "sub": "nothing to wait on", "text": "Monitoring",
              "waitsOn": "b"},
        "d": {"dot": "working", "sub": "", "text": "Running"},
        "e": {"dot": "waiting", "sub": "", "text": "Needs you"},
        "f": {"dot": "watching", "sub": "checks back", "text": "Monitoring",
              "back": {"at": "2026-11-24T12:12:00Z", "what": "CI on #42"}},
        "g": {"dot": "idle", "sub": "", "text": "Nothing open"},
        "h": {"dot": "idle", "sub": "", "text": "Nothing open"},
    }  # fmt: skip
    rows = sidebar_rows(workers, where, "2026-11-24T12:00:00Z")
    assert [row.get("id") for row in rows[:-1]] == ["e", "d", "b", "f", "c", "a"]
    assert rows[-1]["fold"] == "Nothing open · 2"
    assert [row["id"] for row in rows[-1]["rows"]] == ["h", "g"]
    shown = {row["id"]: row for row in [*rows[:-1], *rows[-1]["rows"]]}
    for row in shown.values():
        assert row["classes"][0] == "item" and not {"forked", "nested", "in-team"} & set(
            row["classes"]
        ), row
    # A second worker: ⑂ after its name, where it came from and why on hover.
    origin = "Raise unique reach vs baseline"
    fork = f"Started from “{origin}” with its conversation, because {origin} was busy"
    assert shown["c"]["fork"] == fork and fork in shown["c"]["title"].splitlines()
    assert shown["c"]["kids"][:2] == ["dot.watching", "name"]
    assert shown["g"]["fork"] == "Started from “Answer a teammate” with its conversation"
    assert shown["h"]["fork"] == "Started from “Build model releases” with a brief of its work"
    assert all(not shown[id_]["fork"] for id_ in "abdef")
    # A Compare: each side a row named by its work; Compare says the other side.
    assert shown["d"]["label"] == shown["e"]["label"] == "Speed up the importer"
    assert shown["d"]["compare"] == "Compared with Codex: the same task on each"
    assert shown["e"]["compare"] == "Compared with Copilot: the same task on each"
    # A check-back: its time (within the hour, in how long), what it checks on hover.
    assert shown["f"]["sub"] == "↻ in 12 min"
    later = run_js("return t.clock('2026-11-24T15:28:00Z');")
    assert shown["a"]["sub"] == f"↻ {later}"
    assert shown["a"]["subTip"] == f"Checks back at {later}: the training runs"
    assert shown["f"]["subTip"].startswith("Checks back at ") and shown["f"]["subTip"].endswith(
        ": CI on #42"
    )
    # Waiting on a peer: by that worker's name.
    assert shown["c"]["sub"] == "waits on “Build model releases”"
    assert shown["b"]["sub"] == "" and shown["b"]["label"] == "Build model releases"
    assert shown["b"]["kids"][:2] == ["dot.working", "label"], "a row as before"


def test_a_check_back_says_its_time_relative_within_the_hour():
    found = run_js(
        f"const b = await import({json.dumps((STATIC / 'sidebar.js').as_uri())});\n"
        "const now = Date.parse('2026-11-24T12:00:00Z');\n"
        "const at = (minutes) => new Date(now + minutes * 60000).toISOString();\n"
        "return [0.2, 1, 12, 59.5, 61, -3].map((m) => b.checkBackNote({ at: at(m), what: 'x' },"
        " now)).map((note) => [note.text, note.next && (note.next - now) / 60000]);"
    )
    clock = run_js(
        "return [59.5, 61].map((m) => t.clock(new Date(Date.parse('2026-11-24T12:00:00Z')"
        " + m * 60000).toISOString()));"
    )
    assert found == [
        ["↻ in 1 min", 0.2],
        ["↻ in 1 min", 1],
        ["↻ in 12 min", 1],
        [f"↻ {clock[0]}", 0.5],
        [f"↻ {clock[1]}", 2],
        ["↻ now", None],
    ]


def test_a_worker_waits_on_the_one_it_asked_or_whose_task_its_own_waits_for():
    found = run_js(
        f"const i = await import({json.dumps((STATIC / 'inbox.js').as_uri())});\n"
        "const task = (id, session, status, after = []) => ({ id, session_id: session, status,"
        " after });\n"
        "const tasks = [task('t1', 'a', 'running'), task('t2', 'b', 'queued', ['t1']),"
        " task('t3', 'c', 'queued', ['t4']), task('t4', 'd', 'done'),"
        " task('t5', 'e', 'queued', ['t6']), task('t6', 'e', 'running'),"
        " task('t7', 'f', 'running')];\n"
        "const questions = [{ asker: 'f', target: 'a' }, { asker: 'f', target: 'd' }];\n"
        "return Object.fromEntries(i.waitsOn(tasks, questions));"
    )
    # b's task waits for a's, still open; c's for one done (it starts); e's for its own.
    assert found == {"b": "a", "f": "a"}


def test_a_waiting_task_says_why_and_until_when_in_one_short_line():
    """0.1.64: wherever a task waits, its row says why and, when known, until when, in the
    owner's words, its time first (a narrow row cuts its end): its agent's limit ("Codex
    continues at 2:00 PM" when it goes on by itself at its reset, "can go on" then when the
    owner decides; a limit that said no time, plainly), a worker it works with ("Waiting for
    …", one wording whichever way it is known)."""
    paused = {"agent": "codex", "agent_name": "Codex", "rate": False}
    found = run_js(
        f"const b = await import({json.dumps((STATIC / 'board.js').as_uri())});\n"
        "const now = new Date(2026, 10, 7, 12, 0).getTime();  // Local noon.\n"
        "const at = (hours) => Math.round((now + hours * 3600000) / 1000);\n"
        f"const paused = {json.dumps(paused)};\n"
        "const task = (id, extra) => ({ id, session_id: 'w', status: 'waiting', title: id,"
        " stopped: \"its plan's limit\", created_at: '', updated_at: '', ...extra });\n"
        "const tasks = [\n"
        "  task('auto', { paused: { ...paused, window: '5-hour limit', resets_at: at(2),"
        " go_on_at: at(2) } }),\n"
        "  task('mine', { paused: { ...paused, agent_name: 'Claude', window: 'weekly limit',"
        " resets_at: at(26) } }),\n"
        "  task('rate', { paused: { ...paused, rate: true, resets_at: 0 } }),\n"
        "  task('unsaid', { paused: { ...paused, window: 'weekly limit', resets_at: 0 } }),\n"
        "  task('refused', { paused: { ...paused, agent_name: 'Claude', refused: 'unnamed',"
        ' window: "a limit it didn\'t name", resets_at: at(0.1), go_on_at: at(0.1) } }),\n'
        "  task('credits', { paused: { ...paused, agent_name: 'Claude', refused: 'credits',"
        " resets_at: 0, line: 'Fable requires usage credits, which your organization has"
        " turned off. Switch this worker back to Opus, or turn on usage credits.' } }),\n"
        "  task('peer', { status: 'running', stopped: '', waits_on: '“Build the API”' }),\n"
        "];\n"
        "const worker = { status: 'idle' };\n"
        "return { whys: Object.fromEntries(tasks.map((t) => { const p = b.taskPhase(t, worker,"
        " { now }); return [t.id, [p.section, p.why]]; })),"
        " auto: b.atTime(at(2) * 1000, now), mine: b.atTime(at(26) * 1000, now),"
        " soon: b.atTime(at(0.1) * 1000, now) };"
    )
    assert found["whys"] == {
        "auto": ["monitoring", f"Codex continues {found['auto']} · 5-hour limit"],
        "mine": ["needs", f"Claude can go on {found['mine']} · weekly limit"],
        "rate": ["needs", "Codex is rate-limited; it didn't say until when"],
        "unsaid": ["needs", "Codex's weekly limit is used up; it didn't say until when"],
        # 0.1.80: Claude refusing a request for no plan window's limit (it tries again soon),
        # and a worker's model refused for usage credits (the owner's to decide).
        "refused": ["monitoring", f"Claude continues {found['soon']} · a limit it didn't name"],
        "credits": [
            "needs",
            "Fable requires usage credits, which your organization has turned off. Switch this "
            "worker back to Opus, or turn on usage credits.",
        ],
        "peer": ["monitoring", "Waiting for “Build the API”"],
    }
    assert found["auto"].startswith("at ") and found["mine"].startswith("tomorrow at ")


def test_a_model_claude_refused_for_usage_credits_is_marked_in_its_menus():
    """0.1.80: a model Claude refused for usage credits (needs_credits, from /api/models) says
    so wherever a model menu lists it, Claude's or another agent's."""
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'agentpick.js').as_uri())});\n"
        "return [a.modelText('claude', { id: 'fable', name: 'Fable', needs_credits: true }),"
        " a.modelText('claude', { id: 'opus', name: 'Opus', resolved: 'claude-opus-5-5' }),"
        " a.modelText('codex', { id: 'gpt-x', name: 'GPT X', needs_credits: true })];"
    )
    assert found == ["Fable · needs usage credits", "Opus (now Opus 5.5)",
                     "GPT X · needs usage credits"]  # fmt: skip


def test_a_claude_workers_model_menu_names_its_default_as_settings_does():
    """Page QA's HC28-I1 (0.1.81): a Claude worker's Model menu said "Claude Code's default (now
    claude-opus-5-5)", while Settings and the credits card said "Opus 5.5". The model it stands
    for now by its name: the one Claude lists for it, else its family and version."""
    found = run_js(
        FAKE_DOM + f"const a = await import({json.dumps((STATIC / 'agentpick.js').as_uri())});\n"
        "const native = { id: 'default', name: \"Claude Code's default\","
        " resolved: 'claude-opus-5-5' };\n"
        "const models = [native, { id: 'opus', name: 'Opus', resolved: 'claude-opus-5-5' },"
        " { id: 'sonnet', name: 'Sonnet', resolved: 'claude-sonnet-5-1-20260101' }];\n"
        "const listed = [...models,"
        " { id: 'claude-sonnet-5-1-20260101', name: 'Sonnet 5.1 (new)' }];\n"
        "return [a.modelOptions('claude', models).map((option) => option.textContent),"
        " a.modelText('claude', models[2], listed), a.modelText('claude', native)];"
    )
    assert found == [
        ["Claude Code's default (now Opus 5.5)", "Opus (now Opus 5.5)", "Sonnet (now Sonnet 5.1)"],
        "Sonnet (now Sonnet 5.1 (new))",
        "Claude Code's default (now Opus 5.5)",
    ]


def test_choosing_a_model_that_needs_usage_credits_for_new_workers_warns():
    """Page QA's HC27-L1 (0.1.80 RC1): Settings' New workers on Claude listed plain "Fable",
    which Claude had refused for usage credits; chosen there, each new Claude worker waited on
    its credits card. Marked as in a worker's menu, and chosen, one line says so (the choice
    stands)."""
    found = run_js(
        f"const a = await import({json.dumps((STATIC / 'agentspage.js').as_uri())});\n"
        "return [a.creditsNote('claude', { id: 'fable', name: 'Fable', needs_credits: true }),"
        " a.creditsNote('claude', { id: 'opus', name: 'Opus' }), a.creditsNote('claude', null)];"
    )
    warns = "Fable needs usage credits, so new workers on Claude would wait for them."
    assert found == [warns, "", ""]


def test_a_check_back_says_its_day_when_not_today():
    """0.1.62: "Checks back at 7:12 AM" of a check-back tomorrow morning (the sidebar said its
    day): its day too, as a limit's reset says it. (Moments of today and tomorrow in local time,
    whatever the time of day the test runs at.)"""
    found = tasks_js(
        "const words = (when) => k.waitWords({ id: 't', status: 'running',"
        " check_back: { at: when, what: 'the nightly deploy' } }, null,"
        " { section: 'monitoring', marker: 'check-back', why: '' }).text;\n"
        "const time = (when) => new Date(when).toLocaleTimeString([], { hour: 'numeric',"
        " minute: '2-digit' });\n"
        "const day = new Date();\n"
        "const today = new Date(day.getFullYear(), day.getMonth(), day.getDate(), 23, 59)"
        ".toISOString();\n"
        "const tomorrow = new Date(day.getFullYear(), day.getMonth(), day.getDate() + 1, 9, 0)"
        ".toISOString();\n"
        "return [words(today), time(today), words(tomorrow), time(tomorrow)];"
    )
    today, today_time, tomorrow, tomorrow_time = found
    assert today == f"Checks back at {today_time}: the nightly deploy"
    assert tomorrow == f"Checks back tomorrow at {tomorrow_time}: the nightly deploy"


def test_a_worker_it_waits_for_is_its_line_over_a_pr_it_follows():
    """Review of 0.1.64: a task that opened its PR, then reported it waits for a teammate
    (E157), was placed as waiting for that worker, yet its row and card said "Waiting for review
    on api#12"; one whose worker said whom it waits for (E139) was placed by the PR. The worker
    it waits for is its line, on its row and its card, either way; its PR stays on hover."""
    found = tasks_js(
        f"const b = await import({json.dumps((STATIC / 'board.js').as_uri())});\n"
        + FAKE_DOM
        + """
        s.state.snapshot = { settings: { max_workers: 3 }, sessions: [], tasks: [] };
        const task = (extra) => ({ id: "t", session_id: "w", status: "running",
          title: "Wire the webhook", created_at: "2026-11-07T11:00:00Z",
          updated_at: "2026-11-07T11:50:00Z", active_at: "2026-11-07T11:50:00Z",
          watching: ["github:acme/api#12"], monitoring: [{ key: "github:acme/api#12",
            kind: "pr", label: "api#12", url: "https://github.com/acme/api/pull/12",
            waiting_for: "review" }], ...extra });
        const text = (node) => typeof node === "string" ? node
          : [node.textContent, ...node.children.map(text)].join(" ").replace(/\\s+/g, " ").trim();
        const shown = (t, worker) => {
          const phase = b.taskPhase(t, worker);
          const words = k.waitWords(t, worker, phase);
          return { why: phase.why, row: k.rowWhy(t, worker, phase).text, card: words.text,
            help: words.help, line: text(k.rowLine(t, worker, phase)) };
        };
        return {
          reported: shown(task({ waits_on: "“Build the API”" }), { id: "w", status: "idle" }),
          said: shown(task({}), { id: "w", status: "idle",
            activity: "waiting for “Build the API”" }),
          pr: shown(task({}), { id: "w", status: "idle" }),
        };
        """
    )
    for how in ("reported", "said"):
        shown = found[how]
        assert (shown["why"], shown["row"], shown["card"]) == ("Waiting for “Build the API”",) * 3
        assert shown["line"].startswith("Waiting for “Build the API”"), shown["line"]
        assert "api#12" not in shown["line"], shown["line"]
        assert "api#12: waiting for review" in shown["help"], shown["help"]
    # Waiting on its PR alone: as before.
    assert found["pr"]["card"] == "Waiting for review on api#12"


def test_a_short_name_from_a_title_ends_on_a_whole_phrase():
    """Bug bash WK5: a worker the page has no short name for (team.js shortLabel, as
    teams.short_label) was cut at a word that leads to the next: "Add status filter to"."""
    found = run_js(
        f"""
        const team = await import({json.dumps((STATIC / "team.js").as_uri())});
        return ["Add status filter to list_orders · shop api", "Check prices in the exported CSV",
                "Change h1 in site/index.html", "Log in", "Token Scout: make one",
                "Averyveryverylongwordwithoutanyspaces"].map((title) => team.shortLabel(title));
        """
    )
    from chiefofstaff.teams import short_label

    assert found == [
        "Add status filter", "Check prices", "Change h1", "Log in", "Token Scout",
        "Averyveryverylongwordwit",
    ]  # fmt: skip
    titles = ["Add status filter to list_orders · shop api", "Check prices in the exported CSV",
              "Change h1 in site/index.html", "Log in", "Token Scout: make one",
              "Averyveryverylongwordwithoutanyspaces"]  # fmt: skip
    assert [short_label(title) for title in titles] == found


# The page's functions that draw or sum up what the owner writes.
DRAWINGS = [
    "markdown", "plainText", "gist", "inlineHtml", "slackText", "findUrls", "reportUrls",
    "trimUrl", "firstLine",
]  # fmt: skip
# Each function on each shape, at two sizes ten times apart (as test_long_text_speed's tiers):
# in one thread, once on the larger, then ten times on the smaller (as much text each, one right
# after the other: a busy machine, or one that moves the work to a slower core, slows both
# alike), up to five rounds, at most RATIO times the CPU time for ten times the text in one of
# them (10 to 18 here when it grows with the text, the larger one out of the processor's caches;
# 100 with its square), past FLOOR ms (one under it is not timed again); and never CEILING ms
# (said at once from one run on the smaller, when ten of them would pass it).
DRAWING_GROWTH = """
        const RATIO = 30;
        const rep = (unit, n) => unit.repeat(Math.ceil(n / unit.length)).slice(0, n);
        const shapes = {
          "one long word": (n) => "a".repeat(n), "a.a.a.": (n) => rep("a.", n),
          "a line of dots": (n) => ".".repeat(n), "spaces": (n) => "x" + " ".repeat(n - 2) + "x",
          "tabs": (n) => "x" + "\\t".repeat(n - 2) + "x",
          "blank lines": (n) => "x" + "\\n".repeat(n - 2) + "x",
          "Windows lines": (n) => rep("\\r\\n", n), "old Mac lines": (n) => rep("a\\r", n),
          "line separators": (n) => rep("a\\u2028", n), "many short lines": (n) => rep("a\\n", n),
          "one line of words": (n) => rep("word ", n), "[": (n) => "[".repeat(n),
          "![": (n) => rep("![", n), "open links": (n) => rep("[a](https://", n),
          "*a": (n) => rep("*a", n), "**a": (n) => rep("**a", n), "backticks": (n) => "`".repeat(n),
          "a fence never closed": (n) => "```" + rep("x ", n).slice(3),
          "pipes": (n) => "|".repeat(n), "|-": (n) => rep("|-", n),
          "table rules": (n) => rep("|---", n),
          "rules then a word": (n) => rep("|---|---x\\n", n), "headings": (n) => rep("# a\\n", n),
          "marks alone on lines": (n) => rep("## \\n\\n", n), "quotes": (n) => rep("> a\\n", n),
          "empty quotes": (n) => rep("> \\n", n), "items": (n) => rep("- a\\n", n),
          "empty items": (n) => rep("- \\n", n), "digits": (n) => "7".repeat(n),
          "<https://a|": (n) => rep("<https://a|", n), "https://": (n) => rep("https://", n),
          "Slack stamps": (n) => rep(" \\t| ts ", n), "Chinese": (n) => rep("帮我看看这个日志", n),
          "emoji": (n) => rep("😀", n),
          // RC4 QA's Slack shapes (R4-1, R4-2), and what else Slack's reads found (RC5).
          "open labelled mentions": (n) => rep("<@U0ALICE1|", n),
          "Slack's attribution, open labels": (n) => rep("*Sent using* <@U0BOB0001|", n),
          "a reactions line of one word": (n) => "See below.\\nReactions: " + "a".repeat(n - 22),
          "a Slack block's line": (n) => "=== Message from " + rep("a (U01) at ", n - 17),
          "spaces, then a word": (n) => " ".repeat(n - 1) + "x",
          "blank lines, then a word": (n) => "\\n".repeat(n - 1) + "x",
        };
        // A link, then a long run of what its end drops; a mark, then a long run of spaces or of
        // blank lines, then a word: rules that read the run again from each of its characters,
        // or for each way to split it.
        for (const mark of [".", ")", ",", "?", ";", ":", "!", "&quot;", "&#39;"]) {
          shapes[`a link before ${mark}`] = (n) => "https://e.co/a" + rep(mark, n - 14);
        }
        for (const mark of "?:([{|*_#>-.,;!<&`~'=+/@$%^\\"\\\\") {
          shapes[`${mark} spaces`] = (n) => "x" + mark + " ".repeat(n - 3) + "y";
          shapes[`${mark} lines`] = (n) => "x" + mark + "\\n".repeat(n - 3) + "y";
        }
        const cpu = (run) => {
          const began = process.cpuUsage();
          run();
          const used = process.cpuUsage(began);
          return (used.user + used.system) / 1000;
        };
        const TIMES = SIZE / SMALL;
        const found = [];
        for (const name of NAMES) {
          const fn = t[name];
          for (const [shape, make] of Object.entries(shapes)) {
            const small = make(SMALL), large = make(SIZE);
            const once = cpu(() => fn(small));
            if (once * TIMES > CEILING) {
              found.push([name, shape, SMALL, Math.round(once)]);
              continue;
            }
            let least = Infinity, most = Infinity, over = null;
            // (Under FLOOR at SIZE: too fast for its growth to be read, nor timed again. Each
            // round its growth: the larger once, then the smaller ten times, one right after
            // the other; the least of up to five.)
            for (let round = 0; round < 5 && !over && most > FLOOR && least > RATIO; round += 1) {
              const took = cpu(() => fn(large));
              if (took > CEILING) over = [name, shape, SIZE, Math.round(took)];
              most = Math.min(most, took);
              if (!over && most > FLOOR) {
                const many = cpu(() => { for (let i = 0; i < TIMES; i += 1) fn(small); });
                least = Math.min(least, (took * TIMES) / Math.max(many, 0.001));
              }
            }
            if (over) found.push(over);
            else if (most > FLOOR && least > RATIO) {
              found.push([name, shape, Math.round(least), Math.round(most)]);
            }
          }
        }
        return found;
"""


def drawing_grows(names: list[str], small: int, size: int, floor: int, ceiling: int) -> list:
    """What grows faster than the text (DRAWING_GROWTH) of these functions, at these sizes."""
    return run_js(
        f"const NAMES = {json.dumps(names)}, SMALL = {small}, SIZE = {size}, FLOOR = {floor},"
        f" CEILING = {ceiling};\n" + DRAWING_GROWTH,
        "--single-threaded",  # (Its garbage collector's and compiler's work counted alike.)
    )


def test_drawing_any_shape_stays_linear():
    """0.1.72 RC1 QA, HX-1, the page's side: what the owner writes (200,000 characters) is drawn
    as Markdown where the Router passed it on (its card in a worker's chat) and summed up in a
    line (a task's progress: a cancel's reason). Rules that read a long run again from each of
    its characters took seconds (a run of "[", a link before 200,000 dots), and a table's rule,
    from each of thousands of blank lines, never ended. In every run: each function on each
    shape at 5,000 and 50,000 characters (DRAWING_GROWTH), past 5 ms, never 500 ms; at 200,000,
    test_drawing_200000_characters_of_any_shape_stays_linear."""
    assert drawing_grows(DRAWINGS, 5_000, 50_000, 5, 500) == []


@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("CHIEFOFSTAFF_TEST_SLOW") != "1",
    reason="At full size: set CHIEFOFSTAFF_TEST_SLOW=1 (CI's job Long texts at full size).",
)
@pytest.mark.parametrize("drawing", DRAWINGS)
def test_drawing_200000_characters_of_any_shape_stays_linear(drawing):
    """Each function (one a test, in a node of its own) on each shape at 20,000 and 200,000
    characters (DRAWING_GROWTH), past 20 ms, never 2 s."""
    assert drawing_grows([drawing], 20_000, 200_000, 20, 2000) == []
