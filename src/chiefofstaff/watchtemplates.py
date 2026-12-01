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

from .models import REPO_PLACEHOLDER, Watch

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
            hint="Write the owner's standup as they would post it to their team: Done, Next and "
            "Blocked, a few short first-person lines each (at most 10 lines in all), plain "
            "words, in the language the owner writes in; leave out a part with nothing in it. "
            "Use the facts from Chief of Staff's record below and, when gh is here, the "
            "owner's own PRs merged, opened or reviewed since then (gh search prs "
            "--author=@me --updated '>=<day>', gh search prs --reviewed-by=@me …). Do not "
            "invent work. It is for the owner to read and post themself.",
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


def of(watch: Watch) -> Template | None:
    return TEMPLATES.get(watch.template)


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
    """The owner's repositories as Chief of Staff knows them: those GitHub reviews watches,
    then those of the PRs its workers made or followed, the most recent first."""
    found = list(store.settings().github_repos)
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
    return Watch.model_construct(
        what=what, how="", enabled=True, template=template.id, waited=template.waited,
        at=template.at,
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


def standup_facts(runtime: Runtime, since: float, until: float) -> str:
    """What the record says of the owner's work through Chief of Staff since `since`: what
    finished, what runs now, what waits for them (as Home's Needs you counts it)."""
    from .digest import finished_tasks, names, needs, waiting_parts
    from .store import HELPERS

    store = runtime.store
    finished = finished_tasks(store, since, until)
    running = store.all(
        f"""SELECT id, title FROM tasks WHERE status='running' AND session_id NOT IN ({HELPERS})
        AND session_id IN (SELECT id FROM sessions WHERE role='worker') ORDER BY created_at""",  # noqa: S608
    )
    found = needs(runtime)
    lines = [
        "Facts from Chief of Staff's record (the owner's work through it) for that time:",
        f"- Finished: {names(finished, 8) if finished else 'nothing'}",
        f"- Running now: {names(running, 8) if running else 'nothing'}",
        "- Waiting for the owner: " + (" · ".join(waiting_parts(found)) or "nothing"),
    ]
    if failed := found.tasks("failed"):
        lines.append(f"- Failed: {names(failed, 8)}")
    return "\n".join(lines)
