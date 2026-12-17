"""PR reviews in one place (0.1.75; Settings → General → Pull requests): one list of repositories,
reviews of the PRs where the owner's review is requested or of every new PR, Confirm first or
Automatic. Connections → GitHub reviews is gone and its settings are carried over; review requests
no longer go to the Router. One PR gets one worker, whichever reader finds it first.

Before, with a repository in both lists, a PR requesting the owner's review got two workers (the
Router's, from the review request, and the Shepherd's, from its scan), and with Automatic two
reviews were posted as the owner (B/rel-0174 repro). The Router is a fake session here: where a
review request reaches it, the test does what its prompt says (spawn_worker, the PR's key in
`follow`)."""

import asyncio
import json
import time

import pytest
from conftest import Harness, call_tool, settle

from chiefofstaff import prwork
from chiefofstaff.models import Settings

REPO, NUMBER, SHA, SHA2 = "acme/web", 9, "c0ffee1234567890", "beef00987654321"
TARGET = f"github:{REPO}#{NUMBER}"
URL = f"https://github.com/{REPO}/pull/{NUMBER}"
# As 0.1.74 saved them: the repository in both lists (GitHub reviews, and Also review others'
# PRs in); in GitHub reviews only; in Also review others' PRs in only.
BOTH = {"github_enabled": True, "github_repos": [REPO], "pr_review_repos": [REPO]}
REQUESTED = {"github_enabled": True, "github_repos": [REPO]}
EVERY = {"pr_review_repos": [REPO]}


def pull(number=NUMBER, sha=SHA, author="maya", **extra):
    return {
        "number": number, "state": "open", "title": "Retry the export job", "body": "",
        "user": {"login": author}, "head": {"sha": sha, "ref": f"b{number}"}, "draft": False,
        "created_at": "2999-01-01T00:00:00Z",
        "html_url": f"https://github.com/{REPO}/pull/{number}", **extra,
    }  # fmt: skip


def asked(number=NUMBER, author="maya", updated="2999-01-01T00:00:00Z", draft=False):
    """A row of `gh search prs --review-requested=@me`."""
    return {
        "number": number, "title": "Retry the export job", "isDraft": draft,
        "url": f"https://github.com/{REPO}/pull/{number}", "updatedAt": updated,
        "repository": {"nameWithOwner": REPO}, "author": {"login": author},
    }  # fmt: skip


def fake_github(harness, *, requested=(NUMBER,), pulls=None, sha=SHA, updated="2999-01-01"):
    """The harness's own GitHub (gh_replies, never the real gh): maya's acme/web#9, open, not a
    draft, opened after the repository was added, the owner's review requested on it."""
    pulls = pulls or [pull(sha=sha)]
    replies = harness.gh_replies
    replies["auth status --json hosts"] = json.dumps(
        {"hosts": {"github.com": [{"login": "me", "active": True, "state": "success"}]}}
    )
    by_number = {item["number"]: item for item in pulls}
    replies["search prs"] = json.dumps(
        [asked(n, by_number[n]["user"]["login"], updated) for n in requested]
    )
    replies[f"api repos/{REPO}/pulls?state=open"] = json.dumps(pulls)
    for item in pulls:
        number, head = item["number"], item["head"]["sha"]
        replies[f"api repos/{REPO}/pulls/{number}"] = json.dumps(item)
        # What a read of a followed PR asks (GitHubSource.poll_pull): nothing new on it.
        replies[f"api repos/{REPO}/issues/{number}/comments"] = "[]"
        replies[f"api repos/{REPO}/pulls/{number}/comments"] = "[]"
        replies[f"api repos/{REPO}/pulls/{number}/reviews"] = "[]"
        replies[f"api repos/{REPO}/commits/{head}/check-runs"] = json.dumps({"check_runs": []})
        replies[f"api repos/{REPO}/commits/{head}/status"] = json.dumps({"statuses": []})


async def world(tmp_path, **settings):
    harness = Harness(tmp_path / "data", Settings(**settings))
    runtime = await harness.connect()
    fake_github(harness)
    # The repository was chosen before maya opened her PR.
    harness.store.set(f"prwatch:{REPO}", "2000-01-01T00:00:00Z")
    raw = runtime.github.raw

    async def gh(*arguments, **options):
        await asyncio.sleep(0)  # As a real gh process: others go on meanwhile.
        return await raw(*arguments, **options)

    runtime.github.raw = gh
    return harness, runtime


