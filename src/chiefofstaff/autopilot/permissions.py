"""Autopilot's Allow once (0.1.80, the owner's call of Dec 25): while it is on, it allows a worker's
command card (approvals.py) for the owner, with their own Allow once, except where the card holds
what only they allow (policy.CARD_KINDS: a push to a default branch or a force push, what goes out
in their voice, a repository deleted, their tokens and credentials, their own files, publishing
and going public, their home folder and computer). Such a card waits for them as before, saying
why, and *While you were away* lists it with what it left them.

- **Which cards**: a worker's in its scope (Autopilot.takes: its projects) while a run is on and
  today's credits last, of work that goes on (keeps_going: a task open, or one finished that its
  worker goes on with in its chat; never one the owner stopped); as the card is made (then no
  notification), and those waiting from before (check_commands, at a run's start and each tick:
  a card from before the run, credits again).
- **What it reads**: what of the command only the owner may allow, read as its card was made
  (Approvals.owners_part: its reason, and the whole line read again with only what Autopilot may
  allow let through). Its OK lets through only that, wherever it is used (Events.on_permission).
- **What it keeps**: one `allowed` entry per command it allowed (the worker, the command, the
  card's reason), one `parked` entry per card it left (why), in its record.
- **Stop, and any end of its run, take back what wasn't used** (take_back_oks): an OK it gave
  that its worker hasn't used yet is withdrawn, its card the owner's again (so before a
  downgrade: an earlier version reads any OK as the owner's own). A command that ran on its OK,
  or runs, isn't touched here."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..approvals import KIND, autopilot_oks, named, take_back
from ..store import Store
from .logbook import PARKED, WITHDRAWN, Logbook

if TYPE_CHECKING:
    from .core import Autopilot

ALLOWED = "allowed"
# Why it leaves a card for the owner (Needs you says "Set aside: …"): what only they allow, a
# card made before it could read it (its line unticked, an earlier version), its credits used.
ONLY_YOU = "only you can allow {kind}"
UNREAD = "it was asked before Autopilot could read it"
CREDITS = "today's credits for Autopilot are used"
# What its entry says of why it allowed one; and why one it gave is withdrawn (its card's note).
NONE_OF_YOURS = "none of the checks that protect you"
TAKEN_BACK = "Autopilot's OK was withdrawn when Autopilot stopped, before the command ran"
# A task that ended: its cards are answered only while its worker goes on with it (keeps_going).
ENDED = frozenset({"review", "done", "cancelled", "failed"})


class Permissions:
    """The mixin of Autopilot that answers command cards."""

    def command_card(self: Autopilot, row: dict, draft: dict) -> bool:  # type: ignore[misc]
        """A worker's command waiting for the owner's OK, its card made now or asked about again
        (or still waiting: check_commands): while a run is on, of a worker it takes on work that
        goes on (keeps_going), allowed once for the owner where nothing on it is only theirs to
        allow (its `owners`: ""), else left for them, saying why (once). Whether it allowed it."""
        if not self.ticked or draft["kind"] != KIND or draft["status"] != "pending":
            return False
        if self.run() is None or row.get("closed_at") or not self.takes(row):
            return False
        task_id = draft["target"].get("task_id") or ""
        task = self.runtime.tasks.find(task_id) if task_id else None
        if task and not self.keeps_going(row, task):
            return False  # (Not started again for its sake.)
        kept = self.store.get(f"autopilot:setaside:{draft['id']}")
        if kept and (json.loads(kept).get("why") != CREDITS or self.paused()):
            return False  # (Left for the owner already.)
        owners = draft["target"].get("owners")
        ticket = self.ticket()
        if owners is None:
            self.leave_command(row, draft, UNREAD, ticket)
        elif owners:
            self.leave_command(row, draft, ONLY_YOU.format(kind=owners), ticket)
        elif self.paused():
            self.leave_command(row, draft, CREDITS, ticket)
        else:
            return self.allow_command(row, draft, ticket)
        return False

    def keeps_going(self: Autopilot, row: dict, task: dict) -> bool:  # type: ignore[misc]
        """Whether a card of `task`'s is Autopilot's to answer: its task goes on (open, and not
        stopped), or it finished and its worker goes on with it in its chat (0.1.80 RC2, the
        owner's "来吧 继续做" once a task was done: that work shows under Running): its follow-up
        (the owner's words there since, say), or the worker at it in a turn now. Finished work
        no one goes on with isn't started again for a card's sake. For command cards only: a
        question is answered from the owner's words alone."""
        if self.store.get(f"stopped:{task['id']}"):
            return False
        if task["status"] not in ENDED:
            return True
        if task["session_id"] != row["id"]:
            return False
        if self.store.get(f"followup:{task['id']}"):
            return True
        on = self.runtime.in_turn_on(row["id"])
        return bool(on and on["id"] == task["id"])

    def allow_command(self: Autopilot, row: dict, draft: dict,  # type: ignore[misc]
                      ticket: tuple[str, int] | None) -> bool:  # fmt: skip
        """The owner's Allow once, given by Autopilot (Approvals.autopilot_allows), with its entry,
        in one transaction, while the run it acts for holds."""
        target = draft["target"]
        worker = target.get("title") or self.runtime.display_title(row)
        what = target.get("what") or ""
        with self.store.transaction():
            if not ticket or not self.holds(ticket):
                return False
            if self.store.draft(draft["id"])["status"] != "pending":
                return False
            entry = self.book.append(
                ticket[0], ALLOWED, f"Allowed once for “{worker}”: `{named(target)}` · {what}",
                subject=f"card:{draft['id']}", task_id=target.get("task_id") or "",
                why={"rule": "permission", "reason": NONE_OF_YOURS, "card": what},
                payload={"command": target.get("shown") or target["command"], "card": what,
                         "named": named(target), "worker": worker, "session_id": row["id"],
                         "cwd": target.get("cwd", "")},
            )  # fmt: skip
            self.store.delete(f"autopilot:setaside:{draft['id']}")
            self.runtime.approvals.autopilot_allows(
                draft, {"autopilot": {"entry": entry["id"], "run": entry["run_id"]}}
            )
        self.runtime.publish_state()
        return True

    def leave_command(self: Autopilot, row: dict, draft: dict, why: str,  # type: ignore[misc]
                      ticket: tuple[str, int] | None):  # fmt: skip
        """A card left for the owner: its entry, and why under it in Needs you (set_aside); its
        notification as any card's."""
        kept = self.store.get(f"autopilot:setaside:{draft['id']}")
        if kept and json.loads(kept).get("why") == why:
            return
        target = draft["target"]
        worker = target.get("title") or self.runtime.display_title(row)
        what = target.get("what") or ""
        with self.store.transaction():
            entry = self.book.append(
                ticket[0] if ticket else "", PARKED,
                f"Set aside `{named(target)}` for “{worker}”: {why}", state=PARKED,
                subject=f"card:{draft['id']}", task_id=target.get("task_id") or "",
                why={"rule": "parked", "reason": why, "card": what},
                payload={"command": target.get("shown") or target["command"], "card": what,
                         "worker": worker, "session_id": row["id"], "kind": KIND},
            )  # fmt: skip
            self.store.set(f"autopilot:setaside:{draft['id']}",
                           json.dumps({"why": why, "entry": entry["id"]}))  # fmt: skip
        self.runtime.publish_state()

    async def check_commands(self: Autopilot):  # type: ignore[misc]
        """The command cards waiting for the owner, each as one made now (command_card): one
        from before the run, or left while its credits were used. Nothing awaited: the owner's
        answer to one (Drafts.resolve) settles it first or finds it settled."""
        if self.run() is None:
            return
        for draft in self.store.drafts("pending"):
            if draft["kind"] == KIND and (row := self.store.find_session(draft["session_id"])):
                self.command_card(row, draft)


def take_back_oks(store: Store, book: Logbook, why: str = TAKEN_BACK) -> list[dict]:
    """Every OK Autopilot gave that its worker hasn't used yet (its Stop; a downgrade): taken back
    (Approvals: take_back), each with a `withdrawn` entry of its `allowed` one, in one
    transaction; its card the owner's again, saying why. Returns those cards."""
    cards = []
    with store.transaction():
        allowed = {entry["subject"]: entry for entry in book.entries(kinds=(ALLOWED,),
                                                                     limit=100000)}  # fmt: skip
        for session_id, grant in autopilot_oks(store):
            card = take_back(store, session_id, grant.get("draft") or "", f"{why}.")
            if card is None:
                continue
            cards.append(card)
            if entry := allowed.get(f"card:{card['id']}"):
                book.append(
                    entry["run_id"], WITHDRAWN, f"Withdrawn: {entry['title']}", state=WITHDRAWN,
                    of=entry["id"], subject=entry["subject"], task_id=entry["task_id"],
                    why={"rule": "stopped", "reason": why}, payload={"card": card["id"]},
                )  # fmt: skip
    return cards
