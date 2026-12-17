"""Pull requests beyond a worker's own (shepherd.py; Settings → General → Pull requests):

- **Follow-ups.** PRs the owner reviewed (others', open) are looked at again when new commits come:
  how many of the owner's review comments are addressed (resolved on GitHub, or the code they are
  on changed since: GitHub marks them outdated), in one line under Prepared for you on Home, with
  *Draft follow-up* (a worker checks each comment against the new commits and drafts the owner's
  follow-up review) and *Dismiss* (until the next commits). Read on GitHub: no credits.
- **Reviews of others' PRs** in the repositories the owner chose (one list since 0.1.75, which
  took in Connections → GitHub reviews): each PR where their review is requested, or with Every
  new PR also each PR someone else opens there and each one with new commits since it was last
  reviewed (once a day at most), gets a worker that drafts the owner's review. One worker for
  each PR, whichever way it is found: the one on it gets the next look (consider).
- **The owner's own other PRs** that need something (discovery.py) go to a worker that fixes them,
  at most OWN_A_DAY a day; the rest keep their row, with *Fix it*.

And the one decision for what is published on a PR (pr_mode, publication): on the owner's own PRs,
changes (a fix, an edit of the PR) and replies follow *Changes and replies on your PRs*; reviews of
others' PRs (in the chosen repositories, or a follow-up the owner asked for) follow *Review others'
PRs in*. Each waits for their OK on one card (Confirm first), or goes out by itself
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

# How often PRs the owner reviewed, and the repositories they chose, are read; and the PRs where
# their review is requested there (as GitHub reviews read them, before 0.1.75).
SCAN_SECONDS = 900
REQUESTS_SECONDS = 120
# At most this many PRs read in a scan.
MOST_READ = 25
# Follow-up rows on Home.
FOLLOWUPS_SHOWN = 3
# Reviews of others' PRs started on its own a day (review requests aside: those only spend
# within the day's cap), and a PR reviewed again at most once a day (but at a new request).
REVIEWS_A_DAY = 10
REVIEW_AGAIN_SECONDS = 86400
# A PR's ledger (ledger) is read again this long after its review (or its last read), at most
# LEDGER_READ a scan: gone once the PR is closed or merged (prune_ledger).
LEDGER_DAYS = 7
LEDGER_READ = 5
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
# What the last reads of reviews could not do, and what waits for room (for Settings).
REVIEWS_STATE = "prwork:reviews"
# The review list's repositories where a review request starts no review by itself, as in 0.1.74
# (its GitHub reviews didn't watch them: Shepherd.upgrade_reviews); Every new PR's own reviews
# run there. Until the owner changes the list, which PRs it reviews or how their reviews are
# posted (Shepherd.settings_changed): their choice then applies as Settings shows it.
UNWATCHED = "prwork:unwatched"
WHY_NEW = "A pull request for you (Settings → Pull requests)"
# A task's statuses while its worker is at it (or it waits its turn).
AT_WORK = frozenset({"queued", "running", "waiting"})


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
    PRs as *Changes and replies on your PRs* says, reviews of chosen PRs as *Review others' PRs
    in* says. An approval and a merge always wait for the owner, as does anything else."""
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
    (their words may have steered it), a text in it may hold a secret, names a file on this
    computer, or doesn't read like them, or a review started at their review request (When your
    review is requested) is of one where it isn't requested anymore. `author`: the PR's, read when
    not given. `task_id`: the task it is for (a follow-up the owner asked for is chosen). Callers
    keep their own: a fix is pushed only once its runs show it works, a reply saying it's fixed
    only after its fix went out."""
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
    mark = task_mark(runtime.store, task_id) if review and task_id else {}
    if (
        mark.get("kind") == "review"
        and mark.get("asked")
        and mark.get("target") == target
        and (why := await unrequested(github, repo, int(number)))
    ):
        return "confirm", why
    return "automatic", ""


async def unrequested(github: Any, repo: str, number: int) -> str:
    """Why a review only the owner's review request started (whichever PRs they chose) doesn't go
    out by itself now: the request was withdrawn, or couldn't be checked. "" while it holds."""
    rows, problems = await github.review_requests([repo])
    if any(int(row.get("number") or 0) == number for row in rows):
        return ""
    if problems:
        return "GitHub couldn't say whether your review is still requested"
    return "your review isn't requested on it anymore"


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
    """Follow-ups and reviews of others' PRs while Pull requests is on: review requests every
    REQUESTS_SECONDS (as GitHub reviews read them before 0.1.75), the rest every SCAN_SECONDS,
    with the cards of reviews whose PR was closed since (ended) and the ledger (prune_ledger)."""
    store = shepherd.store
    moment = time.time()
    full = force or moment - float(store.get("prwork:read") or 0) >= SCAN_SECONDS
    if not full and moment - float(store.get("prwork:requests") or 0) < REQUESTS_SECONDS:
        return
    store.set("prwork:requests", str(moment))
    if full:
        store.set("prwork:read", str(moment))
        with suppress(Exception):
            await followups(shepherd)
    with suppress(Exception):
        await reviews(shepherd, listing=full)
    if full:
        with suppress(Exception):
            await ended(shepherd)
        with suppress(Exception):
            await prune_ledger(shepherd)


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
    title = f"Follow up on your review of {row['label']}"
    async with shepherd.review_lock:
        # One PR, one worker: the one on it gets the follow-up, as a task of its own.
        if holder := review_holder(shepherd, row["target"]):
            if open_task(shepherd, holder):
                name = shepherd.runtime.display_title(shepherd.store.session(holder))
                raise ValueError(
                    f"“{name}” is still at work on {row['label']}: Draft follow-up once it reports."
                )
            task = await give_task(
                shepherd, holder, row["target"], title, instructions, kind="followup",
                itself=False,
            )  # fmt: skip
        else:
            task = await start_worker(
                shepherd, row["target"], title, instructions, kind="followup", itself=False
            )
    key = f"prfollow:{target}"
    mark = json.loads(shepherd.store.get(key) or "{}")
    shepherd.store.set(key, json.dumps({**mark, "drafted": row["head"], "task": task["id"]}))
    shepherd.publish()
    return task