def router_asked(harness) -> list[str]:
    return [
        m["text"] for m in harness.store.messages(harness.router_id)
        if "Review requested from the owner" in (m["text"] or "")
    ]  # fmt: skip


async def router_as_told(runtime, harness):
    """Where a review request reached the Router: what its prompt tells it to do with one."""
    if router_asked(harness):
        await call_tool(
            runtime, "spawn_worker", harness.router_id, title=f"Review {REPO}#{NUMBER}",
            instructions=f"Review {URL} for the owner (github:{REPO}#{NUMBER}, by maya): their "
            "review was requested. Draft it with draft_github_review.", follow=[TARGET],
        )  # fmt: skip
        await settle(runtime)


def reviewers(harness, target=TARGET) -> list[str]:
    """The workers on the PR: a review's worker follows the PR it reviews."""
    return sorted(
        session_id
        for session_id in set(harness.store.followers(target))
        if (row := harness.store.find_session(session_id)) and row["role"] == "worker"
    )


def titles(runtime, session_id) -> list[str]:
    return [task["title"] for task in runtime.tasks.for_session(session_id)]


def finish(runtime, session_id):
    """Its worker reported its review: done with it."""
    for task in runtime.tasks.for_session(session_id):
        if task["status"] in {"queued", "running", "waiting"}:
            runtime.tasks.move(task["id"], "review", reason="reported")


def last_id(harness, session_id) -> int:
    return max((m["id"] for m in harness.store.messages(session_id)), default=0)


def posted(harness) -> list[dict]:
    return [
        payload for arguments, payload in harness.gh_calls
        if payload and "event" in payload and "/reviews" in " ".join(arguments)
    ]  # fmt: skip


# One PR, one worker.


@pytest.mark.parametrize("pr_reviews", ["confirm", "automatic"])
async def test_a_requested_review_in_both_lists_gets_one_worker_and_one_review(
    tmp_path, pr_reviews
):
    """Before: the review request went to the Router, which started a worker, and the scan
    started another; with Automatic both reviews were posted as the owner."""
    harness, runtime = await world(tmp_path, **BOTH, pr_reviews=pr_reviews)
    await runtime.github.poll_once()
    await settle(runtime)
    await router_as_told(runtime, harness)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    found = reviewers(harness)
    assert len(found) == 1, found
    assert router_asked(harness) == [], "a review request is never the Router's to start"
    harness.gh_replies[f"api repos/{REPO}/pulls/{NUMBER}/reviews"] = json.dumps(
        {"html_url": f"{URL}#pullrequestreview-1"}
    )
    for number, session_id in enumerate(found, 1):
        await call_tool(
            runtime, "draft_github_review", session_id, repo=REPO, number=NUMBER,
            body=f"Review {number}: the retry loop never ends.", verdict="request_changes",
        )  # fmt: skip
    pending = harness.store.drafts("pending")
    if pr_reviews == "automatic":
        assert len(posted(harness)) == 1 and not pending
    else:
        assert len(pending) == 1 and not posted(harness)


async def test_a_requested_review_found_by_both_readers_at_once_gets_one_worker(tmp_path):
    """Before: the request poll took the PRs followed before the scan started its worker, so the
    Router got the request as well as the scan's worker."""
    harness, runtime = await world(tmp_path, **BOTH)
    await asyncio.gather(prwork.reviews(runtime.shepherd), runtime.github.poll_once())
    await settle(runtime)
    await router_as_told(runtime, harness)
    assert len(reviewers(harness)) == 1, reviewers(harness)
    assert router_asked(harness) == []


async def test_the_worker_on_a_pr_is_told_nothing_untrue_of_its_request(tmp_path):
    """Before: the worker the scan started was told 'New commits on acme/web#9 (head …); the
    owner's review is requested again.' when neither was true."""
    harness, runtime = await world(tmp_path, **BOTH)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    mark = last_id(harness, worker)
    await runtime.github.poll_once()
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    told = [m["text"] for m in harness.store.messages(worker, after=mark)]
    assert not [text for text in told if "requested again" in text or "New commits" in text], told
    assert reviewers(harness) == [worker] and len(titles(runtime, worker)) == 1


