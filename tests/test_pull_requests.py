"""Pull requests (0.1.65; Settings → General → Pull requests): on by default; a checked fix is
pushed to the PR's own branch by itself; replies as the owner chose (Ask me first or Fully
automatic), never with a line saying they were drafted with AI; the PRs the owner reviewed looked
at again when new commits come; others' PRs in chosen repositories reviewed; never an approval
or a merge on its own."""

import json

import pytest
from conftest import Harness, call_tool, settle
from shepherd_world import TARGET, TEST_COMMAND, World
from test_shepherd import STANCES, claimed, comments, fixed, step_result

from chiefofstaff.models import Settings
from chiefofstaff.publish import approve


@pytest.fixture
def world(harness, tmp_path):
    return World(harness, tmp_path)


def prw():
    """prwork, imported where used (each test then fails on its own where it is missing)."""
    from chiefofstaff import prwork

    return prwork


def test_on_by_default_with_both_choices_asking_first():
    settings = Settings()
    assert settings.proactive is True
    chosen = (settings.pr_replies, settings.pr_reviews, settings.pr_review_repos)
    assert chosen == ("ask", "ask", [])
    chosen = Settings(pr_review_repos=["https://github.com/Acme/Web", "acme/web", "acme/api"])
    assert chosen.pr_review_repos == ["acme/web", "acme/api"]


async def test_one_cap_a_day_for_what_nobody_clicked(harness):
    """No credits field: work it starts on its own spends within one built-in cap, whatever an
    earlier version saved (its 0 meant nothing ran unasked)."""
    harness.store.save_settings(Settings(proactive_budget=0))
    runtime = await harness.connect()
    assert runtime.shepherd.budget() == 100
    assert runtime.shepherd.level("fix-ci") == runtime.shepherd.level("address-review") == "prepare"


async def test_a_checked_fix_is_pushed_without_the_owners_ok(world):
    runtime = await claimed(world, auto=True)
    # Once pushed, its CI runs (as GitHub has it right after a push).
    world.github.checks[world.h0] = world.github.default_checks
    world.github.default_checks = [{"name": "ci / test", "status": "IN_PROGRESS", "conclusion": ""}]
    step, sha = await fixed(world, runtime)
    await settle(runtime)
    control = runtime.shepherd.control
    assert world.github.head() == sha, control.actions(step["id"])
    final = control.step(step["id"])
    assert final["state"] == "published" and final["plan"]["itself"]
    assert [a["kind"] for a in control.actions(step["id"])] == ["push"]
    assert [v["verdict"] for v in control.verdicts()] == ["itself"]  # Not the owner's verdict.
    view = runtime.task_actions.view(runtime.tasks.get(world.task))["shepherd"]
    assert view["line"] == f"Pushed a fix for the failing CI ({sha[:7]})."
    assert not view["action"]


async def test_a_fix_is_pushed_on_a_private_repository_without_rulesets(world):
    """GitHub Free has no rulesets for a private repository, and says so when they are read:
    none apply there, so the fix still goes (the e2e repository, live)."""
    runtime = await claimed(world, auto=True)
    world.github.rules = "free"
    assert await runtime.github.branch_rules("acme/api", "fix-login") == []
    world.github.checks[world.h0] = world.github.default_checks
    world.github.default_checks = [{"name": "ci / test", "status": "IN_PROGRESS", "conclusion": ""}]
    step, sha = await fixed(world, runtime)
    await settle(runtime)
    assert world.github.head() == sha, runtime.shepherd.control.actions(step["id"])
    world.github.rules = None  # Unreadable for any other reason: never pushed.
    assert await runtime.github.branch_rules("acme/api", "fix-login") is None


