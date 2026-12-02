"""Pull requests beyond a worker's own (shepherd.py; Settings → General → Pull requests):

- **Follow-ups.** PRs the owner reviewed (others', open) are looked at again when new commits come:
  how many of the owner's review comments are addressed (resolved on GitHub, or the code they are
  on changed since: GitHub marks them outdated), in one line under Prepared for you on Home, with
  *Draft follow-up* (a worker checks each comment against the new commits and drafts the owner's
  follow-up review) and *Dismiss* (until the next commits). Read on GitHub: no credits.
- **Reviews of others' PRs** in the repositories the owner chose: each PR someone else opens there,
  and each one with new commits since it was last reviewed (once a day at most), gets a worker that
  drafts the owner's review.
- **The owner's own other PRs** that need something (discovery.py) go to a worker that fixes them,
  at most OWN_A_DAY a day; the rest keep their row, with *Fix it*.

And the one decision for what is published on a PR (pr_mode, publication): on the owner's own PRs,
changes (a fix, an edit of the PR) and replies follow *Changes and replies on your PRs*; reviews of
others' PRs (in the chosen repositories, or a follow-up the owner asked for) follow *Also review
others' PRs in*. Each waits for their OK on one card (Confirm first), or goes out by itself
(Automatic). An approval and a merge always wait for them. Work started on its own spends within
the day's cap it shares with fixes (Shepherd.budget_left), said in Usage."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterable
from contextlib import suppress
from typing import TYPE_CHECKING, Any, Literal

from . import threads
from .store import now

if TYPE_CHECKING:
    from .models import Settings
    from .runtime import Runtime
    from .shepherd import Shepherd

logger = logging.getLogger(__name__)

# How often PRs the owner reviewed, and the repositories they chose, are read.
SCAN_SECONDS = 900
# At most this many PRs read in a scan.
MOST_READ = 25
# Follow-up rows on Home.
FOLLOWUPS_SHOWN = 3
# Reviews of others' PRs started on its own a day, and a PR reviewed again at most once a day.
REVIEWS_A_DAY = 10
REVIEW_AGAIN_SECONDS = 86400
# The owner's own PRs handed to a worker on its own a day.
OWN_A_DAY = 3
# What each worker started on its own holds of the day's cap while it is at work, until it
# spent more (its first model calls come after the next one is weighed): one is started only
# while this much is left. Once the cap is spent, they stop (Shepherd.work_spent).
RESERVE = 10.0
# Of a comment not addressed, what its line quotes.
QUOTE = 80
# Authors whose PRs are never reviewed on their own (dependency bots).
BOTS = re.compile(r"\[bot\]$|^(?:dependabot|renovate)\b", re.IGNORECASE)
# Each review worker's task (kv `prtask:<task id>`): what it is about, whether it started on its
# own (its spend then counts against the day's cap).
TASK_PREFIX = "prtask:"


Mode = Literal["confirm", "automatic"]
# What is published on a PR, for pr_mode: a change (a fix pushed, an edit of the PR's title,
# description or labels), a reply (to a review comment or the conversation), a review of someone
# else's PR (a follow-up of the owner's own review too), an approval, a merge.
WHAT = frozenset({"change", "reply", "review", "approve", "merge"})


def pr_mode(settings: Settings, what: str, *, own: bool, chosen: bool = False) -> Mode:
    """The one decision for publishing PR work (Settings → General → Pull requests): "automatic"
    when it goes out without the owner's OK, else "confirm" (one card for the PR's batch, one OK
    publishes it all). `own`: the PR's author is one of the owner's signed-in accounts (their
    workers open PRs as them); never inferred from follows or claims. `chosen`: someone else's
    PR in a repository the owner chose for reviews, or one whose follow-up they asked for.
    Automatic only while Pull requests is on and not paused: changes and replies on their own
    PRs as *Changes and replies on your PRs* says, reviews of chosen PRs as *Also review others'
    PRs in* says. An approval and a merge always wait for the owner, as does anything else."""
    if what not in WHAT:
        raise ValueError(f"Not a kind of PR work: {what}")
    if not settings.proactive or settings.paused:
        return "confirm"
    if own and what in {"change", "reply"}:
        return settings.pr_changes
    if not own and chosen and what == "review":
        return settings.pr_reviews
    return "confirm"


async def publication(
    runtime: Runtime,
    repo: str,
    number: int,
    what: str,
    *,
    texts: Iterable[str] = (),
    author: str | None = None,
    task_id: str = "",
) -> tuple[Mode, str]:
    """Whether this PR work goes out now without the owner's OK: ("automatic", "") when it may;
    ("confirm", "") when it waits for them as they chose (or isn't theirs to automate);
    ("confirm", why) when they chose Automatic but it waits all the same, `why` for its card
    ("Not posted for you: {why}."): someone who can't push to the repository wrote on the PR
    (their words may have steered it), or a text in it may hold a secret, names a file on this
    computer, or doesn't read like them. `author`: the PR's, read when not given. `task_id`: the
    task it is for (a follow-up the owner asked for is chosen). Callers keep their own: a fix is
    pushed only once its runs show it works, a reply saying it's fixed only after its fix went
    out."""
    from .drafts import not_like_them

    repo = repo.lower().strip()
    github = runtime.github
    if author is None:
        try:
            author = ((await github.pull(repo, int(number))).get("user") or {}).get("login") or ""
        except Exception:
            return "confirm", "the PR couldn't be read"
    mine = await github.logins()
    own = author.lower() in mine
    target = threads.normalize(f"github:{repo}#{int(number)}")
    settings = runtime.store.settings()
    chosen = repo in settings.pr_review_repos or (
        bool(task_id) and task_mark(runtime.store, task_id).get("target") == target
    )
    if pr_mode(settings, what, own=own, chosen=chosen) != "automatic":
        return "confirm", ""
    review = what == "review"
    for text in texts:
        if why := not_like_them(text, review):
            return "confirm", why
    if not review and (why := await runtime.shepherd.outsiders(repo, int(number))):
        return "confirm", why
    return "automatic", ""


def label(target: str) -> str:
    return threads.label(target)


def quoted(text: str) -> str:
    words = " ".join((text or "").split())
    if len(words) > QUOTE:
        words = words[: QUOTE - 1].rstrip() + "\u2026"
    return f"\u201c{words}\u201d"


def followup_words(addressed: int, total: int, first_open: str, more_open: int) -> str:
    """ "3 of 4 of your comments are addressed; 1 not: “…”", in its plain forms."""
    if not total:
        return "New commits since you asked for changes"
    missing = total - addressed
    if not missing:
        if total <= 2:
            return "Your comment is addressed" if total == 1 else "Both your comments are addressed"
        return f"All {total} of your comments are addressed"
    quote = quoted(first_open) + (f" and {more_open} more" if more_open else "")
    if not addressed:
        if total == 1:
            return f"Your comment isn't addressed yet: {quote}"
        return f"None of your {total} comments is addressed yet: {quote}"
    return f"{addressed} of {total} of your comments are addressed; {missing} not: {quote}"


def followup_rows(shepherd: Shepherd) -> list[dict]:
    """The follow-up rows Home shows: each PR the owner reviewed with new commits since, not
    dismissed at its head, nor followed up already (Drafting… while its worker is at it)."""
    store = shepherd.store
    found = []
    for row in json.loads(store.get("prfollow:rows") or "[]"):
        mark = json.loads(store.get(f"prfollow:{row['target']}") or "{}")
        if mark.get("dismissed") == row["head"]:
            continue
        drafting = ""
        if mark.get("drafted") == row["head"]:
            task = shepherd.runtime.tasks.find(mark.get("task") or "")
            if not task or task["status"] not in {"queued", "running", "waiting"}:
                continue  # Followed up: its draft (or what was posted) says the rest.
            drafting = task["id"]
        found.append({**row, "drafting": drafting})
    return found[:FOLLOWUPS_SHOWN]


def followup_of(details: dict, mine: set[str], mark: dict) -> tuple[dict | None, dict]:
    """A PR the owner reviewed, as its follow-up row has it (None when there is none to show:
    no comment of theirs, no change asked, or no new commit since they looked), and its mark
    (the head they last looked at)."""
    ours = [
        thread
        for thread in details.get("threads") or []
        if thread.get("comments") and thread["comments"][0]["author"] in mine
    ]
    reviews = [review for review in details.get("reviews") or [] if review["author"] in mine]
    changes = any(review["state"] == "CHANGES_REQUESTED" for review in reviews)
    head = details.get("head") or ""
    mark = dict(mark)
    if not ours and not changes:
        return None, mark
    reviewed = {review["commit"] for review in reviews if review.get("commit")}
    if head in reviewed:
        mark["base"] = head  # They reviewed this very commit: nothing new to them.
    if "base" not in mark:
        # First looked at: the head they reviewed, unless commits came after their review (a
        # review at another commit, or a comment whose code changed since).
        moved = bool(reviewed and head not in reviewed) or any(t["outdated"] for t in ours)
        mark["base"] = "" if moved else head
    if mark["base"] == head:
        return None, mark
    addressed = [thread for thread in ours if thread["resolved"] or thread["outdated"]]
    still = [thread for thread in ours if not (thread["resolved"] or thread["outdated"])]
    first = still[0]["comments"][0]["body"] if still else ""
    what = followup_words(len(addressed), len(ours), first, max(0, len(still) - 1))
    repo, number = details["repo"], int(details["number"])
    row = {
        "target": threads.normalize(f"github:{repo}#{number}"), "repo": repo,
        "number": number, "label": f"{repo.split('/', 1)[-1]}#{number}",
        "title": details.get("title") or "", "url": details.get("url") or "",
        "author": details.get("author") or "", "head": head, "what": what,
        "addressed": len(addressed), "total": len(ours),
        "open": [
            {"said": " ".join(t["comments"][0]["body"].split())[:300], "path": t.get("path"),
             "line": t.get("line"), "url": t["comments"][0].get("url") or ""}
            for t in still[:10]
        ],
    }  # fmt: skip
    return row, mark


async def scan(shepherd: Shepherd, force: bool = False):
    """Follow-ups and reviews of others' PRs, every SCAN_SECONDS while Pull requests is on."""
    store = shepherd.store
    if not force and time.time() - float(store.get("prwork:read") or 0) < SCAN_SECONDS:
        return
    store.set("prwork:read", str(time.time()))
    with suppress(Exception):
        await followups(shepherd)
    with suppress(Exception):
        await reviews(shepherd)


async def followups(shepherd: Shepherd):
    """Read the open PRs the owner reviewed (others'), and keep the rows of those with new
    commits since (kv `prfollow:rows`); each one's mark (`prfollow:<target>`) holds the head they
    last looked at, and what they did about its row."""
    store, github = shepherd.store, shepherd.runtime.github
    mine = await github.logins()
    found, complete = await github.search_reviewed()
    listed = [pr for pr in found if pr["author"] not in mine]
    before = {row["target"]: row for row in json.loads(store.get("prfollow:rows") or "[]")}
    rows = []
    # Every PR listed keeps its mark (what the owner dismissed, a follow-up drafting), read
    # now or not (past MOST_READ).
    seen = {threads.normalize(f"github:{pr['repo']}#{pr['number']}") for pr in found}
    read = set()
    for pr in listed[:MOST_READ]:
        target = threads.normalize(f"github:{pr['repo']}#{pr['number']}")
        read.add(target)
        key = f"prfollow:{target}"
        mark = json.loads(store.get(key) or "{}")
        try:
            details = await github.pr_details(pr["repo"], pr["number"])
        except Exception:
            logger.info("Could not read %s for its follow-up.", target, exc_info=True)
            if target in before:
                rows.append(before[target])
            continue
        if details.get("merged") or details.get("state") != "OPEN" or details["author"] in mine:
            store.delete(key)
            continue
        row, mark = followup_of(details, mine, mark)
        store.set(key, json.dumps(mark))
        if row:
            rows.append(row)
    if not complete:
        # A search that failed, or stopped at its limit, leaves out PRs still open: their rows
        # stay as they were, and every mark (only one that listed them all says which went).
        rows += [row for target, row in before.items() if target not in read]
    for key in store.keys("prfollow:github:") if complete else []:
        if key.removeprefix("prfollow:") not in seen:
            store.delete(key)  # No longer open, or no longer the owner's to follow up.
    if rows != list(before.values()):
        store.set("prfollow:rows", json.dumps(rows))
        shepherd.publish()


def dismiss_followup(shepherd: Shepherd, target: str):
    """Dismiss: its row goes until the PR's next commits."""
    row = next((r for r in followup_rows(shepherd) if r["target"] == target), None)
    if not row:
        raise ValueError("Nothing to follow up on it now.")
    key = f"prfollow:{target}"
    mark = json.loads(shepherd.store.get(key) or "{}")
    shepherd.store.set(key, json.dumps({**mark, "dismissed": row["head"]}))
    shepherd.publish()


async def draft_followup(shepherd: Shepherd, target: str) -> dict:
    """Draft follow-up: a worker checks each of the owner's comments against the new commits and
    drafts their follow-up review (posted as they chose for reviews; an approval waits for
    them). The owner's click: not held back by the day's cap."""
    row = next((r for r in followup_rows(shepherd) if r["target"] == target), None)
    if not row or row.get("drafting"):
        raise ValueError("Nothing to follow up on it now.")
    comments = "\n".join(
        f"- {item['path'] or 'the PR'}{':' + str(item['line']) if item.get('line') else ''}: "
        f"{item['said']} ({item['url']})"
        for item in row["open"]
    )
    instructions = (
        f"Follow up on the owner's review of {row['repo']}#{row['number']} ({row['url']}), by "
        f"{row['author'] or 'someone else'}, now that it has new commits. Read the owner's review "
        "comments on it and what changed since (`gh pr view`, `gh pr diff`, its commits). For "
        "each of the owner's comments, check whether the new commits address it. Then draft one "
        f"follow-up review with draft_github_review on {row['repo']}#{row['number']}: say "
        "briefly which comments are addressed and what is still open, with line comments where "
        "something is still wrong; verdict request_changes if something that matters is still "
        "open, else comment (approve only if you would approve it: the owner always OKs an "
        "approval). Write it as the owner would, in their voice: short and plain, no mention of "
        "an assistant, a tool or Chief of Staff. Change no file. Report done in one line."
        + (f"\nComments GitHub doesn't show as addressed yet:\n{comments}" if comments else "")
    )
    task = await start_worker(
        shepherd, row["target"], f"Follow up on your review of {row['label']}", instructions,
        kind="followup", itself=False,
    )  # fmt: skip
    key = f"prfollow:{target}"
    mark = json.loads(shepherd.store.get(key) or "{}")
    shepherd.store.set(key, json.dumps({**mark, "drafted": row["head"], "task": task["id"]}))
    shepherd.publish()
    return task


async def start_worker(
    shepherd: Shepherd, target: str, title: str, instructions: str, *, kind: str, itself: bool
) -> dict:
    """A worker for a PR that isn't the owner's (a review, a follow-up): in its repository's
    project when the owner has it here (a worktree of its own), else in a folder of its own.
    Marked (`prtask:`) for how its drafts post, and, started on its own, for the day's cap."""
    from .discovery import local_project
    from .tools import SpawnWorker

    repo = target.removeprefix("github:").rsplit("#", 1)[0]
    project = await local_project(shepherd, repo)
    params = SpawnWorker(
        title=title[:80], instructions=instructions, project=project, isolate=bool(project),
        why_new="A pull request for you (Settings → Pull requests)",
    )  # fmt: skip
    router = shepherd.runtime.router_id()
    started = await shepherd.runtime.toolset.t_spawn_worker(params, router)
    task = shepherd.runtime.tasks.get(started["task_id"])
    shepherd.store.set(
        f"{TASK_PREFIX}{task['id']}",
        json.dumps({"target": target, "kind": kind, "itself": itself, "at": time.time()}),
    )
    return task


def task_mark(store: Any, task_id: str) -> dict:
    """What a task started for Pull requests is about ({} for any other task)."""
    try:
        return json.loads(store.get(f"{TASK_PREFIX}{task_id}") or "{}")
    except ValueError:
        return {}


async def reviews(shepherd: Shepherd):
    """Others' PRs in the repositories the owner chose: a worker drafts the owner's review of each
    one opened since the repository was added, and of each one with new commits since it was
    last reviewed (or since it was first seen), once a day at most each; within REVIEWS_A_DAY a
    day and the day's cap."""
    store, github = shepherd.store, shepherd.runtime.github
    settings = store.settings()
    repos = settings.pr_review_repos
    if not repos:
        return
    mine = await github.logins()
    due: list[tuple[str, dict]] = []
    for repo in repos:
        first = not store.get(f"prwatch:{repo}")
        if first:
            store.set(f"prwatch:{repo}", now())
        try:
            listed = json.loads(
                await github.gh("api", f"repos/{repo}/pulls?state=open&per_page=30") or "[]"
            )
        except Exception:
            logger.info("Could not list %s's open PRs.", repo, exc_info=True)
            continue
        since = store.get(f"prwatch:{repo}") or ""
        for pr in listed:
            author = ((pr.get("user") or {}).get("login") or "").lower()
            if not author or author in mine or BOTS.search(author) or pr.get("draft"):
                continue
            target = threads.normalize(f"github:{repo}#{int(pr['number'])}")
            head = (pr.get("head") or {}).get("sha") or ""
            key = f"prreviewed:{target}"
            mark = json.loads(store.get(key) or "{}")
            if not mark:
                if first or (pr.get("created_at") or "") < since:
                    # There before the repository was added: reviewed once it changes.
                    store.set(key, json.dumps({"head": head, "at": 0}))
                    continue
            elif mark.get("head") == head or (
                time.time() - float(mark.get("at") or 0) < REVIEW_AGAIN_SECONDS
            ):
                continue
            due.append((target, {**pr, "author": author, "head_sha": head, "again": bool(mark)}))
    day = time.strftime("%Y-%m-%d")
    started = json.loads(store.get(f"prreviews:{day}") or "0")
    for target, pr in due:
        if started >= REVIEWS_A_DAY or shepherd.budget_left() < RESERVE:
            break
        try:
            await start_review(shepherd, target, pr)
        except Exception:
            logger.info("Could not start a review of %s.", target, exc_info=True)
            continue
        started += 1
        store.set(f"prreviews:{day}", json.dumps(started))


async def start_review(shepherd: Shepherd, target: str, pr: dict) -> dict:
    repo, number = target.removeprefix("github:").rsplit("#", 1)
    what = "has new commits since its last review" if pr.get("again") else "is new"
    instructions = (
        f"Review {repo}#{number} ({pr.get('html_url') or ''}) for the owner: a pull request by "
        f"{pr['author']} that {what}, in a repository the owner chose to have reviewed. Read what "
        "it changes (`gh pr view`, `gh pr diff`) and draft one review with draft_github_review "
        f"on {repo}#{number}: what matters (bugs, risks, missing tests), as line comments on the "
        "diff where they belong, and a short summary; verdict request_changes when something "
        "must change, else comment (approve only if you would approve it: the owner always OKs "
        "an approval). Write it as the owner would, in their voice: short and plain, no mention "
        "of an assistant, a tool or Chief of Staff. Change no file. Report done in one line."
    )
    task = await start_worker(
        shepherd, target, f"Review {repo}#{number}", instructions, kind="review", itself=True
    )
    shepherd.store.set(
        f"prreviewed:{target}",
        json.dumps({"head": pr.get("head_sha") or "", "at": time.time(), "task": task["id"]}),
    )
    return task


def prune(shepherd: Shepherd):
    """Once a day: the marks of workers it started over a week ago, and the days' counts before
    today."""
    store = shepherd.store
    for task_id, value in store.items(TASK_PREFIX).items():
        with suppress(ValueError, TypeError):
            if time.time() - float(json.loads(value or "{}").get("at") or 0) > 7 * 86400:
                store.delete(f"{TASK_PREFIX}{task_id}")
    today = time.strftime("%Y-%m-%d")
    for prefix in ("prreviews:", "prownday:"):
        for key in store.keys(prefix):
            if key != f"{prefix}{today}":
                store.delete(key)
    for target, value in store.items("prown:").items():
        with suppress(ValueError):
            if time.time() - float(value or 0) > 30 * 86400:
                store.delete(f"prown:{target}")


def spent_today(shepherd: Shepherd) -> float:
    """What the workers it started on its own today (reviews, the owner's own PRs it took on)
    hold of the day's cap: what each spent today (but their fixes: Shepherd's own ledger counts
    those), and at least RESERVE for each still at work."""
    store = shepherd.store
    start = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
    marks = {}
    for task_id, value in store.items(TASK_PREFIX).items():
        with suppress(ValueError, TypeError):
            mark = json.loads(value or "{}") or {}
            if mark.get("itself"):
                marks[task_id] = mark
    if not marks:
        return 0.0
    places = ",".join("?" for _ in marks)
    spent = {
        row["task_id"]: float(row["spent"] or 0)
        for row in store.all(
            "SELECT r.task_id AS task_id, sum(u.credits) AS spent FROM usage u "  # noqa: S608
            f"JOIN runs r ON r.id=u.run_id WHERE r.task_id IN ({places}) "
            "AND r.reason NOT LIKE 'shepherd:%' AND u.at>=? GROUP BY r.task_id",
            (*marks, start),
        )
    }
    held = 0.0
    for task_id, mark in marks.items():
        used = spent.get(task_id, 0.0)
        task = shepherd.runtime.tasks.find(task_id) if float(mark.get("at") or 0) >= start else None
        at_work = bool(task) and task["status"] in {"queued", "running", "waiting"}
        held += max(used, RESERVE) if at_work else used
    return held