async def test_new_commits_and_a_new_request_a_day_later_go_to_the_worker_on_it(tmp_path):
    """Before: the next day's review started a second worker, and the request reached both."""
    harness, runtime = await world(tmp_path, **BOTH)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    finish(runtime, worker)
    mark = json.loads(harness.store.get(f"prreviewed:{TARGET}"))
    harness.store.set(f"prreviewed:{TARGET}", json.dumps({**mark, "at": time.time() - 86401}))
    fake_github(harness, sha=SHA2, updated="2999-01-02")
    await prwork.reviews(runtime.shepherd)
    await runtime.github.poll_once()
    await settle(runtime)
    assert reviewers(harness) == [worker]
    assert titles(runtime, worker) == [f"Review {REPO}#{NUMBER}", f"Review {REPO}#{NUMBER} again"]
    # Its new commits are reviewed once: the next round starts nothing.
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    assert len(titles(runtime, worker)) == 2


async def test_new_commits_on_every_new_pr_are_reviewed_again_by_the_same_worker(tmp_path):
    """Every new PR, no request: the commits a day later go to the worker that reviewed it."""
    harness, runtime = await world(tmp_path, **EVERY)
    fake_github(harness, requested=())
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    finish(runtime, worker)
    mark = json.loads(harness.store.get(f"prreviewed:{TARGET}"))
    harness.store.set(f"prreviewed:{TARGET}", json.dumps({**mark, "at": time.time() - 86401}))
    fake_github(harness, requested=(), sha=SHA2)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    assert reviewers(harness) == [worker]
    assert titles(runtime, worker)[-1] == f"Review {REPO}#{NUMBER} again"


async def test_the_router_is_refused_a_second_worker_on_a_pr_under_review(tmp_path):
    harness, runtime = await world(tmp_path, **BOTH)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title=f"Review {REPO}#{NUMBER}",
        instructions=f"Review {URL} for the owner.", follow=[TARGET],
    )  # fmt: skip
    said = made.text_result_for_llm
    assert said.startswith("Error: Not started") and worker in said, said
    assert "message_session" in said
    assert reviewers(harness) == [worker]


async def test_a_follow_up_the_owner_asks_for_goes_to_the_worker_on_the_pr(tmp_path):
    harness, runtime = await world(tmp_path, **BOTH)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    finish(runtime, worker)
    row = {
        "target": TARGET, "repo": REPO, "number": NUMBER, "label": "web#9", "url": URL,
        "title": "Retry the export job", "author": "maya", "head": SHA2,
        "what": "Your comment isn't addressed yet", "addressed": 0, "total": 1, "open": [],
    }  # fmt: skip
    harness.store.set("prfollow:rows", json.dumps([row]))
    await prwork.draft_followup(runtime.shepherd, TARGET)
    await settle(runtime)
    assert reviewers(harness) == [worker]
    assert titles(runtime, worker)[-1] == "Follow up on your review of web#9"


# Only when requested; Pull requests off; the day's cap and credits.


async def test_only_requested_prs_are_reviewed_and_a_new_one_is_not(tmp_path):
    """GitHub reviews alone, carried over: When your review is requested. A new PR nobody asked
    the owner about gets nothing; drafts, bots' and the owner's own PRs are left out."""
    harness, runtime = await world(tmp_path, **REQUESTED)
    pulls = [
        pull(9), pull(10), pull(11, author="dependabot[bot]"), pull(12, author="me"),
        pull(13, draft=True),
    ]  # fmt: skip
    fake_github(harness, requested=(9, 11, 12), pulls=pulls)
    harness.gh_replies["search prs"] = json.dumps([
        asked(9), asked(11, "dependabot[bot]"), asked(12, "me"), asked(13, draft=True),
    ])  # fmt: skip
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    assert router_asked(harness) == []
    assert len(reviewers(harness)) == 1
    for number in (10, 11, 12, 13):
        assert reviewers(harness, f"github:{REPO}#{number}") == [], number