async def start_worker(
    shepherd: Shepherd, target: str, title: str, instructions: str, *, kind: str, itself: bool,
    asked: bool = False,
) -> dict:  # fmt: skip
    """A worker for a PR that isn't the owner's (a review, a follow-up): in its repository's
    project when the owner has it here (a worktree of its own), else in a folder of its own.
    Marked (`prtask:`) for how its drafts post, and, started on its own, for the day's cap."""
    from .discovery import local_project
    from .tools import SpawnWorker

    repo = target.removeprefix("github:").rsplit("#", 1)[0]
    project = await local_project(shepherd, repo)
    params = SpawnWorker(
        title=title[:80], instructions=instructions, project=project, isolate=bool(project),
        why_new=WHY_NEW,
    )  # fmt: skip
    router = shepherd.runtime.router_id()
    started = await shepherd.runtime.toolset.t_spawn_worker(params, router)
    task = shepherd.runtime.tasks.get(started["task_id"])
    mark_task(shepherd, task["id"], target, kind, itself, asked)
    return task


async def give_task(
    shepherd: Shepherd, holder: str, target: str, title: str, instructions: str, *, kind: str,
    itself: bool, asked: bool = False,
) -> dict:  # fmt: skip
    """A new task on the PR for the worker on it (one PR, one worker), never a second worker
    for it (same_worker: a busy one would be forked); marked as start_worker marks its own."""
    from .tools import MessageSessionForks

    params = MessageSessionForks.model_validate({
        "session_id": holder, "text": instructions, "task": "new", "title": title[:80],
        "why_new": WHY_NEW, "same_worker": True,
    })  # fmt: skip
    said = await shepherd.runtime.toolset.t_message_session(params, shepherd.runtime.router_id())
    if not (found := re.search(r"\(task (t[0-9a-z]+)\)", str(said))):
        raise RuntimeError(f"{target} not given to its worker: {said}")
    task = shepherd.runtime.tasks.get(found.group(1))
    mark_task(shepherd, task["id"], target, kind, itself, asked)
    return task


def mark_task(
    shepherd: Shepherd, task_id: str, target: str, kind: str, itself: bool, asked: bool = False
):
    """`asked`: a review only the owner's review request started (Every new PR wouldn't have):
    one that waits for their OK once the request is withdrawn (publication)."""
    shepherd.store.set(
        f"{TASK_PREFIX}{task_id}",
        json.dumps({
            "target": target, "kind": kind, "itself": itself, "asked": asked, "at": time.time(),
        }),
    )  # fmt: skip