async def test_a_fix_in_a_fresh_copy_runs_its_commands_there(world):
    """Its worker's checkout isn't at the PR's head (the owner's own PR, its branch checked out
    in their clone; work not pushed): the fix is made in a fresh copy, and the step's commands
    start there. Live, from the worker's folder (out of the step's sandbox) Copilot started
    none ("Cannot start sandboxed command: working directory …"): no fix, only a diagnosis."""
    from shepherd_world import run

    runtime = await claimed(world, auto=True)
    checkout = world.root / "work" / "fix-login" / "api"
    (checkout / "notes.md").write_text("mine, not pushed")
    run("git", "add", "-A", cwd=checkout)
    run("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "wip", cwd=checkout)
    await runtime.shepherd.fix_it(TARGET)
    await settle(runtime)
    step = runtime.shepherd.control.open_step(TARGET)
    assert step["tree"] != str(checkout)
    assert world.session().options["working_directory"] == step["tree"]
    assert step["tree"] in world.session().options["sandbox_config"].readwrite


async def test_a_fix_that_changes_a_test_waits_for_the_owner(world):
    runtime = await claimed(world, auto=True)
    await runtime.shepherd.fix_it(TARGET)
    await settle(runtime)
    step = runtime.shepherd.control.open_step(TARGET)
    tree = __import__("pathlib").Path(step["tree"])
    test = tree / "tests" / "test_app.py"
    test.write_text(test.read_text().replace("== 30", "== 31"))
    sha = world.commit_fix(step["tree"])
    await step_result(
        runtime, world.worker, step=step["id"], outcome="fixed", summary="Changed the test.",
        commit=sha, test_command=TEST_COMMAND,
    )  # fmt: skip
    world.session().emit("session.idle")
    await settle(runtime)
    await settle(runtime)
    step = runtime.shepherd.control.step(step["id"])
    assert step["state"] == "prepared" and step["plan"]["change"] == "approval"
    assert world.github.head() == world.h0 and not world.github.writes


async def checked_replies(world, runtime, stances):
    """Review comments addressed with a fix checked on frozen commits, and replies."""
    await runtime.shepherd.fix_it(TARGET)
    await settle(runtime)
    step = runtime.shepherd.control.open_step(TARGET)
    assert step["kind"] == "address-review", step
    sha = world.commit_fix(step["tree"])
    await step_result(
        runtime, world.worker, step=step["id"], outcome="addressed", summary="Renamed it.",
        commit=sha, test_command=TEST_COMMAND, threads=stances,
    )  # fmt: skip
    world.session().emit("session.idle")
    for _ in range(4):
        await settle(runtime)
    return step["id"], sha


async def test_ask_me_first_pushes_the_fix_and_keeps_the_replies_for_the_owner(world):
    runtime = await world.start(auto=True)
    comments(world)
    await runtime.shepherd.tick()
    step_id, sha = await checked_replies(world, runtime, STANCES)
    control = runtime.shepherd.control
    assert world.github.head() == sha
    assert not [w for w in world.github.writes if w[0] in {"reply", "request-review"}]
    assert [a["kind"] for a in control.actions(step_id)] == ["push"]
    waiting = control.open_step(TARGET)
    assert waiting["state"] == "prepared" and waiting["plan"]["pushed"], waiting
    view = runtime.task_actions.view(runtime.tasks.get(world.task))["shepherd"]
    assert view["action"]["label"] == "Review & post"
    assert "replies wait for you" in view["line"]
    await approve(runtime.shepherd, waiting["id"], {})
    for _ in range(3):
        await settle(runtime)
    replies = [w[3] for w in world.github.writes if w[0] == "reply"]
    assert replies == [STANCES[0]["reply"], STANCES[1]["reply"]]  # No AI line, no second push.
    assert [a["kind"] for a in control.actions(waiting["id"])] == [
        "reply",
        "reply",
        "request-review",
    ]


async def test_fully_automatic_posts_the_replies_as_written(world):
    runtime = await world.start(auto=True, pr_replies="auto")
    comments(world)
    await runtime.shepherd.tick()
    step_id, sha = await checked_replies(world, runtime, STANCES)
    assert world.github.head() == sha
    replies = [w[3] for w in world.github.writes if w[0] == "reply"]
    assert replies == [STANCES[0]["reply"], STANCES[1]["reply"]]
    assert all("AI" not in reply for reply in replies)
    kinds = [a["kind"] for a in runtime.shepherd.control.actions(step_id)]
    assert kinds == ["push", "reply", "reply", "request-review"]
    assert not runtime.shepherd.control.open_step(TARGET)


async def test_a_reply_that_doesnt_read_like_the_owner_waits_for_them(world):
    runtime = await world.start(auto=True, pr_replies="auto")
    comments(world)
    await runtime.shepherd.tick()
    stances = [{"comment": 501, "stance": "fix", "reply": "Certainly! I hope this helps."}]
    _, sha = await checked_replies(world, runtime, stances)
    assert world.github.head() == sha  # The code goes; the words wait.
    assert not [w for w in world.github.writes if w[0] == "reply"]
    assert runtime.shepherd.control.open_step(TARGET)["plan"]["pushed"]


async def test_replies_never_say_they_were_drafted_with_ai(world):
    runtime = await world.start()
    comments(world)
    await runtime.shepherd.tick()
    step_id, _ = await checked_replies(world, runtime, STANCES[:1])
    assert runtime.shepherd.plan_view(step_id)["disclosure"] == "n/a"
    await approve(runtime.shepherd, step_id, {"disclosure": "yes"})
    for _ in range(3):
        await settle(runtime)
    [reply] = [w[3] for w in world.github.writes if w[0] == "reply"]
    assert reply == STANCES[0]["reply"]


async def test_a_fix_may_use_this_computers_servers(world):
    """Tests that start a server work in a fix, as in a sandboxed worker; it still has no
    credentials, no GitHub and only its registries."""
    runtime = await claimed(world)
    await runtime.shepherd.fix_it(TARGET)
    await settle(runtime)
    policy = world.session().options["sandbox_config"]
    assert policy.local_network and policy.credentials is False and policy.outbound is False


# A worker's own drafts: replies on the owner's PR, reviews of others'.


def pull(harness, repo, number, author, sha="abc123"):
    harness.gh_replies[f"api repos/{repo}/pulls/{number}"] = json.dumps(
        {"state": "open", "head": {"sha": sha, "ref": "x"}, "user": {"login": author},
         "title": "A change", "body": ""}
    )  # fmt: skip
    harness.gh_replies["auth status --json hosts"] = json.dumps(
        {"hosts": {"github.com": [{"login": "me", "active": True, "state": "success"}]}}
    )


async def worker(runtime, harness, title):
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title=title, instructions=title
    )
    return json.loads(made.text_result_for_llm)["session_id"]