async def test_with_pull_requests_off_a_requested_review_starts_nothing(tmp_path):
    """Before: the review request went to the Router with Pull requests off too."""
    harness, runtime = await world(tmp_path, **REQUESTED, proactive=False)
    await runtime.github.poll_once()
    await runtime.shepherd.tick()
    await settle(runtime)
    await router_as_told(runtime, harness)
    assert router_asked(harness) == [] and reviewers(harness) == []
    old = harness.store.settings()
    assert (old.pr_review_repos, old.pr_review_scope) == ([REPO], "requested"), "kept"
    new = old.model_copy(update={"proactive": True})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    await prwork.scan(runtime.shepherd, force=True)
    await settle(runtime)
    assert len(reviewers(harness)) == 1, "on again: a request still open is reviewed"


async def test_requested_reviews_count_toward_credits_but_not_ten_a_day(tmp_path):
    harness, runtime = await world(tmp_path, **BOTH)
    shepherd, store, day = runtime.shepherd, harness.store, time.strftime("%Y-%m-%d")
    fake_github(harness, requested=(9,), pulls=[pull(9), pull(10)])
    store.set(f"prreviews:{day}", "10")  # Ten reviews of new PRs started today.
    shepherd.day_credits = 5  # And no room left in the day's credits.
    await prwork.reviews(shepherd)
    await settle(runtime)
    assert reviewers(harness) == [] and reviewers(harness, f"github:{REPO}#10") == []
    waiting = shepherd.snapshot()["reviews"]
    assert waiting["waiting"] == 2 and "credits" in waiting["state"], waiting
    shepherd.day_credits = 100
    await prwork.reviews(shepherd)
    await settle(runtime)
    assert len(reviewers(harness)) == 1, "requested: not held back by ten a day"
    assert reviewers(harness, f"github:{REPO}#10") == [], "a new PR: held back by it"
    assert store.get(f"prreviews:{day}") == "10", "a requested review isn't counted"
    state = shepherd.snapshot()["reviews"]
    assert state["waiting"] == 1 and "today's 10 reviews" in state["state"], state


async def test_why_reviews_cant_be_looked_for_is_said(tmp_path):
    harness, runtime = await world(tmp_path, **REQUESTED)
    harness.gh_replies["search prs"] = RuntimeError("HTTP 502: Bad Gateway")
    await prwork.reviews(runtime.shepherd)
    state = runtime.shepherd.snapshot()["reviews"]
    assert state["problem"] == "Couldn't check review requests in acme: HTTP 502: Bad Gateway"
    harness.gh_replies["auth status --json hosts"] = json.dumps({"hosts": {}})
    runtime.github.accounts_cache = (float("-inf"), [])
    await prwork.reviews(runtime.shepherd)
    state = runtime.shepherd.snapshot()["reviews"]
    signed_out = "GitHub isn't signed in here: run gh auth login to have PRs reviewed."
    assert state["problem"] == signed_out


# What waits for the owner once its PR, its request or its worker is gone.


async def drafted(runtime, harness, session_id, body="The retry loop never ends.") -> dict:
    """The worker drafts its review (Confirm first: a card for the owner)."""
    await call_tool(
        runtime, "draft_github_review", session_id, repo=REPO, number=NUMBER, body=body,
        verdict="request_changes",
    )  # fmt: skip
    return harness.store.drafts("pending")[-1]


@pytest.mark.parametrize("merged", [False, True])
async def test_a_review_waiting_for_the_owner_is_withdrawn_once_its_pr_is_closed(tmp_path, merged):
    """Before: its card stayed after the PR was closed or merged, to send a review of a PR
    that is gone."""
    harness, runtime = await world(tmp_path, **REQUESTED)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    card = await drafted(runtime, harness, worker)
    fake_github(harness, requested=(), pulls=[pull(state="closed", merged=merged)])
    harness.gh_replies[f"api repos/{REPO}/pulls?state=open"] = "[]"
    await prwork.scan(runtime.shepherd, force=True)
    await settle(runtime)
    how = "merged" if merged else "closed"
    assert harness.store.drafts("pending") == []
    assert harness.store.draft(card["id"])["outcome"] == f"Withdrawn: the PR was {how}."
    assert not posted(harness)