def task_mark(store: Any, task_id: str) -> dict:
    """What a task started for Pull requests is about ({} for any other task)."""
    try:
        return json.loads(store.get(f"{TASK_PREFIX}{task_id}") or "{}")
    except ValueError:
        return {}


async def reviews(shepherd: Shepherd, listing: bool = True):
    """Others' PRs in the repositories the owner chose (Settings → General → Pull requests), each
    to one worker (consider): those where the owner's review is requested; with Every new PR,
    also each one opened since the repository was added and each with new commits since its
    review (`listing`: their open PRs read too, every SCAN_SECONDS). Review requests first, and
    never held back by REVIEWS_A_DAY: only by the day's credits. What could not be read, and
    what waits for room, is kept for Settings (reviews_state)."""
    store, github = shepherd.store, shepherd.runtime.github
    settings = store.settings()
    repos = settings.pr_review_repos
    if not repos:
        store.delete(REVIEWS_STATE)
        return
    mine = await github.logins()
    found: dict[str, tuple[dict, str]] = {}
    # Not in a repository whose review requests 0.1.74 didn't watch (UNWATCHED): Every new PR's
    # own rule still reviews its PRs there.
    skipped = set(unwatched(store))
    if asked_in := [repo for repo in repos if repo not in skipped]:
        rows, problems = await github.review_requests(asked_in)
    else:
        rows, problems = [], []
    every = settings.pr_review_scope == "every"
    for row in rows:
        repo = ((row.get("repository") or {}).get("nameWithOwner") or "").lower()
        author = ((row.get("author") or {}).get("login") or "").lower()
        if row.get("isDraft") or not author or author in mine or BOTS.search(author):
            continue
        target = threads.normalize(f"github:{repo}#{int(row['number'])}")
        seen = row.get("updatedAt") or ""
        mark = ledger(store, target)
        if seen and mark.get("seen") == seen and mark.get("task"):
            continue  # Nothing new on it since it went to its worker.
        try:
            pull = await github.pull(repo, int(row["number"]))
        except Exception:
            logger.info("Could not read %s, whose review is requested.", target, exc_info=True)
            continue
        if pull.get("state") != "open" or pull.get("draft"):
            continue
        head = (pull.get("head") or {}).get("sha") or ""
        # Every new PR reviews it too (`listed`): then not a review only its request started.
        also = every and bool(listed_why(store, repo, pull, mark))
        found[target] = (
            {**pull, "author": author, "head_sha": head, "seen": seen, "listed": also},
            "requested",
        )
    listed: list[str] = []
    if settings.pr_review_scope == "every" and listing:
        listed = await every_new(shepherd, repos, mine, found)
    before = store.get(REVIEWS_STATE) or "{}"
    state = json.loads(before)
    waiting = {"requested": [], "listed": []}
    day = time.strftime("%Y-%m-%d")
    counted = json.loads(store.get(f"prreviews:{day}") or "0")
    async with shepherd.review_lock:
        for target, (pr, why) in sorted(found.items(), key=lambda item: item[1][1] != "requested"):
            try:
                outcome = await consider(shepherd, target, pr, why, counted)
            except Exception:
                logger.info("Could not start a review of %s.", target, exc_info=True)
                continue
            if outcome in {"cap", "credits"}:
                waiting["requested" if why == "requested" else "listed"].append(outcome)
            elif outcome == "started" and why != "requested":
                counted += 1
                store.set(f"prreviews:{day}", json.dumps(counted))
    state["requested"] = {"waiting": waiting["requested"], "problems": problems}
    if settings.pr_review_scope != "every":
        state.pop("listed", None)
    elif listing:
        state["listed"] = {"waiting": waiting["listed"], "problems": listed}
    state["signed_in"] = bool(mine)
    if json.dumps(state) != before:
        store.set(REVIEWS_STATE, json.dumps(state))
        shepherd.publish()


