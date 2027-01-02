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
it. It holds too for that command with a check of the worker's own after it that needs nothing on
its own (extended, 0.1.78's P-1a); once it ran, the session's other cards and OKs for it are
settled (P-1b). The worker is told it may run it now, and the owner's chat says what they
allowed. Don't allow tells it so (a closed worker, with its next message: not reopened to hear a
no), and the same command asks no more for half an hour. Never a dead end for the owner: nothing
they say yes to is left that only something else could unlock.

A card whose reasons are all of a kind that has it (policy.TASK_KINDS), on repositories the line
names, has a second choice (0.1.83): Allow for this task. What it covers then runs with no card for
that task's run in that worker (task_oks), until it ends (task_changed) or the owner takes it back
(take_back_task); each command it lets run is a line in the worker's chat (ran_for_task). The card's
own command is allowed once with it, as Allow once does, the task over or not: its worker, told to
go on meanwhile, may have reported before it runs it.

While Autopilot is on (0.1.80), it gives that OK for the owner as the card is made, the same way
(autopilot/permissions.py), but for what only they allow (policy.CARD_KINDS, read of the card's
whole command: owners_part): such a card waits for them. Its OK is marked Autopilot's and lets
through only what Autopilot may allow, wherever it is used (policy.OWNERS_ONLY).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import unicodedata
from collections.abc import Iterable, Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from .envelope import wrap
from .policy import (
    FLOOR_WAIT,
    KIND_PUBLIC,
    KIND_UNKNOWN,
    MERGING_ASKS,
    MOST_WRITE_SHOWN,
    REMOTE_REPOINTED,
    SAYS_FILLED,
    SPOKEN_FOR,
    TASK_KINDS,
    Gated,
    TooComplexError,
    card_kind,
    card_words,
    checks_only,
    gh_later,
    gh_repoint,
    joined_parts,
    line_parts,
    names_read_as,
    part_moves,
    posted_words,
    run_folder,
    shell_commands,
    task_words,
    visibility_card,
    visibility_read,
    write_key,
    write_shown,
    write_where,
    write_whole,
)
from .roles import WORKER
from .store import now

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from .models import DraftDecision
    from .runtime import Runtime

logger = logging.getLogger(__name__)
# The reasons a card names at most (Approvals.held): a line holding more shows them all whole.
MOST_HELD = 6

KIND = "command"
LABEL = "Allow once?"
# How long a grant waits to be used, and a Don't allow holds the same command.
GRANT_SECONDS = 30 * 60
# How long an OK used for a call holds for that call's other asks (seconds: Copilot asks them
# within milliseconds, F-5), and how many such calls are kept.
CALL_SECONDS = 120
CALLS_KEPT = 8
# What of an OK holds for those asks: the command, where, its words, its card, who gave it.
USED = ("command", "cwd", "words", "draft", "by", "task", "within")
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
# What a worker is told as a line with a command the owner allowed in it is refused, or asks
# again, all the same (P-1, 0.1.78: it ran the command with a check of its own, or anything,
# before it, or another part that needs an OK after it).
RUN_ALONE = (
    " The owner allowed exactly `{command}`: run it on its own, as it is, and check its result "
    "with a separate command."
)
# What the owner's card for the same command says, once the one they allowed ran (P-1b); and
# what an answer that reaches it after says (0.1.79, HC21-I1: an Allow once in flight as it was
# withdrawn read "This draft was already handled.").
ALREADY_RAN = "Withdrawn: the same command already ran, as allowed on card {card}."
RAN_ALREADY = "The same command already ran, as allowed on card {card}."
# What may join a check to the command the owner allowed, after it (P-1a): one after the other,
# whatever the first did or as it did; never in the background (`&`), nor at a line's end (where
# a heredoc's body ends: read as a line of its own). And within the check, a pipe too.
FOLLOWS = frozenset({";", "&&", "||"})
PLAIN_JOINERS = FOLLOWS | {"", "|", "|&"}
# What the owner's chat says of their answer (on its card, or their yes in chat).
YOU_ALLOWED = "You allowed once: `{command}`"
YOU_DID_NOT = "You didn't allow: `{command}`"
# "Allow for this task" (0.1.83, the owner's call: a third of their cards repeated one they had
# allowed in the same task). Offered on a card all of whose reasons are kinds of policy.TASK_KINDS
# on repositories it can name; what it covers (scopes: each a kind and a repository) then runs with
# no card, for that task, in that worker, while its run goes on: kept under TASK_OKS_KEY and the
# task's id, with the run it was given in. It ends as the task is reported done, fails, or is
# cancelled or stopped, or goes to another worker (task_changed), or as the owner takes it back:
# a follow-up, a retry and a reopened task start with none. Theirs alone to give, on the card:
# Autopilot's OK and a bare yes in chat are for once.
TASK_OKS_KEY = "taskoks:"
# The OKs of cards that closed as another's "Allow for this task" covered them (`within`: each lets
# its line run once by what its own card would have covered, read as it runs), by session: apart
# from the Allow onces ("grants:"), as an older version would read one as such, whole.
TASK_ONCE_KEY = "taskonce:"
ALLOWED_FOR_TASK = (
    "The owner allowed: `{command}`. Run it now. They allowed the same for the rest of this task: "
    "{scopes}. That runs without asking again until this task ends or they take it back; anything "
    "else still waits on a card."
)
ALSO_ALLOWED = " It covers this one of yours that was waiting too: `{command}`. Run it now."
YOU_ALLOWED_TASK = "You allowed for this task: {scopes}"
ALLOWED_TASK_OUTCOME = "Allowed for this task."
RAN_FOR_TASK = "Allowed for this task: `{command}`"
TAKEN_BACK = (
    "The owner took back what they allowed for the rest of this task: {scopes}. It waits for their "
    "OK on a card again, each time."
)
YOU_TOOK_BACK = "You took back, for this task: {scopes}"
ONCE_ONLY = "This card can be allowed once, not for the whole task."
TASK_OVER = (
    "Its task isn't at work any more, so there is no rest of it to allow this for: allow it once, "
    "or don't."
)
# Autopilot's Allow once for the owner (0.1.80): who gave an OK (a grant's `by`, none for the
# owner's own), what the worker is told, the line in its chat, its card's outcome, and what an
# answer of the owner's that reaches the card after says.
AUTOPILOT = "autopilot"
AUTOPILOT_ALLOWED = "Autopilot allowed for the owner, who is away: `{command}`. Run it now."
AUTOPILOT_YOU = "Autopilot allowed once: `{command}`"
AUTOPILOT_OUTCOME = "Allowed once by Autopilot."
AUTOPILOT_RAN = "Autopilot allowed it once for you."
# Its OK taken back as it stopped, before the command ran (take_back): what the worker is told
# (with its next message), and the line in its chat.
AUTOPILOT_TAKEN_BACK = (
    "Autopilot's OK of `{command}` was withdrawn when Autopilot stopped, before you ran it: it "
    "waits for the owner's OK on its card again. Don't run it until you're told it's allowed."
)
AUTOPILOT_WITHDRAWN = "Autopilot's OK was withdrawn when it stopped: `{command}`"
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


