"""Ready-made watches (Settings → Connections → Watches, and Home's first run): a few watches the
owner adds with one click and edits, instead of writing one from scratch. Each says what it
checks, how often and what it does (static/watchtemplates.js has those words); none sends
anything as the owner: what it finds becomes a draft, a card or a note to them.

Three kinds run them:
- "scan": one of the connector's watches (connector.py), with the template's way to look;
- "report": the connector writes a short report at a time on weekdays (or on Run now), posted
  to the owner only, in Home's chat;
- "record": from Chief of Staff's own record, without a model (Unreviewed agent work).
A watch the owner wrote is a scan; one of a kind only a newer version knows waits for an update.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from .models import DEFAULT_PREFIX, REPO_PLACEHOLDER, Watch

if TYPE_CHECKING:
    from .runtime import Runtime
    from .store import Store

# "newer": a kind a newer version saved that this one can't run (models.with_kind): it waits.
Kind = Literal["scan", "report", "record", "newer"]


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    kind: Kind
    # The watch's words as added: {repos} is the owner's repositories, {repo} the first.
    what: str
    waited: int = 0
    at: str = ""
    # For the connector: how to run it.
    hint: str = ""


TEMPLATES = {
    template.id: template
    for template in (
        Template(
            "replies",
            "Replies you owe",
            "scan",
            "Slack DMs and mentions that ask me something and that I have not answered",
            waited=4,
            hint="In Slack (DMs, and messages that mention the owner): only what asks the owner "
            "something (a question, a request); read each thread or DM, and when the owner "
            "wrote there after it, it is answered (owner_replied).",
        ),
        Template(
            "unreviewed",
            "Unreviewed agent work",
            "record",
            "Finished results that wait for my review",
            waited=24,
        ),
        Template(
            "release",
            "Release readiness",
            "report",
            "Release readiness of {repo}: open PRs, CI on the default branch, and the "
            "changelog against the commits since the last release",
            at="16:00",
            hint="With gh's read commands only: the repository's open PRs with their CI and "
            "review state (gh pr list --state open --json number,title,url,isDraft,"
            "reviewDecision,statusCheckRollup), CI on its default branch (gh run list --branch "
            "<default> --limit 5), its latest release or tag (gh release list --limit 1), the "
            "commits since then (gh api repos/<repo>/compare/<tag>...<default>) and the "
            "changelog's unreleased part (gh api repos/<repo>/contents/CHANGELOG.md, or the "
            "file it keeps). Start with one line: Ready to release, or Not yet and the main "
            "reason. Then a short list: each open PR (number, title, CI, review), the default "
            "branch's CI, and the commits since the last release that the changelog does not "
            "mention, with links. When gh cannot read the repository, say so in one line.",
        ),
        Template(
            "standup",
            "Standup",
            "report",
            "My standup: what I got done since the last one, what is next, and what is blocked",
            at="09:30",
            hint="Give report_watch the standup's done and next_steps as short first-person "
            "lines in the owner's language, without headings or Markdown. Leave text empty. "
            "Chief of Staff adds Blocked from the open questions and tasks when you hand it in; "
            "do not infer blockers from task titles or earlier reports. Put any access limit "
            "in problems. "
            "Use the facts from Chief of Staff's record below and, when gh is here, the "
            "owner's own PRs merged, opened or reviewed since then (gh search prs "
            "--author=@me --updated '>=<day>', gh search prs --reviewed-by=@me …). Do not "
            "invent work. It is for the owner to read and post themself.",
        ),
        Template(
            "requests",
            "Requests from me",
            "scan",
            "My requests to Chief of Staff, written in my own Slack self-DM",
            # How it runs names the owner's self-DM and prefix: Connector.request_hint.
        ),
        Template(
            "issues",
            "New issues on your repos",
            "scan",
            "New issues, and comments on issues, by others on {repos}",
            hint="With gh's read commands only (gh issue list --repo <repo> --search "
            "'updated:>=<day>', gh api 'repos/<repo>/issues/comments?since=<time>'): new issues "
            "and new comments on issues by others, not the owner's own nor bots'. One the owner "
            "commented on after it is answered (owner_replied). Its key: its URL.",
        ),
    )
}
REPO = re.compile(r"(?<![\w.-])([\w.-]+/[\w.-]+)#\d+")
# A watch the owner wrote that asks what Requests from me does (before 0.1.74, its finds could only
# be untrusted events, which start nothing): by its name, or its words about their self-DM and the
# prefix their requests start with.
LOOKALIKE_NAME = re.compile(r"\brequests? from me\b", re.IGNORECASE)
SELF_DM = re.compile(
    r"self[- ]?dm|(?:my )?own (?:slack )?(?:dm|direct message)|dms? (?:with|to) myself",
    re.IGNORECASE,
)
PREFIX_SAID = re.compile(
    r"\b(?:start|begin)(?:s|ning|ing)? with\s+[\"\u201c'\u2018`]?(@?[A-Za-z0-9][\w.-]{1,38}:?)",
    re.IGNORECASE,
)


def of(watch: Watch) -> Template | None:
    return TEMPLATES.get(watch.template)


def tool_named(watch: Watch) -> str:
    """The tool a watch in words names, in a few words (Glean search, when its words name Glean;
    else its How when short), never its long instructions."""
    how = " ".join(watch.how.split())
    if "glean" in f"{watch.what} {how}".casefold():
        return "Glean search"
    return how if len(how) <= 40 else ""


def lookalike(watch: Watch) -> str | None:
    """A watch the owner wrote that does Requests from me's job: the prefix its words name (""
    when they name none); None for any other watch."""
    if watch.template or watch.kept:
        return None
    words = f"{watch.what} {watch.how}"
    said = PREFIX_SAID.search(words)
    if LOOKALIKE_NAME.search(words) or (SELF_DM.search(words) and said):
        return said.group(1) if said else ""
    return None


def kind(watch: Watch) -> Kind:
    """How a watch runs: one the owner wrote is a scan; one of a kind a newer version saved
    runs not at all here (never as a scan of its words)."""
    template = of(watch)
    if template:
        return template.kind
    return "newer" if watch.kept else "scan"


def scans(watch: Watch) -> bool:
    return watch.enabled and kind(watch) == "scan"


def known_repos(store: Store, limit: int = 3) -> list[str]:
    """The owner's repositories as Chief of Staff knows them: those whose PRs it reviews
    (Settings → Pull requests), then those of the PRs its workers made or followed, the most
    recent first."""
    found = list(store.settings().pr_review_repos)
    rows = store.all(
        "SELECT key AS thread, created_at AS at FROM triggers WHERE source='github' "
        "UNION ALL SELECT thread, strftime('%Y-%m-%dT%H:%M:%S', touched, 'unixepoch') AS at "
        "FROM subscriptions WHERE thread LIKE 'github:%' ORDER BY at DESC LIMIT 500"
    )
    for row in rows:
        match = REPO.search(row["thread"] or "")
        if match and (repo := match.group(1).lower()) not in found:
            found.append(repo)
    return found[:limit]


def filled(template: Template, store: Store) -> Watch:
    """The watch one click adds: the template's words, with the owner's repositories (or the
    place to name one, which Settings asks them to fill in)."""
    repos = known_repos(store)
    what = template.what.replace("{repos}", ", ".join(repos) or REPO_PLACEHOLDER).replace(
        "{repo}", repos[0] if repos else REPO_PLACEHOLDER
    )
    requests = template.id == "requests"
    return Watch.model_construct(
        what=what, how="", enabled=True, template=template.id, waited=template.waited,
        at=template.at, channel="", user="", prefix=DEFAULT_PREFIX if requests else "",
    )  # fmt: skip


def report_due(watch: Watch, ran_on: str, moment: datetime, timed: float = 0) -> bool:
    """A report watch runs once each weekday, at its time or as soon after it as Chief of Staff
    runs that day (`ran_on`: the day it last ran, ISO); not for a time that had passed when it
    was added or given that time (`timed`, seconds): that report starts at its next one."""
    if not watch.enabled or kind(watch) != "report" or not watch.at:
        return False
    local = moment.astimezone()
    if local.weekday() >= 5 or local.strftime("%H:%M") < watch.at:
        return False
    hour, minute = map(int, watch.at.split(":"))
    if timed > local.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp():
        return False
    return ran_on != local.date().isoformat()


def report_since(last: float, moment: datetime) -> float:
    """Where a report reads from: the last one, else the workday before (Friday, on a Monday)."""
    if last:
        return last
    local = moment.astimezone()
    return local.timestamp() - (3 if local.weekday() == 0 else 1) * 86400


def standup_work(store: Store, since: float, until: float) -> tuple[list[dict], list[dict]]:
    from .digest import finished_tasks
    from .store import HELPERS

    finished = finished_tasks(store, since, until)
    running = store.all(
        f"""SELECT id, title FROM tasks WHERE status='running' AND session_id NOT IN ({HELPERS})
        AND session_id IN (SELECT id FROM sessions WHERE role='worker') ORDER BY created_at""",  # noqa: S608
    )
    return finished, running


def standup_facts(runtime: Runtime, since: float, until: float) -> str:
    """Facts for Done and Next. Questions aren't a task title or a count of cards: Blocked
    reads the actual asks at publication, not this snapshot."""
    from .digest import Needs, names, needs, waiting_parts

    finished, running = standup_work(runtime.store, since, until)
    next_up = Needs(items=[
        item for item in needs(runtime).items
        if (item["kind"] == "task" and item["marker"] in {"review", "update"})
        or (item["kind"] == "card" and item["draft"]["kind"] not in {"question", "decision"})
        or item["kind"] in {"send", "note"}
    ])  # fmt: skip
    return "\n".join(
        [
            "Facts from Chief of Staff's record (the owner's work through it) for that time:",
            f"- Finished: {names(finished, 8) if finished else 'nothing'}",
            f"- Running now: {names(running, 8) if running else 'nothing'}",
            "- For the owner to follow up: " + (" · ".join(waiting_parts(next_up)) or "nothing"),
        ]
    )


def standup_blockers(runtime: Runtime) -> list[str]:
    """Only asks still live on their card/question and visible under Needs you. Neither a
    task title nor its old progress says what is still being asked."""
    from .digest import NEEDS_WORDS, PR_TO_FIX, item_key, needs

    found = needs(runtime)
    visible = {item_key(item) for item in found.items}
    live = runtime.ledger.live()
    live_refs = {ask["ref"] for ask in live}
    lines = []
    for item in found.of("card"):
        card = item["draft"]
        channel = {"decision": "decision", "question": "ask_user"}.get(card["kind"])
        if channel and (
            card["id"] in live_refs or not runtime.ledger.subject_of(channel, card["id"])
        ):
            # The current card, not an earlier version one of its workers joined. A filed
            # ask settled through another card is no longer live, even before delivery ends.
            lines.append(card["target"].get("question") or card["text"])
    for ask in live:
        if (
            ask["channel"] == "question"
            and visible.intersection(runtime.ledger.keys(ask))
            and (question := runtime.asks.owner_question(ask["ref"]))
        ):
            lines.append(question["text"])
    lines.extend(item["question"]["text"] for item in found.of("team"))
    markers = PR_TO_FIX | {
        "blocked",
        "failed",
        "stopped",
        "stalled",
        "check-failed",
        "runs-unknown",
        "reply-blocked",
    }
    for item in found.of("task"):
        if (marker := item["marker"]) in markers:
            why = "a required task did not finish" if marker == "blocked" else NEEDS_WORDS[marker]
            lines.append(f"“{item['task']['title']}”: {why}")
    return lines


def standup_text(
    runtime: Runtime,
    done: list[str],
    next_steps: list[str],
    problems: str,
) -> str:
    from .decisions import brief

    labels = {
        "Chinese": ("已完成", "下一步", "受阻", "说明"),
        "Japanese": ("完了", "次の予定", "障害", "注記"),
        "Korean": ("완료", "다음 단계", "차단 요인", "참고"),
    }.get(runtime.store.get("owner_language") or "", ("Done", "Next", "Blocked", "Note"))
    sections = []
    for label, items in zip(labels[:3], (done, next_steps, standup_blockers(runtime)), strict=True):
        lines = [f"- {brief(item, 400)}" for item in items[:6] if item.strip()]
        if len(items) > 6:
            lines.append(f"(+{len(items) - 6})")
        if lines:
            sections.append("\n".join([f"{label}:", *lines]))
    if sections and problems:
        sections.append(f"{labels[3]}: {problems}")
    return "\n\n".join(sections)