async def every_new(shepherd: Shepherd, repos: list[str], mine: set[str], found: dict) -> list[str]:
    """Every new PR: each one opened since the repository was added, and each with new commits
    since its review (once a day at most), into `found` (one whose review is requested is there
    already); what could not be read, said."""
    store, github = shepherd.store, shepherd.runtime.github
    problems = []
    for repo in repos:
        first = not store.get(f"prwatch:{repo}")
        if first:
            store.set(f"prwatch:{repo}", now())
        try:
            listed = json.loads(
                await github.gh("api", f"repos/{repo}/pulls?state=open&per_page=30") or "[]"
            )
        except Exception as exc:
            logger.info("Could not list %s's open PRs.", repo, exc_info=True)
            problems.append(unread(repo, exc))
            continue
        for pr in listed:
            author = ((pr.get("user") or {}).get("login") or "").lower()
            if not author or author in mine or BOTS.search(author) or pr.get("draft"):
                continue
            target = threads.normalize(f"github:{repo}#{int(pr['number'])}")
            if target in found:
                continue
            head = (pr.get("head") or {}).get("sha") or ""
            mark = ledger(store, target)
            if not (why := "" if first and not mark else listed_why(store, repo, pr, mark)):
                if not mark:
                    # There before the repository was added: reviewed once it changes.
                    mark = {"head": head, "at": 0, "checked": time.time()}
                    store.set(f"prreviewed:{target}", json.dumps(mark))
                continue
            found[target] = ({**pr, "author": author, "head_sha": head}, why)
    return problems


def listed_why(store: Any, repo: str, pr: dict, mark: dict) -> str:
    """Why Every new PR reviews this PR now (its ledger `mark`): "new", opened since its
    repository was added; "commits", new commits since its review, a day after it at least.
    "" when it doesn't."""
    head = (pr.get("head") or {}).get("sha") or ""
    if not mark:
        since = store.get(f"prwatch:{repo}") or ""
        return "new" if since and (pr.get("created_at") or "") >= since else ""
    if mark.get("head") != head and (
        time.time() - float(mark.get("at") or 0) >= REVIEW_AGAIN_SECONDS
    ):
        return "commits"
    return ""


async def ended(shepherd: Shepherd):
    """Reviews of others' PRs that wait for the owner on a card, of a PR one of its workers
    reviews (its ledger) that was closed or merged since: withdrawn (Drafts.review_ended)."""
    store, github = shepherd.store, shepherd.runtime.github
    waiting: dict[str, tuple[str, int]] = {}
    for draft in store.drafts("pending"):
        target = draft["target"] or {}
        if draft["kind"] != "github" or target.get("in_reply_to") or target.get("reply_to_comment"):
            continue
        with suppress(ValueError, TypeError):
            repo, number = str(target.get("repo") or "").lower(), int(target.get("number") or 0)
            key = threads.normalize(f"github:{repo}#{number}")
            if repo and number and ledger(store, key):
                waiting[key] = (repo, number)
    for key, (repo, number) in waiting.items():
        try:
            pull = await github.pull(repo, number)
        except Exception:
            logger.info("Could not read %s for its review's card.", key, exc_info=True)
            continue
        if pull.get("state") != "open":
            merged = bool(pull.get("merged") or pull.get("merged_at"))
            await shepherd.runtime.drafts.review_ended(repo, number, merged)


async def prune_ledger(shepherd: Shepherd):
    """The ledger of PRs reviewed (or read) over LEDGER_DAYS ago, read again, oldest first and
    LEDGER_READ at most: gone for a PR closed or merged (reopened, it is a new PR to review),
    kept for one still open (or unreadable now) for another LEDGER_DAYS."""
    store, github = shepherd.store, shepherd.runtime.github
    horizon = time.time() - LEDGER_DAYS * 86400
    async with shepherd.review_lock:
        old = []
        for target, value in store.items("prreviewed:").items():
            with suppress(ValueError, TypeError, AttributeError):
                mark = json.loads(value or "{}")
                last = max(float(mark.get("at") or 0), float(mark.get("checked") or 0))
                if last < horizon:
                    old.append((last, target, mark))
        old.sort(key=lambda item: item[:2])
        for _, target, mark in old[:LEDGER_READ]:
            repo, number = target.removeprefix("github:").rsplit("#", 1)
            try:
                state = (await github.pull(repo, int(number))).get("state")
            except Exception:
                logger.info("Could not read %s for its review ledger.", target, exc_info=True)
                state = "open"
            if state == "open":
                store.set(f"prreviewed:{target}", json.dumps({**mark, "checked": time.time()}))
            else:
                store.delete(f"prreviewed:{target}")


def unread(repo: str, exc: Exception) -> str:
    """Why a repository's PRs could not be listed, as Settings says it."""
    from .sources.github import failure_kind

    detail = " ".join(str(exc).removeprefix("GitHub request failed: ").split())[:200]
    if failure_kind(detail) in {"not_found", "permission"}:
        return (
            f"Can't read {repo} with your GitHub accounts: sign in with one that can "
            "(gh auth login)."
        )
    return f"Couldn't list {repo}'s PRs: {detail}"