class RestOfLine:
    """A shell request with another line in it (Approvals.held: what Ask first holds besides the
    parts the floor holds): that line, the request's all else."""

    def __init__(self, request: Any, line: str):
        self.request = request
        self.full_command_text = line

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request, name)


def base_of(found: str) -> str:
    """A reason's base (Gated.base, Worded's), else its words."""
    return getattr(found, "base", "") or str(found)


def rest_of_line(line: str, held: Iterable[str]) -> str | None:
    """A line with the parts the floor's reasons hold (Gated.parts) made `true`, as gated_parts
    reads one: the line itself where the floor holds none; None where one holds it whole (no
    parts) or its parts can't be told apart."""
    floor = [each for each in held if not getattr(each, "ask_first", False)]
    if not floor:
        return line
    taken = {part.strip() for each in floor for part in getattr(each, "parts", ())}
    try:
        parts = line_parts(line)
    except (ValueError, TooComplexError):
        return None
    texts = {text.strip() for text, _ in parts or ()}
    if not parts or not taken or line.strip() in taken or not taken <= texts:
        return None
    return "".join(("true" if text.strip() in taken else text) + joiner for text, joiner in parts)


def held_reason(found: str) -> str:
    """A reason a card's line holds (Approvals.held), in the owner's words: a Gated refusal's, or
    a merge Ask first holds (Worded: its base)."""
    return getattr(found, "reason", "") or card_words(getattr(found, "base", "") or str(found))


def held_said(found: str) -> list[str]:
    """What a card says of a reason its line holds (held_reason), and of a push's, the parts of
    the line that point a remote elsewhere first (Gated.repointed: HC30-L1)."""
    said = [held_reason(found)]
    if repointed := getattr(found, "repointed", ()):
        parts = "; ".join(f"`{first_line(part)[:120]}`" for part in repointed)
        said.append(REMOTE_REPOINTED.format(parts=parts))
    return said


def held_parts(held: Iterable[str], whole: str) -> list[str]:
    """The parts of a line its reasons name (Gated.parts), in the line's order: none (the card
    shows it whole) where one of them is held for the whole of it."""
    found: list[str] = []
    for each in held:
        parts = [part for part in getattr(each, "parts", ()) if part.strip() != whole.strip()]
        if not parts:
            return []
        found += [part for part in parts if part not in found]
    return sorted(found, key=whole.find)


def said_together(kinds: list[str]) -> str:
    """Kinds of the owner's named in one phrase: "A", "A, and B", "A, B, and C"."""
    if len(kinds) < 2:
        return "".join(kinds)
    return f"{', '.join(kinds[:-1])}, and {kinds[-1]}"


def first_line(command: str) -> str:
    """A command's first line, as the owner's chat names it (visible; long ones cut)."""
    lines = visible(command).split("\n")
    line = lines[0][:300] + ("…" if len(lines[0]) > 300 else "")
    return line + (" …" if len(lines) > 1 else "")


def handled_why(draft: dict) -> str:
    """Why an answer can't reach a card no longer waiting, where it says more than that: a
    command's card withdrawn as its command ran (P-1b) says so, and on which card; one Autopilot
    allowed for the owner, so."""
    prefix = ALREADY_RAN.split("{card}")[0]
    outcome = str(draft.get("outcome") or "")
    if draft.get("kind") == KIND and outcome == AUTOPILOT_OUTCOME:
        return AUTOPILOT_RAN
    if draft.get("kind") != KIND or not outcome.startswith(prefix):
        return ""
    return RAN_ALREADY.format(card=outcome.removeprefix(prefix).rstrip("."))


def declined(refused: str, card: str) -> str:
    """What a worker is told as it asks again for what the owner didn't allow (on `card`): its
    refusal's own words of what it is (never its card's, which speak of it to the owner), then
    that they said no there, in place of the wait for their OK and what came after it (a way to
    send it without a card, say: not for what they said no to)."""
    head = refused.split(FLOOR_WAIT.format(card=""), 1)[0].rstrip()
    return f"{head} {DECLINED.format(card=card)}"


def appended(line: str, allowed: str, cwd: str) -> str | None:
    """What a line runs after the command the owner allowed (P-1a, 0.1.78), its top-level
    commands as it writes them: where it starts with that command as allowed (each of its
    top-level commands, runs of spaces aside, joined as they were), then `;`, `&&` or `||`
    alone, and more of the same; and nothing in it runs later than written or elsewhere (a job,
    a trap, a coprocess, a loop, a function: gh_later), moves what runs after it (part_moves:
    `cd`, `export`, `eval`, git or gh changing what they work on…), re-points gh's repository
    (gh_repoint, read in all of it), and what follows holds no subshell, group or substitution,
    and only reads: a check (policy.checks_only; 0.1.78 RC1's P1-1, a release read free alone by
    GitHub's word from before the line, after a change of visibility it allowed). None
    otherwise. That rest must also run at once on its own, as the floor and Ask first read it
    (Approvals.extended)."""
    try:
        parts, mine = line_parts(line), line_parts(allowed)
        if not parts or not mine or len(parts) <= len(mine) or mine[-1][1]:
            return None
        size = len(mine)
        if any(
            normalised(text) != normalised(parts[at][0])
            or (at < size - 1 and joiner != parts[at][1])
            for at, (text, joiner) in enumerate(mine)
        ):
            return None
        rest = parts[size:]
        if parts[size - 1][1] not in FOLLOWS or any(j not in FOLLOWS for _, j in rest[:-1]):
            return None
        after = joined_parts(rest)
        if gh_later(line) or any(part_moves(text) for text, _ in parts):
            return None
        found = shell_commands(after)
        if (
            found is None
            or found[1]
            or any(
                joiner not in PLAIN_JOINERS or not words or words[0] in {"{", "}"}
                for joiner, words in found[0]
            )
        ):
            return None
        if not checks_only(after) or gh_repoint(line, cwd) is not None:
            return None
    except (ValueError, TooComplexError):
        return None
    return after


def runs_within(line: str, allowed: str) -> bool:
    """Whether a line runs the command the owner allowed among its top-level commands, as it was
    allowed (each of them, runs of spaces aside, joined as they were): not only its text (P1-4:
    another release's notes, an echo of it)."""
    try:
        parts, mine = line_parts(line), line_parts(allowed)
    except (ValueError, TooComplexError):
        return False
    if not parts or not mine:
        return False
    size, texts = len(mine), [normalised(text) for text, _ in parts]
    wanted = [normalised(text) for text, _ in mine]
    return any(
        texts[at : at + size] == wanted
        and all(parts[at + one][1] == mine[one][1] for one in range(size - 1))
        for at in range(len(parts) - size + 1)
    )


