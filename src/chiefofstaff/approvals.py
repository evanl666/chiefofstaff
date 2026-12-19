"""A worker's command that waits for the owner's OK (0.1.73), and their OK of it.

The owner's call (Dec 13): ordinary GitHub work runs at once; what still needs them waits on one
card, made as the worker's command is refused (policy.Gated): under Needs you and in the worker's
chat, the command as it runs (what draws nothing shown as an escape: visible), what it does in
plain words, Allow once or Don't allow. Their yes in that worker's chat counts too (its chat, or
Home's @worker): the whole message one bare yes of a short list (said_yes), while exactly that one
command waits for them and the worker asks them nothing (with two or more waiting nothing is
allowed, and both sides are told so). An answer to one of its questions (its question card, one
kept under Needs you, a decision card) is never an OK: the worker is told to ask on the card, so
its questions are about something else (0.1.73 RC2, HC6-2/3). Either grants that very command
(runs of spaces aside), in that session and folder, once, within half an hour (GRANT_SECONDS): the
floor's checks that wait for an OK let it through (policy.LIFTED); every other check still reads
it. The worker is told it may run it now, and the owner's chat says what they allowed. Don't allow
tells it so (a closed worker, with its next message: not reopened to hear a no), and the same
command asks no more for half an hour. Never a dead end for the owner: nothing they say yes to is
left that only something else could unlock.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .envelope import wrap
from .policy import (
    FLOOR_WAIT,
    MOST_WRITE_SHOWN,
    SAYS_FILLED,
    Gated,
    posted_words,
    run_folder,
    write_key,
    write_shown,
    write_where,
    write_whole,
)
from .roles import WORKER
from .store import now

if TYPE_CHECKING:
    from .models import DraftDecision
    from .runtime import Runtime

KIND = "command"
LABEL = "Allow once?"
# How long a grant waits to be used, and a Don't allow holds the same command.
GRANT_SECONDS = 30 * 60
# How long an OK used for a call holds for that call's other asks (seconds: Copilot asks them
# within milliseconds, F-5), and how many such calls are kept.
CALL_SECONDS = 120
CALLS_KEPT = 8
# The most of a command its card's line in the worker's chat, and its notification, show (the
# card itself holds it whole, never cut: HC7-1).
MOST_SHOWN = 4000
# What the worker is told.
ALLOWED = "The owner allowed: `{command}`. Run it now."
ALLOWED_ONCE = " It is allowed once, within half an hour; if your task no longer needs it, don't."
NOT_ALLOWED = (
    "The owner didn't allow: `{command}`. Don't run it; go on without it, or say in your report "
    "what is left for them."
)
# What the owner's chat says of their answer (on its card, or their yes in chat).
YOU_ALLOWED = "You allowed once: `{command}`"
YOU_DID_NOT = "You didn't allow: `{command}`"
# What follows a refusal's own words, in place of their wait for the owner's OK (FLOOR_WAIT),
# when the worker asks again for what they didn't allow (declined).
DECLINED = (
    "The owner didn't allow this on its card (card {card}): don't try it again unless they ask "
    "you to, nor do the same by other means. If your task still needs it, ask them in your "
    "report; else find a way that doesn't need it."
)
SEVERAL_OWNER = (
    "{count} commands wait for your OK, so a yes in chat can't tell which: nothing was allowed. "
    "Allow each on its card under Needs you."
)
SEVERAL_WORKER = (
    "The owner's yes doesn't say which of your {count} commands waiting for their OK it is for, "
    "so nothing was allowed: don't run them; they answer on the cards."
)
# A yes in chat (said_yes): the whole message one of these, any case, spaces and end punctuation
# aside. Nothing else: not one that starts so ("Go check the CI logs first", "OK once the tests
# pass", "Yes if CI is green", "好的, 先跑测试": QA's HC6-3), nor a question.
YES_SAID = frozenset({
    "允许", "可以", "同意", "好", "好的", "行", "yes", "y", "ok", "okay", "sure", "go ahead",
    "allow", "allow it", "approved",
})  # fmt: skip
# What may end a yes, stripped from its end (said_yes): end punctuation, and the spaces between.
YES_ENDS = " .!~\u2026\u3002\uff01\uff5e"
# What a card never shows as it is (HC6-I2): controls (but a line's end), format characters (bidi
# overrides and isolates, zero-width ones, tags), private and unassigned ones, separators other
# than a space, and letters that draw nothing; each as `\uXXXX` (`\UXXXXXXXX` past U+FFFF).
DRAWN_AS_IS = frozenset({"\n", " "})
UNSEEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# And every Default_Ignorable_Code_Point (Unicode's DerivedCoreProperties: the combining grapheme
# joiner, the variation selectors, Mongolian's free variation selectors, Khmer's inherent
# vowels, the Hangul fillers… marks among them that draw nothing; HC7-I1), the Braille blank.
IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)  # fmt: skip
DRAWS_NOTHING = frozenset(
    {chr(code) for low, high in IGNORABLE for code in range(low, high + 1)} | {"\u2800"}
)
# Runs of spaces a grant and its card's key read as one (nothing else: a no-break space is no
# space to the shell).
SPACES = re.compile(r"[ \t]+")


def clock() -> float:
    return time.time()


def normalised(command: str) -> str:
    """A command as a grant and its card name it: each line's runs of spaces and tabs as one
    space (none at its ends), no empty line; every other character as it is."""
    lines = (SPACES.sub(" ", line).strip(" ") for line in command.replace("\r\n", "\n").split("\n"))
    return "\n".join(line for line in lines if line)


def said_yes(text: str) -> bool:
    """Whether the owner's words are a bare yes: the whole message one of YES_SAID, any case,
    its spaces and end punctuation aside (a question mark is no end of a yes). Its end stripped
    as str.rstrip does, in time as the message grows: a regex anchored at the end read a run of
    those that didn't end it again from each of its characters (200,000 dots and a word: about
    a minute, the whole app waiting)."""
    said = " ".join(text.split()).rstrip(YES_ENDS)
    return said.casefold() in YES_SAID


def visible(text: str) -> str:
    """Text as a card shows a command: every character that draws nothing or reorders what
    follows as an escape (UNSEEN_CATEGORIES, DRAWS_NOTHING), so that the owner sees what runs.
    Never cut: an escape is as long as six or ten characters, and what follows it is what runs."""
    shown = []
    for char in text:
        if char not in DRAWN_AS_IS and (
            unicodedata.category(char) in UNSEEN_CATEGORIES or char in DRAWS_NOTHING
        ):
            code = ord(char)
            shown.append(f"\\u{code:04X}" if code <= 0xFFFF else f"\\U{code:08X}")
        else:
            shown.append(char)
    return "".join(shown)


def words_digest(says: Iterable[str]) -> str:
    """What a card's words were (0.1.77, R8: a comment's from a file), for the owner's OK of those
    very words: "" for a card that marks none."""
    said = list(says)
    if not said:
        return ""
    return hashlib.sha256(json.dumps(said, ensure_ascii=False).encode()).hexdigest()[:16]


def named(target: dict) -> str:
    """What a card's command is called in the owner's chat: the parts that need their OK when
    they are part of a longer line (HC7-1: its card shows them first), each of them (RC4-1: the
    second, a push, was left out), else the whole."""
    if parts := target.get("parts"):
        return "; ".join(first_line(part) for part in parts)
    return first_line(target.get("shown") or target["command"])


def first_line(command: str) -> str:
    """A command's first line, as the owner's chat names it (visible; long ones cut)."""
    lines = visible(command).split("\n")
    line = lines[0][:300] + ("…" if len(lines[0]) > 300 else "")
    return line + (" …" if len(lines) > 1 else "")


def declined(refused: str, card: str) -> str:
    """What a worker is told as it asks again for what the owner didn't allow (on `card`): its
    refusal's own words of what it is (never its card's, which speak of it to the owner), then
    that they said no there, in place of the wait for their OK and what came after it (a way to
    send it without a card, say: not for what they said no to)."""
    head = refused.split(FLOOR_WAIT.format(card=""), 1)[0].rstrip()
    return f"{head} {DECLINED.format(card=card)}"


class Approvals:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.bus = runtime.bus

    def key(self, row: dict, request: Any) -> tuple[str, str] | None:
        """What a grant and a card are for: a command (normalised) and the folder it runs in, an
        MCP call (its server, tool and arguments), or a write (its paths and what it writes:
        write_key) and the worker's folder; None for anything else."""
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
        if kind == "write":
            return normalised(write_key(request)), str(row["cwd"] or "")
        return None

    def pending(self, session_id: str) -> list[dict]:
        """The worker's commands waiting for the owner's OK, oldest first."""
        return [
            draft
            for draft in self.store.drafts("pending")
            if draft["kind"] == KIND and draft["session_id"] == session_id
        ]

    def asking(self, session_id: str) -> bool:
        """Whether the worker waits for the owner's answer to a question of its own: a question
        card, one kept under Needs you, or a decision card it waits on."""
        return (
            bool(self.runtime.asks.session_questions(session_id))
            or bool(self.runtime.states[session_id].asking)
            or any(
                asker.get("session_id") == session_id
                for card in self.runtime.decisions.open_cards("decision")
                for asker in card["target"].get("askers") or []
            )
        )

    # Grants: the owner's OK of one command (allowed), or their no to it, for half an hour.

    def grants(self, session_id: str) -> list[dict]:
        found = json.loads(self.store.get(f"grants:{session_id}") or "[]")
        return [grant for grant in found if grant.get("until", 0) > clock()]

    def grant(
        self,
        session_id: str,
        command: str,
        cwd: str,
        draft_id: str,
        allowed: bool = True,
        words: str = "",
    ) -> dict:
        entry = {
            "command": normalised(command),
            "cwd": cwd,
            "draft": draft_id,
            "until": clock() + GRANT_SECONDS,
            "allowed": allowed,
        }
        if words:  # (The words its card showed: the OK holds for them, R8.)
            entry["words"] = words
        self.store.set(f"grants:{session_id}", json.dumps([*self.grants(session_id), entry]))
        return entry

    def granted(self, row: dict, request: Any, allowed: bool = True) -> dict | None:
        """The owner's OK of this very request (`allowed`), or their no to it, while it holds: of
        the words its card showed, when it marked any (a comment's from a file that changed
        since asks again: R8); an OK, for each ask of the call it was used for (called_grant)."""
        key = self.key(row, request)
        if key is None:
            return None
        if allowed and (used := self.called_grant(row, request)):
            return used
        found = [
            grant
            for grant in self.grants(row["id"])
            if (grant["command"], grant["cwd"]) == key and grant.get("allowed", True) is allowed
        ]
        if any(grant.get("words") for grant in found):
            now_said = self.words_now(row, request)
            found = [grant for grant in found if grant.get("words", now_said) == now_said]
        return next(iter(found), None)

    def words_now(self, row: dict, request: Any) -> str:
        """What the words a command posts are now (words_digest of policy.posted_words), read
        where the line runs, as its card read them (run_folder)."""
        if getattr(request, "kind", "") != "shell":
            return ""
        command = str(getattr(request, "full_command_text", "") or "")
        return words_digest(posted_words(command, run_folder(row, request)))

    def use(self, session_id: str, grant: dict, call: str = ""):
        """An OK used: it lets its command run once, in the call it was used for (`call`, its
        tool call's id: called_grant)."""
        kept = [one for one in self.grants(session_id) if one != grant]
        self.store.set(f"grants:{session_id}", json.dumps(kept))
        if not call:
            return
        used = {key: grant[key] for key in ("command", "cwd", "words") if key in grant}
        calls = [one for one in self.calls(session_id) if one.get("call") != call]
        calls.append({**used, "call": call, "until": clock() + CALL_SECONDS})
        self.store.set(f"grantcalls:{session_id}", json.dumps(calls[-CALLS_KEPT:]))

    def calls(self, session_id: str) -> list[dict]:
        """The calls an OK was used for lately (use)."""
        found = json.loads(self.store.get(f"grantcalls:{session_id}") or "[]")
        return [one for one in found if one.get("until", 0) > clock()]

    def called_grant(self, row: dict, request: Any) -> dict | None:
        """The OK used for this very call, asked again (F-5, 0.1.77 RC1 live: Copilot asks twice
        for one call that reaches outside the worker's folders, a path prompt then the command's
        or the write's, the same request each time; the first ask used the OK up, so the second
        was refused under a new card and nothing ran). The same call's id, the same command or
        write, the same words: never another call, nor another command in it."""
        call = str(getattr(request, "tool_call_id", "") or "")
        key = self.key(row, request) if call else None
        if key is None:
            return None
        for used in self.calls(row["id"]):
            if used["call"] == call and (used["command"], used["cwd"]) == key:
                if used.get("words") and used["words"] != self.words_now(row, request):
                    return None
                return used
        return None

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
            return declined(str(refusal), no["draft"])
        words = words_digest(refusal.says)
        draft = next(
            (
                draft
                for draft in self.pending(row["id"])
                if (draft["target"].get("command"), draft["target"].get("cwd", "")) == key
                and draft["target"].get("words", "") == words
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
        # The command as it runs (not as its key reads it), whole, what draws nothing as an
        # escape; and first the parts of it that need the OK, when they are part of a longer
        # line (Gated.parts: HC7-1, a gated command past a cut was never seen).
        exact = str(getattr(request, "full_command_text", "") or "") or command
        whole = exact if target["kind"] == "shell" else command
        if target["kind"] == "write":
            # What it does, where, and what it writes (R4); the folder it goes to, not the
            # worker's, and how much of it the card leaves out (P77-2, P77-4).
            written = write_whole(request)
            whole = write_shown(request)
            if where := write_where(request):
                target["where"] = where
            if len(written) > MOST_WRITE_SHOWN:
                target["cut"] = {"shown": MOST_WRITE_SHOWN, "total": len(written)}
        target["shown"] = visible(whole)
        if parts := [visible(part) for part in refusal.parts if part.strip() != whole.strip()]:
            target["parts"] = parts
        # The words each comment, review or approval in it posts, as posted, what draws nothing as
        # an escape: the card marks where they start and end (Gated.says, RC6-1).
        if says := [visible(words) for words in refusal.says]:
            target["says"] = says
            target["words"] = words_digest(refusal.says)
            if refusal.fills:  # (What gh fills in as it runs, shown as written: RC1-5.)
                target["says_note"] = SAYS_FILLED
        # Its line in the worker's chat and its notification: those parts, or the whole, cut.
        said = "\n".join(parts) if parts else target["shown"]
        said = said if len(said) <= MOST_SHOWN else said[:MOST_SHOWN] + "…"
        draft = self.store.create_draft(row["id"], KIND, target, said, note=refusal.reason)
        self.runtime.add_message(
            row["id"], "draft", said, {"draft_id": draft["id"], "label": LABEL}
        )
        self.bus.publish("draft", draft)
        heading = named(target) if parts else said.splitlines()[0] if said else ""
        # A write's file first: its toast and banner are cut, and the reason is long (P77-2).
        alerted = (
            f"{heading[:200]} · {refusal.reason}"
            if target["kind"] == "write"
            else f"{refusal.reason}: {heading[:200]}"
        )
        self.runtime.alert(
            alerted,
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
        said = named(draft["target"])
        if decision.action in {"send", "answer"}:
            draft = self.allow(draft)
            await self.tell(
                draft,
                ALLOWED.format(command=command) + ALLOWED_ONCE,
                YOU_ALLOWED.format(command=said),
            )
            return draft
        if decision.action != "reject":
            raise ValueError("Allow it once, or don't.")
        draft = self.store.update_draft(
            draft["id"], status="rejected", outcome="Not allowed.", resolved_at=now()
        )
        self.bus.publish("draft", draft)
        self.grant(
            draft["session_id"],
            command,
            draft["target"].get("cwd", ""),
            draft["id"],
            False,
            draft["target"].get("words", ""),
        )
        await self.tell(
            draft, NOT_ALLOWED.format(command=command), YOU_DID_NOT.format(command=said), False
        )
        return draft

    def allow(self, draft: dict) -> dict:
        """The owner's OK: its command may run once, in that session and folder."""
        target = draft["target"]
        self.grant(
            draft["session_id"],
            target["command"],
            target.get("cwd", ""),
            draft["id"],
            words=target.get("words", ""),
        )
        draft = self.store.update_draft(
            draft["id"], status="answered", outcome="Allowed once.", resolved_at=now()
        )
        self.bus.publish("draft", draft)
        return draft

    def heard(self, row: dict, text: str) -> tuple[str, str]:
        """The owner's words in a worker's chat (or Home's @worker; never an answer to one of its
        questions: Runtime.owner_send): a bare yes (said_yes) allows its one command waiting for
        their OK, unless it waits for their answer to a question of its own (their words answer
        that: HC6-2). What the worker is told with them, and what the owner is told after them
        in its chat ("" for nothing): what they allowed; with several waiting, that nothing is,
        and the worker too."""
        if row["role"] != WORKER or not said_yes(text) or self.asking(row["id"]):
            return "", ""
        waiting = self.pending(row["id"])
        if not waiting:
            return "", ""
        if len(waiting) > 1:
            count = len(waiting)
            return SEVERAL_WORKER.format(count=count), SEVERAL_OWNER.format(count=count)
        draft = self.allow(waiting[0])
        target = draft["target"]
        return (
            ALLOWED.format(command=target["command"]) + ALLOWED_ONCE,
            YOU_ALLOWED.format(command=named(target)),
        )

    async def tell(self, draft: dict, text: str, display: str, reopen: bool = True):
        """The worker told of the owner's answer at once (a turn of its own). Closed meanwhile
        (idle, say), it is opened again to hear their OK, never unheard; their no (`reopen`
        False) it hears with its next message, its chat saying so now (HC6-I1)."""
        row = self.store.find_session(draft["session_id"])
        if not row:
            return
        if row["closed_at"] and not reopen:
            task = draft["target"].get("task_id") or None
            prompt = wrap("system", "draft-outcome", text, task=task)
            self.runtime.delivery.hold(row["id"], prompt, kind="notice", display=display)
            return
        if row["closed_at"]:
            try:
                await self.runtime.workers.reopen(row["id"], restore=True)
            except ValueError:
                return  # (One that never started: nothing to run it.)
        await self.runtime.drafts.tell_drafter(draft, text, True, display=display)
