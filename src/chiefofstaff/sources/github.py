"""GitHub review requests on explicitly connected repositories, through the gh CLI."""

import asyncio
import functools
import hashlib
import json
import logging
import math
import os
import re
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from .. import receipts, threads
from ..receipts import APPROVAL, listed
from ..store import Store, now
from . import SourceHost

# How long a PR closed (not merged) stays followed, from when it was closed (or, closed already
# when a session was asked to follow it, from then): to hear if it is reopened.
KEEP_CLOSED_DAYS = 14
# Reads of a followed PR that GitHub says does not exist before it is let go.
MISSING_TRIES = 3
# GitHub's own answers only (case and all): "GitHub CLI not found" (gh missing from PATH) is
# this computer's problem, not a PR that is gone.
NOT_FOUND = re.compile(
    r"HTTP 404\b|\bgh: Not Found\b|Could not resolve to a (?:Repository|PullRequest)\b"
)
FAILED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
# Check runs whose word on whether GitHub started them is kept (see GitHubSource.not_run).
NOT_RUN_KEPT = 400
# A followed PR shows as unreadable on its task after this many failed reads in a row.
SHOWN_AFTER = 3
# How often followed PRs are read (a new follow wakes the loop sooner).
POLL_SECONDS = 120
# After failed reads a PR is read again one poll later, then twice as long each time (four
# times for no access: that seldom mends by itself), at most this long apart. GitHub's rate
# limits reset within the hour too.
MAX_BACKOFF_SECONDS = 3600
# A read due this soon is made now: the next poll is minutes away.
EARLY_SECONDS = 10
# Why a read failed, as the owner is told it. A rate limit first: GitHub answers HTTP 403 for
# it too, and it says nothing of what this account may read.
KINDS = ("permission", "not_found", "rate_limited", "transient")
RATE_LIMITED = re.compile(r"rate limit|HTTP 429\b|too many requests|abuse detection", re.IGNORECASE)
PERMISSION = re.compile(
    r"HTTP 40[13]\b|Resource not accessible|SAML|single sign-on|\bSSO\b|Bad credentials|"
    r"do not have permission|must have (?:admin|push|read|write) (?:rights|access)|"
    r"no longer signed in|requires authentication",
    re.IGNORECASE,
)
# What a rate limit's answer may say of when it ends: seconds to wait, or the reset (epoch).
RETRY_AFTER = re.compile(r"retry[- ]after:?\s*(\d+)", re.IGNORECASE)
RATE_RESET = re.compile(r"x-ratelimit-reset:?\s*(\d{9,})", re.IGNORECASE)
# GitHub not answering, in a few words for the owner.
NOT_ANSWERING = (
    (re.compile(r"timed? ?out|timeout", re.IGNORECASE), "timeout"),
    (re.compile(r"HTTP (5\d\d)"), r"HTTP \1"),
    (
        re.compile(r"connection|EOF|TLS|network|unexpected end|no such host", re.IGNORECASE),
        "network error",
    ),
    (re.compile(r"temporarily|try again|unavailable", re.IGNORECASE), "unavailable"),
)
# What reading a followed PR keeps between reads (its failures, its backoff, where its news got
# to, its head and closing): of no use once nobody follows it. Its news, the tasks' results and
# what they made stay.
READ_STATE = (
    "ghfail",
    "gh404",
    "ghskip",
    "ghwhy",
    "ghnext",
    "ghread",
    "ghsince",
    "ghhead",
    "ghclosed",
    "ghkeep",
)


def failure_kind(error: str) -> str:
    """What a failed read says: "rate_limited", "not_found", "permission", or "transient"
    (GitHub not answering: a 5xx, a timeout, the network; and anything else, so that it is
    tried again, never taken for a PR that is gone or out of reach)."""
    if RATE_LIMITED.search(error):
        return "rate_limited"
    if NOT_FOUND.search(error):
        return "not_found"
    return "permission" if PERMISSION.search(error) else "transient"


def backoff(kind: str, failures: int, step: str) -> float:
    """Seconds until a followed PR that failed `failures` reads in a row is read again. One not
    found is read again at the next poll: three in a row say it is gone."""
    if kind == "not_found" and step == "pull request":
        return POLL_SECONDS
    factor = 4 if kind == "permission" else 2
    return min(MAX_BACKOFF_SECONDS, POLL_SECONDS * factor ** min(max(failures, 1) - 1, 12))


def iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


def clock(moment: float) -> str:
    """A time of day as the owner reads it ("3:05 PM"), in this computer's time zone."""
    local = datetime.fromtimestamp(moment).astimezone()
    return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def why_words(kind: str, detail: str, retry_at: str | None, moment: float) -> str:
    """Why a followed PR could not be read and when it is tried again, in one short sentence
    for the owner (`detail`: GitHub's own words; `moment`: now)."""
    if kind == "rate_limited":
        said = "GitHub rate limit"
    elif kind == "not_found":
        said = "GitHub says there is no such pull request, or no account here can see it"
    elif kind == "permission" and re.search(r"SAML|single sign-on|\bSSO\b", detail, re.IGNORECASE):
        said = "GitHub says this account must be authorized for the organization's SSO to read it"
    elif kind == "permission" and re.search(
        r"Bad credentials|no longer signed in", detail, re.IGNORECASE
    ):
        said = "GitHub no longer accepts the signed-in account (gh auth login signs in again)"
    elif kind == "permission":
        said = "GitHub says this account cannot read it (permission)"
    elif "GitHub CLI not found" in detail:
        said = "The GitHub CLI (gh) is not installed here"
    else:
        cause = next(
            (
                found.expand(words)
                for pattern, words in NOT_ANSWERING
                if (found := pattern.search(detail))
            ),
            "",
        )
        said = (
            f"GitHub did not answer ({cause})" if cause else "Reading it failed (unexpected error)"
        )
    if not retry_at:
        return said
    at = datetime.fromisoformat(retry_at).timestamp()
    if kind == "rate_limited":
        return f"{said}; retrying at {clock(at)}"
    minutes = math.ceil((at - moment) / 60)
    return f"{said}; retrying now" if minutes <= 0 else f"{said}; retrying in {minutes} min"


# What Chief of Staff posted for the owner ended with before 0.1.43, unseen on GitHub but there
# when it is edited or quoted: text that has it is still known as drafted, not the owner's own
# words. What it posts now is known by its id (GitHubSource.posted), else by its words on that PR
# (posted_key): by this install only. What another install posts on the same account (the
# owner's other computer) is taken for the owner's own writing: they approved it before it went.
POSTED_MARK = "<!-- chief-of-staff -->"


def posted_key(label: str, text: str) -> str:
    """A text Chief of Staff posts on a PR ("owner/repo#n"), by its words (spacing aside): known
    as its own also when GitHub's answer, with the id, was lost (a send cut off, comments that
    could not be listed). Not a text another PR got: "LGTM" posted once is no proof elsewhere."""
    words = " ".join(unmarked(text).split())
    found = hashlib.sha256(f"{label.lower()}\n{words}".encode()).hexdigest()[:32]
    return f"github:text:{found}"


def posted_text(store: Store, label: str, text: str) -> bool:
    """Whether Chief of Staff posted this text on that PR (or tried to: a send whose answer was
    lost may have gone out), or it carries the mark it once left."""
    if POSTED_MARK in (text or ""):
        return True
    found = "SELECT id FROM triggers WHERE key=? AND source='github-sent-text'"
    return bool(text.strip()) and bool(store.one(found, (posted_key(label, text),)))


# `git commit` output: "[branch abc1234] message".
COMMITTED = re.compile(r"\[[^\]\n]*? ([0-9a-f]{7,40})\]")


def worker_commits(store: Store) -> set[str]:
    """Commits Chief of Staff's workers made (their `git commit` output names them)."""
    found = set()
    for row in store.all(
        "SELECT output FROM commands WHERE kind='commit' AND exit_code=0 AND output!=''"
    ):
        found.update(COMMITTED.findall(row["output"]))
    return found


# A reflog entry of a commit made in that checkout ("commit: …", "commit (amend): …", a
# cherry-pick, a rebase's picks and the commit it goes on with after a conflict, `git pull
# --rebase`'s too, whatever its options: "pull -q --rebase origin main (pick): …", a merge
# commit), not one a fetch, pull, reset or checkout brought in. Not a rebase's "(finish)": it
# names the new head, someone else's commit when the rebase only fast-forwarded.
MADE_HERE = re.compile(
    r"^(?:commit|cherry-pick|revert|am)\b"
    r"|^(?:pull\b[^:(]*|rebase(?: -i)?) \((?:pick|reword|edit|squash|fixup|continue)\)"
    r"|^(?:merge|pull)\b.*: Merge made by"
)


def worker_folders(store: Store) -> list[str]:
    """The git repositories Chief of Staff's workers worked in, one folder each: their
    worktrees' (a closed worker's worktree may be gone; its branch's log is in the
    repository), the project folders they shared with the owner, and those cloned into their
    own folder."""
    folders = []
    workspaces = store.items("workspace:")
    for row in store.all("SELECT id, repos, cwd FROM sessions WHERE role='worker'"):
        for checkout in json.loads(row["repos"] or "[]"):
            folders += [checkout.get("repo") or "", checkout.get("path") or ""]
        for own in dict.fromkeys(filter(None, [row["cwd"], workspaces.get(row["id"])])):
            folders.append(own)
            with suppress(OSError):
                folders += [entry.path for entry in os.scandir(own) if entry.is_dir()]
    repositories: dict[str, str] = {}
    for folder in dict.fromkeys(filter(None, folders)):
        marker = Path(folder) / ".git"
        # os.path's checks answer False for a folder that cannot be read; Path's raise.
        if os.path.isdir(marker):  # noqa: PTH112
            repositories.setdefault(os.path.realpath(marker), folder)
        elif os.path.isfile(marker):  # noqa: PTH113
            # A worktree: "gitdir: <repository>/.git/worktrees/<x>".
            with suppress(OSError):
                linked = marker.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
                common = str(Path(os.path.realpath(Path(folder) / linked)).parent.parent)
                repositories.setdefault(common, folder)
    return list(repositories.values())


async def made_locally(folders: list[str], shas: list[str]) -> set[str]:
    """Of these commits, those made in one of these folders (their reflogs say so)."""
    from ..workspaces import git

    wanted, found = set(shas), set()
    for folder in folders:
        try:
            # Every branch's log, and each worktree's HEAD's.
            log = await git("-C", folder, "reflog", "show", "--all", "--format=%H %gs", limit=20)
        except ValueError:
            continue
        for line in log.splitlines():
            sha, _, subject = line.partition(" ")
            if sha in wanted and MADE_HERE.search(subject):
                found.add(sha)
        if found == wanted:
            break
    return found


def unmarked(text: str | None) -> str:
    """What was posted, without the mark it once carried: to compare with the draft."""
    return (text or "").replace(POSTED_MARK, "").strip()