@pytest.mark.parametrize("still_requested", [True, False])
async def test_an_automatic_review_waits_once_its_request_is_withdrawn(tmp_path, still_requested):
    """Before: a review started at the owner's review request went out as them after the request
    was withdrawn."""
    chosen = {"pr_review_repos": [REPO], "pr_review_scope": "requested"}
    harness, runtime = await world(tmp_path, **chosen, pr_reviews="automatic")
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    if not still_requested:
        harness.gh_replies["search prs"] = "[]"
    harness.gh_replies[f"api repos/{REPO}/pulls/{NUMBER}/reviews"] = json.dumps(
        {"html_url": f"{URL}#pullrequestreview-1"}
    )
    await call_tool(
        runtime, "draft_github_review", worker, repo=REPO, number=NUMBER,
        body="The retry loop never ends.", verdict="request_changes",
    )  # fmt: skip
    if still_requested:
        assert len(posted(harness)) == 1 and not harness.store.drafts("pending")
        return
    [card] = harness.store.drafts("pending")
    assert card["outcome"] == "Not posted for you: your review isn't requested on it anymore."
    assert not posted(harness)


async def test_a_pr_s_review_ledger_goes_once_it_is_closed_a_week_after_its_review(
    tmp_path, monkeypatch
):
    """Before: each PR's mark (kv prreviewed:) stayed for good. Read again a week after its
    review, oldest first and a few a scan: gone once its PR is closed, else kept another week."""
    harness, runtime = await world(tmp_path, **REQUESTED)
    monkeypatch.setattr(prwork, "LEDGER_READ", 1)
    store, day, numbers = harness.store, 86400, (9, 10, 11)
    pulls = [pull(9, state="closed"), pull(10), pull(11, state="closed")]
    fake_github(harness, requested=(), pulls=pulls)
    for number, ago in zip(numbers, (9 * day, 8 * day, 0), strict=True):
        mark = {"head": SHA, "at": time.time() - ago}
        store.set(f"prreviewed:github:{REPO}#{number}", json.dumps(mark))

    def read() -> list[int]:
        asked = {" ".join(arguments) for arguments, _ in harness.gh_calls}
        return [n for n in numbers if f"api repos/{REPO}/pulls/{n}" in asked]

    def kept() -> list[int]:
        return [n for n in numbers if store.get(f"prreviewed:github:{REPO}#{n}")]

    for reads, marks in (([9], [10, 11]), ([10], [10, 11]), ([], [10, 11])):
        harness.gh_calls.clear()
        await prwork.scan(runtime.shepherd, force=True)
        assert (read(), kept()) == (reads, marks)


async def test_the_next_worker_s_review_replaces_the_card_of_the_one_closed_before_it(tmp_path):
    """Before: once the PR's worker was closed with its review waiting, the next one's review was
    a second card for the PR, and the owner could send both."""
    harness, runtime = await world(tmp_path, **REQUESTED)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [first] = reviewers(harness)
    older = await drafted(runtime, harness, first)
    await runtime.workers.close(first, by="you")
    fake_github(harness, sha=SHA2, updated="2999-01-02")  # New commits; asked again.
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    second = prwork.ledger(harness.store, TARGET).get("session")
    assert second and second != first
    newer = await drafted(runtime, harness, second, body="It still never ends.")
    assert [draft["id"] for draft in harness.store.drafts("pending")] == [newer["id"]]
    assert harness.store.draft(older["id"])["outcome"] == "Replaced by a newer review of this PR."


# Carried over from 0.1.74 (QA B1): no review starts, or posts by itself, where 0.1.74 started
# none. Its Also review others' PRs in reviewed new PRs and new commits; a review request reached
# only GitHub reviews' repositories.

OTHER = "acme/api"


async def upgraded(tmp_path, **values):
    """Settings as 0.1.74 saved them (no pr_review_scope), carried over as 0.1.75's start does;
    maya's acme/web#9 there since before the repository was added, her request of the owner's
    review on it."""
    harness = Harness(tmp_path / "data")
    saved = json.loads(Settings().model_dump_json(context={"stored": True}))
    for key in ("pr_review_scope", "pr_review_list"):
        saved.pop(key, None)
    saved |= {"github_enabled": False, "github_repos": [], "pr_review_repos": [],
              "pr_reviews": "confirm", "proactive": True, **values}  # fmt: skip
    harness.store.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(saved),))
    harness.store.cached = None
    runtime = await harness.connect()
    runtime.shepherd.upgrade_reviews(saved)
    runtime.shepherd.tell_reviews_moved()
    runtime.shepherd.tell_reviews_moved()
    fake_github(harness, pulls=[pull(created_at="1999-01-01T00:00:00Z")])
    harness.store.set(f"prwatch:{REPO}", "2000-01-01T00:00:00Z")
    return harness, runtime