async def test_fully_automatic_posts_a_workers_reply_on_the_owners_pr(tmp_path):
    harness = Harness(tmp_path / "data", Settings(pr_replies="auto"))
    runtime = await harness.connect()
    pull(harness, "acme/app", 7, "me")
    harness.gh_replies["api repos/acme/app/pulls/comments/5"] = json.dumps(
        {
            "id": 5,
            "body": "Rename it?",
            "user": {"login": "maya"},
            "path": "a.py",
            "line": 1,
            "pull_request_url": "https://api.github.com/repos/acme/app/pulls/7",
        }
    )
    harness.gh_replies["api repos/acme/app/pulls/7/comments/5/replies"] = json.dumps(
        {"id": 9, "html_url": "https://github.com/acme/app/pull/7#discussion_r9"}
    )
    harness.gh_replies["api repos/acme/app/pulls/7/comments?"] = "[]"
    worker_id = await worker(runtime, harness, "Fix acme/app#7")
    answer = await call_tool(
        runtime, "draft_github_review", worker_id, repo="acme/app", number=7,
        body="Done: renamed it.", in_reply_to=5,
    )  # fmt: skip
    assert "posted at once" in answer.text_result_for_llm, answer.text_result_for_llm
    [draft] = harness.store.drafts("sent")
    assert draft["final_text"] == "Done: renamed it."
    [entry] = runtime.handled.view()
    assert entry["text"] == "Replied on app#7 for you"
    assert entry["link"] == "https://github.com/acme/app/pull/7#discussion_r9"


async def test_ask_me_first_keeps_a_workers_reply_on_its_card(tmp_path):
    harness = Harness(tmp_path / "data", Settings())
    runtime = await harness.connect()
    pull(harness, "acme/app", 7, "me")
    harness.gh_replies["api repos/acme/app/pulls/comments/5"] = json.dumps(
        {
            "id": 5,
            "body": "Rename it?",
            "user": {"login": "maya"},
            "path": "a.py",
            "line": 1,
            "pull_request_url": "https://api.github.com/repos/acme/app/pulls/7",
        }
    )
    worker_id = await worker(runtime, harness, "Fix acme/app#7")
    answer = await call_tool(
        runtime, "draft_github_review", worker_id, repo="acme/app", number=7,
        body="Done: renamed it.", in_reply_to=5,
    )  # fmt: skip
    assert "waiting for the owner's approval" in answer.text_result_for_llm
    assert [d["status"] for d in harness.store.drafts()] == ["pending"]


