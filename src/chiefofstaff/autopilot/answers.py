"""Autopilot answers (autopilot.md §5.1, A1, A4, A6): a worker's question or decision is answered
when the owner's own words settle it and it asks no permission; otherwise it is parked: left for
the owner under Needs you, saying why, while the work around it goes on.

- **A question card** in a worker's turn (Copilot's ask_user, Claude's AskUserQuestion): not
  drawn while it is judged (two minutes at most); answered into that turn, which goes on under
  the owner's settings for workers (since 0.1.65 never with the Ask-first checks for
  Autopilot's sake); or answered with *the owner is away* and kept under Needs you. A form or a
  link (an MCP tool's) is declined and kept. A Codex worker's is parked.
- **A decision card**: decided in Autopilot's own table (never the shared decisions), its
  askers told in Autopilot's envelope, never the owner's; or it stays, drawn, saying why.
- **A question a worker reported** (report status question): once the Router's turn on it ended
  with it still open, answered in a message to its worker, which goes on; or left as it is.

Each is one transaction: the item's change, its entry, and the delivery in the outbox (sent
once it commits). Nothing is learned from Autopilot's answers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..asks import DECLINED
from ..backend import COPILOT_AGENT
from ..decisions import Decisions
from ..envelope import wrap
from ..ledger import SharedAskError, option_words, related
from ..policy import remote_repo
from ..store import now
from . import basis as owner
from . import judge
from .logbook import ACTIVE, PARKED, RETURNED, UNDONE, WITHDRAWN
from .origin import CARRIED
from .risky import STOP_FIRST

if TYPE_CHECKING:
    from .core import Autopilot

logger = logging.getLogger(__name__)

# The longest a card waits, not drawn, while it is judged; and the judge's own time.
DECIDING = 120.0
JUDGE_SECONDS = 110.0
# Card kinds it answers in a worker's turn, and those it only parks.
ANSWERED = frozenset({"question"})
PARKED_ONLY = frozenset({"form", "link"})
# What the judge's helper session is called (store.py HELPER_KINDS).
JUDGE = "judge"
# A session at work (its turn not over).
BUSY = frozenset({"queued", "starting", "working"})
# Another agent's spend (Claude's, Codex's: tokens, never Copilot's credits) on the day's cap:
# one credit for each 10,000 tokens, more than a premium request's worth of them (so the cap is
# reached sooner, never later), and an interval whose spend isn't known as UNKNOWN_CREDITS.
TOKENS_PER_CREDIT = 10_000
UNKNOWN_CREDITS = 5.0
# A turn of its own that ended (the judge's, a nudge's) is charged once its agent's last usage
# has come in (another agent's arrives as its turn settles).
CHARGE_SETTLE = 1.0
# A report question asking for one of these waits for the owner, whatever was said.
OWNER_ONLY = ("access", "a key", "the key", "money", "budget", "account", "sign in", "log in")


# Why what was for a worker doesn't go out once the run is over, or its project isn't its to act in.
ENDED_FIRST = "Autopilot's run ended before it went out"
NOT_ITS = "its project isn't one Autopilot acts in any more"
# Why what was in flight when Autopilot stopped goes to the owner instead.
STOPPED = "Autopilot was stopped before it decided"
# Why an answer that waited for its worker doesn't go out.
TASK_OVER = "Its task was stopped or cancelled before the answer went out"
TOLD_ELSE = "Its worker was told something else before the answer went out"
# A decision card it was judging when Chief of Staff stopped (kept across it: cut_short).
RESTARTED_JUDGING = "Chief of Staff restarted before Autopilot decided"
JUDGING = "autopilot:judging:"
# Its decision told again to the worker that asks the same choice once more (decided_again).
REPEATED = "repeated"
# A question to go on (followups.py): not judged in time, and one asked too soon after the last.
UNJUDGED = "Autopilot couldn't tell just now whether it needs your OK"
SOON = "Autopilot told it to go on not long ago"
# One choice asked by several (ledger.py): one answer of the owner's reaches them all.
SHARED = "others asked the same choice, so one answer from you reaches them all"


class Later(Exception):  # noqa: N818  (not an error: delivered later)
    """A delivery that waits (stays queued): the owner's work goes first."""


# What may stand around an option in words that only pick it ("Call it …", "use the …, please").
LEADS = (
    r"(?:(?:yes|ok(?:ay)?|please|let's|lets|just|i'd|i|we|the|use|take|pick|choose|go with|"
    r"going with|go for|call it|name it|make it|want|prefer|like|it's|option|number|#|"
    r"(?:the |my )?(?:answer|pick|choice)(?: is)?|用|选项?|就|要|叫|那|请|第|是)"
    r"[\s,:\uff0c\uff1a]*){0,6}"
)
TRAILS = r"(?:[\s,\uff0c]*(?:please|thanks|thank you|then|it is|个|吧|好了|就行|谢谢)){0,3}"
# Past this, the owner's words say more than which option.
PICK = 300


def picks(options: Sequence[str], text: str) -> bool:
    """Whether the owner's words only pick one of these options: it exactly, or its number, with at
    most words of choosing around it. Anything more in them may be about something else."""

    def plain(words: str) -> str:
        words = " ".join(unicodedata.normalize("NFKC", words).casefold().split())
        words = re.sub(r"[\"\u201c\u201d\u300c\u300d`]", "", words.replace("\u2019", "'"))
        return words.strip(" .!\u3002")

    said = plain(text)
    if not said or len(said) > PICK:
        return False
    return any(
        re.fullmatch(rf"{LEADS}(?:{re.escape(plain(option))}|{number}){TRAILS}", said)
        for number, option in enumerate(options, 1)
        if plain(option)
    )


def in_projects(checkouts: list, repos: Sequence[str]) -> bool:
    """Whether a worker works only in these repositories (*Acts in*, "owner/name"): each checkout
    Chief of Staff made for it is of one of them, as it was recorded when it was made (`github`,
    Workspaces.make_checkout; none recorded before 0.1.83), and none it cloned itself is of
    another. What it cloned itself brings it into none."""
    inside = False
    for checkout in checkouts:
        made = "github" in checkout or bool(checkout.get("project"))
        name = checkout.get("github") if made else remote_repo(checkout.get("origin") or "")
        if name in repos:
            inside = inside or made
        elif made or name:
            return False
    return inside


class Withdrawn(Exception):  # noqa: N818  (not an error: Stop came first)
    """A delivery Stop overtook after its claim: never stored for its session. `returned`: why
    what it answered is the owner's again (a line under it in Needs you)."""

    def __init__(self, why: str, returned: str = RETURNED):
        super().__init__(why)
        self.returned = returned


class NotKnown(Exception):  # noqa: N818  (an outcome: it may have gone out)
    """A delivery that began and whose outcome isn't known: never tried again."""