async def rounds(runtime):
    for _ in range(2):
        await runtime.github.poll_once()
        await settle(runtime)
        await prwork.scan(runtime.shepherd, force=True)
        await settle(runtime)


def told(harness, words) -> list[str]:
    return [m["text"] for m in harness.store.messages(harness.router_id) if words in m["text"]]


@pytest.mark.parametrize("marked", [True, False])
async def test_a_review_list_alone_carried_over_starts_no_review_at_a_request(tmp_path, marked):
    """QA B1: 0.1.74's Also review others' PRs in alone (GitHub reviews off), Automatic. Its PR from
    before the repository was added, head unchanged (marked as 0.1.74's first scan left it, or
    never listed), asks for the owner's review: 0.1.74 started nothing for it. Before: a worker,
    and its review posted as the owner, unsaid."""
    harness, runtime = await upgraded(
        tmp_path, pr_review_repos=[REPO], pr_reviews="automatic"
    )  # fmt: skip
    if marked:
        harness.store.set(f"prreviewed:{TARGET}", json.dumps({"head": SHA, "at": 0}))
    await rounds(runtime)
    assert reviewers(harness) == [] and not posted(harness)
    words = f"As in 0.1.74, a review request in {REPO} starts no review by itself"
    assert len(told(harness, words)) == 1, "said once in the Router's chat"
    reviews = runtime.shepherd.snapshot()["reviews"]
    assert words in reviews["state"], "and under the list"
    # Under the list, what holds, beside its one action (Review requests there too).
    assert reviews["state"].endswith("Every new PR still reviews new PRs and new commits there.")
    assert reviews["carried"] == [REPO]
    # The owner changes Pull requests' review choice: it applies as Settings shows it.
    old = harness.store.settings()
    new = old.model_copy(update={"pr_review_scope": "requested"})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    await rounds(runtime)
    assert len(reviewers(harness)) == 1
    assert words not in (runtime.shepherd.snapshot()["reviews"].get("state") or "")


async def test_a_request_where_github_reviews_watched_less_starts_no_review_after_the_upgrade(
    tmp_path,
):
    """QA B1, the subset case: GitHub reviews watched acme/web, Also review others' PRs in listed
    acme/web and acme/api (carried as Every new PR). A request in acme/web is reviewed, as 0.1.74's
    GitHub reviews did; one in acme/api, of a PR Every new PR doesn't review, starts nothing."""
    harness, runtime = await upgraded(
        tmp_path, github_enabled=True, github_repos=[REPO], pr_review_repos=[REPO, OTHER],
        pr_reviews="automatic",
    )  # fmt: skip
    other = {**pull(5, created_at="1999-01-01T00:00:00Z"), "html_url": f"{OTHER}/pull/5"}
    replies = harness.gh_replies
    replies[f"api repos/{OTHER}/pulls?state=open"] = json.dumps([other])
    replies[f"api repos/{OTHER}/pulls/5"] = json.dumps(other)
    replies["search prs"] = json.dumps(
        [asked(), {**asked(5), "repository": {"nameWithOwner": OTHER}}]
    )
    harness.store.set(f"prwatch:{OTHER}", "2000-01-01T00:00:00Z")
    await rounds(runtime)
    assert len(reviewers(harness)) == 1, "acme/web: GitHub reviews watched it"
    assert reviewers(harness, f"github:{OTHER}#5") == []
    assert len(told(harness, f"a review request in {OTHER} starts no review by itself")) == 1


