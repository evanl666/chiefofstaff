"""*While you were away* (autopilot.md §2.4): one card at the end of the Router's chat when a run
ends, stored with its message (the same in every tab), drawn by the daily summary's component.

What it did and left, in a few groups (P1: *Done*, *Decided for you*, *Waiting for you*; since
0.1.80 *Allowed once*: each command it allowed, its worker and why its card asked; since 0.1.81
*Followed up*: each time it told a worker to go on, with the steps it added; *Replied on
Slack*: each reply it sent for the owner, where), one line each
with one action, under each answer or acceptance one quiet *then:* line with what its worker did
next; the credits it spent; one line on how workers ran (as the owner's setting for workers has
them). A daily summary or a Focus summary due during the run is folded into it:
never two cards for the same hours. Nothing happened and nothing waits: one quiet line."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import grammar
from .followups import FOLLOWED
from .logbook import sources_of

if TYPE_CHECKING:
    from .core import Autopilot

# Each group: its kinds, its name, and each row's action.
GROUPS = (
    ("Done", ("accepted", "released", "nudged")),
    ("Decided for you", ("answered", "decided")),
    ("Allowed once", ("allowed",)),
    ("Followed up", (FOLLOWED,)),
    ("Replied on Slack", ("replied",)),
    ("Waiting for you", ("parked", "not-done")),
)
ACTION = {"accepted": "Undo", "decided": "Change", "parked": "Answer", "not-done": "Review",
          "replying": "Cancel"}  # fmt: skip
# What a withdrawal gives back to the owner (Logbook.give_back; an Allow once taken back as it
# stopped: permissions.take_back_oks; a Slack reply it didn't send: replies.py): their question
# or card again; a follow-up only where it answered one (gives_back).
GIVEN_BACK = ("answered", "decided", "allowed", FOLLOWED, "replying")
# Rows a group shows before *View all*.
SHOWN = 3


def window(started: str | None, ended: str | None) -> str:
    """2:10 to 6:00 PM, as "2:10 \u2013 6:00 PM" (one time when they are the same minute, the day
    with each when they differ)."""

    def at(value: str | None) -> datetime | None:
        try:
            return datetime.fromisoformat(value).astimezone() if value else None
        except ValueError:
            return None

    start, end = at(started), at(ended) or datetime.now().astimezone()
    if start is None:
        return ""

    def shown(moment: datetime) -> str:
        half = "AM" if moment.hour < 12 else "PM"
        return f"{moment.hour % 12 or 12}:{moment.minute:02d} {half}"

    if start.date() == end.date():
        first, last = shown(start), shown(end)
        if first == last:
            return first
        if first[-2:] == last[-2:]:
            first = first[:-3]
        return f"{first} \u2013 {last}"
    return f"{start.strftime('%a')} {shown(start)} \u2013 {end.strftime('%a')} {shown(end)}"


def gives_back(entry: dict) -> bool:
    """Whether its withdrawal gives the owner something back (GIVEN_BACK): a follow-up only
    where it answered a question or a card of theirs."""
    if entry["kind"] == FOLLOWED:
        return not str(entry.get("subject") or "").startswith("task:")
    return entry["kind"] in GIVEN_BACK


def still_waits(autopilot: Autopilot, entry: dict) -> bool:
    """A parked item still waits for the owner (not answered or settled since)."""
    store = autopilot.store
    kind, _, ref = (entry.get("subject") or "").partition(":")
    if kind == "card":
        draft = store.one("SELECT session_id, kind, status FROM drafts WHERE id=?", (ref,))
        if not draft:
            return False
        if draft["kind"] in {"decision", "command", "slack"}:
            return draft["status"] == "pending"
        # A question card answered for its turn: it waits as a question under Needs you.
        return bool(store.get(f"ownerq:{draft['session_id']}:{entry.get('task_id') or ''}"))
    if kind == "question":
        return bool(store.get(f"ownerq:{ref}"))
    if kind == "task":
        found = store.one("SELECT status FROM tasks WHERE id=?", (ref,))
        return (found or {}).get("status") == "review"
    return True


def withdrawn_of(entries: list[dict]) -> dict[str, str]:
    """What never went out (Stop, a restart: its `withdrawn` entry), and why: never said done
    or decided for the owner; an answer or a decision is theirs again (GIVEN_BACK)."""
    return {
        entry["of"]: str((entry.get("why") or {}).get("reason") or "").rstrip(".")
        for entry in entries
        if entry["kind"] == "withdrawn" and entry["of"]
    }


def action_of(autopilot: Autopilot, entry: dict) -> str:
    """What its row offers: Undo only while the task holds the result it accepted (the owner's
    later acceptance, a later result, is never undone from here); Cancel while a Slack reply
    waits to go out or is being sent."""
    if entry["kind"] == "replying":
        waiting = any(item["entry"] == entry["id"] for item in autopilot.pending_replies())
        return "Cancel" if waiting else ""
    if entry["kind"] == "accepted":
        task = autopilot.runtime.tasks.find(entry["task_id"]) if entry["task_id"] else None
        if not task or autopilot.accepted_entry(task) != entry["id"]:
            return ""
    return ACTION.get(entry["kind"], "Open")


def card(autopilot: Autopilot, run: dict) -> tuple[str, dict[str, Any]]:
    """The card's text (what the Router and notifications read) and its parts (the page's)."""
    book, store = autopilot.book, autopilot.store
    entries = book.entries(run_id=run.get("id", ""), limit=100000)
    since = run.get("summarized") or ""
    shown = [entry for entry in entries if not since or entry["at"] >= since]
    later = {}
    for entry in entries:
        if entry["kind"] == "after" and entry["of"]:
            for source in sources_of(entry):
                later.setdefault(source, []).append(entry["title"].removeprefix("then: "))
    groups = []
    counts = {"done": 0, "left": 0}
    withdrawn = withdrawn_of(entries)
    for name, kinds in GROUPS:
        rows = []
        for entry in shown:
            given_back = entry["id"] in withdrawn and gives_back(entry)
            if entry["id"] in withdrawn and not given_back:
                continue  # Never went out, nothing of the owner's in it (a note): not done.
            if name == "Waiting for you":
                if entry["kind"] not in kinds and not given_back:
                    continue
                if not still_waits(autopilot, entry):
                    continue
            elif entry["kind"] not in kinds or given_back:
                continue
            undone = bool(book.entries(of=entry["id"], kinds=("undone",), limit=1))
            # Under *Waiting for you*, what waits and why ("Set aside" is the group's name).
            text, action = entry["title"], "" if undone else action_of(autopilot, entry)
            if given_back:
                payload = entry.get("payload") or {}
                asked = payload.get("question") or entry["title"]
                text, action = f"“{asked[:120]}”: {withdrawn[entry['id']]}", ACTION["parked"]
                if entry["kind"] == "allowed" and payload.get("named"):
                    worker = payload.get("worker") or "its worker"
                    text = f"`{payload['named']}` for “{worker}”: {withdrawn[entry['id']]}"
                if entry["kind"] == "replying":
                    where = payload.get("where") or "your Slack reply"
                    text = f"{where[:1].upper()}{where[1:]}: {withdrawn[entry['id']]}"
            elif name == "Waiting for you":
                text = text.removeprefix("Set aside ")
            rows.append({
                "entry": entry["id"], "text": text, "kind": entry["kind"],
                "action": action,
                "then": "; ".join(later.get(entry["id"], [])[-2:]),
                "undone": undone, "task_id": entry["task_id"], "subject": entry["subject"],
            })  # fmt: skip
        if rows:
            groups.append({"name": name, "rows": rows, "more": max(0, len(rows) - SHOWN)})
            counts["left" if name == "Waiting for you" else "done"] += len(rows)
    usual = "act on their own" if store.settings().worker_yolo else "ask before changing things"
    settings_line = f"Workers kept your usual setting: {usual}."
    folded = [line for line in (store.get(f"autopilot:folded:{run.get('id', '')}") or "").split(
        "\n\n") if line]  # fmt: skip
    spent = round(autopilot.spent_today(), 1)
    cap = store.settings().autopilot_credits
    moment = datetime.now().astimezone()
    ended = run.get("ended_at")
    when = window(run.get("started_at"), ended)
    if not counts["done"] and not counts["left"]:
        end = datetime.fromisoformat(ended).astimezone() if ended else moment
        text = f"Autopilot ended at {grammar.clock(end, moment, 'en')}: nothing came up."
    else:
        did = f"did {counts['done']} thing{'s' if counts['done'] != 1 else ''}"
        left = f"left {counts['left']} for you"
        shares = ((did, counts["done"]), (left, counts["left"]))
        what = " and ".join(part for part, count in shares if count)
        text = f"Autopilot {what}. {spent:g} of {cap:g} credits."
    lines = [f"While you were away · {when}", text]
    if counts["done"] or counts["left"]:
        lines.append(settings_line)
    for group in groups:
        lines.append(group["name"])
        lines += [f"{'•' if group['name'] == 'Waiting for you' else '✓'} {row['text']}"
                  for row in group["rows"][:SHOWN]]  # fmt: skip
    lines += folded
    parts = {
        "run": run.get("id"), "window": when, "started_at": run.get("started_at"),
        "ended_at": ended, "ended_by": run.get("ended_by"), "said": text,
        "settings": settings_line if counts["done"] or counts["left"] else "",
        "groups": groups, "folded": folded, "credits": {"spent": spent, "cap": cap},
        "quiet": not counts["done"] and not counts["left"],
    }  # fmt: skip
    return (text if parts["quiet"] and not folded else "\n".join(lines)), parts
