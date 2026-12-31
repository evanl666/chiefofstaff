"""The Autopilot record as the page reads it (autopilot.md §10.4): every run, newest first, each
opening to its actions, one line each, unfolding to what, why, the evidence, exactly what, the
outcome and what its worker did next, with its one action. Opening it checks the chain."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .core import ACTIONS
from .followups import FOLLOWED
from .logbook import PARKED, UNDONE, sources_of
from .summary import ACTION, action_of, still_waits, withdrawn_of

if TYPE_CHECKING:
    from .core import Autopilot

# Shown as actions (one line each); the rest are states of them, or of the run.
SHOWN = ("answered", "decided", "allowed", "repeated", "accepted", "released", "nudged",
         FOLLOWED, PARKED, "not-done", "stopping", "handed-back", "replying",
         "replied")  # fmt: skip
STATES = {"withdrawn": "withdrawn", "undone": "undone", "unknown": "not known whether it went "
          "out", "done": "done", "failed": "failed"}  # fmt: skip


def runs(autopilot: Autopilot, limit: int = 50) -> dict[str, Any]:
    """Every run, newest first, with its counts; and whether the record holds."""
    book = autopilot.book
    chain = book.check()
    found = []
    for run in book.runs(limit):
        entries = book.entries(run_id=run["id"], limit=100000)
        withdrawn = withdrawn_of(entries)  # Never went out: nothing it did.
        found.append({
            "id": run["id"], "started_at": run["started_at"], "until": run["until"],
            "ended_at": run["ended_at"], "ended_by": run["ended_by"], "state": run["state"],
            "actions": sum(1 for e in entries
                           if e["kind"] in ACTIONS and e["id"] not in withdrawn),
            "left": sum(1 for e in entries if e["kind"] in {PARKED, "not-done"}
                        and still_waits(autopilot, e)),
        })  # fmt: skip
    return {
        "runs": found,
        "chain": {"ok": chain.ok, "after": chain.after, "seq": chain.seq},
    }


def actions(autopilot: Autopilot, run_id: str) -> list[dict]:
    """A run's actions, newest first, each with its later states and what came next."""
    book = autopilot.book
    entries = book.entries(run_id=run_id, limit=100000)
    chain = book.check()
    broken = chain.seq if not chain.ok else 0
    later: dict[str, list[dict]] = {}
    for entry in entries:
        for source in sources_of(entry) if entry["kind"] == "after" else [entry["of"]]:
            if source:
                later.setdefault(source, []).append(entry)
    shown = []
    for entry in reversed(entries):
        if entry["kind"] not in SHOWN:
            continue
        if entry["kind"] == "replying" and any(
            e["kind"] == "replied" for e in later.get(entry["id"], [])
        ):
            continue  # Sent: its `replied` line says so.
        after = [e for e in later.get(entry["id"], []) if e["kind"] == "after"]
        states = [e for e in later.get(entry["id"], []) if e["kind"] in STATES]
        undone = any(e["kind"] == UNDONE for e in states)
        action = "" if undone or not ACTION.get(entry["kind"]) else action_of(autopilot, entry)
        if entry["kind"] in {PARKED, "not-done"} and not still_waits(autopilot, entry):
            action = ""
        shown.append({
            "id": entry["id"], "at": entry["at"], "kind": entry["kind"], "text": entry["title"],
            "task_id": entry["task_id"], "subject": entry["subject"], "action": action,
            "state": STATES.get(states[-1]["kind"], "") if states else "",
            "state_why": reason_of(states[-1]) if states else "",
            "then": [e["title"].removeprefix("then: ") for e in after[-3:]],
            "unverified": bool(broken and entry["seq"] >= broken),
        })  # fmt: skip
    return shown


def entry(autopilot: Autopilot, entry_id: str) -> dict:
    """One entry unfolded: why, evidence and exactly what, whole (its blobs read), and later
    entries about it."""
    book = autopilot.book
    found = book.entry(entry_id)
    if not found:
        raise LookupError("No such entry in the Autopilot record.")
    return {
        "id": found["id"], "run_id": found["run_id"], "at": found["at"], "kind": found["kind"],
        "text": found["title"], "task_id": found["task_id"], "subject": found["subject"],
        "why": found["why"],
        "evidence": book.whole(found["evidence"]), "payload": book.whole(found["payload"]),
        "later": [{"at": e["at"], "kind": e["kind"], "text": e["title"], "why": reason_of(e),
                   "evidence": book.whole(e["evidence"])}
                  for e in later_of(book, entry_id)],
    }  # fmt: skip


def later_of(book: Any, entry_id: str) -> list[dict]:
    """What came of an entry, as written: its later states, and the `after` entries it led to
    (one may list it with others)."""
    found = {e["id"]: e for e in book.entries(of=entry_id, limit=200)}
    found |= {e["id"]: e for e in book.afters(entry_id)}
    return sorted(found.values(), key=lambda e: e["seq"])


def reason_of(entry: dict) -> str:
    """Why an entry says it is so (a withdrawal's: what came first), without its stop."""
    return str((entry.get("why") or {}).get("reason") or "").rstrip(".")


def markdown(autopilot: Autopilot, run_id: str) -> str:
    """*Copy as Markdown*: a run, each action with what it rested on and what became of it."""
    run = autopilot.book.run(run_id)
    if not run:
        raise LookupError("No such run.")
    lines = [f"# Autopilot · {run['started_at']} to {run['ended_at'] or 'now'}", ""]
    for item in reversed(actions(autopilot, run_id)):
        full = entry(autopilot, item["id"])
        state = f" ({item['state']})" if item["state"] else ""
        lines.append(f"- {item['at']} · {item['text']}{state}")
        if item["state_why"]:
            lines.append(f"  - {item['state']}: {item['state_why']}")
        for cite in (full["why"] or {}).get("basis") or []:
            lines.append(f"  - because you said “{cite.get('quote', '')}” ({cite.get('id', '')})")
        if reason := (full["why"] or {}).get("reason"):
            lines.append(f"  - why: {reason}")
        lines += [f"  - then: {then}" for then in item["then"]]
    return "\n".join(lines) + "\n"