@pytest.mark.parametrize("new", [False, True])
async def test_under_every_new_pr_a_review_only_a_request_started_waits_once_it_is_withdrawn(
    tmp_path, new
):
    """QA B1, related (b8327d32). Fresh 0.1.75 settings, Every new PR and Automatic: a PR that asks
    for the owner's review is reviewed (a control: requests count where the owner chose Every new
    PR). Withdrawn before its worker drafts: a review only the request started (a PR from before
    the repository was added) waits for the owner's OK; a new PR's, Every new PR's own, still posts.
    Before: both posted."""
    every = {"pr_review_repos": [REPO], "pr_review_scope": "every", "pr_reviews": "automatic"}
    harness, runtime = await world(tmp_path, **every)
    fake_github(harness, pulls=[pull(created_at=("2999" if new else "1999") + "-01-01T00:00:00Z")])
    if not new:
        harness.store.set(f"prreviewed:{TARGET}", json.dumps({"head": SHA, "at": 0}))
    await prwork.scan(runtime.shepherd, force=True)
    await settle(runtime)
    [worker] = reviewers(harness)
    harness.gh_replies["search prs"] = "[]"
    harness.gh_replies[f"api repos/{REPO}/pulls/{NUMBER}/reviews"] = json.dumps(
        {"html_url": f"{URL}#pullrequestreview-1"}
    )
    await call_tool(
        runtime, "draft_github_review", worker, repo=REPO, number=NUMBER,
        body="The retry loop never ends.", verdict="request_changes",
    )  # fmt: skip
    if new:
        assert len(posted(harness)) == 1 and not harness.store.drafts("pending")
        return
    [card] = harness.store.drafts("pending")
    assert card["outcome"] == "Not posted for you: your review isn't requested on it anymore."
    assert not posted(harness)


# The Router's spawn_worker on a PR under review, however it writes the PR (QA M4): before, the
# check read only a github.com/…/pull/N link or a github: key, and under Automatic both reviews
# posted as the owner.

SPELLED = [
    "Review acme/web#9 for the owner.",
    "Review ACME/Web#9 for the owner.",
    "Review PR 9 in acme/web for the owner.",
    "Review PR #9 of acme/web for the owner.",
    "Review pull request 9 in acme/web, for the owner.",
    "Review #9 of acme/web for the owner.",
    "Review https://www.github.com/acme/web/pull/9 for the owner.",
    "Review https://github.com/acme/web/pulls/9 for the owner.",
    "Review https://GitHub.com/Acme/Web/pull/9/files?w=1#diff-1 for the owner.",
    "Review github:Acme/Web#9 for the owner.",
]
OTHER_PRS = [
    "Review acme/web#90 for the owner.",
    "Review acme/webapp#9 for the owner.",
    "Review other/web#9 for the owner.",
    "Review PR 9 in acme/web-docs for the owner.",
    "Review https://github.com/acme/web/issues/9 for the owner.",
]


async def under_review(tmp_path):
    chosen = {"pr_review_repos": [REPO], "pr_review_scope": "requested", "pr_reviews": "automatic"}
    harness, runtime = await world(tmp_path, **chosen)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [worker] = reviewers(harness)
    return harness, runtime, worker


@pytest.mark.parametrize("words", SPELLED)
async def test_the_router_is_refused_a_second_worker_however_it_writes_the_pr(tmp_path, words):
    harness, runtime, worker = await under_review(tmp_path)
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Review the PR", instructions=words,
        why_new="the owner asked",
    )  # fmt: skip
    said = made.text_result_for_llm
    assert said.startswith("Error: Not started") and worker in said, said


@pytest.mark.parametrize("words", OTHER_PRS)
async def test_a_worker_on_another_pr_is_not_refused(tmp_path, words):
    harness, runtime, _worker = await under_review(tmp_path)
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title="Review the PR", instructions=words,
        why_new="the owner asked",
    )  # fmt: skip
    assert made.result_type == "success", made.text_result_for_llm


@pytest.mark.parametrize("follow", [True, False])
async def test_a_router_started_worker_s_review_replaces_the_closed_one_s_card(tmp_path, follow):
    """QA L4: once the PR's worker was closed with its review waiting, a worker the Router started
    on the PR (the owner asked again: allowed, nobody on it) drafted a second card for it, and
    both could be sent. Only Pull requests' own next worker replaced it."""
    harness, runtime = await world(tmp_path, **REQUESTED)
    await prwork.reviews(runtime.shepherd)
    await settle(runtime)
    [first] = reviewers(harness)
    older = await drafted(runtime, harness, first)
    await runtime.workers.close(first, by="you")
    made = await call_tool(
        runtime, "spawn_worker", harness.router_id, title=f"Review {REPO}#{NUMBER} again",
        instructions=f"Review {URL} again for the owner and draft one review.",
        why_new="the owner asked", **({"follow": [TARGET]} if follow else {}),
    )  # fmt: skip
    assert made.result_type == "success", made.text_result_for_llm
    second = json.loads(made.text_result_for_llm)["session_id"]
    newer = await drafted(runtime, harness, second, body="It still never ends.")
    assert [draft["id"] for draft in harness.store.drafts("pending")] == [newer["id"]]
    assert harness.store.draft(older["id"])["outcome"] == "Replaced by a newer review of this PR."