async def test_a_review_in_a_chosen_repository_posts_but_an_approval_waits(tmp_path):
    harness = Harness(tmp_path / "data", Settings(pr_review_repos=["acme/web"], pr_reviews="auto"))
    runtime = await harness.connect()
    pull(harness, "acme/web", 5, "maya")
    harness.gh_replies["api repos/acme/web/pulls/5/reviews"] = json.dumps(
        {"html_url": "https://github.com/acme/web/pull/5#pullrequestreview-1"}
    )
    worker_id = await worker(runtime, harness, "Review acme/web#5")
    answer = await call_tool(
        runtime, "draft_github_review", worker_id, repo="acme/web", number=5,
        body="The retry loop never ends when the queue stays full.", verdict="request_changes",
    )  # fmt: skip
    assert "posted at once" in answer.text_result_for_llm, answer.text_result_for_llm
    posted = [payload for _, payload in harness.gh_calls if payload and "event" in payload]
    assert posted[-1]["event"] == "REQUEST_CHANGES"
    assert runtime.handled.view()[0]["text"] == "Reviewed web#5 for you, asking for changes"
    # An approval always waits for the owner, whatever they chose.
    approval = await call_tool(
        runtime, "draft_github_review", worker_id, repo="acme/web", number=5, body="LGTM",
        verdict="approve",
    )  # fmt: skip
    assert "waiting for the owner's approval" in approval.text_result_for_llm
    [waiting] = harness.store.drafts("pending")
    assert waiting["target"]["verdict"] == "approve"
    assert waiting["outcome"] == "Not posted for you: an approval always waits for you."
    assert [p["event"] for _, p in harness.gh_calls if p and "event" in p] == ["REQUEST_CHANGES"]


async def test_a_review_outside_the_chosen_repositories_waits(tmp_path):
    harness = Harness(
        tmp_path / "data",
        Settings(
            pr_review_repos=["acme/web"], pr_reviews="auto", github_enabled=True,
            github_repos=["acme/app"],
        ),
    )  # fmt: skip
    runtime = await harness.connect()
    pull(harness, "acme/app", 7, "maya")
    worker_id = await worker(runtime, harness, "Review acme/app#7")
    answer = await call_tool(
        runtime, "draft_github_review", worker_id, repo="acme/app", number=7, body="Looks fine."
    )
    assert "waiting for the owner's approval" in answer.text_result_for_llm


# PRs the owner reviewed: followed up when new commits come.


def thread(number, body, *, resolved=False, outdated=False, author="me"):
    return {
        "id": f"T{number}", "resolved": resolved, "outdated": outdated, "path": "app.py",
        "line": number, "comments": [{"id": number, "author": author, "body": body,
                                      "url": f"https://x/{number}"}],
    }  # fmt: skip


def reviewed(head, threads, review_commit="old"):
    return {
        "repo": "acme/web", "number": 41, "title": "Retry the export job", "author": "maya",
        "url": "https://github.com/acme/web/pull/41", "state": "OPEN", "merged": False,
        "head": head, "threads": threads,
        "reviews": [{"author": "me", "state": "CHANGES_REQUESTED", "commit": review_commit}],
    }  # fmt: skip


def test_followup_says_how_many_of_the_owners_comments_are_addressed():
    threads = [
        thread(1, "Handle the empty list before the retry loop"),
        thread(2, "Name it export_retries", resolved=True),
        thread(3, "Log the job id", outdated=True),
        thread(4, "Add a test", outdated=True),
        thread(5, "Nice", author="sam"),  # Not the owner's.
    ]
    row, mark = prw().followup_of(reviewed("new", threads), {"me"}, {})
    assert row["what"] == (
        "3 of 4 of your comments are addressed; 1 not: "
        "\u201cHandle the empty list before the retry loop\u201d"
    )
    assert (row["addressed"], row["total"], row["label"]) == (3, 4, "web#41")
    # Looked at again at the same head: the same row; after the owner reviewed that head, none.
    again, _ = prw().followup_of(reviewed("new", threads), {"me"}, mark)
    assert again["head"] == "new"
    gone, _ = prw().followup_of(reviewed("new", threads, review_commit="new"), {"me"}, mark)
    assert gone is None


def test_followup_waits_for_new_commits():
    threads = [thread(1, "Handle the empty list")]
    row, mark = prw().followup_of(reviewed("same", threads, review_commit="same"), {"me"}, {})
    assert row is None and mark == {"base": "same"}
    row, _ = prw().followup_of(reviewed("next", threads, review_commit="same"), {"me"}, mark)
    assert row["what"] == "Your comment isn't addressed yet: \u201cHandle the empty list\u201d"


