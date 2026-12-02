import json

from conftest import call_tool, settle
from test_round10_github import answering
from test_round10_lifecycle import app_pr, pr_view, spawn, view

from chiefofstaff import threads


async def test_pr_authorship_labels_and_submitted_reviews_are_not_task_roles(harness):
    runtime = await harness.connect()
    harness.own_pull("acme/app", 7)
    labels = [{"name": "area: parser", "color": "eeeeee"}, {"name": "Ready for review"}]
    reading = {
        "labels": labels,
        "author": {"login": "contributor"},
        "reviewRequests": [{"login": "me"}],
        "latestReviews": [
            {"author": {"login": "contributor"}, "state": "COMMENTED", "submittedAt": "2025-01-01"},
            {"author": {"login": "me"}, "state": "PENDING", "submittedAt": "2025-01-01"},
        ],
    }
    harness.gh_replies[f"pr view {app_pr(7)}"] = pr_view(**reading)
    worker, task = await spawn(runtime, harness.router_id, "Review the parser change")
    harness.store.create_draft(worker, "github", {"repo": "acme/app", "number": 7}, "LGTM")
    await call_tool(runtime, "report", worker, status="done", summary=f"Reviewed {app_pr(7)}.")
    await settle(runtime)
    [pr] = view(runtime, task["id"])["deliverables"]
    assert (pr["role"], pr["ownership"], pr["reviewed_by_me"]) == ("reviewed", "other", False)
    assert pr["labels"] == ["area: parser", "Ready for review"]

    reading["latestReviews"].append(
        {"author": {"login": "ME"}, "state": "CHANGES_REQUESTED", "submittedAt": "2025-02-01"}
    )
    harness.gh_replies[f"pr view {app_pr(7)}"] = pr_view(**reading)
    assert await runtime.task_actions.refresh_prs(task["id"])
    harness.gh_calls.clear()
    [pr] = view(runtime, task["id"])["deliverables"]
    assert pr["role"] == "reviewed" and pr["reviewed_by_me"] and pr["ownership"] == "other"
    assert not harness.gh_calls
    await call_tool(
        runtime,
        "message_session",
        harness.router_id,
        session_id=worker,
        task="new",
        why_new="test",
        title="Write release notes",
        text="Write release notes.",
    )
    notes = runtime.tasks.current(worker)
    await call_tool(runtime, "report", worker, status="done", summary=f"Notes mention {app_pr(7)}.")
    await settle(runtime)
    assert view(runtime, notes["id"])["deliverables"] == [], "a review is not every task's"


async def test_pr_artifacts_use_cached_poll_facts_not_the_opened_flag(harness):
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Fix the parser")
    actions = runtime.task_actions
    actions.record_opened(task["id"], [app_pr(7)])
    [pr] = view(runtime, task["id"])["deliverables"]
    assert (pr["role"], pr["ownership"], pr["reviewed_by_me"], pr["labels"]) == (
        "created",
        "unknown",
        False,
        [],
    )
    answering(harness)
    harness.own_pull("acme/app", 7, labels=[{"name": "needs tests"}])
    harness.gh_replies["api repos/acme/app/pulls/7/reviews"] = json.dumps(
        [
            {"user": {"login": "me"}, "state": "COMMENTED", "submitted_at": "2020-01-01T00:00:00Z"},
        ]
    )
    await runtime.github.poll_pull("github:acme/app#7", 1793600000)
    harness.gh_calls.clear()
    [pr] = view(runtime, task["id"])["deliverables"]
    assert (pr["ownership"], pr["reviewed_by_me"], pr["labels"]) == ("mine", True, ["needs tests"])
    assert not harness.gh_calls

    harness.gh_replies[f"pr view {app_pr(7)}"] = pr_view(labels=[])
    await call_tool(runtime, "report", worker, status="done", summary=f"Opened {app_pr(7)}.")
    await settle(runtime)
    [pr] = view(runtime, task["id"])["deliverables"]
    assert pr["labels"] == [] and pr["reviewed_by_me"], "removed label; still a submitted review"
    runtime.github.accounts_cache = (0, [])
    [pr] = view(runtime, task["id"])["deliverables"]
    assert pr["ownership"] == "unknown" and not pr["reviewed_by_me"]