async def test_settings_says_how_many_wait_for_the_credits_and_how_many_for_tomorrow(tmp_path):
    """QA L5: 3 new PRs past the ten a day and 1 requested review past the day's credits. Before:
    "4 wait: today's credits for Pull requests are used."."""
    every = {"pr_review_repos": [REPO], "pr_review_scope": "every"}
    harness, runtime = await world(tmp_path, **every)
    shepherd, day = runtime.shepherd, time.strftime("%Y-%m-%d")
    fake_github(harness, requested=(9,), pulls=[pull(9), pull(10), pull(11), pull(12)])
    harness.store.set(f"prreviews:{day}", "10")
    shepherd.day_credits = 5
    await prwork.reviews(shepherd)
    await settle(runtime)
    state = shepherd.snapshot()["reviews"]
    assert state["waiting"] == 4, state
    assert state["state"] == (
        "1 waits: today's credits for Pull requests are used. 3 wait for tomorrow: today's 10 "
        "reviews are done."
    )


@pytest.mark.parametrize(
    ("repos", "kept"),
    [
        ([OTHER, REPO], True),
        ([" ACME/API ", REPO, OTHER], True),
        ([REPO], False),
        ([REPO, OTHER, "acme/docs"], False),
    ],
)
async def test_the_carried_restriction_holds_until_the_list_itself_changes(tmp_path, repos, kept):
    """QA B1-F1: the same repositories saved in another order ended what was carried over from
    0.1.74, and a request alone then started a review. Their case, repeats and spaces as the
    list writes them, too; a repository added or removed is a new choice."""
    harness, runtime = await upgraded(
        tmp_path, pr_review_repos=[REPO, OTHER], pr_reviews="automatic"
    )
    old = harness.store.settings()
    assert old.pr_review_repos == [REPO, OTHER] and harness.store.get(prwork.UNWATCHED)
    new = Settings.model_validate({**old.model_dump(), "pr_review_repos": repos})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    assert bool(harness.store.get(prwork.UNWATCHED)) is kept, new.pr_review_repos


@pytest.mark.parametrize(
    ("change", "kept"),
    [({"pr_reviews": "confirm"}, True), ({"pr_review_scope": "requested"}, False)],
)
async def test_the_carried_restriction_holds_through_a_change_of_mode(tmp_path, change, kept):
    """RC2-1: Confirm first or Automatic changed ended what was carried over from 0.1.74, and the
    note never said so. Now only Review requests there too, a repository added or removed, or a
    change of which PRs it reviews ends it."""
    harness, runtime = await upgraded(tmp_path, pr_review_repos=[REPO], pr_reviews="automatic")
    old = harness.store.settings()
    new = Settings.model_validate({**old.model_dump(), **change})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    assert bool(harness.store.get(prwork.UNWATCHED)) is kept, change


async def test_review_requests_there_too_has_them_reviewed_and_keeps_every_new_pr(tmp_path):
    """HC13-1: the one way out that adds requests without losing Every new PR's reviews. Before,
    the note sent the owner to When your review is requested, which ends those."""
    harness, runtime = await upgraded(tmp_path, pr_review_repos=[REPO], pr_reviews="automatic")
    fake_github(harness, pulls=[pull(created_at="1999-01-01T00:00:00Z"), pull(10)])
    await rounds(runtime)
    assert reviewers(harness) == [], "the old PR, only requested: nothing, as in 0.1.74"
    assert len(reviewers(harness, f"github:{REPO}#10")) == 1, "a new PR: Every new PR's own"
    said = prwork.requests_too(runtime.shepherd)
    assert said == f"Review requests in {REPO} are reviewed from now on."
    assert not harness.store.get(prwork.UNWATCHED)
    assert "carried" not in runtime.shepherd.snapshot()["reviews"]
    assert harness.store.settings().pr_review_scope == "every", "Every new PR kept"
    await rounds(runtime)
    assert len(reviewers(harness)) == 1, "its request reviewed now"
    assert prwork.requests_too(runtime.shepherd) == "", "nothing more to lift"