async def test_followups_rows_dismiss_and_draft(harness, monkeypatch):
    runtime = await harness.connect()
    shepherd = runtime.shepherd
    details = reviewed("new", [thread(1, "Handle the empty list"), thread(2, "Ok", resolved=True)])

    async def logins():
        return {"me"}

    async def search_reviewed():
        return [{"repo": "acme/web", "number": 41, "author": "maya"},
                {"repo": "acme/mine", "number": 2, "author": "me"}]  # fmt: skip

    async def pr_details(repo, number):
        assert (repo, number) == ("acme/web", 41)
        return details

    monkeypatch.setattr(runtime.github, "logins", logins)
    monkeypatch.setattr(runtime.github, "search_reviewed", search_reviewed)
    monkeypatch.setattr(runtime.github, "pr_details", pr_details)
    await prw().followups(shepherd)
    [row] = prw().followup_rows(shepherd)
    assert row["what"] == (
        "1 of 2 of your comments are addressed; 1 not: \u201cHandle the empty list\u201d"
    )
    started = []

    async def start_worker(shepherd, target, title, instructions, *, kind, itself):
        started.append((target, title, kind, itself))
        return {"id": "t1", "session_id": "s1"}

    monkeypatch.setattr(prw(), "start_worker", start_worker)
    await prw().draft_followup(shepherd, row["target"])
    assert started == [("github:acme/web#41", "Follow up on your review of web#41", "followup",
                        False)]  # fmt: skip
    # Its worker at it: the row says so (no task t1 here: its row goes as once it's done).
    assert prw().followup_rows(shepherd) == []
    # New commits: a new row; Dismiss hides it until the next ones.
    details["head"] = "newer"
    await prw().followups(shepherd)
    [row] = prw().followup_rows(shepherd)
    prw().dismiss_followup(shepherd, row["target"])
    assert prw().followup_rows(shepherd) == []


# Others' PRs in chosen repositories.


async def test_new_and_updated_prs_in_a_chosen_repository_get_a_review(harness, monkeypatch):
    harness.store.save_settings(Settings(pr_review_repos=["acme/web"]))
    runtime = await harness.connect()
    shepherd = runtime.shepherd
    listed = [
        {"number": 1, "user": {"login": "maya"}, "head": {"sha": "a1"}, "created_at": "2000-01-01"},
        {"number": 2, "user": {"login": "me"}, "head": {"sha": "b1"}, "created_at": "2000-01-01"},
    ]

    async def logins():
        return {"me"}

    async def gh(*arguments, **_):
        assert arguments[:2] == ("api", "repos/acme/web/pulls?state=open&per_page=30")
        return json.dumps(listed)

    monkeypatch.setattr(runtime.github, "logins", logins)
    monkeypatch.setattr(runtime.github, "gh", gh)
    started = []

    async def start_worker(shepherd, target, title, instructions, *, kind, itself):
        started.append((target, title, kind, itself))
        return {"id": f"t{len(started)}", "session_id": "s"}

    monkeypatch.setattr(prw(), "start_worker", start_worker)
    await prw().reviews(shepherd)
    assert started == []  # There before the repository was added: not reviewed as new.
    listed.append({"number": 3, "user": {"login": "sam"}, "head": {"sha": "c1"},
                   "created_at": "2999-01-01T00:00:00Z", "html_url": "u"})  # fmt: skip
    listed.append({"number": 4, "user": {"login": "dependabot[bot]"}, "head": {"sha": "d1"},
                   "created_at": "2999-01-01T00:00:00Z"})  # fmt: skip
    listed.append({"number": 5, "user": {"login": "sam"}, "head": {"sha": "e1"}, "draft": True,
                   "created_at": "2999-01-01T00:00:00Z"})  # fmt: skip
    await prw().reviews(shepherd)
    assert started == [("github:acme/web#3", "Review acme/web#3", "review", True)]
    # New commits on one there before: reviewed; again on the same day: not.
    listed[0]["head"]["sha"] = "a2"
    await prw().reviews(shepherd)
    assert [s[0] for s in started] == ["github:acme/web#3", "github:acme/web#1"]
    listed[0]["head"]["sha"] = "a3"
    await prw().reviews(shepherd)
    assert len(started) == 2


