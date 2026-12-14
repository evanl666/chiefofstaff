"""A worker's command that waits for the owner's OK (0.1.73), and their OK of it.

The owner's call (Dec 13): ordinary GitHub work runs at once; what still needs them waits on one
card, made as the worker's command is refused (policy.Gated): under Needs you and in the worker's
chat, the command, what it does in plain words, Allow once or Don't allow. Their yes in chat counts
too: an answer to the worker's question, or a short yes in its chat while exactly that one command
waits for them (with two or more waiting nothing is allowed, and both sides are told so). Either
grants that very command (its spaces aside), in that session and folder, once, within half an hour
(GRANT_SECONDS): the floor's checks that wait for an OK let it through (policy.LIFTED); every other
check still reads it. The worker is told it may run it now. Don't allow tells it so, and the same
command asks no more for half an hour. Never a dead end for the owner: nothing they say yes to is
left that only something else could unlock.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, Any

from .policy import FLOOR_WAIT, Gated
from .roles import WORKER
from .store import now

if TYPE_CHECKING:
    from .models import DraftDecision
    from .runtime import Runtime

KIND = "command"
LABEL = "Allow once?"
# How long a grant waits to be used, and a Don't allow holds the same command.
GRANT_SECONDS = 30 * 60
# The most of a command a card's text shows (its target holds it whole).
MOST_SHOWN = 4000
# What the worker is told.
ALLOWED = "The owner allowed: `{command}`. Run it now."
ALLOWED_ONCE = " It is allowed once, within half an hour; if your task no longer needs it, don't."
NOT_ALLOWED = (
    "The owner didn't allow: `{command}`. Don't run it; go on without it, or say in your report "
    "what is left for them."
)
DECLINED = (
    "Denied: {reason}. The owner didn't allow this command (card {card}): don't run it again "
    "unless they ask you to."
)
SEVERAL_OWNER = (
    "{count} commands wait for your OK, so a yes in chat can't tell which: nothing was allowed. "
    "Allow each on its card under Needs you."
)
SEVERAL_WORKER = (
    "The owner's yes doesn't say which of your {count} commands waiting for their OK it is for, "
    "so nothing was allowed: don't run them; they answer on the cards."
)
# A yes (said_yes): its first words, in English (whole words) and Chinese; one character of
# Chinese only alone or before a stop (好, 行, 嗯, 对: "好久" and "对了" say something else).
YES_WORDS = re.compile(
    r"(?:(?:yes|yeah|yep|yup|y|ok|okay|k|sure|go ahead|go for it|go|do it|allow(?:ed)?|"
    r"approve[d]?|fine|lgtm|proceed|confirm(?:ed)?|please do|please go ahead)\b|"
    r"允许|可以|同意|好的|好吧|是的|对的|批准|确认|没问题|准了|去吧|执行吧?|继续吧?|做吧|干吧|"
    r"删吧|合并吧|推吧|行吧|嗯嗯|(?:好|行|嗯|对|是)(?=$|[\s,.!~\u3001\uff0c\u3002\uff01\uff5e]))",
    re.IGNORECASE,
)
NOT_YES = re.compile(
    r"不(?!错)|别|没(?!问题)|否|勿|拒绝|取消|等等|等一下|但|不过|除非|只是|"
    r"\b(?:no|nope|not|don'?t|do not|never|wait|stop|cancel|hold on|but|however|unless)\b|"
    r"[?\uff1f]|[吗呢]\s*$",
    re.IGNORECASE,
)
# The most a yes in chat says (an answer to the worker's question may say more).
MOST_YES = 60


def clock() -> float:
    return time.time()


def normalised(command: str) -> str:
    """A command as a grant and its card name it: each line's spaces as one, no empty line."""
    lines = (" ".join(line.split()) for line in command.replace("\r\n", "\n").split("\n"))
    return "\n".join(line for line in lines if line)


def said_yes(text: str, answer: bool = False) -> bool:
    """Whether the owner's words are a plain yes: a short one (`answer`: their answer to the
    worker's question, of any length) that starts with yes and holds no no, no condition and no
    question."""
    said = text.strip().strip(".!~\u2026\u3002\uff01\uff5e")
    if not said or (not answer and len(said) > MOST_YES):
        return False
    if NOT_YES.search(said):
        return False
    return bool(YES_WORDS.match(said)) or said in {"👍", "✅", "👌"}