def ledger(store: Any, target: str) -> dict:
    """What was done of a PR to review (kv `prreviewed:<target>`): the head its review was of
    (`head`), when (`at`), its task and worker (`task`, `session`), why (`why`: requested, new,
    commits), how GitHub's search last had it (`seen`) and when prune_ledger last read it
    (`checked`). {} for one never seen."""
    try:
        found = json.loads(store.get(f"prreviewed:{target}") or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def review_holder(shepherd: Shepherd, target: str, mark: dict | None = None) -> str:
    """The worker on another's PR, "" when none (one PR, one worker): the one its review went to,
    while it is open; else one that follows it for a task of its (a review the owner asked the
    Router for, from Slack say), which is then its worker."""
    from .roles import WORKER

    store = shepherd.store
    mark = ledger(store, target) if mark is None else mark
    session = mark.get("session") or ""
    if session and (row := store.find_session(session)) and not row["closed_at"]:
        return session
    for follower in sorted(set(store.followers(target))):
        row = store.find_session(follower)
        if (
            row
            and row["role"] == WORKER
            and not row["closed_at"]
            and shepherd.runtime.thread_task(follower, target)
        ):
            return follower
    return ""


def open_task(shepherd: Shepherd, session_id: str) -> dict | None:
    """A task of this worker's at work or waiting its turn (none: it is free for another)."""
    for task in shepherd.runtime.tasks.for_session(session_id):
        if task["status"] in AT_WORK:
            return task
    return None


async def consider(shepherd: Shepherd, target: str, pr: dict, why: str, counted: int) -> str:
    """Another's PR to review, to one worker (the caller holds shepherd.review_lock): left to the
    worker on it while it is at it ("on it": what came since reaches it on the PR it follows);
    nothing again for a head reviewed already ("reviewed"); held back by REVIEWS_A_DAY (but a
    review request: "cap") or the day's credits ("credits"); else a new task for the worker on
    it once it is free ("busy" till then), or a new worker ("started"). Its ledger says which,
    and for which head. A worker the owner had review it (the Router's) is the one on it: its
    task there counts as the review of the head it is first seen at."""
    store = shepherd.store
    key = f"prreviewed:{target}"
    mark = ledger(store, target)
    head = pr.get("head_sha") or ""
    seen = pr.get("seen") or mark.get("seen") or ""
    holder = review_holder(shepherd, target, mark)
    current = shepherd.runtime.thread_task(holder, target) if holder else None
    if current and mark.get("session") != holder:
        mark = {**mark, "session": holder, "task": current["id"], "head": head,
                "at": time.time(), "why": why}  # fmt: skip
    if mark.get("seen") != seen and mark:
        mark["seen"] = seen
    if mark:
        store.set(key, json.dumps(mark))
    if current and current["status"] in AT_WORK:
        return "on it"
    if mark.get("task") and mark.get("head") == head:
        return "reviewed"
    if why != "requested" and counted >= REVIEWS_A_DAY:
        return "cap"
    if shepherd.budget_left() < RESERVE:
        return "credits"
    if holder and open_task(shepherd, holder):
        return "busy"
    again = bool(mark.get("task")) or why == "commits"
    repo, number = target.removeprefix("github:").rsplit("#", 1)
    instructions = review_instructions(repo, number, pr, why, again)
    title = f"Review {repo}#{number}" + (" again" if again else "")
    asked = why == "requested" and not pr.get("listed")
    if holder:
        task = await give_task(
            shepherd, holder, target, title, instructions, kind="review", itself=True, asked=asked
        )
    else:
        task = await start_worker(
            shepherd, target, title, instructions, kind="review", itself=True, asked=asked
        )
    store.set(key, json.dumps({
        "head": head, "at": time.time(), "task": task["id"], "session": task["session_id"],
        "why": why, "seen": seen,
    }))  # fmt: skip
    return "started"


def review_instructions(repo: str, number: str, pr: dict, why: str, again: bool) -> str:
    what = (
        "has new commits since its last review" if again
        else "asks for the owner's review" if why == "requested"
        else "is new"
    )  # fmt: skip
    return (
        f"Review {repo}#{number} ({pr.get('html_url') or ''}) for the owner: a pull request by "
        f"{pr['author']} that {what}, in a repository the owner chose to have reviewed. Read what "
        "it changes (`gh pr view`, `gh pr diff`) and draft one review with draft_github_review "
        f"on {repo}#{number}: what matters (bugs, risks, missing tests), as line comments on the "
        "diff where they belong, and a short summary; verdict request_changes when something "
        "must change, else comment (approve only if you would approve it: the owner always OKs "
        "an approval). Write it as the owner would, in their voice: short and plain, no mention "
        "of an assistant, a tool or Chief of Staff. Change no file. Report done in one line."
    )


def reviews_state(shepherd: Shepherd) -> dict:
    """What Settings says under the review list ({} while nothing is to be said): `problem`, why
    reviews can't be looked for (GitHub signed out, a repository it can't read, a search that
    failed), and `state`, how many wait for room (`waiting`) and for what."""
    found = json.loads(shepherd.store.get(REVIEWS_STATE) or "{}")
    parts = [found.get("requested") or {}, found.get("listed") or {}]
    problems = [problem for part in parts for problem in part.get("problems") or []]
    held = [why for part in parts for why in part.get("waiting") or []]
    if problems and not found.get("signed_in", True):
        problem = "GitHub isn't signed in here: run gh auth login to have PRs reviewed."
    elif problems:
        problem = problems[0] + (f" (and {len(problems) - 1} more)" if len(problems) > 1 else "")
    else:
        problem = ""
    count = len(held)
    # Each reason with its own count: the day's credits, and the ten new-PR reviews a day.
    spent, capped = held.count("credits"), count - held.count("credits")
    parts = []
    if spent:
        parts.append(
            f"{spent} wait{'s' if spent == 1 else ''}: today's credits for Pull requests are used."
        )
    if capped:
        parts.append(
            f"{capped} wait{'s' if capped == 1 else ''} for tomorrow: today's {REVIEWS_A_DAY} "
            "reviews are done."
        )
    state = " ".join(parts)
    settings = shepherd.store.settings()
    if carried := [repo for repo in unwatched(shepherd.store) if repo in settings.pr_review_repos]:
        state = " ".join(filter(None, [state, carried_words(carried, settings.pr_review_scope)]))
    found = {"problem": problem, "waiting": count, "state": state}
    # Carried over from 0.1.74: Settings offers Review requests there too beside it.
    return {**found, "carried": carried} if carried else found if problem or count else {}


def unwatched(store: Any) -> list[str]:
    """UNWATCHED's repositories ([] once the owner changed the review choice, or for one never
    carried over from 0.1.74)."""
    try:
        found = json.loads(store.get(UNWATCHED) or "[]")
    except ValueError:
        return []
    return [repo for repo in found if isinstance(repo, str)] if isinstance(found, list) else []


def carried_words(repos: list[str], scope: str) -> str:
    """What Settings says under the list of UNWATCHED's repositories, beside its one action,
    Review requests there too (requests_too)."""
    from .shepherd import named

    said = f"As in 0.1.74, a review request in {named(repos)} starts no review by itself"
    if scope == "requested":
        return f"{said}."
    return f"{said}; Every new PR still reviews new PRs and new commits there."


def carried_note(repos: list[str], scope: str) -> str:
    """The same, for the Router's chat (once), with each thing that ends it, exactly: Review
    requests there too, a repository added or removed (Shepherd.reviews_chosen), which PRs it
    reviews; not Confirm first or Automatic."""
    if scope == "requested":
        return (
            f"{carried_words(repos, scope)} Choose Review requests there too, under the list, to "
            "have them reviewed. Adding or removing a repository, or choosing Every new PR, also "
            "ends this."
        )
    return (
        f"{carried_words(repos, scope)} Choose Review requests there too, under the list, to have "
        "them reviewed as well. Adding or removing a repository also ends this, as does choosing "
        "When your review is requested, which then reviews only the PRs where your review is "
        "requested."
    )


def requests_too(shepherd: Shepherd) -> str:
    """Review requests there too (Settings, under the list): a review request in each repository
    carried over from 0.1.74 (UNWATCHED) is reviewed from now on, as the list says. All of them:
    one sentence names them, and the list itself says which repositories are reviewed. What it
    did, in words, once ("" when nothing was carried over)."""
    from .shepherd import named

    store = shepherd.store
    repos = [repo for repo in unwatched(store) if repo in store.settings().pr_review_repos]
    store.delete(UNWATCHED)
    shepherd.publish()
    return f"Review requests in {named(repos)} are reviewed from now on." if repos else ""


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