async def test_old_receipts_with_task_ownership_or_sent_drafts_do_not_prove_authorship(harness):
    runtime = await harness.connect()
    _, task = await spawn(runtime, harness.router_id, "Port the parser")
    runtime.github.accounts_cache = (
        0,
        [{"login": "personal", "active": True}, {"login": "work", "active": False}],
    )
    harness.store.set("ghaccount:acme", "Work")
    prs = [
        {"label": "acme/app#1", "role": "modified", "own": True, "author": "contributor"},
        {"label": "acme/app#2", "role": "reviewed", "author": "WORK", "review_state": "sent"},
        {"label": "acme/app#3", "own": True},
    ]
    rows = runtime.task_actions.deliverables(task, prs, [])
    assert [(r["role"], r["ownership"], r["reviewed_by_me"]) for r in rows] == [
        ("modified", "other", False),
        ("reviewed", "mine", False),
        ("created", "unknown", False),
    ]


async def test_tickets_are_explicit_task_links_or_declared_work_not_report_mentions(harness):
    runtime = await harness.connect()
    cloud = "https://team.atlassian.net/browse/OPS-12"
    tracker = "https://tracker.example.test/tools/jira/browse"
    ticket = f"{tracker}/OPS-12"
    other = f"{tracker}/OPS-13"
    mention = f"{tracker}/OPS-14"
    wiki = "https://team.atlassian.net/wiki/spaces/OPS/pages/123/Runbook"
    worker, task = await spawn(
        runtime,
        harness.router_id,
        "Plan the release",
        instructions=f"Resolve [Flaky build]({cloud}?watch=1#comment-5). See also {mention}.",
    )
    artifacts = [
        {"url": ticket + "?view=details", "name": "Release checklist", "status": "Triage"},
        {"url": other, "name": "Release checklist", "status": "Blocked"},
        {"url": ticket + "/#comment/3", "name": "Release checklist", "status": "Ready for QA"},
        {"url": ticket + "#activity"},
        {"url": wiki, "name": "Runbook", "status": "draft"},
    ]
    await call_tool(
        runtime,
        "report",
        worker,
        status="done",
        artifacts=artifacts,
        summary=f"Created the runbook. See also {mention}, {cloud}/logs and OPS-92.",
    )
    await settle(runtime)
    rows = view(runtime, task["id"])["deliverables"]
    assert {(r["url"], r["kind"], r["title"], r["status"]) for r in rows} == {
        (cloud, "ticket", "Flaky build", ""),
        (ticket, "ticket", "Release checklist", "Ready for QA"),
        (other, "ticket", "Release checklist", "Blocked"),
        (wiki, "doc", "Runbook", "draft"),
    }
    assert len(rows) == 4 and all(
        not {"reviewed_by_me", "ownership", "labels"} & r.keys() for r in rows
    )
    assert view(runtime, task["id"])["monitoring"] == []

    await call_tool(
        runtime,
        "message_session",
        harness.router_id,
        session_id=worker,
        task="new",
        why_new="test",
        title="Write release notes",
        text="Write release notes.",
    )
    notes = runtime.tasks.current(worker)
    await call_tool(
        runtime,
        "report",
        worker,
        status="done",
        summary=f"Related: {cloud}.",
        artifacts=[{"name": "Follow-up", "url": other}],
    )
    await settle(runtime)
    [row] = view(runtime, notes["id"])["deliverables"]
    assert (row["kind"], row["url"], row["title"], row["status"]) == (
        "ticket",
        other,
        "Follow-up",
        "",
    )


def test_only_canonical_jira_issue_routes_in_instructions_count():
    issue = "http://issues.example.test/browse/OPS-7"
    local = "http://jira:8080/engineering/browse/OPS-8"
    unrelated = [
        issue + "/logs/4",
        issue + ".log",
        "https://jira.example.test/browse/not-an-issue",
        "https://wiki.atlassian.net/wiki/spaces/OPS/pages/123/browse/OPS-10",
        "https://gitlab.com/group/repo/browse/OPS-12",
        "https://logs.example.test/logs/browse/OPS-7",
        "https://example.test/redirect?next=" + issue,
        "https://user@jira.example.test/browse/OPS-7",
    ]
    assignment = "\n".join(
        [
            issue + "#comment/15",
            local,
            *unrelated,
            "`https://jira.example.test/browse/OPS-3`",
            "> https://jira.example.test/browse/OPS-4",
            "Logs: https://jira.example.test/browse/OPS-5",
        ]
    )
    assert threads.assigned_tickets(assignment) == {issue: "", local: ""}