def stays_put(line: str, cwd: str) -> bool:
    """Whether a card's line runs its parts where it is asked, on what its folder holds (P1-2):
    no part moves those after it (part_moves: `cd`, `pushd`, `export`, git or gh changing what
    they work on…), runs later (gh_later) or re-points gh's repository (gh_repoint). False where
    it can't be read so: a card is kept in doubt."""
    try:
        parts = line_parts(line)
        return (
            bool(parts)
            and not gh_later(line)
            and not any(part_moves(text) for text, _ in parts)
            and gh_repoint(line, cwd) is None
        )
    except (ValueError, TooComplexError):
        return False


def gated_in(target: dict) -> frozenset[str]:
    """The parts of a card's command that needed the owner's OK (Gated.parts; the whole when it
    named none), each as a grant reads a command."""
    return frozenset(normalised(part) for part in target.get("parts") or [target["command"]])


def held_only(reason: str | None, line: str, allowed: frozenset[str]) -> bool:
    """Whether what a check holds of a line (its reason, None for nothing) is only parts the
    owner allowed (gated_in), each where it runs in that line: never what a part before it
    makes held (a push after a command the floor can't tell leaves it as it was)."""
    if reason is None:
        return True
    if not isinstance(reason, Gated):
        return False
    parts = [part for part in reason.parts if part.strip()] or [line]
    return {normalised(visible(part)) for part in parts} <= allowed


def owners_first(grant: dict) -> bool:
    """A grant's order among those for one command: the owner's own before Autopilot's."""
    return bool(grant.get("by"))


def autopilot_oks(store: Any) -> list[tuple[str, dict]]:
    """The OKs Autopilot gave that are not used yet (nor past their half hour), every session's:
    (its session, the grant)."""
    return [
        (session_id, grant)
        for session_id, value in store.items("grants:").items()
        for grant in json.loads(value or "[]")
        if grant.get("by") == AUTOPILOT and grant.get("until", 0) > clock()
    ]


def take_back(store: Any, session_id: str, draft_id: str, why: str) -> dict | None:
    """An OK Autopilot gave of a card, not used yet, withdrawn (as it stopped, 0.1.80; before a
    downgrade, which would read it as the owner's own): its grant gone, the card pending again
    for the owner, saying `why` (its note). None where it was used, or its card settled since."""
    found = [grant for grant in json.loads(store.get(f"grants:{session_id}") or "[]")
             if grant.get("until", 0) > clock()]  # fmt: skip
    kept = [g for g in found if not (g.get("by") == AUTOPILOT and g.get("draft") == draft_id)]
    if len(kept) == len(found):
        return None
    store.set(f"grants:{session_id}", json.dumps(kept))
    try:
        draft = store.draft(draft_id)
    except LookupError:
        return None
    if draft["kind"] != KIND or draft["status"] != "answered":
        return None
    if draft.get("outcome") != AUTOPILOT_OUTCOME:
        return None
    return store.update_draft(draft_id, status="pending", outcome=why, resolved_at=None)


def covers(given: dict) -> frozenset[tuple[str, str]]:
    """What the owner allowed for a task on one card covers (its scopes), for what another may too:
    changes to a repository's PRs, for their titles and descriptions as well."""
    return frozenset(
        ("pr-changes" if kind == "pr-words" else kind, where) for kind, where in given["scopes"]
    )


class Reasons(list):
    """The reasons a card's line holds (Approvals.held), and whether they are all of them."""

    whole: bool = True


def stood_on(store: Any, grant: dict) -> frozenset[tuple[str, str]]:
    """What was allowed for a task that an OK's line runs by, that task over or not: what its card
    left out as allowed already (its `under`); and, of a card that closed as covered (`within`),
    what it would have covered itself."""
    try:
        target = store.draft(grant.get("draft") or "")["target"]
    except LookupError:
        return frozenset()
    scopes = [*(target.get("under") or ()), *(target.get("for_task") or () if grant.get("within")
                                              else ())]  # fmt: skip
    return frozenset((kind, where) for kind, where in scopes)


def drop_task_oks(
    store: Any, task_id: str, over: list[dict], taken_back: bool = False
) -> list[dict]:
    """What the owner allowed for a task (TASK_OKS_KEY: `over`, of it) gone from the store; taken
    back, with each OK of one command it gave or that stood on it (stood_on) and wasn't used yet,
    which the task's end leaves. A card still waiting that left out what a line does under it
    names that now, its whole line shown, and is for once (an older version, or an OK of it later,
    lets the whole line run). The cards so changed."""
    gone = {(kind, repo) for one in over for kind, repo in one["scopes"]}
    cards = {card for one in over for card in one.get("cards", [])}
    given = json.loads(store.get(f"{TASK_OKS_KEY}{task_id}") or "[]")
    kept = [one for one in given if one["card"] not in {each["card"] for each in over}]
    if kept:
        store.set(f"{TASK_OKS_KEY}{task_id}", json.dumps(kept))
    else:
        store.delete(f"{TASK_OKS_KEY}{task_id}")
    for session_id in {one["session"] for one in over} if taken_back else ():
        for key in (f"grants:{session_id}", f"{TASK_ONCE_KEY}{session_id}"):
            found = json.loads(store.get(key) or "[]")
            left = [one for one in found
                    if not (one.get("task") and one.get("draft") in cards)
                    and not (one.get("allowed", True) and stood_on(store, one) & gone)]  # fmt: skip
            if len(left) < len(found):
                store.set(key, json.dumps(left))
    gone -= {(kind, repo) for one in kept for kind, repo in one["scopes"]}
    changed = []
    for draft in store.drafts("pending"):
        target = draft["target"]
        under = (
            {tuple(scope) for scope in target.get("under") or ()} if draft["kind"] == KIND else ()
        )
        if not under or not (named := gone & set(under)):
            continue
        left_out = {"parts", "under", "for_task", "for_task_said"}
        more = {key: value for key, value in target.items() if key not in left_out}
        if still := sorted(map(list, set(under) - named)):
            more["under"] = still
        more["what"] = f"{target['what']}; {task_words(named)}"
        changed.append(store.update_draft_target(draft["id"], more))
    return changed


def end_task_oks(store: Any) -> int:
    """Before a downgrade: all the owner allowed for a task, over (an older version knows none of
    it, and upgrading back must revive none), but the Allow once of each card's own command, as
    any. How many tasks had any."""
    found = store.items(TASK_OKS_KEY)
    for task_id, value in found.items():
        drop_task_oks(store, task_id, json.loads(value or "[]"))
    for key in store.items(TASK_ONCE_KEY):
        store.delete(f"{TASK_ONCE_KEY}{key}")
    return len(found)


