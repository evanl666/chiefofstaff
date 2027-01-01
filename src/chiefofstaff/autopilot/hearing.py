"""The owner writing to the Router while something of Autopilot's waits to go out (0.1.83 N3):
"don't answer Alice" in the main chat may be about it, and only the Router reads that. So nothing
queued goes while one of their messages there isn't handled (its turn over). Then a Slack reply
starts its two minutes again, its session having had time to take it back, and what was for a
worker is read again as it goes: one stored for it already, which nothing else would read, is
taken back."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Autopilot

# How many of the owner's latest messages to the Router are looked at.
LOOK = 20


class Hearing:
    """The mixin of Autopilot that waits for the Router to hear the owner."""

    def told_router(self: Autopilot, since: str = "") -> list[dict]:  # type: ignore[misc]
        """The owner's latest messages to the Router itself (not its copy of one to a worker, nor
        an Autopilot command, answered without it), newest first, by any road; since then."""
        found = self.store.all(
            "SELECT id, created_at FROM messages WHERE session_id=? AND kind='owner' AND "
            "json_extract(meta, '$.to') IS NULL AND "
            "json_extract(meta, '$.autopilot_command') IS NULL AND created_at>=? "
            "ORDER BY id DESC LIMIT ?",
            (self.runtime.router_id(), since, LOOK),
        )
        return [self.store.message(row["id"]) for row in found]

    def hearing(self: Autopilot) -> bool:  # type: ignore[misc]
        """Whether the Router has a message of the owner's it hasn't handled: not sent to it yet,
        or its turn on it goes on."""
        router = self.runtime.router_id()
        marks = self.runtime.delivery.delivery_marks(router)
        at_work = self.store.session(router)["status"] == "working"
        rested = int(self.store.get(f"idle:{router}") or 0)
        for message in self.told_router():
            stands = self.runtime.delivery.delivery_of(message, marks)
            if stands == "processed":
                return False  # (As those before it.)
            if stands == "" and not (at_work and message["id"] > rested):
                continue  # (An agent that shows nothing it receives: by its last turn's end.)
            if stands == "received" and not at_work:
                continue  # Its turn on it ended in an error, and said no end.
            if stands != "undelivered":
                return True
        return False

    def told_since(self: Autopilot, item: dict) -> int:  # type: ignore[misc]
        """The owner's newest message to the Router since this was queued (0 for none), or since
        it was last put off for one (`heard`)."""
        fresh = self.book.item(item["id"]) or item
        newest = next(iter(self.told_router(item["created_at"])), None)
        told = int(newest["id"]) if newest else 0
        return told if told > int(fresh["payload"].get("heard") or 0) else 0

    def at_work(self: Autopilot, session_id: str) -> bool:  # type: ignore[misc]
        row = self.store.find_session(session_id)
        return bool(row) and (
            row["status"] == "working" or self.runtime.delivery.has_unsent(session_id)
        )