class Approvals:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.bus = runtime.bus

    def key(self, row: dict, request: Any) -> tuple[str, str] | None:
        """What a grant and a card are for: a command (normalised) and the folder it runs in, or
        an MCP call (its server, tool and arguments); None for anything else."""
        kind = getattr(request, "kind", "")
        if kind == "shell":
            command = normalised(str(getattr(request, "full_command_text", "") or ""))
            folder = getattr(request, "cwd", None) or getattr(
                request, "resolved_working_directory", None
            )  # (Codex's and Claude's; Copilot's.)
            return command, str(folder or row["cwd"] or "")
        if kind == "mcp":
            args = getattr(request, "args", None)
            said = json.dumps(args if args is not None else {}, sort_keys=True, ensure_ascii=False)
            server = getattr(request, "server_name", "") or ""
            return normalised(f"{server} {getattr(request, 'tool_name', '') or ''} {said}"), ""
        return None

    def pending(self, session_id: str) -> list[dict]:
        """The worker's commands waiting for the owner's OK, oldest first."""
        return [
            draft
            for draft in self.store.drafts("pending")
            if draft["kind"] == KIND and draft["session_id"] == session_id
        ]

    def asking(self, session_id: str) -> bool:
        """Whether the worker waits for the owner's answer to a question of its own."""
        return bool(self.runtime.asks.session_questions(session_id)) or bool(
            self.runtime.states[session_id].asking
        )

    # Grants: the owner's OK of one command (allowed), or their no to it, for half an hour.

    def grants(self, session_id: str) -> list[dict]:
        found = json.loads(self.store.get(f"grants:{session_id}") or "[]")
        return [grant for grant in found if grant.get("until", 0) > clock()]

    def grant(
        self, session_id: str, command: str, cwd: str, draft_id: str, allowed: bool = True
    ) -> dict:
        entry = {
            "command": normalised(command),
            "cwd": cwd,
            "draft": draft_id,
            "until": clock() + GRANT_SECONDS,
            "allowed": allowed,
        }
        self.store.set(f"grants:{session_id}", json.dumps([*self.grants(session_id), entry]))
        return entry

    def granted(self, row: dict, request: Any, allowed: bool = True) -> dict | None:
        """The owner's OK of this very request (`allowed`), or their no to it, while it holds."""
        key = self.key(row, request)
        if key is None:
            return None
        return next(
            (
                grant
                for grant in self.grants(row["id"])
                if (grant["command"], grant["cwd"]) == key and grant.get("allowed", True) is allowed
            ),
            None,
        )

    def use(self, session_id: str, grant: dict):
        """An OK used: it lets its command run once."""
        kept = [one for one in self.grants(session_id) if one != grant]
        self.store.set(f"grants:{session_id}", json.dumps(kept))

    def spoke(self, session_id: str):
        """The owner wrote to the worker: their no to a command holds no longer (it asks on a
        card again, should it run it: their new words may have changed their mind)."""
        found = self.grants(session_id)
        if any(not grant.get("allowed", True) for grant in found):
            kept = [grant for grant in found if grant.get("allowed", True)]
            self.store.set(f"grants:{session_id}", json.dumps(kept))

    # The card.

    async def ask(self, row: dict, request: Any, refusal: Gated) -> str:
        """A request held for the owner's OK (the floor's, or Ask first's): its card, made now
        (one already waiting for the same command is it), what the worker is told. One they
        said no to within half an hour gets none."""
        key = self.key(row, request)
        if key is None:
            return str(refusal)
        if no := self.granted(row, request, allowed=False):
            return DECLINED.format(reason=refusal.reason, card=no["draft"])
        draft = next(
            (
                draft
                for draft in self.pending(row["id"])
                if (draft["target"].get("command"), draft["target"].get("cwd", "")) == key
            ),
            None,
        ) or self.card(row, request, refusal, *key)
        return str(refusal).replace(
            FLOOR_WAIT.format(card=""), FLOOR_WAIT.format(card=f" (card {draft['id']})"), 1
        )

    def card(self, row: dict, request: Any, refusal: Gated, command: str, cwd: str) -> dict:
        """A card for the owner: the command, what it does, in the worker's chat and under Needs
        you, with its notification."""
        task = self.runtime.turn_task(row["id"]) or (
            (self.runtime.tasks.current(row["id"]) or {}).get("id") or ""
        )
        target = {
            "command": command,
            "cwd": cwd,
            "what": refusal.reason,
            "kind": getattr(request, "kind", ""),
            "task_id": task,
            "title": self.runtime.display_title(row),
        }
        if target["kind"] == "mcp":
            target["server"] = str(getattr(request, "server_name", "") or "")
            target["tool"] = str(getattr(request, "tool_name", "") or "")
        shown = command if len(command) <= MOST_SHOWN else command[:MOST_SHOWN] + "…"
        draft = self.store.create_draft(row["id"], KIND, target, shown, note=refusal.reason)
        self.runtime.add_message(
            row["id"], "draft", shown, {"draft_id": draft["id"], "label": LABEL}
        )
        self.bus.publish("draft", draft)
        self.runtime.alert(
            f"{refusal.reason}: {shown.splitlines()[0][:200] if shown else ''}",
            session_id=row["id"],
            needs_action=True,
            title=f"{LABEL} · {self.runtime.display_title(row)}",
            draft_id=draft["id"],
        )
        return draft

    async def decide(self, draft: dict, decision: DraftDecision) -> dict:
        """The owner's answer on its card: Allow once (the worker told to run it now), or Don't
        allow (told not to)."""
        command = draft["target"]["command"]
        if decision.action in {"send", "answer"}:
            draft = self.allow(draft)
            await self.tell(
                draft,
                ALLOWED.format(command=command) + ALLOWED_ONCE,
                f"You allowed once: {command.splitlines()[0][:300]}",
            )
            return draft
        if decision.action != "reject":
            raise ValueError("Allow it once, or don't.")
        draft = self.store.update_draft(
            draft["id"], status="rejected", outcome="Not allowed.", resolved_at=now()
        )
        self.bus.publish("draft", draft)
        self.grant(draft["session_id"], command, draft["target"].get("cwd", ""), draft["id"], False)
        await self.tell(
            draft,
            NOT_ALLOWED.format(command=command),
            f"You didn't allow: {command.splitlines()[0][:300]}",
        )
        return draft

    def allow(self, draft: dict) -> dict:
        """The owner's OK: its command may run once, in that session and folder."""
        target = draft["target"]
        self.grant(draft["session_id"], target["command"], target.get("cwd", ""), draft["id"])
        draft = self.store.update_draft(
            draft["id"], status="answered", outcome="Allowed once.", resolved_at=now()
        )
        self.bus.publish("draft", draft)
        return draft

    def heard(self, row: dict, text: str, answer: bool = False) -> tuple[str, str]:
        """The owner's words to a worker (`answer`: to its question): a yes allows its one command
        waiting for their OK. What the worker is told with them, and what the owner is told
        after them in its chat ("" for nothing): with several waiting, nothing is allowed, and
        both say so."""
        if row["role"] != WORKER or not said_yes(text, answer):
            return "", ""
        waiting = self.pending(row["id"])
        if not waiting:
            return "", ""
        if len(waiting) > 1:
            count = len(waiting)
            return SEVERAL_WORKER.format(count=count), SEVERAL_OWNER.format(count=count)
        draft = self.allow(waiting[0])
        return ALLOWED.format(command=draft["target"]["command"]) + ALLOWED_ONCE, ""

    async def tell(self, draft: dict, text: str, display: str):
        """The worker told of the owner's answer at once (a turn of its own); closed meanwhile
        (idle, say), it is opened again to hear it: their OK never goes unheard."""
        row = self.store.find_session(draft["session_id"])
        if not row:
            return
        if row["closed_at"]:
            try:
                await self.runtime.workers.reopen(row["id"], restore=True)
            except ValueError:
                return  # (One that never started: nothing to run it.)
        await self.runtime.drafts.tell_drafter(draft, text, True, display=display)