class Alone:
    """A worker's shell request, as if its line were only `text` (Approvals.extended)."""

    def __init__(self, request: Any, text: str):
        self.request = request
        self.full_command_text = text

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request, name)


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
        found += json.loads(self.store.get(f"{TASK_ONCE_KEY}{session_id}") or "[]")
        return [grant for grant in found if grant.get("until", 0) > clock()]

    def keep(self, session_id: str, grants: list[dict]):
        """A session's OKs and noes, kept: a card's closed as covered apart (TASK_ONCE_KEY)."""
        whole = [grant for grant in grants if not grant.get("within")]
        self.store.set(f"grants:{session_id}", json.dumps(whole))
        key = f"{TASK_ONCE_KEY}{session_id}"
        if within := [grant for grant in grants if grant.get("within")]:
            self.store.set(key, json.dumps(within))
        elif self.store.get(key):
            self.store.delete(key)

    def grant(
        self,
        session_id: str,
        command: str,
        cwd: str,
        draft_id: str,
        allowed: bool = True,
        words: str = "",
        by: str = "",
        task: bool = False,
        within: bool = False,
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
        if by:  # (Autopilot's, for the owner: it lifts only what Autopilot may allow.)
            entry["by"] = by
        if task:  # (Given with "Allow for this task": it goes when that is taken back.)
            entry["task"] = True
        if within:  # (By another card's: read by what its own card would have covered, stood_on.)
            entry["within"] = True
        self.keep(session_id, [*self.grants(session_id), entry])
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
        # The owner's own first, a whole one: Autopilot's lets through less (0.1.80), as does one
        # of a card closed as covered.
        return min(
            found, key=lambda one: (owners_first(one), bool(one.get("within"))), default=None
        )

    # Allow for this task: what the owner allowed for the rest of a task (TASK_OKS_KEY).

    def given(self, task_id: str) -> list[dict]:
        """What the owner allowed for a task, in the order they did, whether or not it holds."""
        return json.loads(self.store.get(f"{TASK_OKS_KEY}{task_id}") or "[]") if task_id else []

    def at_work(self, session_id: str) -> tuple[dict, dict] | None:
        """The task of a worker's turn and its run, while it is at it: not reported, ended or
        stopped, and this worker's; None otherwise."""
        task_id = self.runtime.turn_task(session_id)
        task = (task_id and self.runtime.tasks.find(task_id)) or self.runtime.tasks.current(
            session_id
        )
        if (
            not task
            or task["session_id"] != session_id
            or task["status"] not in {"running", "waiting"}
            or self.store.get(f"stopped:{task['id']}")
        ):
            return None
        run = self.store.one(
            "SELECT * FROM runs WHERE task_id=? AND session_id=? AND ended_at IS NULL "
            "ORDER BY started_at DESC LIMIT 1",
            (task["id"], session_id),
        )
        return (task, run) if run else None

    def task_oks(self, row: dict) -> frozenset[tuple[str, str]]:
        """What the owner allowed for the task this worker is at (policy.TASK_OKS), as it holds
        now: given for this very run of it, in this worker."""
        if row["role"] != WORKER or not (work := self.at_work(row["id"])):
            return frozenset()
        task, run = work
        return frozenset(
            (kind, repo)
            for one in self.given(task["id"])
            if one["run"] == run["id"] and one["session"] == row["id"]
            for kind, repo in one["scopes"]
        )

    def holds(self, row: dict, used: AbstractSet[tuple[str, str]]) -> bool:
        """Whether all a request was let through by for its task still is allowed for it."""
        return set(used) <= self.task_oks(row)

    def reading(self, row: dict, grant: dict | None) -> frozenset[tuple[str, str]] | None:
        """What is read as allowed for its task as an OK lets its line run (Events.floor's `oks`):
        what is, and what the OK stood on as it was given (stood_on), its task over or not. None
        where that is no more: Autopilot's too, which reads none of it."""
        if grant is None or grant.get("by") or not (stood := stood_on(self.store, grant)):
            return None
        return self.task_oks(row) | stood

    async def does_what_was_covered(self, row: dict, request: Any, grant: dict) -> bool:
        """Whether a line whose card closed as covered (`within`) does what that covers and no
        more now: pointed at another repository since, say, it asks as any other."""
        oks, events = self.reading(row, grant), self.runtime.events
        try:
            return await events.floor(row, request, record=False, oks=oks) is None and (
                self.runtime.yolo(row) or await events.denial(row, request, oks=oks) is None
            )
        except Exception:  # (Not read: it asks.)
            logger.warning("Couldn't read %s's line again.", row["id"], exc_info=True)
            return False

    def still(self, row: dict, grant: dict | None, used: AbstractSet[tuple[str, str]]) -> bool:
        """Whether what let a request run holds still, once GitHub answered what it was read by:
        what it ran by of its task's, and the OK given with that (taken back meanwhile)."""
        stood = self.reading(row, grant) or frozenset()
        if not self.holds(row, set(used) - stood):
            return False
        if not grant or not (grant.get("task") or stood) or "call" in grant:
            return True
        return {k: v for k, v in grant.items() if k != "covers"} in self.grants(row["id"])

    def ran_for_task(
        self,
        row: dict,
        request: Any,
        used: AbstractSet[tuple[str, str]],
        grant: dict | None,
        call: str,
    ):
        """A request let run by what the owner allowed for the task (or the card that did, its
        task over or not): recorded in the worker's chat, by its command, once for each of its
        call's asks. An OK of one command in it given with that is used up: it ran."""
        once = grant if grant and grant.get("task") else None
        key = self.key(row, request)
        if key is None or not (used or once) or (grant and "call" in grant):
            return
        work = self.at_work(row["id"])
        task_id = work[0]["id"] if work else ""
        if grant:  # (Its card's task, over or not.)
            with suppress(LookupError):
                task_id = self.store.draft(grant["draft"])["target"].get("task_id") or task_id
        given = self.given(task_id)
        ran = [call, hashlib.sha256(key[0].encode()).hexdigest()[:16]]
        if call and any(ran in one.get("ran", []) for one in given):
            return
        for one in given:
            one["ran"] = [*one.get("ran", []), ran][-CALLS_KEPT:]
        if given:
            self.store.set(f"{TASK_OKS_KEY}{task_id}", json.dumps(given))
        whole = str(getattr(request, "full_command_text", "") or "") or key[0]
        found = self.grants(row["id"])
        kept = [
            one
            for one in found
            if one == grant
            or not one.get("task")
            or one["cwd"] != key[1]
            or not (one["command"] == key[0] or runs_within(whole, one["command"]))
        ]
        if len(kept) < len(found):
            self.keep(row["id"], kept)
        said = RAN_FOR_TASK.format(command=first_line(whole))
        meta = {"task_ok_ran": sorted(map(list, used)), "task_id": task_id}
        self.runtime.add_message(row["id"], "notice", said, meta)

    async def offer(self, row: dict, request: Any, held: Iterable[str]) -> list[tuple[str, str]]:
        """What "Allow for this task" would cover on a card holding these reasons ((kind,
        repository) each), or [] where it isn't offered: each of them of a kind and on
        repositories that can be told (Gated.scopes), all of them read (Reasons), the worker at
        its task; and with that allowed the whole request runs, as the floor and Ask first read
        it: never a card whose line does more than it names."""
        held = list(held)
        kinds = {"shell", "mcp"}
        if getattr(request, "kind", "") not in kinds or not held or not self.at_work(row["id"]):
            return []
        if any(not getattr(each, "scopes", ()) or getattr(each, "visibility", 0) for each in held):
            return []
        scopes = {scope for each in held for scope in getattr(each, "scopes", ())}
        oks = self.task_oks(row) | scopes
        events = self.runtime.events
        try:
            if await events.floor(row, request, record=False, oks=oks) is not None:
                return []
            if not self.runtime.yolo(row) and await events.denial(row, request, oks=oks):
                return []
        except Exception:  # (Not read: for once only.)
            logger.warning("Couldn't read %s's line again.", row["id"], exc_info=True)
            return []
        return sorted(scopes)

    def allow_for_task(self, draft: dict) -> tuple[dict, list[dict]]:
        """The owner's "Allow for this task": the card's command allowed, as Allow once (the task
        over by the time it runs, too), and what it covers for the rest of the task (its
        `for_task`). The worker's other cards of the same task that it covers whole are settled
        with it, each allowed once as well, but by what it covers alone, read again as it runs
        (`within`; 0.1.83: an Allow once of one let it run after its remote was pointed
        elsewhere). Raises where the card doesn't offer it, or its task isn't at work any more."""
        target, session_id = draft["target"], draft["session_id"]
        scopes = [[kind, repo] for kind, repo in target.get("for_task") or [] if kind in TASK_KINDS]
        if not scopes:
            raise ValueError(ONCE_ONLY)
        work = self.at_work(session_id)
        if work is None or work[0]["id"] != target.get("task_id"):
            raise ValueError(TASK_OVER)
        task, run = work
        # (A repository's PRs changed any way: their titles and descriptions too, task_lifts.)
        covered = [*scopes, *(["pr-words", repo] for kind, repo in scopes if kind == "pr-changes")]
        others = [
            other
            for other in self.pending(session_id)
            if other["id"] != draft["id"]
            and other["target"].get("task_id") == task["id"]
            and (wanted := other["target"].get("for_task"))
            and all(scope in covered for scope in wanted)
        ]
        entry = {
            "card": draft["id"],
            "cards": [draft["id"], *(other["id"] for other in others)],
            "scopes": scopes,
            "session": session_id,
            "run": run["id"],
            "at": now(),
        }
        self.store.set(f"{TASK_OKS_KEY}{task['id']}", json.dumps([*self.given(task["id"]), entry]))
        return self.allow(draft, task=True), [self.settled(other) for other in others]

    def settled(self, draft: dict) -> dict:
        """A card closed as what was allowed for its task covers it, its line allowed once so."""
        target = draft["target"]
        self.grant(draft["session_id"], target["command"], target.get("cwd", ""), draft["id"],
                   words=target.get("words", ""), task=True, within=True)  # fmt: skip
        draft = self.store.update_draft(
            draft["id"], status="answered", outcome=ALLOWED_TASK_OUTCOME, resolved_at=now()
        )
        self.bus.publish("draft", draft)
        return draft

    def take_back_task(self, card_id: str) -> dict:
        """The owner takes back what they allowed for a task on this card: it covers nothing from
        now on, nor does an Allow once given with it that wasn't used yet; a card still waiting
        that left it out names it. With it goes what another card allowed that covers any of it
        (two open at once, say), whole, and the worker and the chat are told of all that ended.
        The worker is told with its next message."""
        draft = self.store.draft(card_id)
        task_id = draft["target"].get("task_id") or ""
        given = self.given(task_id)
        over = [each for each in given if each["card"] == card_id]
        if not over:
            raise ValueError("That already ended: nothing is allowed by it any more.")
        for _ in given:  # (What one of those covers, another may too.)
            gone = frozenset().union(*map(covers, over))
            over = [each for each in given if covers(each) & gone]
        self.end(over, task_id, "taken back")
        one = over[0]
        said = task_words({(kind, where) for each in over for kind, where in each["scopes"]})
        prompt = wrap(
            "system", "draft-outcome", TAKEN_BACK.format(scopes=said), task=task_id or None
        )
        self.runtime.delivery.hold(
            one["session"], prompt, kind="notice", display=YOU_TOOK_BACK.format(scopes=said)
        )
        return {"said": "Taken back: it waits for your OK again."}

    def end(self, over: list[dict], task_id: str, how: str):
        """What the owner allowed for a task, over (`how`): gone, and, taken back, each OK of one
        command given with it or that stood on it; its line in the chat says so, and the cards
        waiting that left it out name it."""
        changed = drop_task_oks(self.store, task_id, over, taken_back=how == "taken back")
        for draft in changed:
            self.bus.publish("draft", draft)
        for one in over:
            for found in self.store.all(
                "SELECT id FROM messages WHERE session_id=? AND "
                "json_extract(meta, '$.task_ok.card')=?",
                (one["session"], one["card"]),
            ):
                meta = self.store.message(found["id"])["meta"]
                self.store.update_message_meta(
                    found["id"], {**meta, "task_ok": {**meta["task_ok"], "over": how}}
                )
                self.bus.publish("message", {**self.store.message(found["id"]), "amended": True})

    def task_changed(self, task: dict):
        """A task changed (Runtime.task_changed): what the owner allowed for it ends as the run it
        was given in does (reported, failed, accepted, cancelled), as it is stopped, or as it
        goes to another worker."""
        if not (given := self.given(task["id"])):
            return
        going = task["status"] in {"running", "waiting"}
        going = going and not self.store.get(f"stopped:{task['id']}")
        runs = {run["id"] for run in self.runtime.tasks.runs(task["id"]) if not run["ended_at"]}
        over = [
            one
            for one in given
            if not going or one["session"] != task["session_id"] or one["run"] not in runs
        ]
        if over:
            self.end(over, task["id"], "ended")

    def start(self):
        """As Chief of Staff starts: what was allowed for a task that ended meanwhile (by an
        earlier version, say) ends."""
        for task_id in self.store.items(TASK_OKS_KEY):
            task = self.runtime.tasks.find(task_id)
            if task and task["id"] == task_id:
                self.task_changed(task)
            else:
                self.store.delete(f"{TASK_OKS_KEY}{task_id}")

    def words_now(self, row: dict, request: Any) -> str:
        """What the words a command posts are now (words_digest of policy.posted_words), read
        where the line runs, as its card read them (run_folder)."""
        if getattr(request, "kind", "") != "shell":
            return ""
        command = str(getattr(request, "full_command_text", "") or "")
        return words_digest(posted_words(command, run_folder(row, request)))

    async def extended(self, row: dict, request: Any) -> dict | None:
        """The owner's OK of a command, for a line that runs it and then a check of the
        worker's own (P-1a, 0.1.78: the 0.1.77 RC2 Copilot lane's K1, 1.0.128 with haiku, 7 of
        8 runs: `X` allowed, the worker ran `X; gh repo view …`, refused under a second card).
        Only that command as allowed (in that session and folder, with the words its card
        showed), then what `appended` lets follow it that the floor and Ask first each let run
        at once read alone, in the folder the line runs in: anything that needs an OK, or asks
        first, asks again. Used as the OK is, once (the grant, with the line it `covers`)."""
        if row["role"] != WORKER or getattr(request, "kind", "") != "shell":
            return None
        key = self.key(row, request)
        if key is None:
            return None
        line = str(getattr(request, "full_command_text", "") or "")
        folder = run_folder(row, request)
        events = self.runtime.events
        for grant in sorted(self.grants(row["id"]), key=owners_first):
            if not grant.get("allowed", True) or grant["cwd"] != key[1]:
                continue
            if not key[0].startswith(grant["command"]):
                continue
            after = appended(line, grant["command"], folder)
            if after is None:
                continue
            if grant.get("words") and grant["words"] != self.words_now(row, request):
                continue
            try:
                allowed = gated_in(self.store.draft(grant.get("draft") or "")["target"])
            except LookupError:
                continue
            alone = Alone(request, after)
            if await events.floor(row, alone) is not None or await events.denial(row, alone):
                continue
            # And the whole line, as the floor (and Ask first, as it asks first) holds it: only
            # what the owner allowed, read where it runs.
            oks = self.reading(row, grant)
            if not held_only(await events.floor(row, request, oks=oks), line, allowed):
                continue
            if not self.runtime.yolo(row) and not held_only(
                await events.denial(row, request, oks=oks), line, allowed
            ):
                continue
            return {**grant, "covers": key[0]}
        return None

    def run_alone(self, row: dict, request: Any) -> str:
        """What a worker is told as a line that holds a command the owner allowed, but isn't
        that command (nor one its OK holds for: extended), is refused: run it on its own (P-1).
        "" for any other."""
        key = self.key(row, request) if getattr(request, "kind", "") == "shell" else None
        if key is None:
            return ""
        line = str(getattr(request, "full_command_text", "") or "")
        for grant in self.grants(row["id"]):
            if (
                grant.get("allowed", True)
                and grant["cwd"] == key[1]
                and grant["command"] != key[0]
                and runs_within(line, grant["command"])
            ):
                return RUN_ALONE.format(command=grant["command"])
        return ""

    def use(self, session_id: str, grant: dict, call: str = ""):
        """An OK used: it lets its command run once (or the line it `covers`: extended), in the
        call it was used for (`call`, its tool call's id: called_grant). The first time, the
        session's other cards and OKs for that same command are settled (P-1b)."""
        allowed = {key: value for key, value in grant.items() if key != "covers"}
        found = self.grants(session_id)
        kept = [one for one in found if one != allowed]
        self.keep(session_id, kept)
        if len(kept) < len(found):
            self.settle(session_id, allowed)
        if not call:
            return
        used = {key: grant[key] for key in USED if key in grant}
        used["command"] = grant.get("covers", grant["command"])
        calls = [one for one in self.calls(session_id) if one.get("call") != call]
        calls.append({**used, "call": call, "until": clock() + CALL_SECONDS})
        self.store.set(f"grantcalls:{session_id}", json.dumps(calls[-CALLS_KEPT:]))

    def settle(self, session_id: str, grant: dict):
        """The command the owner allowed ran (P-1b, 0.1.78): the session's other cards still
        waiting whose parts that need an OK (gated_in) are all of that same command, in the
        same folder with the same words, are withdrawn, saying so; and another OK of one, not
        used yet, is spent (K1: a second card for the line with a check left waiting; allowed,
        it would have run the command again, a comment posted twice). Only where neither line
        moves where those parts run or what they act on (stays_put; 0.1.78 RC1's P1-2: a card
        for `cd ../web && git push origin main` was withdrawn as the folder's push ran, and its
        push lost). A card for more, or in doubt, stays."""
        try:
            card = self.store.draft(grant.get("draft") or "")
        except LookupError:
            return
        target = card["target"]
        if target.get("kind") != "shell" or not stays_put(target["command"], target.get("cwd", "")):
            return
        ran = gated_in(target)

        def same(other: dict) -> bool:
            return (
                other.get("kind") == "shell"
                and other.get("cwd", "") == target.get("cwd", "")
                and other.get("words", "") == target.get("words", "")
                and gated_in(other) <= ran
                and stays_put(other["command"], other.get("cwd", ""))
            )

        for draft in self.pending(session_id):
            if same(draft["target"]):
                draft = self.store.update_draft(
                    draft["id"],
                    status="rejected",
                    outcome=ALREADY_RAN.format(card=card["id"]),
                    resolved_at=now(),
                )
                self.bus.publish("draft", draft)
        found = self.grants(session_id)
        kept = []
        for one in found:
            if one.get("allowed", True) and one.get("draft"):
                try:
                    if same(self.store.draft(one["draft"])["target"]):
                        continue
                except LookupError:
                    pass
            kept.append(one)
        if len(kept) < len(found):
            self.keep(session_id, kept)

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

    def made_public(self, grant: dict, request: Any) -> set[str]:
        """The repositories an OK's line may make public as it runs (PRE-3; Events.made_public):
        on any card's line, each change of visibility it reads (policy.visibility_read), by name,
        or "" (every one the worker's tasks created) where it can't name the repository; and ""
        on a card for a change of visibility (Gated.visibility; on a card from before it, by its
        reason: visibility_card) where the line runs what it can't read, or it reads no change.
        0.1.79's QA: R2-1, `uv run gh repo edit …` counted none; R2-2, an allowed push after
        `eval "$(ssh-agent -s)"` (words made up) counted all; R3-1, a rename of
        `repos/{owner}/{repo}` with `visibility=public` on its card counted none."""
        if getattr(request, "kind", "") != "shell":
            return set()
        found, blind = visibility_read(str(getattr(request, "full_command_text", "") or ""))
        try:
            target = self.store.draft(grant.get("draft") or "")["target"]
        except LookupError:
            target = {}
        if (target.get("visibility") or visibility_card(target.get("what", ""))) and (
            blind or not found
        ):
            return found | {""}
        return found

    def spoke(self, session_id: str):
        """The owner wrote to the worker: their no to a command holds no longer (it asks on a
        card again, should it run it: their new words may have changed their mind)."""
        found = self.grants(session_id)
        if any(not grant.get("allowed", True) for grant in found):
            kept = [grant for grant in found if grant.get("allowed", True)]
            self.keep(session_id, kept)

    # The card.

    async def ask(
        self,
        row: dict,
        request: Any,
        refusal: Gated,
        by_autopilot: bool = False,
        used: AbstractSet[tuple[str, str]] = frozenset(),
    ) -> str:
        """A request held for the owner's OK (the floor's, or Ask first's): its card, made now
        (one already waiting for the same command is it), naming every reason its line holds
        (held: read as the refusal was, with Autopilot's OK too, `by_autopilot`), what the worker
        is told. One they said no to within half an hour gets none. `used`: what the owner
        allowed for the task that the rest of the line runs by, which its card leaves out."""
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
        )
        autopilot = self.runtime.autopilot
        if draft is None:
            held = await self.held(row, request, refusal, by_autopilot)
            # What of it only the owner may allow, read once Autopilot's line is ticked.
            owners = (
                await self.owners_part(row, request, refusal, held) if autopilot.ticked else None
            )
            for_task = await self.offer(row, request, held) if held.whole else []
            draft = self.card(
                row,
                request,
                refusal,
                *key,
                owners=owners,
                held=held,
                used=used,
                for_task=for_task,
            )
        else:
            autopilot.command_card(row, draft)  # (One from before its run: it may allow it now.)
        return str(refusal).replace(
            FLOOR_WAIT.format(card=""), FLOOR_WAIT.format(card=f" (card {draft['id']})"), 1
        )

    async def held(
        self, row: dict, request: Any, refusal: Gated, by_autopilot: bool = False
    ) -> Reasons:
        """Every reason a card's line holds (0.1.81, page QA's HC28-L1 and HC30-L1: a card named
        the first alone), read as the refusal was (`by_autopilot`: with Autopilot's OK), each
        with those found before it spoken for (policy.SPOKEN_FOR): the refusal, then the floor's
        others; for a worker that asks first, what Ask first holds of the rest of the line (the
        parts the floor holds made `true`: rest_of_line), then of all of it a merge
        (MERGING_ASKS) or a kind of the owner's not named yet (`sudo` on a push), not its own
        words for what the floor holds already (a comment, an issue's deletion). Up to
        MOST_HELD."""
        found: Reasons = Reasons([refusal])
        if getattr(request, "kind", "") != "shell":
            return found
        events = self.runtime.events
        spoken = {base_of(refusal)}

        async def next_held(asks: bool, given: Any) -> str | None:
            token = SPOKEN_FOR.set(frozenset(spoken))
            try:
                if asks:
                    more = await events.denial(row, given, owners=by_autopilot)
                else:
                    more = await events.floor(row, given, owners=by_autopilot, record=False)
            finally:
                SPOKEN_FOR.reset(token)
            base = getattr(more, "base", "")
            if (
                more is None
                or base in spoken
                or not (isinstance(more, Gated) or base == MERGING_ASKS)
            ):
                return None
            spoken.add(base)
            return more

        try:
            while len(found) < MOST_HELD and (more := await next_held(False, request)):
                found.append(more)
            if self.runtime.yolo(row):
                return found
            line = str(getattr(request, "full_command_text", "") or "")
            if (rest := rest_of_line(line, found)) is not None:
                given = request if rest == line else RestOfLine(request, rest)
                while len(found) < MOST_HELD and (more := await next_held(True, given)):
                    found.append(more)
            kinds = {card_kind(base_of(each)) for each in found}
            while len(found) < MOST_HELD and (more := await next_held(True, request)):
                kind = card_kind(base_of(more))
                if base_of(more) == MERGING_ASKS or (kind != "" and kind not in kinds):
                    found.append(more)
                    kinds.add(kind)
        except Exception:  # (Not read: the card names what it found.)
            found.whole = False
            logger.warning("Couldn't read all of %s's line.", row["id"], exc_info=True)
        found.whole = found.whole and len(found) < MOST_HELD
        return found

    async def owners_part(
        self, row: dict, request: Any, refusal: Gated, held: Iterable[str] = ()
    ) -> str:
        """What of a command only the owner may allow, as Autopilot reads it as its card is made
        (0.1.80): "" for nothing, policy.KIND_ phrases else, each kind of the owner's its line
        holds (`held`, 0.1.81) after the first: the first by its reason (Gated.base:
        policy.card_kind); then all of it read again by the floor and, as the worker asks
        first, by Ask first, with only what Autopilot may allow let through (policy.OWNERS_ONLY):
        anything they hold then is the owner's (another part of the line, a field after the one
        its card names), as is a card whose OK may change a repository's visibility, or a line
        that changes one (visibility_read), or anything not read."""
        first = await self.owners_first(row, request, refusal)
        if not first:
            return first
        kinds = [first]
        for found in held:
            kind = card_kind(getattr(found, "base", ""))
            if kind != "" and (kind or KIND_UNKNOWN) not in kinds:
                kinds.append(kind or KIND_UNKNOWN)
        return said_together(kinds)

    async def owners_first(self, row: dict, request: Any, refusal: Gated) -> str:
        """The first of the owner's kinds a card holds, as owners_part reads it."""
        kind = card_kind(refusal.base)
        if kind != "":
            return kind or KIND_UNKNOWN
        line = str(getattr(request, "full_command_text", "") or "")
        events = self.runtime.events
        try:
            if refusal.visibility or (
                getattr(request, "kind", "") == "shell" and visibility_read(line)[0]
            ):
                return KIND_PUBLIC
            held = await events.floor(row, request, owners=True, record=False)
            if held is None and not self.runtime.yolo(row):
                held = await events.denial(row, request, owners=True)
        except Exception:  # (Not read: the owner's.)
            logger.warning("Autopilot couldn't read a command of %s's.", row["id"], exc_info=True)
            return KIND_UNKNOWN
        if held is None:
            return ""
        return card_kind(getattr(held, "base", "")) or KIND_UNKNOWN

    def card(
        self,
        row: dict,
        request: Any,
        refusal: Gated,
        command: str,
        cwd: str,
        owners: str | None = None,
        held: Iterable[str] = (),
        used: AbstractSet[tuple[str, str]] = frozenset(),
        for_task: Sequence[tuple[str, str]] = (),
    ) -> dict:
        """A card for the owner: the command, what it does (every reason its line holds, `held`),
        in the worker's chat and under Needs you, with its notification. `owners`: what of it
        only they may allow (owners_part; None where Autopilot's line isn't ticked); `for_task`,
        `used`: what "Allow for this task" would cover, and what one given before does: Autopilot
        allows the card at once where nothing is, while it is on (its notification then
        none)."""
        held = list(held) or [refusal]
        task = self.runtime.turn_task(row["id"]) or (
            (self.runtime.tasks.current(row["id"]) or {}).get("id") or ""
        )
        target = {
            "command": command,
            "cwd": cwd,
            "what": "; ".join(dict.fromkeys(reason for each in held for reason in held_said(each))),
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
        if parts := [visible(part) for part in held_parts(held, whole)]:
            target["parts"] = parts
        # A program's name spelled with a letter drawn like another, and what it is read as.
        if target["kind"] == "shell" and (named_so := names_read_as(whole)):
            target["read_as"] = [
                {"name": visible(name), "read": read} for name, read in named_so.items()
            ]
        # The words each comment, review or approval in it posts, as posted, what draws nothing as
        # an escape: the card marks where they start and end (Gated.says, RC6-1).
        if says := [visible(words) for words in refusal.says]:
            target["says"] = says
            target["words"] = words_digest(refusal.says)
            if refusal.fills:  # (What gh fills in as it runs, shown as written: RC1-5.)
                target["says_note"] = SAYS_FILLED
        if any(getattr(found, "visibility", False) for found in held):
            target["visibility"] = True  # (Its OK may make a repository public: made_public, R2-1.)
        if owners is not None:
            target["owners"] = owners
        # "Allow for this task", where all it holds is of a kind that has it; and what of the line
        # runs by one given before, which the card leaves out (stood_on).
        if for_task:
            target["for_task"] = [list(scope) for scope in for_task]
            target["for_task_said"] = task_words(for_task)
        if used:
            target["under"] = sorted(map(list, used))
        # Its line in the worker's chat and its notification: those parts, or the whole, cut.
        said = "\n".join(parts) if parts else target["shown"]
        said = said if len(said) <= MOST_SHOWN else said[:MOST_SHOWN] + "…"
        draft = self.store.create_draft(row["id"], KIND, target, said, note=target["what"])
        self.runtime.add_message(
            row["id"], "draft", said, {"draft_id": draft["id"], "label": LABEL}
        )
        self.bus.publish("draft", draft)
        # (One Autopilot allows for the owner now: nothing to tell them.)
        if not self.runtime.autopilot.command_card(row, draft):
            self.alert_card(row, draft)
        return draft

    def alert_card(self, row: dict, draft: dict):
        """A card's notification: what it does, and its command (the parts of it that need the
        owner's OK first, when it is part of a longer line)."""
        target, said = draft["target"], draft["text"]
        heading = named(target) if target.get("parts") else said.splitlines()[0] if said else ""
        # A write's file first: its toast and banner are cut, and the reason is long (P77-2).
        alerted = (
            f"{heading[:200]} · {target['what']}"
            if target["kind"] == "write"
            else f"{target['what']}: {heading[:200]}"
        )
        self.runtime.alert(
            alerted,
            session_id=row["id"],
            needs_action=True,
            title=f"{LABEL} · {self.runtime.display_title(row)}",
            draft_id=draft["id"],
        )

    def taken_back(self, draft: dict):
        """An OK Autopilot gave that wasn't used, taken back as it stopped (take_back): its card
        drawn for the owner again, with its notification; its worker told, with its next
        message, not to run the command until it is told it's allowed."""
        self.bus.publish("draft", draft)
        row = self.store.find_session(draft["session_id"])
        if not row:
            return
        self.alert_card(row, draft)
        target = draft["target"]
        prompt = wrap(
            "system", "draft-outcome", AUTOPILOT_TAKEN_BACK.format(command=target["command"]),
            task=target.get("task_id") or None,
        )  # fmt: skip
        said = AUTOPILOT_WITHDRAWN.format(command=named(target))
        self.runtime.delivery.hold(row["id"], prompt, kind="notice", display=said)

    async def decide(self, draft: dict, decision: DraftDecision) -> dict:
        """The owner's answer on its card: Allow once (the worker told to run it now), Allow for
        this task (told so, and what it covers from now on: allow_for_task), or Don't allow (told
        not to)."""
        command = draft["target"]["command"]
        said = named(draft["target"])
        if decision.action == "allow_task":
            draft, others = self.allow_for_task(draft)
            scopes = draft["target"]["for_task_said"]
            text = ALLOWED_FOR_TASK.format(command=command, scopes=scopes)
            text += "".join(ALSO_ALLOWED.format(command=one["target"]["command"]) for one in others)
            meta = {"task_ok": {"card": draft["id"]}}
            await self.tell(draft, text, YOU_ALLOWED_TASK.format(scopes=scopes), meta=meta)
            return draft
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

    def allow(self, draft: dict, by: str = "", task: bool = False) -> dict:
        """The owner's OK: its command may run once, in that session and folder; `by`: Autopilot
        gave it for them (its OK lets through less: Events.on_permission); `task`: they gave it
        with "Allow for this task"."""
        target = draft["target"]
        self.grant(
            draft["session_id"],
            target["command"],
            target.get("cwd", ""),
            draft["id"],
            words=target.get("words", ""),
            by=by,
            task=task,
        )
        outcome = AUTOPILOT_OUTCOME if by == AUTOPILOT else "Allowed once."
        outcome = ALLOWED_TASK_OUTCOME if task else outcome
        draft = self.store.update_draft(
            draft["id"], status="answered", outcome=outcome, resolved_at=now()
        )
        self.bus.publish("draft", draft)
        return draft

    def autopilot_allows(self, draft: dict, meta: dict) -> dict:
        """Autopilot's Allow once for the owner (0.1.80), as theirs (allow, then tell): its OK
        Autopilot's, the worker told so, and the owner's chat with its line (`meta`: its entry in
        Autopilot's record)."""
        draft = self.allow(draft, by=AUTOPILOT)
        target = draft["target"]
        text = AUTOPILOT_ALLOWED.format(command=target["command"]) + ALLOWED_ONCE
        said = AUTOPILOT_YOU.format(command=named(target))
        self.runtime.background(self.tell(draft, text, said, meta=meta))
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

    async def tell(
        self, draft: dict, text: str, display: str, reopen: bool = True, meta: dict | None = None
    ):
        """The worker told of the owner's answer at once (a turn of its own). Closed meanwhile
        (idle, say), it is opened again to hear their OK, never unheard; their no (`reopen`
        False) it hears with its next message, its chat saying so now (HC6-I1). `meta`: on the
        line its chat shows (Autopilot's)."""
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
        await self.runtime.drafts.tell_drafter(draft, text, True, display=display, meta=meta)