def github_time(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def body(item: dict) -> str:
    return " ".join(unmarked(item.get("body")).split())[:1500] or "(no text)"


logger = logging.getLogger(__name__)


def end(process: asyncio.subprocess.Process):
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()


async def gh(
    *arguments: str,
    payload: dict | None = None,
    token: str = "",
    running: set[asyncio.subprocess.Process] | None = None,
) -> str:
    """`token`: act as that signed-in account instead of gh's active one. `running`: where the
    call's process is, while it runs (GitHubSource.stop ends what is left of them)."""
    executable = shutil.which("gh")
    if not executable:
        raise RuntimeError(
            "GitHub CLI not found. Install gh and sign in before connecting reviews."
        )
    env = {key: value for key, value in os.environ.items() if not key.startswith("CHIEFOFSTAFF_")}
    env.update(GH_PROMPT_DISABLED="1", GH_PAGER="cat", NO_COLOR="1")
    if token:
        env["GH_TOKEN"] = token
    process = await asyncio.create_subprocess_exec(
        executable,
        *arguments,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    if running is not None:
        running.add(process)
    try:
        async with asyncio.timeout(30):
            stdout, stderr = await process.communicate(
                json.dumps(payload).encode() if payload is not None else None
            )
    except TimeoutError as exc:
        end(process)
        await process.wait()
        raise RuntimeError("GitHub request timed out.") from exc
    except BaseException:
        # Cut short (Chief of Staff stops): the request ends with it, never left running to
        # finish later (R3: a share's POST that made its gist after the next start had looked).
        end(process)
        raise
    finally:
        if running is not None:
            running.discard(process)
    if process.returncode:
        raise GitHubError(
            "GitHub request failed: " + stderr.decode(errors="replace")[:1500],
            stdout.decode(errors="replace")[:20000],
        )
    return stdout.decode(errors="replace")


class GitHubError(RuntimeError):
    """gh failed: its words, and what GitHub answered (`body`: an API call's JSON, if any; gh
    prints it on its output, its error says only "HTTP 409")."""

    def __init__(self, message: str, body: str = ""):
        super().__init__(message)
        self.body = body


def answered(exc: BaseException) -> dict:
    """What GitHub answered to a failed API call (its JSON object), or {}."""
    try:
        found = json.loads(getattr(exc, "body", "") or "null")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


# What gh says when the account it used cannot see a repository (another may).
ACCESS_ERRORS = re.compile(
    r"HTTP 40[34]|Could not resolve to a Repository|SAML|do not have permission|"
    r"cannot be searched",
    re.IGNORECASE,
)
# How long a signed-in account's token is reused before gh is asked for it again.
TOKEN_SECONDS = 300
# A 403 that says nothing about this account's access: another account must not take over.
TRANSIENT = re.compile(r"rate limit|abuse detection|try again later", re.IGNORECASE)


# A review's verdict, as GitHub's review event.
REVIEW_EVENTS = {"approve": "APPROVE", "request_changes": "REQUEST_CHANGES", "comment": "COMMENT"}

# Why GitHub refused a merge (gh prints GraphQL's words), as the owner reads it.
HEAD_MOVED = re.compile(r"Head branch was modified|expected head (?:sha|oid)", re.IGNORECASE)
MERGE_REFUSALS = (
    (re.compile(r"Base branch was modified", re.IGNORECASE), "Its base branch moved: try again."),
    (
        re.compile(r"not mergeable|merge conflict", re.IGNORECASE),
        "GitHub cannot merge it as it is (a conflict, or a check or review it requires): see "
        "the PR.",
    ),
    (
        re.compile(r"required status check|status checks? .*(?:expected|pending)", re.IGNORECASE),
        "A check GitHub requires has not passed yet.",
    ),
    (
        re.compile(r"approving review|review is required", re.IGNORECASE),
        "GitHub requires an approving review first.",
    ),
)


# A PR in one of GitHub's stacks merges only through GitHub's asynchronous merge: gh's merge
# (GraphQL's mergePullRequest) and the REST merge refuse it. That merge runs in the background,
# and merges (or queues) the open PRs below it in its stack with it.
STACKED = re.compile(r"part of a stack|merging stacked PRs", re.IGNORECASE)
# GitHub's answer for rulesets on a private repository whose plan has none (GitHub Free).
NO_RULESETS = re.compile(r"Upgrade to GitHub Pro or make this repository public", re.IGNORECASE)
MERGE_REQUEST = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
STACK_STATE = re.compile(r"Invalid stack state:\s*(.*)", re.IGNORECASE | re.DOTALL)
# How long the owner's click waits for a stack's merge (then it is followed in the background),
# and how long it is followed at most, in seconds; the pauses between its reads.
MERGE_WAIT = 12.0
MERGE_FOLLOW = 600.0
MERGE_PAUSES = (1.0, 2.0, 3.0, 5.0, 8.0, 13.0, 15.0)
# What gh's merge flag does, in words.
MERGED_WORDS = {
    "--squash": "squashed and merged",
    "--merge": "merged",
    "--rebase": "rebased and merged",
}
# A stacked PR whose stack merge can't be used (a GitHub without it, its stack unreadable).
STACK_UNAVAILABLE = (
    "It is in a stack on GitHub, and GitHub's merge for stacks couldn't be used from here "
    "({why}): merge it on GitHub, from the PR's page."
)


class StackBelow(ValueError):  # noqa: N818 (not an error: the owner's word first)
    """Merging a PR merges the open PRs below it in its stack too: said first. `below`: them,
    bottom first, as they are now ({number, head, title})."""

    def __init__(self, label: str, below: list[dict]):
        self.below = below
        numbers = [f"#{pr['number']}" for pr in below]
        those = "it" if len(below) == 1 else "them"
        super().__init__(
            f"Not merged yet: {label} is in a stack above {listed(numbers, 5)}, and GitHub merges "
            f"a stack from the bottom, so merging it merges {those} too. Merge all "
            f"{len(below) + 1} from here, or merge {numbers[0]} first."
        )


class MergePending(Exception):  # noqa: N818 (a state, not an error: GitHub is at it)
    """GitHub merges it in the background (a stack's merge): `follow()` follows it to its end,
    its words then (None if it is still at it after MERGE_FOLLOW)."""

    def __init__(self, follow: Callable[[], Awaitable[str | None]]):
        super().__init__("GitHub is merging it in the background.")
        self.follow = follow


def merge_refusal(error: str) -> tuple[str, bool]:
    """Why a merge failed, in words, and whether it is that new commits came (the head the
    card shows is not the PR's any more)."""
    if HEAD_MOVED.search(error):
        return "New commits were pushed since: check them, then merge.", True
    if found := STACK_STATE.search(error):
        said = " ".join(found.group(1).split())[:200]
        return (
            f"Its stack on GitHub can't merge as it is ({said}): fix it there, then merge.",
            False,
        )
    for pattern, reason in MERGE_REFUSALS:
        if pattern.search(error):
            return reason, False
    plain = re.sub(
        r"^(?:GitHub request failed:\s*)?(?:GraphQL:\s*)?|\s*\(mergePullRequest\)", "", error
    )
    return " ".join(plain.split())[:300] or "GitHub refused.", False


def stack_words(label: str, result: dict, below: list[dict], method: str) -> str:
    """What became of a stacked PR's merge, in words (a failure raised, GitHub's reason in it)."""
    status = result.get("status")
    message = " ".join(str((result.get("details") or {}).get("message") or "").split())
    numbers = [f"#{pr['number']}" for pr in below]
    where = f" with {listed(numbers, 5)} below it in its stack" if below else ""
    if status == "merged":
        return f"{label} {MERGED_WORDS.get(method, 'merged')}{where} (GitHub's stack merge)."
    if status == "enqueued":
        return (
            f"{label}{where} is in its merge queue: GitHub merges it once the queue's checks pass."
        )
    raise RuntimeError(f"GitHub didn't merge it: {message[:300] or 'it gave no reason'}")


class NoAccess:
    """Whether a gh failure means this account cannot see the repository (another may)."""

    @staticmethod
    def search(text: str) -> bool:
        return bool(ACCESS_ERRORS.search(text)) and not TRANSIENT.search(text)


NO_ACCESS = NoAccess()
REPOSITORY_ARGUMENT = re.compile(
    r"^(?:repos/|--repo=?|https://github\.com/)([A-Za-z0-9_.-]+)/[A-Za-z0-9_.-]+"
)


def owner_of(arguments: tuple[str, ...]) -> str:
    """The repository owner a gh command is about ("" when none)."""
    for index, argument in enumerate(arguments):
        if argument == "--repo" and index + 1 < len(arguments):
            argument = "--repo=" + arguments[index + 1]
        if found := REPOSITORY_ARGUMENT.match(argument):
            return found.group(1).lower()
    return ""


def diff_lines(files: list[dict]) -> dict[str, dict[str, set[int]] | None]:
    """The lines of each changed file a review comment can be on, by side; None when GitHub
    gives no patch (a binary or very large file) to check against."""
    lines: dict[str, dict[str, set[int]] | None] = {}
    for changed in files:
        patch = changed.get("patch")
        if patch is None:
            # A binary file has no lines to comment on; a very large one is not checked.
            binary = not (changed.get("additions") or changed.get("deletions"))
            lines[changed["filename"]] = {"LEFT": set(), "RIGHT": set()} if binary else None
            continue
        sides: dict[str, set[int]] = {"LEFT": set(), "RIGHT": set()}
        old = new = 0
        for row in patch.split("\n"):
            if hunk := re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", row):
                old, new = int(hunk.group(1)), int(hunk.group(2))
            elif row.startswith("+"):
                sides["RIGHT"].add(new)
                new += 1
            elif row.startswith("-"):
                sides["LEFT"].add(old)
                old += 1
            elif not row.startswith("\\"):  # "\ No newline at end of file"
                sides["LEFT"].add(old)
                sides["RIGHT"].add(new)
                old += 1
                new += 1
        lines[changed["filename"]] = sides
    return lines


def snippet(files: list[dict], path: str, line: int, side: str = "RIGHT", around: int = 3) -> str:
    """The diff lines around a comment's line (as the PR shows them), for the owner to see what
    it is about; "" when GitHub gives no patch for the file."""
    changed = next((f for f in files if f.get("filename") == path), None)
    patch = (changed or {}).get("patch")
    if not patch:
        return ""
    rows: list[tuple[int | None, int | None, str]] = []
    old = new = 0
    for row in patch.split("\n"):
        if hunk := re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", row):
            old, new = int(hunk.group(1)), int(hunk.group(2))
            rows.append((None, None, "…"))
        elif row.startswith("+"):
            rows.append((None, new, row))
            new += 1
        elif row.startswith("-"):
            rows.append((old, None, row))
            old += 1
        elif not row.startswith("\\"):
            rows.append((old, new, row))
            old += 1
            new += 1
    key = 0 if side == "LEFT" else 1
    found = next((i for i, row in enumerate(rows) if row[key] == line), None)
    if found is None:
        return ""
    picked = [row[2] for row in rows[max(0, found - around) : found + 1] if row[2] != "…"]
    return "\n".join(text[:200] for text in picked)


def same_text(posted: str, drafted: str) -> bool:
    """Whether a posted text is a drafted one, copied and perhaps edited a little."""
    from difflib import SequenceMatcher

    def plain(text: str) -> str:
        return " ".join(re.sub(r"[^\w\s@]", " ", text).casefold().split())

    posted, drafted = plain(posted), plain(drafted)
    if not posted or not drafted:
        return False
    if min(len(posted), len(drafted)) < 40:
        return posted == drafted  # "LGTM" is no copy of "LGTM!" by itself.
    shorter, longer = sorted((posted, drafted), key=len)
    if shorter in longer and len(shorter) >= 0.6 * len(longer):
        return True
    return SequenceMatcher(None, posted, drafted, autojunk=False).ratio() >= 0.8


# GitHub's clock and this computer's may differ: what was sent is looked for from this long
# before it was sent.
CLOCK_SLACK = 60


class UnsureError(Exception):
    """More than one item on GitHub could be what was sent: which one, if any, is not known."""


def sent_as(item: dict, text: str, accounts: set[str], since: str) -> bool:
    """Whether a comment or review on GitHub may be what was sent: posted by one of `accounts`,
    at `since` or after (ISO: when it was sent; CLOCK_SLACK earlier), with exactly that text
    (the mark it once carried aside). One whose author or time can't be read is not."""
    if ((item.get("user") or {}).get("login") or "").lower() not in accounts:
        return False
    if since and not posted_since(item, since):
        return False
    return unmarked(item.get("body")).replace("\r\n", "\n") == text.strip().replace("\r\n", "\n")


def posted_since(item: dict, since: str) -> bool:
    """Whether a comment or review was posted at `since` (ISO) or after, CLOCK_SLACK earlier."""
    try:
        when = datetime.fromisoformat(item.get("created_at") or item.get("submitted_at") or "")
        start = datetime.fromisoformat(since)
    except ValueError:
        return False
    start = start if start.tzinfo else start.replace(tzinfo=UTC)
    when = when if when.tzinfo else when.replace(tzinfo=UTC)
    return when.timestamp() >= start.timestamp() - CLOCK_SLACK


def the_one(found: list[dict], what: str, published: str) -> str:
    """The URL of the one item found that is what was sent, "" for none; UnsureError for more."""
    if len(found) > 1:
        raise UnsureError(
            f"{len(found)} {what} with its text are there, posted as you since it was sent"
        )
    return (found[0].get("html_url") or published) if found else ""


def pages(text: str) -> list:
    """The items of a paginated gh api answer: one array, or (older gh) one array per page
    printed back to back."""
    decoder, items, at = json.JSONDecoder(), [], 0
    text = text.strip()
    while at < len(text):
        page, at = decoder.raw_decode(text, at)
        items += page if isinstance(page, list) else [page]
        while at < len(text) and text[at].isspace():
            at += 1
    return items


SUBMITTED_REVIEW = {"APPROVED", "COMMENTED", "CHANGES_REQUESTED", "DISMISSED"}


# A repository's visibility, its branches, when it was created and whose it is, as the floor
# reads a worker's write (repo_facts).
REPO_FACTS_BRANCHES = 20
REPO_FACTS = (
    "query RepoFacts($owner: String!, $name: String!) { repository(owner: $owner, name: $name) "
    "{ isPrivate createdAt owner { login } "
    f'refs(refPrefix: "refs/heads/", first: {REPO_FACTS_BRANCHES}) {{ totalCount '
    "nodes { name } } } }"
)


class GitHubSource:
    name = "github"

    def __init__(self, store: Store, host: SourceHost, *, gh_command=gh):
        self.store = store
        self.host = host
        # gh's calls under way (the real gh's): ended by stop, as Chief of Staff stops.
        self.running: set[asyncio.subprocess.Process] = set()
        self.raw: Callable[..., Awaitable[str]] = (
            functools.partial(gh, running=self.running) if gh_command is gh else gh_command
        )
        # Every call goes through the account that can see the repository it is about.
        self.gh = self.routed
        # Never read yet (not 0: the monotonic clock starts at boot, so 0 can be "just now").
        self.accounts_cache: tuple[float, list[dict]] = (float("-inf"), [])
        self.tokens: dict[str, tuple[float, str]] = {}
        self.changed = asyncio.Event()
        self.job: asyncio.Task | None = None
        self.status = {"enabled": False, "connected": False, "error": "", "last_checked": None}
        # What a followed PR's poll is reading now: when it fails, what could not be read.
        self.reading: dict[str, str] = {}
        # One read of a PR at a time (the poll's, or one the owner asked for now).
        self.locks: dict[str, asyncio.Lock] = {}
        self.clock = time.time

    async def start(self):
        self.job = asyncio.create_task(self.loop())

    async def stop(self):
        if self.job:
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)
        # A call still under way (a share's POST, say) ends with Chief of Staff.
        for process in list(self.running):
            end(process)

    def wake(self):
        self.changed.set()

    async def loop(self):
        while True:
            self.changed.clear()
            try:
                await self.poll_once()
            except Exception as exc:
                if self.status["error"] != str(exc):
                    logger.warning("GitHub watcher failed: %s", exc)
                self.status.update(connected=False, error=str(exc)[:500])
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout=POLL_SECONDS)

    async def signed_in(self, fresh: bool = False) -> list[dict]:
        """The github.com accounts signed in to gh ({login, active})."""
        cached_at, accounts = self.accounts_cache
        if not fresh and time.monotonic() - cached_at < 600:
            return accounts
        try:
            status = json.loads(await self.raw("auth", "status", "--json", "hosts"))
        except Exception:
            return accounts  # An older gh, or none signed in: nothing else to try.
        accounts = [
            {"login": account["login"], "active": bool(account.get("active"))}
            for account in status.get("hosts", {}).get("github.com", [])
            if account.get("state") == "success" and account.get("login")
        ]
        self.accounts_cache = (time.monotonic(), accounts)
        return accounts

    async def accounts(self) -> list[str]:
        """The other signed-in accounts, tried when gh's active one cannot see a repository.
        Read afresh: the owner may just have signed in with the one that can."""
        return [
            account["login"]
            for account in await self.signed_in(fresh=True)
            if not account["active"]
        ]

    async def acting_login(self, repo: str) -> str:
        """The account that reaches this repository (lowercase): the one remembered for its
        owner, else gh's active one. What it publishes there is published as it."""
        if remembered := self.store.get(f"ghaccount:{repo.split('/')[0].lower()}"):
            return remembered.lower()
        active = [a["login"] for a in await self.signed_in() if a["active"]]
        return active[0].lower() if active else ""

    async def logins(self) -> set[str]:
        """The owner's GitHub logins (lowercase)."""
        return {account["login"].lower() for account in await self.signed_in()}

    def observe_artifact(self, label: str, pull: dict, reviews: list[dict]) -> int:
        """Only the artifact facts from an existing gh PR/REST read, shared by its tasks. A
        later limited latestReviews page need not repeat every historically submitted review."""
        key = f"prartifact:{label.lower()}"
        old = json.loads(self.store.get(key) or "{}")
        facts = dict(old)
        if author := ((pull.get("author") or pull.get("user") or {}).get("login") or "").lower():
            facts["author"] = author
        if isinstance(labels := pull.get("labels"), list):
            names = (item.get("name") for item in labels if isinstance(item, dict))
            facts["labels"] = list(
                dict.fromkeys(name for name in names if isinstance(name, str) and name)
            )
        reviewers = set(old.get("reviewers") or [])
        for review in reviews:
            login = (review.get("author") or review.get("user") or {}).get("login")
            if (
                login
                and (review.get("submittedAt") or review.get("submitted_at"))
                and (review.get("state") in SUBMITTED_REVIEW)
            ):
                reviewers.add(login.lower())
        if reviewers:
            facts["reviewers"] = sorted(reviewers)
        if facts != old:
            facts["revision"] = old.get("revision", 0) + 1
            self.store.set(key, json.dumps(facts))
        return facts.get("revision", 0)

    def artifact_fields(self, label: str, author: str = "") -> dict:
        """Account facts, never inferred from the task's role. Reads only local observations."""
        facts = json.loads(self.store.get(f"prartifact:{label.lower()}") or "{}")
        accounts = self.accounts_cache[1]
        mine = {a["login"].lower() for a in accounts if a["active"]}
        # Another signed-in account may be a bot/teammate; count the one actually bound to
        # this repo as well, but not a remembered account that has since signed out.
        if others := {a["login"].lower() for a in accounts if not a["active"]}:
            routed = self.store.get(f"ghaccount:{label.split('/')[0].lower()}")
            mine |= others & {(routed or "").lower()}
        author = (facts.get("author") or author or "").lower()
        return {
            "ownership": ("mine" if author in mine else "other") if mine and author else "unknown",
            "reviewed_by_me": not mine.isdisjoint(facts.get("reviewers") or []),
            "labels": facts.get("labels") or [],
        }

    async def routed(self, *arguments: str, payload: dict | None = None) -> str:
        """gh as the account that can see the repository: the one remembered for its owner,
        else gh's active one, else another signed in (a company account, say)."""
        owner = owner_of(arguments)
        if not owner:
            return await self.raw(*arguments, payload=payload)
        remembered = self.store.get(f"ghaccount:{owner}") or ""
        failure: RuntimeError | None = None
        tried: set[str] = set()
        for login in [remembered, ""]:
            if login in tried:
                continue
            tried.add(login)
            try:
                return await self.as_account(owner, login, remembered, arguments, payload)
            except RuntimeError as exc:
                if not NO_ACCESS.search(str(exc)):
                    raise
                failure = failure or exc
        for login in await self.accounts():
            if login in tried:
                continue
            try:
                return await self.as_account(owner, login, remembered, arguments, payload)
            except RuntimeError as exc:
                if not NO_ACCESS.search(str(exc)):
                    raise
        # The first attempt above always runs, so `failure` is set by now.
        raise failure or RuntimeError("No GitHub account could be tried.")

    async def as_account(self, owner, login, remembered, arguments, payload) -> str:
        """One attempt as `login` ("": gh's active account); a 403/404 means try another, and
        the first that answers is remembered for the owner. A failed attempt wrote nothing, so
        trying again as another account cannot post twice."""
        token = ""
        if login:
            try:
                token = await self.token(login)
            except RuntimeError as exc:
                raise RuntimeError(f"HTTP 403: {login} is no longer signed in to gh") from exc
        extra = {"token": token} if token else {}
        try:
            reply = await self.raw(*arguments, payload=payload, **extra)
        except RuntimeError:
            if login:
                # Revoked, rotated or signed out since: gh is asked for it again next time.
                self.tokens.pop(login, None)
            raise
        if login != remembered:
            if login:
                self.store.set(f"ghaccount:{owner}", login)
            else:
                self.store.delete(f"ghaccount:{owner}")
        return reply

    async def token_for(self, repo: str) -> str:
        """The token of the account that can see this repository, for a command that runs gh
        itself (a clone); "" for gh's active account."""
        try:
            await self.gh("api", f"repos/{repo}", "--jq", ".full_name")
        except RuntimeError:
            return ""
        login = self.store.get(f"ghaccount:{repo.split('/')[0].lower()}")
        return await self.token(login) if login else ""

    async def token(self, login: str) -> str:
        cached_at, token = self.tokens.get(login, (float("-inf"), ""))
        if time.monotonic() - cached_at < TOKEN_SECONDS:
            return token
        token = (
            await self.raw("auth", "token", "--hostname", "github.com", "--user", login)
        ).strip()
        self.tokens[login] = (time.monotonic(), token)
        return token

    async def pull(self, repo: str, number: int) -> dict:
        return json.loads(await self.gh("api", f"repos/{repo}/pulls/{int(number)}"))

    def seen(self, key: str) -> bool:
        return bool(self.store.one("SELECT id FROM triggers WHERE key=?", (key,)))

    def sent_by_us(self, key: str) -> bool:
        """Chief of Staff posted it (as the owner). Not just read by a PR's follower."""
        found = "SELECT id FROM triggers WHERE key=? AND source='github-sent'"
        return bool(self.store.one(found, (key,)))

    def posting(self, target: dict, *texts: str):
        """Texts about to be posted on the target PR: known as Chief of Staff's by their words,
        whatever comes back (see posted_key)."""
        label = f"{target['repo']}#{int(target['number'])}"
        for text in texts:
            if text.strip():
                self.store.add_trigger("github-sent-text", posted_key(label, text), "")

    def posted(self, key: str, text: str, target: dict):
        """What Chief of Staff posted for a draft: never news to the PR's followers, and a
        reply to it is news to the task that drafted it (a reviewer that does not own the PR)."""
        self.store.add_trigger("github-sent", key, text)
        if target.get("task_id"):
            self.store.set(f"ghby:{key}", target["task_id"])

    async def poll_once(self):
        settings = self.store.settings()
        self.status["enabled"] = settings.github_enabled
        if settings.paused:
            return
        followed = self.host.followed("github:")
        self.forget_unfollowed({sub["thread"] for sub in followed})
        if not (settings.github_enabled or followed):
            self.status.update(connected=False, error="")
            return
        errors = []
        if settings.github_enabled:
            # Its failure (one owner's search, say) must not stop the followed PRs.
            errors = await self.poll_review_requests(settings, {sub["thread"] for sub in followed})
        for sub in followed:
            # One inaccessible PR must not stop the others.
            await self.read_followed(sub["thread"], sub["since"])
        self.status.update(connected=True, error="; ".join(errors)[:500], last_checked=now())

    async def read_followed(self, thread: str, since: float, at_once: bool = False) -> bool:
        """Read a followed PR, unless it is waiting out its backoff after failed reads
        (`at_once`: the owner asked to try now). True when it was read."""
        async with self.locks.setdefault(thread, asyncio.Lock()):
            moment = self.clock()
            # Failures in a row (ghfail) count real reads only: one backing off is not read
            # before its next read is due (ghnext).
            failures = int(self.store.get(f"ghfail:{thread}") or 0)
            due = self.store.get(f"ghnext:{thread}") or ""
            waiting = bool(failures and due and not at_once)
            if waiting and moment < datetime.fromisoformat(due).timestamp() - EARLY_SECONDS:
                return False
            try:
                followed = await self.poll_pull(thread, since)
            except Exception as exc:
                await self.read_failed(thread, failures + 1, exc)
                return False
            self.reading.pop(thread, None)
            if not followed:
                self.forget(thread)  # Let go as it ended: nothing of it is read again.
            else:
                self.read_ok(thread)
            return True

    async def read_failed(self, thread: str, failures: int, exc: Exception):
        """A followed PR could not be read: why, said on its task's card once it has failed a
        few times in a row; when it is read again; let go once GitHub said three times in a
        row that it does not exist."""
        logger.warning("Could not read followed %s (%s): %s", thread, failures, exc)
        before = json.loads(self.store.get(f"ghwhy:{thread}") or "{}")
        detail = " ".join(str(exc).removeprefix("GitHub request failed: ").split())[:300]
        kind, step, moment = failure_kind(detail), self.reading.pop(thread, ""), self.clock()
        retry = moment + backoff(kind, failures, step)
        reset = await self.rate_reset(thread, detail) if kind == "rate_limited" else None
        if reset and reset > moment:
            # When GitHub lifts it, sooner or later than backing off would (within the hour).
            retry = min(reset, moment + MAX_BACKOFF_SECONDS)
        found = {
            "kind": kind,
            "step": step,
            "error": why_words(kind, detail, iso(retry), moment),
            "detail": detail,
            "at": iso(moment),
            "retry_at": iso(retry),
        }
        self.store.set(f"ghfail:{thread}", str(failures))
        self.store.set(f"ghwhy:{thread}", json.dumps(found))
        self.store.set(f"ghnext:{thread}", iso(retry))
        if failures == SHOWN_AFTER or (
            failures > SHOWN_AFTER and (before.get("kind"), before.get("step")) != (kind, step)
        ):
            self.host.read_health_changed(thread)  # Its task's card says so now.
        missing = int(self.store.get(f"gh404:{thread}") or 0)
        if kind == "not_found" and step == "pull request":
            missing += 1
        elif kind == "permission" or step != "pull request":
            missing = 0  # GitHub refuses it, or the PR itself was read: it is there.
        # A rate limit or GitHub not answering says nothing of it either way: the count stays.
        if missing:
            self.store.set(f"gh404:{thread}", str(missing))
        else:
            self.store.delete(f"gh404:{thread}")
        if missing >= MISSING_TRIES:
            # No such PR (an example in a report, a typo), or no account sees it: following it
            # can never bring news.
            self.host.missing(
                thread, "GitHub has no such pull request, or none of your accounts can see it"
            )

    async def rate_reset(self, thread: str, detail: str) -> float | None:
        """When GitHub lifts the rate limit a read of this PR hit (epoch seconds), when it says:
        in its answer, else the reading account's REST limit (asking does not count against
        it). None for a secondary limit, which says no time."""
        if found := RETRY_AFTER.search(detail):
            return self.clock() + int(found.group(1))
        if found := RATE_RESET.search(detail):
            return float(found.group(1))
        owner = thread.removeprefix("github:").split("/")[0]
        login = self.store.get(f"ghaccount:{owner}") or ""
        try:
            extra = {"token": await self.token(login)} if login else {}
            core = json.loads(await self.raw("api", "rate_limit", **extra))["resources"]["core"]
        except Exception:
            return None
        return float(core["reset"]) if core.get("remaining") == 0 and core.get("reset") else None

    async def retry(self, thread: str) -> bool:
        """Read a followed PR now, whatever its backoff (the owner asked): True when it was
        read. Failed again, it is read next after the backoff that failure brings."""
        since = next(
            (sub["since"] for sub in self.host.followed("github:") if sub["thread"] == thread),
            None,
        )
        if since is None:
            raise ValueError(f"Nothing follows {threads.label(thread)} now.")
        return await self.read_followed(thread, since, at_once=True)

    def read_ok(self, thread: str, whole: bool = True):
        """A followed PR was read: what failed before is over, its backoff too, and its task's
        card says so at once. `whole`: all of it (comments, reviews, CI); else only the PR
        itself, which clears only a failure to read the PR itself."""
        why = json.loads(self.store.get(f"ghwhy:{thread}") or "{}")
        if not whole and why.get("step") not in {None, "", "pull request"}:
            return
        failed = int(self.store.get(f"ghfail:{thread}") or 0)
        for key in ("ghfail", "gh404", "ghskip", "ghwhy"):
            self.store.delete(f"{key}:{thread}")
        moment = self.clock()
        if whole:
            self.store.set(f"ghread:{thread}", iso(moment))
            self.store.set(f"ghnext:{thread}", iso(moment + POLL_SECONDS))
        elif failed:
            self.store.set(f"ghnext:{thread}", iso(moment))  # Read whole at the next poll.
        if failed:
            self.host.read_health_changed(thread)

    def forget(self, thread: str):
        """What reading a PR kept (see READ_STATE), once nobody follows it: a PR followed again
        later starts afresh."""
        for prefix in READ_STATE:
            self.store.delete(f"{prefix}:{thread}")
        self.reading.pop(thread, None)
        if (lock := self.locks.get(thread)) and not lock.locked():
            del self.locks[thread]

    def forget_unfollowed(self, followed: set[str]):
        """Read state left of PRs nobody follows now (its worker closed, the task it was
        followed for gone): nothing reads them till they are followed again. (Before, following
        a Slack thread wrote some under its key too.)"""
        left = {
            key.removeprefix(f"{prefix}:")
            for prefix in READ_STATE
            for key in self.store.keys(f"{prefix}:")
        }
        for thread in (left | set(self.locks)) - followed:
            self.forget(thread)

    def why(self, thread: str) -> dict:
        """Why a followed PR could not be read last, as the owner is told it: {kind (one of
        KINDS), error (in words, with when it is tried again), step, at, retry_at (ISO, or None),
        detail (GitHub's own words)}; {} when its last read worked."""
        why = json.loads(self.store.get(f"ghwhy:{thread}") or "{}")
        if not why:
            return {}
        # Before: GitHub's words in "error", and kinds "access" and "other".
        detail = why["detail"] if "detail" in why else why.get("error") or ""
        kind = why.get("kind") if why.get("kind") in KINDS else failure_kind(detail)
        retry_at = why.get("retry_at") or self.store.get(f"ghnext:{thread}") or None
        return {
            "kind": kind,
            "error": why_words(kind, detail, retry_at, self.clock()),
            "step": why.get("step") or "",
            "at": why.get("at") or "",
            "retry_at": retry_at,
            "detail": detail,
        }

    async def poll_review_requests(self, settings, followed: set[str]) -> list[str]:
        """Review requests in the owner's repositories become triggers. What failed, said (one
        owner's search or one PR failing does not stop the others)."""
        # One search per owner: each runs as the account that sees that owner's repositories
        # (@me is that account).
        owners: dict[str, list[str]] = {}
        for repo in settings.github_repos:
            owners.setdefault(repo.split("/")[0], []).append(repo)
        requests = []
        errors = []
        for owner, repos in owners.items():
            arguments = [
                "search",
                "prs",
                "--review-requested=@me",
                "--state=open",
                "--limit=50",
                "--json=number,title,repository,url,author,isDraft",
                *(f"--repo={repo}" for repo in repos),
            ]
            try:
                requests += json.loads(await self.gh(*arguments))
            except Exception as exc:
                logger.warning("Could not search review requests in %s: %s", owner, exc)
                errors.append(f"Review requests in {owner}: {str(exc)[:200]}")
        for request in requests:
            repo = request["repository"]["nameWithOwner"].lower()
            if repo not in settings.github_repos or request.get("isDraft"):
                continue
            try:
                pull = await self.pull(repo, request["number"])
            except Exception as exc:
                logger.warning("Could not read %s#%s: %s", repo, request["number"], exc)
                continue
            if pull["state"] != "open":
                continue
            sha = pull["head"]["sha"]
            key = f"github:{repo}#{request['number']}@{sha}"
            if self.store.one("SELECT id FROM triggers WHERE key=?", (key,)):
                continue
            author = (request.get("author") or {}).get("login", "unknown")
            thread = f"github:{repo}#{request['number']}"
            if thread in followed and await self.host.on_thread(
                "github",
                thread,
                [key],
                f"New commits on {repo}#{request['number']} (head {sha[:12]}); the owner's "
                "review is requested again.",
            ):
                continue  # Whoever follows the PR handles the re-review, not the Router.
            await self.host.on_trigger(
                "github",
                [key],
                f"Review requested from the owner on {repo}#{request['number']}: "
                f"{request['title']}\nAuthor: {author}\nURL: {request['url']}\nHead: {sha[:12]}\n"
                f"Thread key: github:{repo}#{request['number']}",
            )
        return errors

    async def poll_pull(self, thread: str, since: float) -> bool:
        """New comments, reviews, CI results and the end of a followed PR go to its followers.
        False when it was let go (it ended)."""
        match = threads.GITHUB_PR.fullmatch(thread)
        if not match:
            raise ValueError(f"Not a pull request thread: {thread}")
        repo, number = match.groups()
        started = github_time(datetime.now(UTC).timestamp() - 60)
        after = self.store.get(f"ghsince:{thread}") or github_time(since)
        self.reading[thread] = "pull request"
        pull = await self.pull(repo, int(number))
        if title := " ".join((pull.get("title") or "").split())[:200]:
            self.store.set(f"prtitle:{repo.lower()}#{number}", title)  # Shown with its number.
        base = f"repos/{repo}"
        items: list[tuple[str, str]] = []
        replies: dict[str, tuple[str, str]] = {}
        # The owner's own comments and reviews are not news to the sessions following the PR:
        # those of the account they act as on this repository (what Chief of Staff posts as).
        # Another account signed in on this machine (a teammate's, a bot's) may be someone else.
        self.reading[thread] = "account"
        mine = {await self.acting_login(repo)} - {""}

        def theirs(item: dict) -> bool:
            return ((item.get("user") or {}).get("login") or "").lower() not in mine

        # Every page: GitHub lists oldest first, so on a busy PR the new ones are on the last.
        self.reading[thread] = "comments"
        for comment in pages(
            await self.gh(
                "api", f"{base}/issues/{number}/comments?since={after}&per_page=100", "--paginate"
            )
        ):
            if not theirs(comment):
                continue
            items.append(
                (
                    f"github:issuecomment:{comment['id']}",
                    f"{comment['user']['login']} commented: {body(comment)} "
                    f"({comment['html_url']})",
                )
            )
        self.reading[thread] = "review comments"
        for comment in pages(
            await self.gh(
                "api", f"{base}/pulls/{number}/comments?since={after}&per_page=100", "--paginate"
            )
        ):
            if not theirs(comment):
                continue
            line = comment.get("line") or comment.get("original_line") or ""
            key = f"github:reviewcomment:{comment['id']}"
            said = (
                f"{comment['user']['login']} on {comment.get('path')}:{line}: "
                f"{body(comment)} ({comment['html_url']})"
            )
            items.append((key, said))
            root = comment.get("in_reply_to_id")
            for answered in (f"github:reviewcomment:{root}", f"github:reviewthread:{root}"):
                if root and self.sent_by_us(answered):
                    # It answers a comment Chief of Staff posted (or a conversation it replied
                    # in): news to the task that wrote it.
                    replies[key] = (self.store.get(f"ghby:{answered}") or "", said)
                    break
        self.reading[thread] = "reviews"
        reviews = pages(
            await self.gh("api", f"{base}/pulls/{number}/reviews?per_page=100", "--paginate")
        )
        self.observe_artifact(f"{repo}#{number}", pull, reviews)
        for review in reviews:
            if review.get("state") == "PENDING" or (review.get("submitted_at") or "") < after:
                continue
            if not theirs(review):
                continue
            if review.get("state") == "COMMENTED" and not (review.get("body") or "").strip():
                # It only holds line comments (a reply to one is such a review): listed above.
                continue
            state = review["state"].lower().replace("_", " ")
            items.append(
                (
                    f"github:review:{review['id']}",
                    f"{review['user']['login']} {state}: {body(review)} ({review['html_url']})",
                )
            )
        sha = pull["head"]["sha"]
        last = self.store.get(f"ghhead:{thread}")
        # New commits (a re-requested review already said so: not twice).
        if (
            last
            and last != sha
            and not self.seen(f"github:{repo}#{number}@{sha}")
            and (line := await self.pushed(repo, last, sha, (pull.get("base") or {}).get("ref")))
        ):
            items.append((f"github:head:{repo}#{number}@{sha}", line))
        self.reading[thread] = "CI checks"
        ci = await self.ci_result(base, sha)
        if ci and (ci.get("not_run") or (not last and ci["at"] and ci["at"] < github_time(since))):
            # Its first look, at CI that finished before it was followed: where it stands, not
            # news (a PR named in passing would bring its old failures). CI GitHub never started
            # (its Actions minutes used up) is nothing for a worker to fix: its card says so.
            self.store.add_trigger("github", f"github:ci:{repo}#{number}@{sha}:{ci['outcome']}", "")
        elif ci:
            # Keyed by the outcome too: a check that failed and passed when run again on the
            # same commit is news.
            items.append(
                (
                    f"github:ci:{repo}#{number}@{sha}:{ci['outcome']}",
                    f"CI on {sha[:7]}: {ci['text']}",
                )
            )
        state = "merged" if pull.get("merged") else pull["state"]
        if state == "open" and pull.get("mergeable_state") == "dirty":
            # Once per head and base: its author has to merge or rebase (bug bash 9: nobody
            # was told, and its chips said "approved").
            onto = (pull.get("base") or {}).get("ref") or "its base"
            items.append(
                (
                    f"github:conflicts:{thread}@{sha}:{(pull.get('base') or {}).get('sha', '')}",
                    f"It has merge conflicts with {onto}: merge or rebase it and push.",
                )
            )
        kept = False
        if state != "open":
            ended = pull.get("merged_at") or pull.get("closed_at")
            when = datetime.fromisoformat(ended).timestamp() if ended else time.time()
            before = bool(ended) and when < since
            asked = float(self.store.get(f"ghkeep:{thread}") or 0)
            if before and not asked:
                # Already finished when followed (a PR cited in passing): just stop
                # following it.
                self.host.unfollow(thread)
                return False
            if state == "merged" and before:
                # Merged already when followed on request (follow_thread): what is said there
                # reaches its follower for a while (bug E111: dropped at once, unsaid).
                if time.time() - asked > KEEP_CLOSED_DAYS * 86400:
                    self.host.missing(
                        thread,
                        f"it was merged before it was followed, and {KEEP_CLOSED_DAYS} days "
                        "have passed (what is said there now is not noticed)",
                    )
                    return False
                kept = True
            elif state == "merged":
                items.append((f"github:state:{thread}:merged", "The PR was merged."))
            else:
                # Closed, not merged (while followed, or followed on request once closed): it
                # stays followed for a while, so its reopening (or a comment) is news.
                if time.time() - (asked if before else when) > KEEP_CLOSED_DAYS * 86400:
                    self.host.missing(
                        thread,
                        f"it stayed closed for {KEEP_CLOSED_DAYS} days after it was "
                        f"{'followed' if before else 'closed'} (a reopening after that is not "
                        "noticed)",
                    )
                    return False
                kept = True
                self.store.set(f"ghclosed:{thread}", ended or now())
                if not before:
                    gone = await self.branch_gone(pull)
                    items.append(
                        (
                            f"github:state:{thread}:closed:{ended}",
                            f"The PR was closed, not merged, and its branch {gone} was deleted: "
                            "it can be reopened only once the branch is pushed again."
                            if gone
                            else f"The PR was closed, not merged. It stays followed for "
                            f"{KEEP_CLOSED_DAYS} days, so a reopening reaches you.",
                        )
                    )
        elif closed := self.store.get(f"ghclosed:{thread}"):
            items.append((f"github:state:{thread}:reopened:{closed}", "The PR was reopened."))
            self.store.delete(f"ghclosed:{thread}")
        fresh = [(key, line) for key, line in items if not self.seen(key)]
        if fresh:
            lines = "\n".join(f"- {line}" for _, line in fresh)
            self.reading[thread] = "delivery"
            await self.host.on_thread(
                "github",
                thread,
                [key for key, _ in fresh],
                f"New activity on {repo}#{number}, a PR you follow:\n{lines}",
                lines,
                replies={key: replies[key] for key, _ in fresh if key in replies},
            )
        self.store.set(f"ghsince:{thread}", started)
        self.store.set(f"ghhead:{thread}", sha)
        if state != "open" and not kept:
            self.host.unfollow(thread, finished=True, merged=state == "merged")
            return False
        return True

    async def branch_gone(self, pull: dict) -> str:
        """The name of a closed PR's head branch when it no longer exists (deleted, or its fork
        gone), else ""."""
        head = pull.get("head") or {}
        if "repo" in head and head["repo"] is None:
            return head.get("ref") or "its branch"  # GitHub's null: the fork is gone.
        ref, repo = head.get("ref") or "", (head.get("repo") or {}).get("full_name") or ""
        if not (ref and repo):
            return ""
        try:
            await self.gh("api", f"repos/{repo}/git/ref/heads/{ref}")
        except RuntimeError as exc:
            return ref if NOT_FOUND.search(str(exc)) else ""
        return ""

    async def pushed(self, repo: str, old: str, new: str, base: str | None = None) -> str:
        """What was pushed between two heads, by whom; "" when only the account Chief of Staff
        works as pushed (a worker's own commits are not news to it). Commits already on the PR's
        base branch are not the PR's: a rebase onto a base others moved, or a merge of it,
        brings theirs in."""
        rewritten = f"The branch was rewritten (force-pushed): the head is now {new[:7]}."
        try:
            compare = json.loads(await self.gh("api", f"repos/{repo}/compare/{old}...{new}"))
        except RuntimeError:
            return rewritten
        commits = compare.get("commits") or []
        if base and commits:
            with suppress(RuntimeError, ValueError):
                path = f"repos/{repo}/compare/{quote(base, safe='/')}...{new}"
                own = json.loads(await self.gh("api", path))
                listed = own.get("commits") or []
                if len(listed) >= (own.get("total_commits") or 0):  # Not cut at 250.
                    shas = {commit.get("sha") for commit in listed}
                    commits = [commit for commit in commits if commit.get("sha") in shas]

        def login(commit: dict) -> str:
            return ((commit.get("author") or {}).get("login") or "").lower()

        acting = await self.acting_login(repo)
        # Its workers' own commits: by the account it works as, or committed in one of their
        # checkouts (a git email GitHub does not know shows no login; `git commit -q` says
        # nothing, so their checkouts' logs are asked).
        made = worker_commits(self.store)

        def ours(commit: dict) -> bool:
            sha = commit.get("sha") or ""
            return login(commit) == acting or any(sha.startswith(short) for short in made)

        diverged = compare.get("status") == "diverged"
        unknown = [c["sha"] for c in commits if c.get("sha") and not ours(c)]
        if diverged and not any(new.startswith(short) for short in made):
            unknown.append(new)
        if unknown:
            made |= await made_locally(worker_folders(self.store), unknown)
        if commits and all(ours(commit) for commit in commits):
            return ""
        if diverged and any(new.startswith(short) for short in made):
            return ""  # Rewritten in a worker's checkout (rebased, amended): its own head.
        if not commits or diverged or compare.get("status") == "behind":
            return rewritten
        shown = "; ".join(
            f"{login(c) or c['commit']['author']['name']}: "
            f"{(c['commit']['message'].splitlines() or [''])[0][:120]}"
            for c in commits[-5:]
        )
        more = f" (the last 5 of {len(commits)})" if len(commits) > 5 else ""
        return f"{len(commits)} new commit(s), the head is now {new[:7]}{more}: {shown}"

    async def ci_result(self, base: str, sha: str) -> dict | None:
        """Once every check on the commit is finished (Actions check runs and commit statuses,
        each by its latest run): what they came to; None while any is still running."""
        runs = json.loads(
            await self.gh("api", f"{base}/commits/{sha}/check-runs?per_page=100")
        ).get("check_runs", [])
        await self.not_run(base.removeprefix("repos/"), runs)
        try:
            statuses = json.loads(await self.gh("api", f"{base}/commits/{sha}/status")).get(
                "statuses", []
            )
        except RuntimeError:
            statuses = []
        latest: dict[str, tuple[str, str]] = {}  # Name -> (when, outcome).
        ended = ""
        waiting_for: list[str] = []
        for run in runs:
            if run["status"] != "completed" and APPROVAL.search(run["name"]):
                waiting_for.append(run["name"])  # A person's approval, not CI.
                continue
            if run["status"] != "completed":
                return None
            when = run.get("completed_at") or ""
            ended = max(ended, when)
            if when >= latest.get(run["name"], ("", ""))[0]:
                latest[run["name"]] = (when, "not_run" if run.get("not_run") else
                                       run.get("conclusion") or "")  # fmt: skip
        for status in statuses:  # GitHub lists each context's latest first.
            if status["context"] not in latest:
                if status.get("state") == "pending" and APPROVAL.search(status["context"]):
                    waiting_for.append(status["context"])
                    continue
                if status.get("state") == "pending":
                    return None
                ended = max(ended, status.get("updated_at") or "")
                latest[status["context"]] = ("", status.get("state") or "")
        if not latest:
            return None
        failed = sorted(
            name for name, (_, outcome) in latest.items() if outcome in FAILED | {"error"}
        )
        if failed:
            return {
                "outcome": "failed-" + ",".join(failed),
                "text": f"failed: {', '.join(failed)}",
                "at": ended,
            }
        if refused := sorted(name for name, (_, outcome) in latest.items() if outcome == "not_run"):
            why = next(run["not_run"] for run in runs if run.get("not_run"))
            return {
                "outcome": "notrun-" + ",".join(refused),
                "text": f"didn't run: {why}",
                "at": ended,
                "not_run": why,
            }
        if waiting_for:
            names = ", ".join(sorted(set(waiting_for)))
            return {
                "outcome": "passed-awaiting",
                "text": f"all {len(latest)} CI checks passed; waiting for approval: {names}",
                "at": ended,
            }
        return {"outcome": "passed", "text": f"all {len(latest)} checks passed", "at": ended}

    async def files(self, repo: str, number: int) -> list[dict]:
        """The PR's changed files, each with its patch."""
        return pages(
            await self.gh(
                "api", f"repos/{repo}/pulls/{int(number)}/files?per_page=100", "--paginate"
            )
        )

    async def diff_lines(self, repo: str, number: int) -> dict:
        return diff_lines(await self.files(repo, number))

    async def heads(self, repo: str, number: int) -> set[str]:
        """The PR's head as GitHub has it, and its branch's head: the PR lags a push to its
        branch by a second or two, so a review checked against the PR alone could land on the
        commit before. The branch is not read when it cannot be (a deleted fork)."""
        pull = await self.pull(repo, number)
        if pull["state"] != "open":
            raise ValueError(f"{repo}#{number} is not open.")
        head = pull["head"]
        found = {head["sha"]}
        source = (head.get("repo") or {}).get("full_name") or ""
        if source and head.get("ref"):
            path = f"repos/{source}/git/ref/heads/{quote(head['ref'], safe='/')}"
            try:
                ref = json.loads(await self.gh("api", path))
            except RuntimeError as exc:
                if not NO_ACCESS.search(str(exc)):
                    raise
            else:
                found.add(((ref or {}).get("object") or {}).get("sha") or "")
        return found

    async def find_review(self, target: dict, body: str, since: str = "") -> str:
        """The URL of a published review with this body on the target PR, or "": posted as the
        owner at `since` (ISO: when it was sent) or after (UnsureError when more than one is).
        One without a body (a bare approval, line comments only) is told by who submitted it,
        on which commit, with which verdict, and when."""
        reviews = pages(
            await self.gh(
                "api", f"repos/{target['repo']}/pulls/{int(target['number'])}/reviews", "--paginate"
            )
        )
        if body.strip():
            # Read back as find_reply reads a reply: posted as the owner, since, this body.
            accounts = await self.logins()
            found = [review for review in reviews if sent_as(review, body, accounts, since)]
            return the_one(found, "reviews", "Review published.")
        login = await self.acting_login(target["repo"])
        event = REVIEW_EVENTS.get(target.get("verdict", ""), "COMMENT")
        state = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}.get(
            event, "COMMENTED"
        )
        for review in reviews:
            author = ((review.get("user") or {}).get("login") or "").lower()
            if (
                (not login or author == login)
                and review.get("state") == state
                and review.get("commit_id") == target.get("head_sha")
                and not (review.get("body") or "").strip()
                and (not since or posted_since(review, since))
            ):
                return review.get("html_url") or "Review published."
        return ""

    async def review_comment(
        self, repo: str, number: int, comment_id: int, *, token: str = ""
    ) -> dict:
        """A review comment on a PR, as the owner sees it next to a drafted reply."""
        path = f"repos/{repo}/pulls/comments/{int(comment_id)}"
        comment = json.loads(
            await self.raw("api", path, "--hostname", "github.com", token=token)
            if token
            else await self.gh("api", path)
        )
        if token and (
            comment.get("id") != comment_id
            or comment.get("in_reply_to_id")
            or str(comment.get("pull_request_url")).lower()
            != f"https://api.github.com/repos/{repo}/pulls/{number}"
        ):
            raise ValueError("The reply must name a review-thread root on the exact PR.")
        if not str(comment.get("pull_request_url", "")).endswith(f"/pulls/{int(number)}"):
            raise ValueError(f"Comment {comment_id} is not on {repo}#{number}.")
        return {
            "author": (comment.get("user") or {}).get("login", ""),
            "body": body(comment)[:1500],
            "path": comment.get("path") or "",
            "line": comment.get("line") or comment.get("original_line") or "",
            "url": comment.get("html_url") or "",
            **(
                {"updated": comment.get("updated_at"), "node": comment.get("node_id")}
                if token
                else {}
            ),
        }

    async def conversation_comment(self, repo: str, number: int, comment_id: int) -> dict:
        """A comment in a PR's conversation (not on a line): a top-level comment, or a review's
        summary, as the owner sees it next to a drafted answer."""
        try:
            comment = json.loads(
                await self.gh("api", f"repos/{repo}/issues/comments/{int(comment_id)}")
            )
            if not str(comment.get("issue_url", "")).endswith(f"/issues/{int(number)}"):
                raise ValueError(f"Comment {comment_id} is not on {repo}#{number}.")
        except RuntimeError:
            # Not a top-level comment: a review's summary, by the review's id.
            comment = json.loads(
                await self.gh("api", f"repos/{repo}/pulls/{int(number)}/reviews/{int(comment_id)}")
            )
        return {
            "author": (comment.get("user") or {}).get("login", ""),
            "body": body(comment)[:1500],
            "url": comment.get("html_url") or "",
        }

    async def publish_conversation_reply(self, target: dict, text: str, *, token: str = "") -> str:
        repo, number = target["repo"], int(target["number"])
        self.posting(target, text)
        send = functools.partial(self.raw, token=token) if token else self.gh
        posted = json.loads(
            await send(
                "api",
                f"repos/{repo}/issues/{number}/comments",
                "--method=POST",
                "--input=-",
                *(("--hostname", "github.com") if token else ()),
                payload={"body": text},
            )
        )
        if posted.get("id"):
            # Our own reply must not come back as activity on the followed PR.
            self.posted(f"github:issuecomment:{posted['id']}", text, target)
        elif token:
            raise RuntimeError("GitHub did not confirm the completion reply.")
        return posted.get("html_url", "Reply published.")

    async def find_conversation_reply(
        self, target: dict, text: str, since: str = "", *, token: str = "", author: str = ""
    ) -> str:
        """The URL of the comment sent on the target PR's conversation, read back as find_reply
        reads a reply: exactly this text, posted as the owner at `since` or after."""
        accounts = {author} if author else await self.logins()
        path = f"repos/{target['repo']}/issues/{int(target['number'])}/comments"
        listed = (
            await self.raw("api", path, "--paginate", "--hostname", "github.com", token=token)
            if token
            else await self.gh("api", path, "--paginate")
        )
        found = [comment for comment in pages(listed) if sent_as(comment, text, accounts, since)]
        return the_one(found, "comments", "Reply published.")

    async def graphql(self, repo: str, query: str, **variables: str) -> dict:
        """A GraphQL call as the account that reaches the repository (the one that posts
        there), its variables passed as strings."""
        owner = repo.split("/", 1)[0].lower()
        remembered = self.store.get(f"ghaccount:{owner}") or ""
        arguments = ["api", "graphql", "-f", f"query={query}"]
        for name, value in variables.items():
            arguments += ["-f", f"{name}={value}"]
        return json.loads(await self.as_account(owner, remembered, remembered, arguments, None))

    async def repo_facts(self, repo: str) -> dict:
        """What the floor reads a worker's write by (0.1.73, policy.repo_is_own, repo_private):
        whether a repository is private, and its branches (REPO_FACTS_BRANCHES of them, and how
        many there are); when it was created and whose it is ("created", "owner": "" when GitHub
        doesn't say), for a record that says a worker's task created it (Events.confirm_claims)."""
        owner, _, name = repo.partition("/")
        data = await self.graphql(repo, REPO_FACTS, owner=owner, name=name)
        found = (data.get("data") or {}).get("repository")
        if not isinstance(found, dict):
            raise LookupError(f"GitHub says nothing of {repo}.")
        refs = found.get("refs") or {}
        whose = found.get("owner")
        whose = whose if isinstance(whose, dict) else {}
        return {
            "private": bool(found.get("isPrivate")),
            "branches": [str(node.get("name") or "") for node in refs.get("nodes") or []],
            "count": int(refs.get("totalCount") or 0),
            "created": str(found.get("createdAt") or ""),
            "owner": str(whose.get("login") or ""),
        }

    async def merge_method(self, repo: str) -> str:
        """How the repository lets a PR merge (gh's flag): squash, else a merge commit, else
        rebase."""
        found = json.loads(await self.gh("api", f"repos/{repo}"))
        return next(
            (
                flag
                for flag, allowed in (
                    ("--squash", found.get("allow_squash_merge", True)),
                    ("--merge", found.get("allow_merge_commit", True)),
                    ("--rebase", found.get("allow_rebase_merge", True)),
                )
                if allowed
            ),
            "--merge",
        )

    async def merge(self, target: dict, wait: float = MERGE_WAIT) -> str:
        """Merge a PR, its head as it was shown (GitHub refuses if it moved), the way the
        repository allows: squash, else a merge commit, else rebase. One in a stack on GitHub
        (gh's merge refuses it) through GitHub's asynchronous merge (merge_stacked)."""
        method = await self.merge_method(target["repo"])
        try:
            await self.gh(
                "pr", "merge", f"https://github.com/{target['repo']}/pull/{int(target['number'])}",
                method, "--match-head-commit", target["head"],
            )  # fmt: skip
        except RuntimeError as exc:
            if not STACKED.search(str(exc)):
                raise
            return await self.merge_stacked(target, method, wait)
        return f"{target['label']} {MERGED_WORDS[method]}."

    async def merge_stacked(self, target: dict, method: str, wait: float) -> str:
        """A PR in a stack on GitHub, merged by GitHub's asynchronous merge at the head shown,
        which merges the open PRs below it too: only those the owner was shown with it
        (`target["stack_below"]`; StackBelow says them first). Followed for `wait` seconds, then
        in the background (MergePending); a queue's base queues it."""
        repo, number = target["repo"], int(target["number"])
        found = await self.stack_of(repo, number)
        if found is None:
            raise RuntimeError(STACK_UNAVAILABLE.format(why="its stack couldn't be read"))
        stack, below = found
        shown = {(int(pr["number"]), pr.get("head")) for pr in target.get("stack_below") or []}
        if any((pr["number"], pr["head"]) not in shown for pr in below):
            raise StackBelow(target["label"], below)
        base = (stack.get("base") or {}).get("ref") or ""
        rules = await self.branch_rules(repo, base) if base else []
        queue = any(rule.get("type") == "merge_queue" for rule in rules or [])
        action = "merge_queue" if queue else "direct_merge"
        request = await self.merge_async(repo, number, target["head"], method, action)

        async def follow(seconds: float) -> str | None:
            result = await self.follow_merge(repo, number, request, seconds)
            return (
                None
                if result.get("status") == "pending"
                else stack_words(target["label"], result, below, method)
            )

        if (words := await follow(wait)) is not None:
            return words
        raise MergePending(lambda: follow(MERGE_FOLLOW))

    async def stack_of(self, repo: str, number: int) -> tuple[dict, list[dict]] | None:
        """A PR's stack on GitHub (its `stack`: number, position, base; {} for none) and the open
        PRs below it there, bottom first ({number, head, title}); None when unreadable."""
        try:
            stack = (await self.pull(repo, number)).get("stack") or {}
            if not isinstance(stack, dict) or int(stack.get("position") or 1) <= 1:
                return (stack if isinstance(stack, dict) else {}), []
            detail = json.loads(await self.gh("api", f"repos/{repo}/stacks/{int(stack['number'])}"))
            below = []
            for pr in detail.get("pull_requests") or []:
                if int(pr.get("number") or 0) == int(number):
                    return stack, below
                if pr.get("state") == "open" and not pr.get("merged_at"):
                    head = str((pr.get("head") or {}).get("sha") or "")
                    title = str(pr.get("title") or "")
                    below.append({"number": int(pr["number"]), "head": head, "title": title})
        except (RuntimeError, ValueError, TypeError, KeyError):
            logger.info("Could not read the stack of %s#%s.", repo, number, exc_info=True)
        return None

    @staticmethod
    def merge_async_call(
        repo: str, number: int, head: str, method: str, action: str
    ) -> tuple[list[str], dict]:
        """GitHub's asynchronous merge of a PR at `head` (its gh command and body): `method`
        gh's flag, only for a direct merge (a queue decides its own)."""
        payload = {"sha": head, "merge_action": action}
        if action == "direct_merge":
            payload["merge_method"] = method.removeprefix("--")
        path = f"repos/{repo}/pulls/{int(number)}/merge-async"
        return ["gh", "api", path, "--method=PUT", "--input=-"], payload

    async def merge_async(
        self,
        repo: str,
        number: int,
        head: str,
        method: str,
        action: str,
        login: str = "",
        gate: Callable[[], None] | None = None,
    ) -> dict:
        """Ask GitHub to merge it in the background (as `login` when given, else the account
        that reaches the repository): its answer ({status, details}). One it is at already for
        this head is followed, not asked again (409); one of another head or way refuses."""
        argv, payload = self.merge_async_call(repo, number, head, method, action)
        try:
            if login:
                text = await self.bound(login, *argv[1:], payload=payload, gate=gate)
            else:
                text = await self.gh(*argv[1:], payload=payload)
            found = json.loads(text or "{}")
        except RuntimeError as exc:
            found = answered(exc)
            details = found.get("details") or {}
            if found.get("status") == "pending" and details.get("expected_head_sha") != head:
                raise RuntimeError(
                    "Another merge of it, of another commit, is under way on GitHub: see the PR."
                ) from exc
            if found.get("status") not in {"pending", "failed"}:
                if NOT_FOUND.search(str(exc)):
                    why = "GitHub here has no asynchronous merge"
                    raise RuntimeError(STACK_UNAVAILABLE.format(why=why)) from exc
                raise
        except ValueError as exc:
            raise RuntimeError(
                "GitHub's answer to the merge couldn't be read: see the PR."
            ) from exc
        if found.get("status") == "pending":
            uuid = str((found.get("details") or {}).get("uuid") or "")
            if not MERGE_REQUEST.fullmatch(uuid):
                raise RuntimeError("GitHub took the merge with no request to follow: see the PR.")
            self.store.set(f"mergeasync:{repo}#{int(number)}",
                           json.dumps({"uuid": uuid, "head": head, "at": time.time()}))  # fmt: skip
        return found

    async def merge_result(self, repo: str, number: int, uuid: str) -> dict:
        """Where GitHub is with a merge it took ({status, details}); one it no longer knows (its
        result is kept a day) is read from the PR: merged or not."""
        path = f"repos/{repo}/pulls/{int(number)}/merge-async/{uuid}"
        try:
            return json.loads(await self.gh("api", path))
        except RuntimeError as exc:
            if not NOT_FOUND.search(str(exc)):
                raise
        if (await self.pull(repo, number)).get("merged"):
            return {"status": "merged", "details": {"message": "Pull request was merged."}}
        return {"status": "failed", "details": {"message": "GitHub no longer has that merge."}}

    async def follow_merge(self, repo: str, number: int, request: dict, seconds: float) -> dict:
        """A merge GitHub took, read until it ends or `seconds` pass (its last answer)."""
        found, key = request, f"mergeasync:{repo}#{int(number)}"
        uuid = str((request.get("details") or {}).get("uuid") or "")
        deadline = self.clock() + seconds
        pauses = iter(MERGE_PAUSES)
        while found.get("status") == "pending":
            left = deadline - self.clock()
            if left <= 0:
                return found
            await self.pause(min(next(pauses, MERGE_PAUSES[-1]), left))
            found = await self.merge_result(repo, number, uuid)
        self.store.delete(key)
        return found

    async def pause(self, seconds: float):
        await asyncio.sleep(seconds)

    async def resolve_thread(self, target: dict) -> str:
        """Resolve the review thread the replied-to comment is in: "" when done, else why not."""
        owner, name = target["repo"].split("/", 1)
        query = (
            "query($owner:String!,$name:String!){repository(owner:$owner,name:$name)"
            f"{{pullRequest(number:{int(target['number'])}){{reviewThreads(first:100){{nodes"
            "{id isResolved comments(first:100){nodes{databaseId}}}}}}}"
        )
        found = await self.graphql(target["repo"], query, owner=owner, name=name)
        if found.get("errors"):
            return str(found["errors"][0].get("message", "GitHub refused"))[:200]
        pull = ((found.get("data") or {}).get("repository") or {}).get("pullRequest") or {}
        wanted = int(target["in_reply_to"])
        for thread in (pull.get("reviewThreads") or {}).get("nodes") or []:
            ids = {c.get("databaseId") for c in (thread.get("comments") or {}).get("nodes") or []}
            if wanted not in ids:
                continue
            if thread.get("isResolved"):
                return ""
            mutation = (
                "mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}"
            )
            done = await self.graphql(target["repo"], mutation, id=thread["id"])
            if done.get("errors"):
                return str(done["errors"][0].get("message", "GitHub refused"))[:200]
            return ""
        return "its conversation was not found on the PR"

    async def owner_posted(self, target: dict, text: str, since: str = "") -> str:
        """The URL of what the owner posted themself on the target PR, since the draft was
        written, that is this text (copied from a draft, perhaps edited a little), or "". Not
        what Chief of Staff posted (also as the owner), nor a reply in another thread."""
        repo, number = target["repo"], int(target["number"])
        mine = await self.logins()
        candidates: list[tuple[str, dict]] = []
        in_reply_to = target.get("in_reply_to")
        if in_reply_to or target.get("anywhere"):
            path = f"repos/{repo}/pulls/{number}/comments"
            for item in pages(await self.gh("api", path, "--paginate")):
                if in_reply_to and item.get("in_reply_to_id") != in_reply_to:
                    continue
                candidates.append((f"github:reviewcomment:{item.get('id')}", item))
        if not in_reply_to:
            path = f"repos/{repo}/issues/{number}/comments"
            for item in pages(await self.gh("api", path, "--paginate")):
                candidates.append((f"github:issuecomment:{item.get('id')}", item))
            path = f"repos/{repo}/pulls/{number}/reviews"
            for item in pages(await self.gh("api", path, "--paginate")):
                candidates.append((f"github:review:{item.get('id')}", item))
        # GitHub's times are whole seconds: one posted the second the draft was written counts.
        start = datetime.fromisoformat(since).replace(microsecond=0) if since else None
        for key, item in candidates:
            if ((item.get("user") or {}).get("login") or "").lower() not in mine:
                continue
            when = item.get("created_at") or item.get("submitted_at") or ""
            if start and when and datetime.fromisoformat(when) < start:
                continue  # Before the draft was written: another reply.
            if self.sent_by_us(key):
                continue  # Chief of Staff posted it (as the owner): not theirs by hand.
            if same_text(item.get("body") or "", text):
                return item.get("html_url") or "Posted."
        return ""

    async def find_reply(
        self,
        target: dict,
        text: str,
        *,
        authors: Iterable[str] = (),
        since: str = "",
        token: str = "",
    ) -> str:
        """The URL of the reply sent to the target comment, read back: exactly this text, on
        that PR in that conversation, posted as one of `authors` (the owner's own accounts when
        none is named) at `since` (ISO: when it was sent) or after; "" when none is.
        UnsureError when more than one is: which one, if any, was sent is not known."""
        accounts = {author.lower() for author in authors} or await self.logins()
        path = f"repos/{target['repo']}/pulls/{int(target['number'])}/comments"
        listed = (
            await self.raw("api", path, "--paginate", "--hostname", "github.com", token=token)
            if token
            else await self.gh("api", path, "--paginate")
        )
        found = [
            comment
            for comment in pages(listed)
            if str(comment.get("in_reply_to_id")) == str(target["in_reply_to"])
            and sent_as(comment, text, accounts, since)
        ]
        return the_one(found, "replies", "Reply published.")

    async def publish_reply(self, target: dict, text: str, *, token: str = "") -> str:
        repo, number = target["repo"], int(target["number"])
        self.posting(target, text)
        send = functools.partial(self.raw, token=token) if token else self.gh
        reply = json.loads(
            await send(
                "api",
                f"repos/{repo}/pulls/{number}/comments/{int(target['in_reply_to'])}/replies",
                "--method=POST",
                "--input=-",
                *(("--hostname", "github.com") if token else ()),
                payload={"body": text},
            )
        )
        if reply.get("id"):
            # Our own reply must not come back as activity on the followed PR.
            self.posted(f"github:reviewcomment:{reply['id']}", text, target)
            # Later replies in that conversation name its first comment (GitHub's threads
            # are flat): they answer this one too.
            root = reply.get("in_reply_to_id") or target["in_reply_to"]
            self.posted(f"github:reviewthread:{root}", text, target)
        elif token:
            raise RuntimeError("GitHub did not confirm the completion reply.")
        return reply.get("html_url", "Reply published.")

    async def publish_review(self, target: dict, body: str) -> str:
        settings = self.store.settings()
        repo = target["repo"]
        if target.get("via", "connected") == "connected" and repo not in settings.github_repos:
            raise ValueError("This repository is no longer connected; nothing was published.")
        if target.get("in_reply_to"):
            return await self.publish_reply(target, body)
        if target.get("reply_to_comment"):
            return await self.publish_conversation_reply(target, body)
        if await self.heads(repo, target["number"]) != {target["head_sha"]}:
            raise ValueError("The PR changed after the draft was written; nothing was published.")
        event = REVIEW_EVENTS.get(target.get("verdict", ""), "COMMENT")
        payload = {"event": event, "commit_id": target["head_sha"], "body": body}
        if comments := target.get("comments"):
            payload["comments"] = [
                {
                    "path": comment["path"],
                    "line": comment["line"],
                    "side": comment.get("side", "RIGHT"),
                    "body": comment["body"],
                }
                | (
                    {
                        "start_line": comment["start_line"],
                        "start_side": comment.get("side", "RIGHT"),
                    }
                    if comment.get("start_line")
                    else {}
                )
                for comment in comments
            ]
        path = f"repos/{repo}/pulls/{int(target['number'])}/reviews"
        self.posting(target, body, *(comment["body"] for comment in comments or []))
        note = ""
        try:
            reply = await self.gh("api", path, "--method=POST", "--input=-", payload=payload)
        except RuntimeError as exc:
            # GitHub refuses (422, nothing published) to approve or request changes on one's
            # own pull request: a comment is what it allows.
            if event == "COMMENT" or "422" not in str(exc):
                raise
            payload["event"] = "COMMENT"
            reply = await self.gh("api", path, "--method=POST", "--input=-", payload=payload)
            note = " (posted as a comment: GitHub allows no approval on your own PR)"
        review = json.loads(reply)
        if review.get("id"):
            self.observe_artifact(f"{repo}#{target['number']}", {}, [review])
            # Our own review, and its line comments, must not come back as activity on the
            # followed PR.
            self.posted(f"github:review:{review['id']}", body, target)
            if target.get("comments"):
                try:
                    posted = pages(
                        await self.gh(
                            "api",
                            f"repos/{repo}/pulls/{int(target['number'])}/reviews/"
                            f"{review['id']}/comments",
                            "--paginate",
                        )
                    )
                except Exception:
                    logger.info("Could not list the review's comments.", exc_info=True)
                    posted = []
                for comment in posted:
                    self.posted(
                        f"github:reviewcomment:{comment['id']}", comment.get("body", ""), target
                    )
        return review.get("html_url", "Review published.") + note

    # The shepherd's reads and writes (shepherd.py), used only while Prepared for you is on.

    DETAILS = (
        "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
        "databaseId nameWithOwner viewerPermission defaultBranchRef{name} "
        "pullRequest(number:NUMBER){number state isDraft merged title url updatedAt createdAt "
        "author{login} headRefName headRefOid baseRefName baseRefOid isCrossRepository "
        "mergeStateStatus reviewDecision "
        "headRepository{databaseId nameWithOwner defaultBranchRef{name}} "
        "labels(first:30){nodes{name}} "
        "reviewRequests(first:30){nodes{requestedReviewer{... on User{login}}}} "
        "latestOpinionatedReviews(first:30){nodes{author{login} state submittedAt "
        "commit{oid}}} "
        "reviewThreads(first:100){nodes{id isResolved isOutdated path line "
        "comments(first:50){nodes{databaseId author{login} body createdAt url}}}} "
        "commits(last:1){nodes{commit{oid statusCheckRollup{state contexts(first:100){nodes{"
        "__typename ... on CheckRun{name status conclusion detailsUrl databaseId startedAt "
        "completedAt "
        "isRequired(pullRequestNumber:NUMBER) checkSuite{workflowRun{databaseId}}} "
        "... on StatusContext{context state targetUrl isRequired(pullRequestNumber:NUMBER)}"
        "}}}}}}}}}"
    )

    async def pr_details(self, repo: str, number: int) -> dict:
        """A PR as the shepherd reads it, in one GraphQL query: its state, head and base (with
        their repositories), checks (each by its latest run, with isRequired), review decision
        and threads, merge state, labels, and the account's permission on the repository.
        Unknown stays unknown: a field GitHub did not give is None, never a guess."""
        owner, name = repo.split("/", 1)
        query = self.DETAILS.replace("NUMBER", str(int(number)))
        found = await self.graphql(repo, query, owner=owner, name=name)
        if found.get("errors") and not (found.get("data") or {}).get("repository"):
            raise RuntimeError(str(found["errors"][0].get("message", "GitHub refused"))[:300])
        repository = (found.get("data") or {}).get("repository") or {}
        pull = repository.get("pullRequest")
        if not pull:
            raise RuntimeError(f"HTTP 404: {repo}#{number} not found")
        head_repo = pull.get("headRepository") or {}
        commit = ((pull.get("commits") or {}).get("nodes") or [{}])[-1].get("commit") or {}
        rollup = commit.get("statusCheckRollup") or {}
        checks = []
        for node in (rollup.get("contexts") or {}).get("nodes") or []:
            if node.get("__typename") == "CheckRun":
                run = ((node.get("checkSuite") or {}).get("workflowRun") or {}).get("databaseId")
                checks.append({
                    "name": node.get("name") or "", "kind": "check",
                    "status": (node.get("status") or "").upper(),
                    "conclusion": (node.get("conclusion") or "").upper(),
                    "required": node.get("isRequired"), "url": node.get("detailsUrl") or "",
                    "id": node.get("databaseId"), "run": run,
                    "started_at": node.get("startedAt") or "",
                    "completed_at": node.get("completedAt") or "",
                })  # fmt: skip
            elif node.get("__typename") == "StatusContext":
                state = (node.get("state") or "").upper()
                checks.append({
                    "name": node.get("context") or "", "kind": "status",
                    "status": "COMPLETED" if state not in {"PENDING", "EXPECTED"} else "PENDING",
                    "conclusion": {"SUCCESS": "SUCCESS", "FAILURE": "FAILURE",
                                   "ERROR": "ERROR"}.get(state, ""),
                    "required": node.get("isRequired"), "url": node.get("targetUrl") or "",
                    "id": None, "run": None,
                })  # fmt: skip
        # A check GitHub never started is CI that did not run: nothing to fix (Shepherd.failing).
        await self.not_run(repo, checks)
        threads_found = []
        for node in (pull.get("reviewThreads") or {}).get("nodes") or []:
            comments = [
                {
                    "id": item.get("databaseId"),
                    "author": ((item.get("author") or {}).get("login") or "").lower(),
                    "body": unmarked(item.get("body"))[:4000],
                    "at": item.get("createdAt") or "",
                    "url": item.get("url") or "",
                }
                for item in (node.get("comments") or {}).get("nodes") or []
            ]
            threads_found.append({
                "id": node.get("id") or "", "resolved": bool(node.get("isResolved")),
                "outdated": bool(node.get("isOutdated")), "path": node.get("path") or "",
                "line": node.get("line"), "comments": comments,
            })  # fmt: skip
        reviews = [
            {
                "author": ((node.get("author") or {}).get("login") or "").lower(),
                "state": node.get("state") or "",
                "commit": (node.get("commit") or {}).get("oid") or "",
                "at": node.get("submittedAt") or "",
            }
            for node in (pull.get("latestOpinionatedReviews") or {}).get("nodes") or []
        ]
        return {
            "repo": (repository.get("nameWithOwner") or repo).lower(),
            "repo_id": repository.get("databaseId"),
            "permission": repository.get("viewerPermission"),
            "default_branch": (repository.get("defaultBranchRef") or {}).get("name"),
            "number": pull.get("number") or int(number),
            "state": pull.get("state") or "",
            "merged": bool(pull.get("merged")),
            "draft": bool(pull.get("isDraft")),
            "title": (pull.get("title") or "")[:200],
            "url": pull.get("url") or f"https://github.com/{repo}/pull/{number}",
            "updated": pull.get("updatedAt") or "",
            "created": pull.get("createdAt") or "",
            "author": ((pull.get("author") or {}).get("login") or "").lower(),
            "head": pull.get("headRefOid") or "",
            "head_ref": pull.get("headRefName") or "",
            "head_repo": (head_repo.get("nameWithOwner") or "").lower(),
            "head_repo_id": head_repo.get("databaseId"),
            "head_default": (head_repo.get("defaultBranchRef") or {}).get("name"),
            "base": pull.get("baseRefOid") or "",
            "base_ref": pull.get("baseRefName") or "",
            "fork": bool(pull.get("isCrossRepository")),
            "merge_state": pull.get("mergeStateStatus") or "",
            "review": pull.get("reviewDecision") or "",
            "labels": [n.get("name") or "" for n in (pull.get("labels") or {}).get("nodes") or []],
            "requested": [
                ((n.get("requestedReviewer") or {}).get("login") or "").lower()
                for n in (pull.get("reviewRequests") or {}).get("nodes") or []
                if (n.get("requestedReviewer") or {}).get("login")
            ],
            "reviews": reviews,
            "threads": threads_found,
            "checks": checks,
            "checks_head": commit.get("oid") or "",
        }

    async def stacked_on(self, repo: str, branch: str) -> int | None:
        """How many open PRs are based on this branch (a PR on it is stacked under them); None
        when it could not be read."""
        path = f"repos/{repo}/pulls?base={quote(branch, safe='')}&state=open&per_page=5"
        try:
            return len(json.loads(await self.gh("api", path)) or [])
        except (RuntimeError, ValueError):
            return None

    async def branch_protected(self, repo: str, branch: str) -> bool | None:
        """Whether GitHub says the branch is protected; None when it could not be read."""
        path = f"repos/{repo}/branches/{quote(branch, safe='')}"
        try:
            found = json.loads(await self.gh("api", path))
        except (RuntimeError, ValueError):
            return None
        value = found.get("protected") if isinstance(found, dict) else None
        return value if isinstance(value, bool) else None

    async def branch_rules(self, repo: str, branch: str) -> list[dict] | None:
        """The rules of rulesets that apply to the branch ([] for none); None when unreadable.
        None either on a private repository whose plan has no rulesets (GitHub Free): GitHub
        answers that the feature needs another plan, so no ruleset applies there."""
        path = f"repos/{repo}/rules/branches/{quote(branch, safe='')}"
        try:
            found = json.loads(await self.gh("api", path))
        except RuntimeError as exc:
            return [] if NO_RULESETS.search(str(exc)) else None
        except ValueError:
            return None
        return (
            [rule for rule in found if isinstance(rule, dict)] if isinstance(found, list) else None
        )

    VOICES = """query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { pullRequest(number: NUMBER) {
    author { login __typename }
    comments(first: 100) { pageInfo { hasNextPage } nodes { author { login __typename } } }
    reviews(first: 100) { pageInfo { hasNextPage } nodes { author { login __typename } } }
    reviewThreads(first: 100) { pageInfo { hasNextPage } nodes {
      comments(first: 100) { pageInfo { hasNextPage } nodes { author { login __typename } } } } }
  } }
}"""

    async def voices(self, repo: str, number: int) -> dict[str, bool] | None:
        """Everyone who wrote on a PR, by login (lowercased): its author, and the authors of its
        conversation comments, reviews and line comments; True for a GitHub App's bot (installed
        on the repository by its admins). None when not all of it could be read."""
        owner, name = repo.split("/", 1)
        query = self.VOICES.replace("NUMBER", str(int(number)))
        try:
            found = await self.graphql(repo, query, owner=owner, name=name)
        except (RuntimeError, ValueError):
            return None
        pull = ((found.get("data") or {}).get("repository") or {}).get("pullRequest")
        if not pull or found.get("errors"):
            return None
        voices: dict[str, bool] = {}
        threads = pull.get("reviewThreads") or {}
        if (threads.get("pageInfo") or {}).get("hasNextPage"):
            return None  # More than one page of them: not all read.
        lists = [pull.get(field) or {} for field in ("comments", "reviews")]
        lists.append(pull.get("latestOpinionatedReviews") or {})
        lists += [thread.get("comments") or {} for thread in threads.get("nodes") or []]
        authors = [pull.get("author")]
        for part in lists:
            if (part.get("pageInfo") or {}).get("hasNextPage"):
                return None
            authors += [node.get("author") for node in part.get("nodes") or []]
        for author in authors:
            # (No author: a deleted account, GitHub's "ghost": not known to have write access.)
            login = ((author or {}).get("login") or "ghost").lower()
            voices[login] = (author or {}).get("__typename") == "Bot"
        return voices

    async def permission(self, repo: str, login: str) -> str | None:
        """Someone's permission on the repository (admin, maintain, write, triage, read, none);
        None when it could not be read."""
        path = f"repos/{repo}/collaborators/{quote(login, safe='')}/permission"
        try:
            found = json.loads(await self.gh("api", path))
        except (RuntimeError, ValueError):
            return None
        role = (
            (found.get("role_name") or found.get("permission")) if isinstance(found, dict) else None
        )
        return str(role).lower() if role else None

    async def failed_runs(self, repo: str, sha: str) -> list[dict]:
        """The workflow runs on a commit that failed, each with its failed jobs."""
        found = json.loads(
            await self.gh("api", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=50")
        )
        runs = []
        for run in (found or {}).get("workflow_runs") or []:
            if run.get("conclusion") not in FAILED:
                continue
            jobs = json.loads(
                await self.gh(
                    "api", f"repos/{repo}/actions/runs/{int(run['id'])}/jobs?filter=latest"
                )
            )
            runs.append({
                "id": int(run["id"]), "name": run.get("name") or "",
                "attempt": run.get("run_attempt") or 1, "conclusion": run.get("conclusion"),
                "event": run.get("event") or "", "path": run.get("path") or "",
                "url": run.get("html_url") or "",
                "jobs": [
                    {"id": job.get("id"), "name": job.get("name") or "",
                     "conclusion": job.get("conclusion") or "",
                     "steps": [
                         {"name": step.get("name") or "", "conclusion": step.get("conclusion")}
                         for step in job.get("steps") or []
                         if step.get("conclusion") in FAILED
                     ]}
                    for job in (jobs or {}).get("jobs") or []
                    if job.get("conclusion") in FAILED
                ],
            })  # fmt: skip
        return runs

    async def failed_log(self, repo: str, run_id: int, most: int = 2000) -> str:
        """The logs of a run's failed jobs, at most `most` lines per job."""
        text = await self.gh("run", "view", str(int(run_id)), "--log-failed", "--repo", repo)
        kept: dict[str, list[str]] = {}
        for line in text.splitlines():
            job = line.split("\t", 1)[0]
            lines = kept.setdefault(job, [])
            if len(lines) < most:
                lines.append(line)
        return "\n".join(line for lines in kept.values() for line in lines)

    async def not_run(self, repo: str, checks: list[dict]) -> int:
        """Marks each check GitHub refused to start (the account's Actions minutes or spending
        limit used up, the account locked): `not_run` says why (receipts.not_run_why). Only a
        check that failed within seconds is looked into, by its annotations, once per check run
        (the answer is kept); one that cannot be read now stays as it is. How many it marked."""
        kept = json.loads(self.store.get("checksnotrun") or "{}")
        marked, read = 0, False
        for check in checks:
            if not receipts.failed_at_once(check):
                continue
            key = f"{repo.lower()}:{receipts.check_run_id(check)}"
            if key not in kept:
                try:
                    found = await self.annotations(repo, int(key.rsplit(":", 1)[1]))
                except Exception:
                    logger.info("Could not read the annotations of %s.", key, exc_info=True)
                    continue
                kept[key] = receipts.not_run_why(item["message"] for item in found)
                read = True
            if kept[key]:
                check["not_run"] = kept[key]
                marked += 1
        if read:
            self.store.set("checksnotrun", json.dumps(dict(list(kept.items())[-NOT_RUN_KEPT:])))
        return marked

    async def annotations(self, repo: str, check_id: int) -> list[dict]:
        found = json.loads(
            await self.gh("api", f"repos/{repo}/check-runs/{int(check_id)}/annotations")
        )
        return [
            {
                "path": item.get("path") or "",
                "line": item.get("start_line"),
                "level": item.get("annotation_level") or "",
                "message": (item.get("message") or "")[:1000],
            }
            for item in found or []
            if isinstance(item, dict)
        ][:50]

    async def run_attempt(self, repo: str, run_id: int) -> int | None:
        try:
            found = json.loads(await self.gh("api", f"repos/{repo}/actions/runs/{int(run_id)}"))
        except (RuntimeError, ValueError):
            return None
        return int(found.get("run_attempt") or 1) if isinstance(found, dict) else None

    async def ref_head(self, repo: str, branch: str) -> str | None:
        """The commit a branch is at on GitHub; None when it could not be read."""
        path = f"repos/{repo}/git/ref/heads/{quote(branch, safe='/')}"
        try:
            found = json.loads(await self.gh("api", path))
        except (RuntimeError, ValueError):
            return None
        return ((found or {}).get("object") or {}).get("sha") if isinstance(found, dict) else None

    async def requested_reviewers(self, repo: str, number: int) -> list[str]:
        found = json.loads(
            await self.gh("api", f"repos/{repo}/pulls/{int(number)}/requested_reviewers")
        )
        return [(user.get("login") or "").lower() for user in (found or {}).get("users") or []]

    async def search_mine(self) -> list[dict]:
        """The owner's open PRs on github.com, as each signed-in account sees them (its own
        search), newest first: {repo, number, title, url, draft, updated, account}."""
        found: dict[str, dict] = {}
        fields = "repository,number,title,url,isDraft,updatedAt,createdAt"
        for account in await self.signed_in():
            login = account["login"]
            try:
                token = "" if account["active"] else await self.token(login)
                text = await self.raw(
                    "search", "prs", "--author=@me", "--state=open", "--sort=updated",
                    "--limit", "100", "--json", fields, **({"token": token} if token else {}),
                )  # fmt: skip
            except RuntimeError:
                logger.info("Could not search %s's open PRs.", login, exc_info=True)
                continue
            for item in json.loads(text or "[]"):
                repo = ((item.get("repository") or {}).get("nameWithOwner") or "").lower()
                if not repo:
                    continue
                key = f"{repo}#{int(item['number'])}"
                found.setdefault(key, {
                    "repo": repo, "number": int(item["number"]),
                    "title": (item.get("title") or "")[:200], "url": item.get("url") or "",
                    "draft": bool(item.get("isDraft")), "updated": item.get("updatedAt") or "",
                    "created": item.get("createdAt") or "", "account": login.lower(),
                })  # fmt: skip
        return sorted(found.values(), key=lambda pr: pr["updated"], reverse=True)

    REVIEWED_LIMIT = 50

    async def search_reviewed(self) -> tuple[list[dict], bool]:
        """Open PRs each signed-in account reviewed (shepherd's follow-ups, prwork.py), newest
        first: {repo, number, title, url, author, updated, account}; and whether that is all of
        them (False when an account's search failed or reached its limit, or none is signed
        in)."""
        found: dict[str, dict] = {}
        fields = "repository,number,title,url,author,updatedAt"
        accounts = await self.signed_in()
        complete = bool(accounts)
        for account in accounts:
            login = account["login"]
            try:
                token = "" if account["active"] else await self.token(login)
                text = await self.raw(
                    "search", "prs", "--reviewed-by=@me", "--state=open", "--sort=updated",
                    "--limit", str(self.REVIEWED_LIMIT), "--json", fields,
                    **({"token": token} if token else {}),
                )  # fmt: skip
                items = json.loads(text or "[]")
            except (RuntimeError, ValueError):
                logger.info("Could not search the PRs %s reviewed.", login, exc_info=True)
                complete = False
                continue
            if len(items) >= self.REVIEWED_LIMIT:
                complete = False
            for item in items:
                repo = ((item.get("repository") or {}).get("nameWithOwner") or "").lower()
                if not repo:
                    continue
                found.setdefault(f"{repo}#{int(item['number'])}", {
                    "repo": repo, "number": int(item["number"]),
                    "title": (item.get("title") or "")[:200], "url": item.get("url") or "",
                    "author": ((item.get("author") or {}).get("login") or "").lower(),
                    "updated": item.get("updatedAt") or "", "account": login.lower(),
                })  # fmt: skip
        return sorted(found.values(), key=lambda pr: pr["updated"], reverse=True), complete

    async def bound(
        self,
        login: str,
        *arguments: str,
        payload: dict | None = None,
        gate: Callable[[], None] | None = None,
    ) -> str:
        """A write as exactly this account: its token asked of gh afresh, its identity checked
        with GitHub, and never another account tried (the shared routing is not used). `gate`:
        called last before it is sent, nothing awaited after it (it raises to stop the write)."""
        if not login:
            raise RuntimeError("No account is bound to this write.")
        try:
            token = (
                await self.raw("auth", "token", "--hostname", "github.com", "--user", login)
            ).strip()
        except RuntimeError as exc:
            raise RuntimeError(f"{login} is not signed in to gh on this computer.") from exc
        me = json.loads(await self.raw("api", "user", "--jq", "{login: .login}", token=token))
        if (me.get("login") or "").lower() != login.lower():
            raise RuntimeError(f"gh's token for {login} is another account's.")
        if gate:
            gate()
        return await self.raw(*arguments, payload=payload, token=token)

    async def bound_user(self, login: str) -> tuple[str, int]:
        """As `bound`'s check: the account's token asked of gh afresh and its identity checked
        with GitHub (never another account, nor the shared routing), with its numeric id, which
        a share link binds its card to (logins can be renamed). (token, id)."""
        if not login:
            raise RuntimeError("No account is bound to this write.")
        try:
            token = (
                await self.raw("auth", "token", "--hostname", "github.com", "--user", login)
            ).strip()
        except RuntimeError as exc:
            raise RuntimeError(f"{login} is not signed in to gh on this computer.") from exc
        if not token:
            raise RuntimeError(f"gh did not return a token for {login}.")
        me = json.loads(
            await self.raw(
                "api",
                "user",
                "--hostname",
                "github.com",
                "--jq",
                "{login: .login, id: .id}",
                token=token,
            )
        )
        if (me.get("login") or "").lower() != login.lower() or not isinstance(me.get("id"), int):
            raise RuntimeError(f"gh's token for {login} is another account's.")
        return token, me["id"]

    async def bound_token(self, login: str) -> str:
        """The bound account's token, its identity checked (for git's push)."""
        token = (
            await self.raw("auth", "token", "--hostname", "github.com", "--user", login)
        ).strip()
        me = json.loads(await self.raw("api", "user", "--jq", "{login: .login}", token=token))
        if (me.get("login") or "").lower() != login.lower():
            raise RuntimeError(f"gh's token for {login} is another account's.")
        return token