def clock(iso: str) -> str:
    try:
        moment = datetime.fromisoformat(iso).astimezone()
    except ValueError:
        return ""
    return f"{moment.strftime('%a')} {moment.hour % 12 or 12}:{moment.minute:02d} " + (
        "AM" if moment.hour < 12 else "PM"
    )


class Answers:
    """The mixin of Autopilot that answers or parks what workers ask."""

    # The judge: one item at a time, its proposal through its one tool.

    async def ask_judge(self: Autopilot, text: str,  # type: ignore[misc]
                        ticket: tuple[str, int] | None = None,  # type: ignore[misc]
                        item: str = "") -> judge.ProposeAnswer | None:  # type: ignore[misc]  # fmt: skip
        """The judge's proposal for one item (`item`: the card it is about), None when it gave
        none in time, or Stop came, or the card was settled, while another item was judged
        before it (never asked then), or as it was judged (settled_meanwhile)."""
        async with self.judge_lock:
            if (ticket is not None and not self.holds(ticket)) or item in self.settled:
                return None
            future: asyncio.Future = asyncio.get_running_loop().create_future()
            self.proposal = future
            self.judging_item = item
            token = CARRIED.set(None)  # The judge is Autopilot's own, never continued work.
            started = datetime.now(UTC).timestamp()
            session_id = ""
            try:
                for _ in range(60):  # Its last turn ending (it ends once it proposed): 30 s.
                    last = self.runtime.toolset.last_special(JUDGE)
                    if future.done() or not last or last["status"] not in BUSY:
                        break
                    await asyncio.sleep(0.5)
                if self.uncharged:
                    # The last item's spend, its turn over (or given up on), before this one's.
                    self.charge_judge(*self.uncharged)
                if future.done() or self.paused():
                    return None  # Stopped meanwhile (abandon), or the day's cap reached.
                made = await self.runtime.toolset.start_special(JUDGE, "Autopilot's judge", text)
                session_id = made["session_id"]
                return await asyncio.wait_for(future, JUDGE_SECONDS)
            except Exception:
                logger.warning("Autopilot's judge gave no proposal.", exc_info=True)
                return None
            finally:
                CARRIED.reset(token)
                self.proposal = None
                self.judging_item = ""
                if session_id:
                    # Charged once its turn ends (its closing call too: judge_turn_over), or
                    # when the next item begins, whichever comes first; now, when its turn
                    # ended before this wait did (no proposal).
                    self.uncharged = (session_id, started)
                    if not self.judge_busy(session_id):
                        self.charge_later(session_id, started, judge=True)

    def judge_busy(self: Autopilot, session_id: str) -> bool:  # type: ignore[misc]
        row = self.store.find_session(session_id)
        return bool(row) and row["status"] in BUSY

    def judge_turn_over(self: Autopilot, row: dict):  # type: ignore[misc]
        """A turn ended (Events): the judge's, its item's spend charged."""
        if self.uncharged and self.uncharged[0] == row["id"]:
            self.charge_later(row["id"], self.uncharged[1], judge=True)

    def charge_later(self: Autopilot, session_id: str, started: float,  # type: ignore[misc]
                     judge: bool = False):  # fmt: skip
        """What a turn of its own spent, once it has ended (the judge's, a nudge's): on the
        day's cap, its agent's last usage come in first."""
        charge = self.charge_judge if judge else self.charge_turn
        asyncio.get_running_loop().call_later(CHARGE_SETTLE, charge, session_id, started)

    def charge_turn(self: Autopilot, session_id: str, started: float):  # type: ignore[misc]
        self.spend(self.usage_since(session_id, started))

    def charge_judge(self: Autopilot, session_id: str, started: float):  # type: ignore[misc]
        """The judge's spend for one item, once."""
        if self.uncharged == (session_id, started):
            self.uncharged = None
            self.spend(self.usage_since(session_id, started))

    async def t_propose_answer(self: Autopilot, params: judge.ProposeAnswer, caller: str):  # type: ignore[misc]
        if not self.store.get(f"{JUDGE}:{caller}"):
            raise ValueError("Only Autopilot's judge proposes answers.")
        if self.proposal is None or self.proposal.done():
            raise ValueError("Nothing is being judged now.")
        self.proposal.set_result(params)
        # Its task is over with its proposal: its turn ends there (no report owed, so no turn
        # after it that would keep the next item from being judged).
        task = self.runtime.tasks.current(caller)
        if task and task["status"] not in {"done", "cancelled"}:
            self.runtime.tasks.move(task["id"], "done", result="Proposed an answer.")
        return "Proposed. You are done: end your turn, and do not call report."

    def usage_since(self: Autopilot, session_id: str, since: float) -> float:  # type: ignore[misc]
        """What a session spent since then, in credits: Copilot's, and another agent's tokens
        as TOKENS_PER_CREDIT has them (an interval not known: UNKNOWN_CREDITS)."""
        store = self.store
        copilot = store.value(
            "SELECT coalesce(sum(credits), 0) FROM usage WHERE session_id=? AND at>=?",
            (session_id, since),
        )
        store.agent_usage_table()
        found = store.one(
            "SELECT coalesce(sum(CASE WHEN kind!='unknown' THEN tokens ELSE 0 END), 0) AS t, "
            "coalesce(sum(CASE WHEN kind='unknown' THEN 1 ELSE 0 END), 0) AS u "
            "FROM agent_usage WHERE session_id=? AND at>=?",
            (session_id, since),
        ) or {}  # fmt: skip
        tokens, unknown = found.get("t") or 0, found.get("u") or 0
        return float(copilot) + tokens / TOKENS_PER_CREDIT + unknown * UNKNOWN_CREDITS

    async def judged(
        self: Autopilot,  # type: ignore[misc]
        *,
        kind: str,
        question: str,
        options: list[str],
        why: str,
        task: dict,
        context: str,
        ticket: tuple[str, int] | None = None,
        item: str = "",
    ) -> tuple[judge.Verdict, list[owner.Item]]:
        """Code's verdict on one item (the judge asked only when code can't settle it; `item`:
        the card it is about)."""
        if judge.permission(question, *options):
            return judge.Verdict(parked="it asks for a permission only you can give"), []
        offered = owner.basis_for(self.runtime, task)
        if not offered:
            return judge.Verdict(parked="nothing you said settles it"), []
        if self.uncharged and not self.judge_busy(self.uncharged[0]):
            self.charge_judge(*self.uncharged)  # The last item's spend first: on the cap.
        if self.paused():
            return judge.Verdict(parked="today's credits for Autopilot are used"), offered
        text = judge.prompt(kind=kind, question=question, options=options, why=why, task=task,
                            offered=offered, context=context)  # fmt: skip
        proposal = await self.ask_judge(text, ticket, item)
        if proposal is None and self.paused():
            return judge.Verdict(parked="today's credits for Autopilot are used"), offered
        if proposal is None:
            return judge.Verdict(parked="it couldn't be judged just now"), offered
        cited = [cite.model_dump() for cite in proposal.basis]
        refusal = owner.refusal(self.runtime, task, cited, offered, proposal.answer, options)
        verdict = judge.accepted(proposal, question=question, options=options, offered=offered,
                                 basis_refusal=refusal)  # fmt: skip
        return verdict, offered

    def basis_still(self: Autopilot, task: dict, verdict: judge.Verdict,  # type: ignore[misc]
                    offered: list[owner.Item]) -> str:  # type: ignore[misc]  # fmt: skip
        """Its basis checked again just before the answer is delivered."""
        return owner.refusal(self.runtime, task, list(verdict.basis), offered, verdict.answer,
                             verdict.options)  # fmt: skip

    def because(self: Autopilot, verdict: judge.Verdict, offered: list[owner.Item]) -> str:  # type: ignore[misc]
        """“because you said “Postgres for v1” (Mon 10:02 AM)”."""
        at = {item.id: item.at for item in offered}
        said = [
            f"“{cite['quote']}”" + (f" ({when})" if (when := clock(at.get(cite["id"], ""))) else "")
            for cite in verdict.basis
        ]
        return "because you said " + " and ".join(said) if said else ""

    # Which items it takes.

    def takes(self: Autopilot, row: dict) -> bool:  # type: ignore[misc]
        """Whether a run is on and this is a worker of the owner's in scope."""
        if not self.ticked or row.get("role") != "worker" or self.runtime.special(row):
            return False
        if self.run() is None:
            return False
        repos = self.store.settings().autopilot_repos
        if not repos:
            return True
        return in_projects(json.loads(row.get("repos") or "[]"), repos)

    def given(self: Autopilot, task_id: str, ids: list[int]):  # type: ignore[misc]
        """The owner's messages to the Router a task was given by their refs ({owner:<ref>}):
        in its scope from then on (basis.py). Kept only while its line is ticked."""
        if not self.ticked or not task_id or not ids:
            return
        key = f"{owner.REFS}{task_id}"
        kept = set(json.loads(self.store.get(key) or "[]"))
        if not set(ids) <= kept:
            self.store.set(key, json.dumps(sorted(kept | set(ids))))

    def task_of(self: Autopilot, session_id: str, task_id: str = "") -> dict | None:  # type: ignore[misc]
        tasks = self.runtime.tasks
        return (tasks.find(task_id) if task_id else None) or tasks.current(session_id)

    def context_of(self: Autopilot, task: dict) -> str:  # type: ignore[misc]
        """What the judge reads as data: the task's instructions and its latest report."""
        report = self.store.one(
            "SELECT text FROM messages WHERE session_id=? AND kind='report' ORDER BY id DESC "
            "LIMIT 1",
            (task["session_id"],),
        )
        latest = (report or {}).get("text", "")
        return f"Instructions: {task.get('goal', '')}\n\nLatest report: {latest}"

    def looked_at(self: Autopilot) -> tuple[set[str], set[str]]:  # type: ignore[misc]
        """The cards it is judging now and their tasks, and the result it checks now (RC4 live
        L3: it said "Awaiting acceptance" meanwhile): Autopilot's until it sets them aside or
        gives them back, so never the owner's to count (Needs you, the Router's needs_owner)."""
        cards: set[str] = set()
        tasks: set[str] = set()
        for draft_id in list(self.deciding):
            try:
                draft = self.store.draft(draft_id)
            except LookupError:
                continue
            if draft["status"] != "pending":
                continue  # Settled meanwhile (settled_meanwhile): no longer looked at.
            cards.add(draft_id)
            askers = (draft.get("target") or {}).get("askers") or []
            tasks |= {asker.get("task_id") or "" for asker in askers}
            if not askers and (task := self.runtime.drafts.task_of(draft)):
                tasks.add(task["id"])
        checked = self.runtime.tasks.find(self.verifying) if self.verifying else None
        if checked and checked["status"] == "review":  # (Not once the owner took it first.)
            tasks.add(checked["id"])
        tasks.discard("")
        return cards, tasks

    def settled_meanwhile(self: Autopilot, card_id: str):  # type: ignore[misc]
        """A card it holds was settled by someone else (the owner answered it, in its chat or
        through the Router; its task ended): never judged on. Its judgment, under way, ends now
        (filed nowhere: the card is not pending); one waiting for the judge is never asked."""
        if card_id not in self.deciding:
            return
        self.settled.add(card_id)
        if self.judging_item == card_id and self.proposal is not None and not self.proposal.done():
            self.proposal.set_result(None)

    # A1 to A3: a card in a worker's turn.

    def holds_card(self: Autopilot, row: dict, kind: str) -> bool:  # type: ignore[misc]
        """Whether this card is Autopilot's to decide first (not drawn meanwhile)."""
        return kind in ANSWERED | PARKED_ONLY and self.takes(row)

    async def check_cards(self: Autopilot):  # type: ignore[misc]
        """Questions in a worker's turn from before this run (0.1.83 RC1 QA, H3: turned on with a
        worker already asking, nothing happened): each looked at once, as if asked now."""
        run = self.run()
        if run is None:
            return
        for draft in self.store.drafts("pending"):
            answer = self.runtime.asks.requests.get(draft["id"])
            row = self.store.find_session(draft["session_id"])
            if draft["kind"] not in ANSWERED or draft["created_at"] >= run["started_at"]:
                continue
            if not answer or answer.done() or not row or not self.takes(row):
                continue
            if draft["id"] not in self.looked:
                self.looked.add(draft["id"])
                await self.decide_card(row, draft, answer, drawn=True)

    async def decide_card(self: Autopilot, row: dict, draft: dict, answer: asyncio.Future,  # type: ignore[misc]
                          drawn: bool = False):  # fmt: skip
        """A card held from the page while it is judged: answered into its turn, or parked (then
        drawn, once, with its notification). `drawn`: it was the owner's before this run began
        (check_cards), and is again when it isn't answered: as it was, its turn waiting, saying
        why Autopilot didn't."""
        ticket = self.ticket()  # What it acts for: filed only if still so (holds).
        if not drawn:  # (The owner may be at it: never hidden from them meanwhile.)
            self.deciding.add(draft["id"])
            self.runtime.publish_state()
        target, kind = draft["target"], draft["kind"]
        task = self.task_of(row["id"])
        reason, verdict, offered, go_on = "", judge.Verdict(), [], ""
        found, reading, asked = "", None, {}

        def leave(why: str, judged: str = "", to_go_on: bool = False):
            if why == STOPPED or drawn:
                self.release_card(row, draft, task, ticket, why, judged, drawn)
            else:
                self.park_card(row, draft, answer, task, why, judged, ticket=ticket,
                               to_go_on=to_go_on)  # fmt: skip

        if kind in PARKED_ONLY:
            reason = "it asks for a sign-in or private values only you can give"
        elif not task:
            reason = "it is not about a task"
        elif not self.in_turn_answer(row):
            reason = "its worker can't take Autopilot's answer in this turn"
        elif self.runtime.ledger.shared("ask_user", draft["id"], row["id"]):
            reason = SHARED
        else:
            # When it only asks whether to go on, its task open: followed up (followups.py).
            asked = {"id": draft["id"], "text": target.get("question") or draft["text"],
                     "options": list(target.get("choices") or []),
                     "at": draft["created_at"]}  # fmt: skip
            reason = UNJUDGED
            with suppress(TimeoutError):
                go_on, reason, found, reading = await asyncio.wait_for(
                    self.go_on_asked(row, task, asked, ticket), DECIDING
                )
        if asked and task and not go_on and not reason:
            with suppress(TimeoutError):
                verdict, offered = await asyncio.wait_for(
                    self.judged(kind="question", question=target.get("question") or draft["text"],
                                options=list(target.get("choices") or []), why="", task=task,
                                context=self.context_of(task), ticket=ticket,
                                item=draft["id"]),
                    DECIDING,
                )  # fmt: skip
            reason = verdict.parked or ("" if verdict.answer else "it couldn't be judged in time")
        try:
            if answer.done():
                return  # The owner answered it first.
            if go_on and task and reading:
                if not self.holds(ticket):
                    leave(STOPPED)
                elif refused := self.follow_up_card(row, draft, answer, task, go_on, reading,
                                                    ticket):  # fmt: skip
                    leave(refused, to_go_on=True)
                return
            if not reason and task:
                reason = self.basis_still(task, verdict, offered)
            if not self.holds(ticket):
                leave(STOPPED)
            elif reason:
                leave(reason, verdict.reason or found, to_go_on=bool(reading))
            elif refused := self.answer_card(row, draft, answer, task or {}, verdict, offered,
                                             ticket):  # fmt: skip
                leave(refused, verdict.reason)
        finally:
            self.deciding.discard(draft["id"])
            self.settled.discard(draft["id"])
            self.runtime.publish_state()

    def in_turn_answer(self: Autopilot, row: dict) -> bool:  # type: ignore[misc]
        """Whether an answer may go into this worker's running turn: on Copilot or Claude, which
        take it as the owner's answer; never on Codex."""
        return self.runtime.agent(row["id"]) in {COPILOT_AGENT, "claude"}

    def answer_card(self: Autopilot, row: dict, draft: dict, answer: asyncio.Future, task: dict,  # type: ignore[misc]
                    verdict: judge.Verdict, offered: list[owner.Item],  # type: ignore[misc]
                    ticket: tuple[str, int] | None) -> str:  # type: ignore[misc]  # fmt: skip
        """Its answer into the turn, filed under the run it was judged in, if that still holds
        (else nothing: STOPPED), and settled in the ledger as the one ask of its choice (else
        nothing: SHARED). "" once answered."""
        because = self.because(verdict, offered)
        with self.store.transaction():
            if not ticket or not self.holds(ticket):
                return STOPPED
            try:
                claimed = self.runtime.ledger.claim(
                    "ask_user", draft["id"], verdict.answer, row["id"], alone=True
                )
            except SharedAskError:
                return SHARED
            entry = self.book.append(
                ticket[0], "answered",
                f"Answered “{draft['text'][:120]}”: {verdict.answer}",
                subject=f"card:{draft['id']}", task_id=task.get("id", ""),
                why={"rule": "owner-basis", "basis": list(verdict.basis), "judge": verdict.reason},
                payload={"question": draft["text"], "answer": verdict.answer},
            )  # fmt: skip
            said = f"Answered by Autopilot: {verdict.answer[:400]}"
            self.store.update_draft(draft["id"], status="answered", resolved_at=now(), outcome=said)
        self.origins.keep(row["id"], {"entries": [entry["id"]]})  # It goes on Autopilot's word.
        self.notice(row["id"], task, entry, f"Autopilot answered: {verdict.answer}, {because}.")
        self.runtime.bus.publish("draft", self.store.draft(draft["id"]))
        self.runtime.background(
            self.runtime.ledger.pass_on(claimed, verdict.answer, by="autopilot")
        )
        if not answer.done():
            answer.set_result({
                "answer": f"{verdict.answer}\n\n(Answered for the owner by Autopilot, from what "
                          f"they said: {because.removeprefix('because you said ')}.)",
                "wasFreeform": verdict.answer not in (draft["target"].get("choices") or []),
            })  # fmt: skip
        return ""

    def release_card(self: Autopilot, row: dict, draft: dict, task: dict | None,  # type: ignore[misc]
                     ticket: tuple[str, int] | None, why: str = STOPPED,  # type: ignore[misc]
                     judged: str = "", drawn: bool = False):  # fmt: skip
        """Stopped while it was judged, or the owner's from before this run (`drawn`): the card is
        theirs as if Autopilot had never held it (its turn waits for their answer), saying why;
        nothing answered."""
        if ticket:
            with self.store.transaction():
                entry = self.book.append(
                    ticket[0], PARKED, f"Set aside “{draft['text'][:120]}”: {why}",
                    state=PARKED, subject=f"card:{draft['id']}",
                    task_id=(task or {}).get("id", ""),
                    why={"rule": "parked", "reason": why, **({"judge": judged} if judged else {})},
                    payload={"question": draft["text"], "kind": draft["kind"]},
                )  # fmt: skip
                self.store.set(f"autopilot:setaside:{draft['id']}",
                               json.dumps({"why": why, "entry": entry["id"]}))  # fmt: skip
        self.deciding.discard(draft["id"])
        self.settled.discard(draft["id"])
        if not drawn:
            self.runtime.asks.draw(row, draft)

    def park_card(self: Autopilot, row: dict, draft: dict, answer: asyncio.Future,  # type: ignore[misc]
                  task: dict | None, reason: str, judged: str = "",  # type: ignore[misc]
                  ticket: tuple[str, int] | None = None,  # type: ignore[misc]
                  to_go_on: bool = False):  # fmt: skip
        """Its turn goes on without it; it waits under Needs you, saying why, drawn once.
        `to_go_on`: it asked whether to go on, so it is told what to stop before (STOP_FIRST)."""
        kind = draft["kind"]
        with self.store.transaction():
            self.book.append(
                ticket[0] if ticket else "", PARKED, f"Set aside “{draft['text'][:120]}”: {reason}",
                state=PARKED, subject=f"card:{draft['id']}", task_id=(task or {}).get("id", ""),
                why={"rule": "parked", "reason": reason, "judge": judged},
                payload={"question": draft["text"], "kind": kind},
            )  # fmt: skip
            self.store.update_draft(draft["id"], status="answered", resolved_at=now(),
                                    outcome=f"Set aside by Autopilot: {reason}")  # fmt: skip
            choices = draft["target"].get("choices") or []
            listed = f"\n\nChoices: {', '.join(map(str, choices))}" if choices else ""
            text, task_id = draft["text"] + listed, (task or {}).get("id", "")
            self.runtime.asks.record_question(row["id"], text, task_id,
                                              why=f"Set aside: {reason}.")  # fmt: skip
            # That question is this card, set aside: never judged again (check_questions).
            for question in self.runtime.asks.session_questions(row["id"]):
                if question.get("task_id") == task_id and question.get("text") == text[:6000]:
                    self.store.set(f"autopilot:judged:{question['id']}", question.get("at", ""))
        self.runtime.bus.publish("draft", self.store.draft(draft["id"]))
        title = f"Set aside by Autopilot · {self.runtime.display_title(row)}"
        self.runtime.alert(draft["text"], session_id=row["id"], needs_action=True, title=title,
                           draft_id=draft["id"])  # fmt: skip
        if not answer.done():
            answer.set_result(
                DECLINED[kind] if kind in PARKED_ONLY
                else {"answer": judge.PARKED_ANSWER + (f" {STOP_FIRST}" if to_go_on else ""),
                      "wasFreeform": True}
            )  # fmt: skip

    def notice(self: Autopilot, session_id: str, task: dict | None, entry: dict, text: str):  # type: ignore[misc]
        """One line in the worker's chat, marked as Autopilot's, linking to its entry."""
        self.runtime.add_message(
            session_id, "notice", text,
            {"autopilot": {"entry": entry["id"], "run": entry["run_id"]},
             **({"task_id": task["id"]} if task else {})},
        )  # fmt: skip

    # A4: decision cards.

    def holds_decision(self: Autopilot, row: dict) -> bool:  # type: ignore[misc]
        return self.takes(row)

    async def decide_decision(self: Autopilot, row: dict, card: dict):  # type: ignore[misc]
        """A decision card held from the page while it is judged."""
        ticket = self.ticket()  # What it acts for: filed only if still so (holds).
        self.deciding.add(card["id"])
        held = {"run": ticket[0] if ticket else "", "session": row["id"]}
        self.store.set(f"{JUDGING}{card['id']}", json.dumps(held))
        self.runtime.publish_state()
        cut = False
        try:
            target = card["target"]
            task = self.task_of(row["id"], (target.get("askers") or [{}])[0].get("task_id", ""))
            options = [str(option.get("choice") or "") for option in target.get("options") or []]
            reason, verdict, offered = "", judge.Verdict(), []
            if target.get("replaces"):
                reason = "it reconsiders what you decided"
            elif not task:
                reason = "it is not about a task"
            elif self.runtime.ledger.shared("decision", card["id"]):
                reason = SHARED
            else:
                with suppress(TimeoutError):
                    verdict, offered = await asyncio.wait_for(
                        self.judged(kind="decision", question=target["question"], options=options,
                                    why=target.get("why", ""), task=task,
                                    context=self.context_of(task), ticket=ticket,
                                    item=card["id"]),
                        DECIDING,
                    )  # fmt: skip
                reason = verdict.parked or ("" if verdict.answer else "it wasn't judged in time")
            card = self.store.draft(card["id"])
            if card["status"] != "pending":
                return  # The owner (or the Router) decided it first.
            if not reason and task:
                reason = self.basis_still(task, verdict, offered)
            if not self.holds(ticket):
                self.park_decision(row, card, task, STOPPED, ticket=ticket)
            elif reason:
                self.park_decision(row, card, task, reason, verdict.reason, ticket=ticket)
            elif refused := self.decide(row, card, task or {}, verdict, offered, ticket):
                self.park_decision(row, card, task, refused, ticket=ticket)
        except asyncio.CancelledError:
            cut = True  # Chief of Staff stopping: the owner's once it starts again (cut_short).
            raise
        finally:
            self.deciding.discard(card["id"])
            self.settled.discard(card["id"])
            if not cut:
                self.store.delete(f"{JUDGING}{card['id']}")
            self.runtime.publish_state()

    def cut_short(self: Autopilot):  # type: ignore[misc]
        """After a restart (started): decision cards it was judging are the owner's; the judge's
        turn cut short is over (when no resume came to it first: on another agent, say)."""
        self.give_back_judging()
        judging = self.runtime.toolset.last_special(JUDGE)
        if judging and judging["status"] in BUSY:
            self.judge_cut_short(judging)

    def give_back_judging(self: Autopilot):  # type: ignore[misc]
        """A decision card it was judging when Chief of Staff stopped: the owner's, drawn once,
        set aside saying why (never judged for nobody). Not one still judged here."""
        for card_id, value in self.store.items(JUDGING).items():
            if card_id in self.deciding:
                continue
            self.store.delete(f"{JUDGING}{card_id}")
            held = json.loads(value or "{}")
            try:
                card = self.store.draft(card_id)
            except LookupError:
                continue
            row = self.store.find_session(held.get("session") or "")
            if card["status"] != "pending" or not row or row["closed_at"]:
                continue  # (Decided, or its worker gone: under Needs you as any card.)
            if any(message["kind"] == "draft" and message["meta"].get("draft_id") == card["id"]
                   for message in self.store.messages(row["id"])):  # fmt: skip
                continue  # Set aside already, as it stopped.
            asker = (card["target"].get("askers") or [{}])[0]
            task = self.task_of(row["id"], asker.get("task_id") or "")
            run = held.get("run") or ""
            self.park_decision(row, card, task, RESTARTED_JUDGING,
                               ticket=(run, 0) if run else None)  # fmt: skip

    def judge_cut_short(self: Autopilot, row: dict):  # type: ignore[misc]
        """The judge's turn cut short (Chief of Staff or its agent restarted): over, never
        resumed (Runtime.resume_working), nothing of it sent again; an item judged now is set
        aside at once (it couldn't be judged), one from before Chief of Staff stopped is the
        owner's (give_back_judging). Its spend charged once."""
        session_id = row["id"]
        if prompts := self.store.prompts(session_id):
            self.store.set(f"sent:{session_id}", str(max(m["id"] for m in prompts)))
        task = self.runtime.tasks.current(session_id)
        if task and task["status"] not in {"done", "cancelled"}:
            self.runtime.tasks.move(task["id"], "done", result="Cut short by a restart.")
        if row["status"] in BUSY:
            self.runtime.update_session(session_id, status="idle", activity="")
        if self.proposal is not None and not self.proposal.done():
            self.proposal.set_result(None)  # Charged as any item (uncharged).
        elif task:
            with suppress(ValueError):
                began = datetime.fromisoformat(task["created_at"])
                self.spend(self.usage_since(session_id, began.timestamp()))
        self.give_back_judging()

    def decide(self: Autopilot, row: dict, card: dict, task: dict, verdict: judge.Verdict,  # type: ignore[misc]
               offered: list[owner.Item], ticket: tuple[str, int] | None) -> str:  # type: ignore[misc]  # fmt: skip
        """Its decision, filed under the run it was judged in if that still holds (else nothing:
        STOPPED), settled in the ledger as the one ask of its choice (else nothing: SHARED);
        "" once decided, or when the owner decided first."""
        target = card["target"]
        because = self.because(verdict, offered)
        with self.store.transaction():
            fresh = self.store.draft(card["id"])
            if fresh["status"] != "pending":
                return ""
            if not ticket or not self.holds(ticket):
                return STOPPED
            try:
                claimed = self.runtime.ledger.claim("decision", card["id"], verdict.answer,
                                                    alone=True)  # fmt: skip
            except SharedAskError:
                return SHARED
            run_id = ticket[0]
            entry = self.book.append(
                run_id, "decided", f"“{target['question'][:120]}” → {verdict.answer}",
                subject=f"card:{card['id']}", task_id=task.get("id", ""),
                why={"rule": "owner-basis", "basis": list(verdict.basis), "judge": verdict.reason},
                payload={"question": target["question"], "options": target.get("options") or [],
                         "choice": verdict.answer},
            )  # fmt: skip
            decided = self.book.decide(
                run_id=run_id, entry_id=entry["id"], card_id=card["id"],
                question=target["question"], options=target.get("options") or [],
                choice=verdict.answer, basis=list(verdict.basis), askers=target.get("askers") or [],
            )  # fmt: skip
            said = f"Decided by Autopilot: {verdict.answer[:400]}"
            self.store.update_draft(card["id"], status="answered", resolved_at=now(), outcome=said)
            for asker in target.get("askers") or []:
                said = (
                    f"Your decision card asked: {target['question']}\n\nDecided for the owner by "
                    f"Autopilot (they are away), from what they said: {verdict.answer}. "
                    f"{because[0].upper() + because[1:]}."
                    if because
                    else ""
                )
                self.book.queue(run_id, entry["id"], "worker", {
                    "session_id": asker["session_id"], "task_id": asker.get("task_id") or "",
                    "text": said, "display": f"Autopilot decided: {verdict.answer}",
                    "decision": decided, "go_on": True, "told": self.last_told(asker["session_id"]),
                }, ticket[1])  # fmt: skip
        self.runtime.bus.publish("draft", self.store.draft(card["id"]))
        self.runtime.background(
            self.runtime.ledger.pass_on(claimed, verdict.answer, by="autopilot")
        )
        self.runtime.background(self.dispatch())
        return ""

    def park_decision(self: Autopilot, row: dict, card: dict, task: dict | None, reason: str,  # type: ignore[misc]
                      judged: str = "", ticket: tuple[str, int] | None = None):  # type: ignore[misc]  # fmt: skip
        """It stays for the owner, now drawn, with why; its worker goes on meanwhile."""
        with self.store.transaction():
            entry = self.book.append(
                ticket[0] if ticket else "", PARKED,
                f"Set aside “{card['target']['question'][:120]}”: {reason}", state=PARKED,
                subject=f"card:{card['id']}", task_id=(task or {}).get("id", ""),
                why={"rule": "parked", "reason": reason, "judge": judged},
                payload={"question": card["target"]["question"]},
            )  # fmt: skip
            self.store.set(f"autopilot:setaside:{card['id']}",
                           json.dumps({"why": reason, "entry": entry["id"]}))  # fmt: skip
        self.runtime.add_message(row["id"], "draft", card["text"],
                                 {"draft_id": card["id"], "label": "Decision"})  # fmt: skip
        self.runtime.bus.publish("draft", self.store.draft(card["id"]))
        self.runtime.alert(card["text"], session_id=row["id"], needs_action=True,
                           title=f"Decision · {row['title']}", draft_id=card["id"])  # fmt: skip

    def decided_before(self: Autopilot, caller: str, task: dict | None, question: str,  # type: ignore[misc]
                       options: list[str], subjects: set[str]) -> dict | None:  # type: ignore[misc]  # fmt: skip
        """Its decision in force that this worker's ask on its task is the same choice as
        (Decisions.t_ask_decision, QA Q9), by the rules an owner's decision is reused by: the
        same subject (`subjects`, the ledger's), its question related, or two choices or more
        the same, neither asking about something the other doesn't (0.1.61: the metrics
        server's port is not the API server's). None when it never decided."""
        if not task:
            return None
        for decision in reversed(self.book.decisions(task_id=task["id"], status=ACTIVE)):
            if not any(a.get("session_id") == caller for a in decision["askers"]):
                continue
            subject = self.runtime.ledger.subject_of("decision", decision["card_id"]) or {}
            choices = [str(o.get("choice") or "") for o in decision["options"]]
            values = option_words([*options, *choices, decision["choice"]])
            if (
                subject.get("id") in subjects
                or related(question, decision["question"], values)
                or Decisions.alike_options(options, choices, question, decision["question"])
            ):
                return decision
        return None

    def decided_again(self: Autopilot, row: dict, task: dict, decision: dict, question: str) -> str:  # type: ignore[misc]
        """Asked the same choice again while it is on: its decision in force, as an owner's is
        reused (no judge, no card), quoting what the owner said; in the worker's chat and its
        record, not another thing it did. "" when the run ended meanwhile."""
        ticket = self.ticket()
        with self.store.transaction():
            if not ticket or not self.holds(ticket):
                return ""
            entry = self.book.append(
                ticket[0], REPEATED, f"Told again: “{question[:120]}” → {decision['choice']}",
                subject=f"card:{decision['card_id']}", task_id=task["id"], of=decision["entry"],
                why={"rule": "owner-basis", "basis": decision["basis"],
                     "decision": decision["id"]},
                payload={"question": question, "choice": decision["choice"],
                         "decided": decision["question"]},
            )  # fmt: skip
        said = f"Autopilot answered again: {decision['choice']}, as it decided before"
        self.notice(row["id"], task, entry, said)
        quotes = " and ".join(f"“{c['quote']}”" for c in decision["basis"] if c.get("quote"))
        return (
            f"Autopilot decided this already for the owner (they are away), at "
            f"{clock(decision['created_at'])}, from what they said: {decision['choice']}"
            + (f", because they said {quotes}" if quotes else "")
            + ". Go on with it: do not ask again. Only if yours is another decision that this "
            "does not settle, ask it again with distinct=true."
        )

    def change(self: Autopilot, entry_id: str) -> dict:  # type: ignore[misc]
        """*Change* on a decision it made: the card again, for the owner; their answer is
        recorded as theirs and every task that asked is told (Decisions.answer)."""
        entry = self.book.entry(entry_id)
        decided = self.book.decisions(card_id=(entry or {}).get("subject", "").partition(":")[2])
        if not entry or entry["kind"] != "decided" or not decided:
            raise ValueError("Only a decision Autopilot made can be changed here.")
        decision = decided[-1]
        if decision["status"] == WITHDRAWN:
            raise ValueError("It was withdrawn before it went out: the card is yours to answer.")
        if decision["status"] != ACTIVE:
            raise ValueError("You changed it already.")
        card = self.store.draft(decision["card_id"])
        askers = [a for a in decision["askers"] if self.store.find_session(a["session_id"])]
        if not askers:
            raise ValueError("The workers that asked are gone: there's nothing to change.")
        target = {**card["target"], "askers": askers, "changes": decision["id"],
                  "previous": decision["choice"]}  # fmt: skip
        fresh = self.store.create_draft(askers[0]["session_id"], "decision", target, card["text"])
        self.runtime.add_message(askers[0]["session_id"], "draft", card["text"],
                                 {"draft_id": fresh["id"], "label": "Decision"})  # fmt: skip
        self.runtime.bus.publish("draft", fresh)
        return fresh

    def decision_changed(self: Autopilot, decision_id: str, choice: str):  # type: ignore[misc]
        """The owner answered its *Change* card: theirs now (Decisions.answer records it as the
        owner's own and tells every asker), Autopilot's no longer in force. One withdrawn by
        Stop meanwhile was never in force: it stays withdrawn."""
        decision = self.book.decision(decision_id)
        if not decision or not self.book.change_decision(decision_id, "owner"):
            return
        self.book.append(
            decision["run_id"], UNDONE, f"Changed by you: → {choice}", state=UNDONE,
            of=decision["entry"], subject=f"card:{decision['card_id']}",
            why={"rule": "owner", "by": "you", "ingress": "page"},
            payload={"was": decision["choice"], "now": choice},
        )  # fmt: skip
        self.runtime.publish_state()

    # A6: a question a worker reported, once the Router's turn on it is over.

    async def check_questions(self: Autopilot):  # type: ignore[misc]
        """Questions under Needs you, the Router's turn over: judged, each once in a run, those
        from before it too (the run that turns it on looks at each anew: Autopilot.start)."""
        run = self.run()
        ticket = self.ticket()
        if run is None:
            return
        router = self.store.find_session(self.runtime.router_id())
        if (
            not router
            or router["status"] == "working"
            or self.runtime.delivery.has_unsent(router["id"])
        ):
            return  # Its turn on them first (the Router may answer them).
        for question_id in [key.removeprefix("ownerq:") for key in self.store.keys("ownerq:")]:
            question = self.runtime.asks.owner_question(question_id)
            if not question:
                continue
            # Judged once each: a later question on the same task has its id, asked later.
            key = f"autopilot:judged:{question['id']}"
            if self.store.get(key) == question.get("at", ""):
                continue
            session_id = question["id"].split(":", 1)[0]
            row = self.store.find_session(session_id)
            if not row or not self.takes(row) or question.get("about_draft"):
                continue
            self.store.set(key, question.get("at", ""))
            await self.decide_question(row, question, ticket)
            if not self.holds(ticket):
                return  # Stopped: the rest wait for the owner.

    async def decide_question(self: Autopilot, row: dict, question: dict,  # type: ignore[misc]
                              ticket: tuple[str, int] | None = None):  # type: ignore[misc]  # fmt: skip
        ticket = ticket or self.ticket()
        task = self.task_of(row["id"], question.get("task_id") or "")
        reason, verdict, offered = "", judge.Verdict(), []
        go_on, found, reading = "", "", None
        text = question["text"]
        if question.get("kind") == "blocked" and any(w in text.lower() for w in OWNER_ONLY):
            reason = "it asks for an access, a key or money"
        elif not task or task["id"] != (question.get("task_id") or task["id"]):
            reason = "it is not about a task"
        elif self.runtime.ledger.shared("question", question["id"]):
            reason = SHARED
        elif question.get("kind") != "blocked":
            # When it only asks whether to go on, its task open: followed up (followups.py).
            go_on, reason, found, reading = await self.go_on_asked(row, task, question, ticket)
        if reason == SOON:
            # Told to go on not long ago: looked at again once the next may go.
            self.store.delete(f"autopilot:judged:{question['id']}")
            return
        if task and not go_on and not reason:
            verdict, offered = await self.judged(
                kind="question", question=text, options=list(question.get("options") or []),
                why=question.get("why") or "", task=task, context=self.context_of(task),
                ticket=ticket,
            )  # fmt: skip
            reason = verdict.parked
            if not reason:
                reason = self.basis_still(task, verdict, offered)
        current = self.runtime.asks.owner_question(question["id"])
        if not current or current.get("at") != question.get("at"):
            return  # Answered (by the owner, the Router) meanwhile, or asked again.
        if not ticket:
            return
        if go_on and task and reading and self.holds(ticket):
            await self.follow_up_question(row, task, question, go_on, reading, ticket)
            return
        run_id = ticket[0]
        if not self.holds(ticket):
            reason = STOPPED.replace("decided", "answered")
        if reason:
            with self.store.transaction():
                entry = self.book.append(
                    run_id, PARKED, f"Set aside “{text[:120]}”: {reason}",
                    state=PARKED, subject=f"question:{question['id']}",
                    task_id=(task or {}).get("id", ""),
                    why={"rule": "parked", "reason": reason, "judge": verdict.reason or found},
                    payload={"question": text},
                )  # fmt: skip
                self.store.set(f"autopilot:setaside:{question['id']}",
                               json.dumps({"why": reason, "entry": entry["id"]}))  # fmt: skip
            self.runtime.publish_state()
            return
        because = self.because(verdict, offered)
        with self.store.transaction():
            if not self.holds(ticket):
                return  # (Not reached: nothing awaited since holds was read.)
            entry = self.book.append(
                run_id, "answered", f"Answered “{text[:120]}”: {verdict.answer}",
                subject=f"question:{question['id']}", task_id=(task or {}).get("id", ""),
                why={"rule": "owner-basis", "basis": list(verdict.basis), "judge": verdict.reason},
                payload={"question": text, "answer": verdict.answer},
            )  # fmt: skip
            # Under Needs you until the answer is stored for its worker (deliver_worker).
            self.book.queue(run_id, entry["id"], "worker", {
                "session_id": row["id"], "task_id": (task or {}).get("id", ""),
                "text": f"Your question: {text}\n\nAnswered for the owner by Autopilot (they are "
                        f"away), from what they said: {verdict.answer}. "
                        f"{because[0].upper() + because[1:]}.",
                "display": f"Autopilot answered: {verdict.answer}, {because}.",
                "go_on": True,
                "answer": verdict.answer,
                "question": {"id": question["id"], "at": question.get("at", ""), "text": text,
                             "task_id": question.get("task_id") or ""},
                # As it stood, for the owner should its answer never go out (Logbook.ask_again).
                "asked": {part: question[part] for part in question if part != "id"},
                "told": self.last_told(row["id"]),
            }, ticket[1])  # fmt: skip
        self.runtime.publish_state()
        await self.dispatch()

    # The outbox: a message to a worker.

    async def deliver_worker(self: Autopilot, item: dict) -> str:  # type: ignore[misc]
        """An answer, a decision, a nudge: in Autopilot's envelope, never the owner's; its turn
        carries the entry's origin. Waits (stays queued) while the owner's work wants a slot."""
        payload: dict[str, Any] = item["payload"]
        row = self.store.find_session(payload["session_id"])
        if not row or row["closed_at"]:
            return "its worker was closed"
        task = self.runtime.tasks.find(payload["task_id"]) if payload.get("task_id") else None
        origin = {"entries": [item["entry"]]}
        attributes = {"task": task["id"]} if task else {}
        if payload.get("decision"):
            attributes["decision"] = payload["decision"]
        prompt = wrap("system", "autopilot", payload["text"], **attributes)
        meta = {"autopilot": {"entry": item["entry"], "run": item["run_id"]}, "outbox": item["id"],
                **({"task_id": task["id"]} if task else {})}  # fmt: skip
        others = [o for o in self.store.open_sessions("worker") if o["id"] != row["id"]]
        if any(self.runtime.workers.wants_slot(other) for other in others):
            raise Later("the owner's work waits for a slot")

        def holds():
            """Stop since its claim, its run's end or its time passed withdraws it (Withdrawn), as
            does its project left out of *Acts in*, and all that decides a follow-up read again
            (still_followup); nothing else is done here."""
            self.still_on(item)
            if not self.takes(self.store.find_session(row["id"]) or row):
                raise Withdrawn(NOT_ITS, NOT_ITS)
            self.still_followup(item)
            self.still_answer(item)
            if self.hearing():
                raise Later("the owner wrote to the Router")

        def still():
            """In the transaction that stores it for the worker (nothing awaited after): still
            Autopilot's to give (else withdrawn); then what it answers leaves Needs you, and the
            worker carries its origin from here, its task going on."""
            holds()
            if asked := payload.get("question"):
                try:
                    claimed.append(self.runtime.ledger.claim(
                        "question", asked["id"], payload.get("answer") or "", alone=True
                    ))  # fmt: skip
                except SharedAskError:
                    raise Withdrawn("Others asked the same choice meanwhile.", SHARED) from None
                self.store.delete(f"ownerq:{asked['id']}")
                self.store.delete(f"autopilot:setaside:{asked['id']}")
                # The Router hears it is no longer open (with its next message).
                self.runtime.asks.closed(row["id"], [asked], "")
            self.origins.keep(row["id"], origin)
            fresh = self.runtime.tasks.find(task["id"]) if task else None
            if fresh and payload.get("go_on") and fresh["status"] == "waiting":
                self.runtime.asks.go_on(fresh, chat=False)

        claimed: list[tuple[list[dict], list[dict]]] = []
        holds()
        if told := self.told_since(item):  # Heard by now, and all that decides this read since.
            self.book.put_off(item["id"], heard=told)
        with self.origins.carrying(origin):
            message = await self.runtime.delivery.deliver(
                row["id"], prompt, kind="notice", display=payload["display"], meta=meta,
                check=still,
            )  # fmt: skip
        self.book.stored(item["id"], message["id"])
        for settled in claimed:
            await self.runtime.ledger.pass_on(settled, payload.get("answer") or "", by="autopilot")
        if payload.get("question"):
            self.runtime.publish_state()
        return ""

    def last_told(self: Autopilot, session_id: str) -> int:  # type: ignore[misc]
        """The owner's or the Router's newest message to a worker (0 for none)."""
        return int(self.store.value(
            "SELECT coalesce(max(id), 0) FROM messages WHERE session_id=? AND "
            "kind IN ('owner', 'router')", (session_id,)
        ))  # fmt: skip

    def still_answer(self: Autopilot, item: dict, stored: bool = False):  # type: ignore[misc]
        """What it has for a worker, before it is stored for it and again (`stored`) as it is sent:
        none once its question was answered, its task stopped or cancelled, or that worker told
        something else by the owner or the Router (never both answers), or once its decision was
        changed, or is being. Raises Withdrawn."""
        payload = item.get("payload") or {}
        if (asked := payload.get("question")) and not stored:  # (Stored: it left Needs you.)
            current = self.runtime.asks.owner_question(asked["id"])
            if not current or current.get("at") != asked.get("at"):
                raise Withdrawn("Its question was answered before it went out.")
        task = self.runtime.tasks.find(payload.get("task_id") or "")
        if task and (task["status"] == "cancelled" or self.store.get(f"stopped:{task['id']}")):
            raise Withdrawn(TASK_OVER, TASK_OVER)
        if "told" in payload and self.last_told(payload.get("session_id") or "") > payload["told"]:
            raise Withdrawn(TOLD_ELSE, TOLD_ELSE)
        if not (decided := payload.get("decision")):
            return
        if (self.book.decision(decided) or {}).get("status") != ACTIVE:
            raise Withdrawn("Its decision was changed before it went out.")
        if any(card["kind"] == "decision" and card["target"].get("changes") == decided
               for card in self.store.drafts("pending")):  # fmt: skip
            raise Withdrawn("You're changing its decision.")

    def still_on(self: Autopilot, item: dict):  # type: ignore[misc]
        """What was queued for a worker goes only while the run it was queued in is on."""
        if self.holds((item["run_id"], item["generation"])):
            return
        run = self.book.run(item["run_id"]) or {}
        if self.ticked and self.book.generation() == item["generation"] and self.over(run):
            raise Withdrawn(ENDED_FIRST, ENDED_FIRST)
        if run.get("ended_by") == "time":
            raise Withdrawn(ENDED_FIRST, ENDED_FIRST)
        raise Withdrawn("Autopilot was stopped before it went out.")

    def draw_returned(self: Autopilot, rows: list[dict], alert: bool = True):  # type: ignore[misc]
        """What withdrawn answers were for, the owner's again (Logbook.give_back): each card
        drawn for them, with its notification, as one set aside is; Needs you says why."""
        drawn = set()
        for row in rows:
            decision = self.book.decision((row.get("payload") or {}).get("decision") or "")
            if not decision or decision["status"] != WITHDRAWN or decision["card_id"] in drawn:
                continue
            card = self.store.draft(decision["card_id"])
            if not card or card["status"] != "pending":
                continue
            drawn.add(card["id"])
            asker = (decision["askers"] or [{}])[0].get("session_id") or ""
            session = self.store.find_session(asker or row["payload"].get("session_id", ""))
            if session and not session["closed_at"]:
                self.runtime.add_message(session["id"], "draft", card["text"],
                                         {"draft_id": card["id"], "label": "Decision"})  # fmt: skip
                if alert:
                    self.runtime.alert(card["text"], session_id=session["id"], needs_action=True,
                                       title=f"Decision · {session['title']}",
                                       draft_id=card["id"])  # fmt: skip
            self.runtime.bus.publish("draft", card)
        if rows:
            self.runtime.publish_state()