async def test_reviews_started_on_their_own_stop_at_the_days_cap(harness, monkeypatch):
    harness.store.save_settings(Settings(pr_review_repos=["acme/web"]))
    runtime = await harness.connect()
    runtime.shepherd.day_credits = 0
    harness.store.set("prwatch:acme/web", "2000-01-01T00:00:00Z")
    listed = [{"number": 3, "user": {"login": "sam"}, "head": {"sha": "c1"},
               "created_at": "2999-01-01T00:00:00Z"}]  # fmt: skip

    async def logins():
        return {"me"}

    async def gh(*arguments, **_):
        return json.dumps(listed)

    async def start_worker(*arguments, **_):
        raise AssertionError("over the day's cap")

    monkeypatch.setattr(runtime.github, "logins", logins)
    monkeypatch.setattr(runtime.github, "gh", gh)
    monkeypatch.setattr(prw(), "start_worker", start_worker)
    await prw().reviews(runtime.shepherd)


# Upgrading from an earlier version's settings.


def old_settings(store, **values):
    saved = json.loads(Settings().model_dump_json(context={"stored": True}))
    for key in ("pr_replies", "pr_reviews", "pr_review_repos"):
        saved.pop(key)
    saved.update(values)
    store.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(saved),))
    store.cached = None


async def test_an_upgrade_turns_it_on_unless_the_owner_turned_it_off(tmp_path):
    harness = Harness(tmp_path / "data")
    old_settings(harness.store, proactive=False)
    runtime = await harness.connect()
    runtime.shepherd.upgrade_settings()
    assert harness.store.settings().proactive is True
    runtime.shepherd.tell_turned_on()
    notice = harness.store.messages(harness.router_id)[-1]
    assert notice["text"].startswith("Pull requests is on: Chief of Staff now fixes")
    # Once only: saved again as off by the owner, it stays off.
    harness.store.save_settings(harness.store.settings().model_copy(update={"proactive": False}))
    runtime.shepherd.upgrade_settings()
    assert harness.store.settings().proactive is False


async def test_an_upgrade_keeps_it_off_where_it_was_turned_off_after_use(tmp_path):
    harness = Harness(tmp_path / "data")
    old_settings(harness.store, proactive=False)
    runtime = await harness.connect()
    runtime.shepherd.control.ensure()  # It was on once: its tables were made then.
    runtime.shepherd.upgrade_settings()
    assert harness.store.settings().proactive is False


def test_the_settings_an_earlier_version_reads_are_all_still_saved():
    """0.1.63 and 0.1.64 forbid fields they don't know: they drop the new ones as they read
    them (Store.read_settings keeps what is valid), and find every one of theirs."""
    saved = json.loads(
        Settings(pr_replies="auto", pr_review_repos=["acme/web"]).model_dump_json(
            context={"stored": True}
        )
    )
    for key in ("proactive", "proactive_worker_prs", "proactive_my_prs", "proactive_levels",
                "proactive_budget", "step_hosts", "proactive_repos"):  # fmt: skip
        assert key in saved


async def test_what_its_own_workers_spend_counts_against_the_days_cap(harness):
    """A review it started on its own spends from the day's cap (its fix attempts count in
    their own ledger, never twice); one the owner clicked for (a follow-up) does not."""
    runtime = await harness.connect()
    store = runtime.store
    for task_id, itself in (("tauto", True), ("tclick", False)):
        store.execute(
            "INSERT INTO runs(id, task_id, session_id, status, reason, started_at) "
            "VALUES (?,?,?,?,?,?)",
            (f"r-{task_id}", task_id, "s", "done", "", "2026-12-01T00:00:00+00:00"),
        )
        store.execute(
            "INSERT INTO runs(id, task_id, session_id, status, reason, started_at) "
            "VALUES (?,?,?,?,?,?)",
            (f"rs-{task_id}", task_id, "s", "done", "shepherd:fix-ci", "2026-12-01T00:00:00+00:00"),
        )
        store.set(f"prtask:{task_id}", json.dumps({"target": "x", "itself": itself, "at": 0}))
        for run in (f"r-{task_id}", f"rs-{task_id}"):
            store.record_usage("s", "worker", "m", 7.0, 1.0, 10, 10, run_id=run)
    assert prw().spent_today(runtime.shepherd) == 7.0
    assert runtime.shepherd.budget() == 93.0
    # A week on, its mark goes.
    prw().prune(runtime.shepherd)
    assert not store.items("prtask:")
