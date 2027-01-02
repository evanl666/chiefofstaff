"""The asks ledger (QA10 E151, E152, E158, E159): every ask of the owner, whatever it came by,
is filed under a subject, the one choice it is about, so that one choice is asked once, answered
once, and known by every worker that waits on it.

- Channels: a decision card (`decision`, ask_decision), a question or blocked report
  (`question`, by its `ownerq:` id), a question card (`ask_user`, Copilot's ask_user), a note of
  the Router's that needs the owner (`notify`), and an ask at the end of a done report filed as
  a question (Tools.embedded_ask).
- Sameness is Chief of Staff's, not the asking model's: what two asks name (a command, a file, a
  PR, a version, a day: named.py) and their topic words (numbers whole, Chinese as character
  pairs) are compared, with no model call (a tool call answers at once). The same within one owner
  request (a team is a request's tasks) or a worker's own tasks joins one subject; across requests
  it is only "possibly the same", for the owner to Merge. When unsure, they are two asks.
- Any answer settles the subject: every other ask on it is answered in its own channel with
  the same words, each worker once (`settle`), and a choice is kept as the decision on it.
  Autopilot's answer (autopilot/answers.py) settles an ask only when it is the one open on its
  subject, of one asker (`alone`): one answer for several is the owner's; never a decision.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime
from itertools import pairwise
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from . import catalog
from .envelope import wrap
from .limits import heuristic_view
from .models import DraftDecision
from .named import (
    DECLINES,
    Ask,
    Verdict,
    compare,
    keys,
    shared_options,
    short_answer,
    without,
)
from .peers import clip
from .roles import ROUTER
from .store import hours_ago, now
from .tasks import OPEN

if TYPE_CHECKING:
    from .runtime import Runtime

logger = logging.getLogger(__name__)

SAME = "same"
POSSIBLY = "possibly"
LATIN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)*")
# Words any question to the owner uses: they tell no choice from another.
STOP = catalog.STOP | frozenset(
    "about again all any ask asked asking call choose choice confirm decide decided decision "
    "get go going if instead into is keep kept know may might more must need needed needs next "
    "no not now ok okay one option options pick prefer question shall should so some still "
    "suggest than think us use want wants yes".split()
)
CJK_STOP = frozenset(
    "我们 你们 是否 需要 还是 哪个 哪一 应该 选择 决定 一下 可以 这个 那个 什么 现在 继续 请你 "
    "请您 是不 不是 要不 不要 用哪 你的 我的 的话 一个".split()
)
# Which ask of a subject Needs you shows (the others fold into it): the richest first.
CHANNELS = ("decision", "ask_user", "question", "notify")
# Open asks compared for "possibly the same" on Home (pairs: a few dozen at most).
COMPARED = 40
# Options that answer any question say nothing of what is chosen.
ANSWERS = frozenset("yes no ok okay yeah sure y n true false".split())
# A joined ask of the Router's (notify_owner refused as asked already) waits this long at most.
ROUTER_ASK_HOURS = 72


class SharedAskError(Exception):
    """An answer that may settle only an ask alone on its subject (Autopilot's): others wait on
    the same choice, or it has several askers. Nothing was settled."""


def reopen(store: Any, channel: str, ref: str):
    """What Autopilot answered and then withdrew (Stop before its answer went out): open again,
    as asked (Logbook.give_back, in its transaction)."""
    store.execute(
        "UPDATE asks SET status='open', answer='', settled_at=NULL WHERE channel=? AND ref=? "
        "AND status='settled'",
        (channel, ref),
    )


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(text.split()).rstrip(".!?\u3002\uff01\uff1f")


def stem(word: str) -> str:
    """A word without the ending its other forms differ by: serve, serves, served, serving."""
    if not word.isalpha() or len(word) <= 3:
        return word
    for suffix in ("ing", "ed"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    else:
        if word.endswith("s") and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "aeiouls":
        word = word[:-1]  # (running, runn: run)
    return word


def topic(text: str) -> frozenset[str]:
    """What a question is about: its telling words (numbers whole: "1.11", "v0.1.58"), and
    character pairs of Chinese and Japanese text; a long one's of its start and end
    (heuristic_view: an answer in chat may be the owner's 200,000 characters)."""
    text = unicodedata.normalize("NFKC", heuristic_view(text)).casefold()
    found = {stem(word) for word in LATIN.findall(text) if word not in STOP}
    for run in catalog.CJK.findall(text):
        pairs = [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]
        found.update(pair for pair in pairs if pair not in CJK_STOP)
    return frozenset(found)


def apart(a: frozenset[str], b: frozenset[str], values: frozenset[str] = frozenset()) -> bool:
    """Whether two asks' words each name something the other does not (the API's port and the
    metrics server's, staging and prod, login and signup: QA 0.1.61 Q3, Q4): two choices,
    however many words they share. Not numbers, nor the options' own words (`values`): those
    are what is chosen ("serve 1.12 instead?" asks the same choice as "which k?")."""

    def telling(mine: frozenset[str], theirs: frozenset[str]) -> bool:
        # (Chinese pairs: one whose characters are all in the other's words says nothing new.)
        chars = {c for word in theirs for c in word}
        return any(
            word not in values
            and len(word) > 1
            and not any(c.isdigit() for c in word)
            and not (catalog.CJK.fullmatch(word) and set(word) <= chars)
            for word in mine - theirs
        )

    return telling(a, b) and telling(b, a)


# How a question asks for more than another does ("Delete the backups and the database?").
ADDS = re.compile(r"\b(?:and|plus|also)\b|&|和|以及|并且|还有|同时", re.IGNORECASE)
# How a question in Chinese asks at all: of no choice in particular (and its pairs with the words
# around them neither).
POLITE = re.compile(
    "可不可以|能不能|要不要|行不行|可以吗|行吗|好吗|可否|能否|是否|可以|请问|吗|呢|"
    "(?:请|麻烦)(?:你|您)?(?:决定|选择|确认|拍板|定|选)(?:一下|下)?"
)


# Words that join two others: a word more after one is no closer name ("cents or whole units").
JOINS = frozenset("or and to of in on for with".split())
# What ends a label or a clause: what follows starts anew ("Invoices: …", "[billing] …",
# "Invoices - …", "For invoices, …", 【账单】…).
BREAK = re.compile("[:;,.!?()\\[\\]{}|\\n\u3001\u3002\u3010\u3011\u2014]|\\s(?:[-\u2013/>]+|=>)\\s")


def stems(words: str) -> frozenset[str]:
    return frozenset(stem(word) for word in words.split())


# What a question says is done, or how, and not which thing it is about: "Invoices: round totals
# to cents?" asks what "Invoices: totals in cents?" does (QA 0.1.83), and "Invoices: monthly totals
# …" may not. Words that hardly ever name a thing; when unsure, a word is a closer name.
DONE = stems(
    "abort absorb accept acknowledge acquire activate adapt adjust adopt aggregate align "
    "allocate allow alter always amend announce append apply arrange ask assemble assign "
    "assume authenticate avoid await calculate choose cite clamp classify coalesce collapse "
    "collect combine compare compile compress compute concatenate condense confirm "
    "consolidate consume crop deactivate debounce decide decline decode decrease decrypt "
    "deduct dedupe deduplicate defer define delegate deliver demote deny deprecate derive "
    "describe detach detect determine disallow discard disclose dismiss dispatch distribute "
    "divide embed emit encourage encrypt enforce enqueue enrich ensure enumerate erase "
    "escalate evaluate evict exclude exempt expand expose extend extract flatten flip flush "
    "forbid fulfil generate give honor ignore implement impose include increase increment "
    "infer inform ingest inherit inject insert inspect interpolate interpret invalidate "
    "invert invoke isolate join keep locate maintain mandate mark mask memoize migrate mimic "
    "multiply mute obfuscate omit onboard overwrite paginate parse perform persist pluralize "
    "populate postpone predict prefer prefetch prepare prepend preserve prevent prohibit "
    "promote propagate protect provide provision prune publish purge raise rank reassign "
    "rebuild recalculate receive recommend reconcile reconnect redact redeem reduce refuse "
    "regenerate reindex relocate remember remind renew reorder rephrase replicate reproduce "
    "require reschedule resize resolve respect restrict restructure resubmit retain retrieve "
    "reveal revise revoke rewrite round serialize serve settle shorten shrink shuffle "
    "simulate snooze squash stagger strip submit substitute subtract suggest suppress suspend "
    "terminate throttle tighten tolerate transcribe transform transmit treat trim truncate "
    "tweak unlock unpublish use validate verify waive warn withdraw withhold wrap"
)
# These may ("the store page", "store hours"): what is done only to several, no such name's
# ("store session tokens").
DONE_TO = stems(
    "attach cap convert create delete encode fetch format hide highlight limit move name pad "
    "pause put reject remove rename render replace restart resume retry reuse rotate save "
    "send set show skip sort store take translate"
)
# (What the second word of such a name is.)
NAMED = frozenset(
    "buttons colors colours conflicts credits errors events fields hours icons keys limits links "
    "locations modes names notes options orders pages permissions points policies requests rules "
    "settings sizes states strings tables tags times".split()
)
# Most words that end so say how; these name one.
NAMES_IN_LY = frozenset(
    "anomaly assembly butterfly costly daily early elderly emily family fortnightly friendly "
    "hourly italy july kelly likely molly monopoly monthly nightly only orderly quarterly reply "
    "sally supply timely weekly yearly".split()
)
# How much of an option: "whole units or cents" offers what "units or cents" does.
MEASURES = stems("whole full exact")
# Labels that are what is done: what follows names the thing ("Delete: store pages?").
DOES = frozenset(
    "approve cancel close delete disable drop enable install kill merge reject remove rename "
    "restart revert stop uninstall".split()
)
# The same in Chinese: what is done, and the words before it that say how, or to what.
HAN_DONE = (
    "四舍五入|取整|进位|舍去|截断|显示|展示|保存|存储|存放|使用|采用|改用|选用|限制|限定|命名|保留|"
    "设为|设定|设成|改成|改为|换成|发送|发给|计算|隐藏|忽略|跳过|重试|始终|总是|一律|一直"
)
HAN_HOW = "统一|自动|直接|立即|马上|应该|需要|继续|都|先|再|应|需|要|把|将|用|按"
HAN_ACTS = re.compile(f"(?:{HAN_HOW})*+(?:{HAN_DONE})(?:{HAN_HOW}|{HAN_DONE})*+")
HAN_FIRST = re.compile(f"(?:{HAN_HOW})++")
HAN_NEXT = re.compile(HAN_DONE)
# What makes the word before it a name (显示名称, 重试次数), and an act (四舍五入到分).
HAN_NAMED = re.compile(
    "名|按钮|方式|规则|权限|路径|空间|次数|时间|时长|期限|条件|列表|"
    "字段|页|图标|位置|格式|顺序|状态|周期|策略|范围|说明|选项|功能|"
    "结果|模式|类型|数量|大小|目录|文件|服务|菜单|键|率|的"
)
HAN_AFTER = frozenset("到为成在至给于进用按以")
HAN_DOES = tuple(
    "重启 删除 移除 关闭 停止 取消 卸载 安装 禁用 启用 批准 拒绝 合并 回滚 重命名".split()
)


def shared_start(one: str, other: str) -> int:
    """How many characters two texts start with alike."""
    return next(
        (at for at, (a, b) in enumerate(zip(one, other, strict=False)) if a != b),
        min(len(one), len(other)),
    )


def several(words: Sequence[tuple[str, bool]]) -> bool:
    """Whether the name a question goes on with is of several things ("session tokens in …")."""
    for word, starts in words:
        if starts or word in VALUE_STOP or word in JOINS:
            return False
        if word == "data" or (len(word) > 3 and word[-1] == "s" and word[-2] not in "sui"):
            return True
    return False


def acts(words: list[tuple[str, bool]], at: int) -> bool:
    """Whether a question's word says what is done, or how, not which thing: the first after its
    label, or one right before "to", "in" and the like ("totals round to cents"). `words`: each
    with whether a label or a clause ended before it (`split_words`)."""
    (before, _), (word, starts), (after, _) = words[at - 1 : at + 2]
    known = stem(word)
    done = known in DONE or (len(word) > 5 and word.endswith(("ize", "ify")))
    if not starts:
        return done and after in JOINS
    if known in MEASURES:
        return words[at + 2 : at + 3] == [("or", False)]
    return before not in DOES and (
        done
        or (len(word) > 4 and word.endswith("ly") and word not in NAMES_IN_LY)
        or (known in DONE_TO and after not in NAMED and several(words[at + 1 : at + 4]))
    )


def han_acts(added: str, before: str, after: str, starts: bool) -> bool:
    """The same of what one question in Chinese adds within another's words."""
    if len(added) > 12 or HAN_NAMED.match(after):
        return False
    if not starts:
        return after[:1] in HAN_AFTER and bool(HAN_ACTS.fullmatch(added))
    if before.endswith(HAN_DOES):
        return False
    first = HAN_FIRST.fullmatch(added) and HAN_NEXT.match(after)  # (自动 before 保存…)
    return bool(first or HAN_ACTS.fullmatch(added))


def split_words(text: str) -> list[tuple[str, bool]]:
    """A text's words, each with whether a label or a clause ended before it."""
    found, at = [], 0
    for word in LATIN.finditer(text):
        found.append((word[0], bool(BREAK.search(text, at, word.start()))))
        at = word.end()
    return found


def split_han(text: str) -> tuple[str, set[int]]:
    """A text's Chinese characters in a row, and where a label or a clause ended before one."""
    parts: list[str] = []
    starts: set[int] = set()
    at = size = 0
    for run in catalog.CJK.finditer(text):
        if BREAK.search(text, at, run.start()):
            starts.add(size)
        parts.append(run[0])
        size += len(run[0])
        at = run.end()
    return "".join(parts), starts


def closer(one: str, other: str, words: frozenset[str]) -> bool:
    """Whether a question says more closely which thing another is about, one of `words` (its
    own) set within the other's: "Restart the billing server?" of "Restart the server?",
    重启计费服务器 of 重启服务器. Not one that says what is done, or how (`acts`)."""
    mine, theirs = (
        POLITE.sub(" ", unicodedata.normalize("NFKC", heuristic_view(text)).casefold())
        for text in (one, other)
    )
    written = split_words(mine)
    said = [stem(word) for word, _ in written]
    pairs = set(pairwise(stem(word) for word in LATIN.findall(theirs)))
    if any(
        word in words
        and before not in JOINS
        and not after[0].isdigit()  # ("Publish version 0.1.82?")
        and (before, after) in pairs
        and not acts(written, at)
        for at, (before, word, after) in enumerate(zip(said, said[1:], said[2:], strict=False), 1)
    ):
        return True
    (a, starts), (b, _) = split_han(mine), split_han(theirs)
    start = shared_start(a, b)
    end = shared_start(a[start:][::-1], b[start:][::-1])
    more = len(a) - len(b)
    if not (start and end) or start + end != len(b) or more < 2:
        return False
    # (What is added may start as what follows it does: each place it can stand in.)
    places = [start]
    while places[-1] > 1 and a[places[-1] - 1] == a[places[-1] - 1 + more]:
        places.append(places[-1] - 1)
    return not any(
        han_acts(a[at : at + more], a[:at], a[at + more :], at in starts) for at in places[:12]
    )


def words_of(new: Ask, old: Ask) -> tuple[frozenset[str], frozenset[str]]:
    """The telling words of two asks, a command or a file both name as one word each."""
    left, mine = without(new.text, old)
    right, theirs = without(old.text, new)
    return topic(POLITE.sub(" ", left)) | mine, topic(POLITE.sub(" ", right)) | theirs


def weighed(
    new: Ask, old: Ask, values: frozenset[str] = frozenset(), stated: bool = False
) -> tuple[Verdict, frozenset[str], frozenset[str]]:
    """Whether two asks are about one choice, by what they name and by what their other words
    say (ALIKE: nothing tells them apart), and the telling words of each."""
    verdict = compare(new, old, values, stated)
    a, b = words_of(new, old)
    if verdict == Verdict.UNSURE or verdict == Verdict.OTHER:
        return verdict, a, b
    values |= chosen(new) | chosen(old) | both(new, old)
    more, less = a - b - values, b - a - values
    if (
        (more and ADDS.search(new.text) and not ADDS.search(old.text))
        or (more and closer(new.text, old.text, more))
        or (less and closer(old.text, new.text, less))
        or other_values(new, old)
        or apart(a, b, values)
    ):
        verdict = Verdict.UNSURE
    return verdict, a, b


def likeness(
    one: str | Ask, other: str | Ask, values: frozenset[str] = frozenset(), stated: bool = False
) -> tuple[str, float]:
    """Whether an ask is about the same choice as another (its answer, or its card, would be the
    first one's): SAME (the same words, or most of the shorter one's telling words in the other,
    and nothing in each the other does not name), POSSIBLY (several shared), or "" (not: too
    little shared, or each names another command, file, PR, version, day…). When unsure, not the
    same: the owner sees both (Merge). `values`: words that say nothing of what it is about (whom
    the Router's note names). `stated`: `one` is a decision as the Router says it."""
    new, old = (ask if isinstance(ask, Ask) else Ask(ask) for ask in (one, other))
    said = plain(new.text)
    if said and said == plain(old.text):
        verdict = compare(new, old, values, stated)
        if verdict < Verdict.UNSURE and other_values(new, old):
            verdict = Verdict.UNSURE
        if verdict < Verdict.UNSURE:
            return SAME, 1.0
        return ("", 0.0) if verdict == Verdict.OTHER else (POSSIBLY, 1.0)
    verdict, a, b = weighed(new, old, values, stated)
    shared = len(a & b)
    if verdict == Verdict.OTHER or shared < (1 if any("\x1f" in word for word in a & b) else 2):
        return "", 0.0
    small, large = sorted((len(a), len(b)))
    held = shared / small
    # Two words a long report happens to share with a short question are not its subject.
    if held >= 0.6 and (shared >= 3 or large <= 8) and verdict == Verdict.ALIKE:
        return SAME, held
    if held >= 0.35:
        return POSSIBLY, held
    return "", 0.0


def option_words(options: Sequence[str]) -> frozenset[str]:
    """The words of the options an ask gives (Rule A, Rule B: rule, a, b)."""
    found: set[str] = set()
    for option in options:
        text = unicodedata.normalize("NFKC", option).casefold()
        found |= {stem(word) for word in LATIN.findall(text)}
        found |= topic(option)
    return frozenset(found)


def telling_options(ask: Ask) -> list[frozenset[str]]:
    """What each option of an ask says that its others don't, but those that only decline."""
    offered = [option_words([o]) for o in ask.options if not DECLINES.match(o)]
    offered = [words for words in offered if words]
    common = frozenset.intersection(*offered) if len(offered) > 1 else frozenset()
    return [rest for words in offered if (rest := words - common - ANSWERS)]


def chosen(ask: Ask) -> frozenset[str]:
    """The words of an ask that are what is chosen, not what it is about: those of its options
    ("Redis or Postgres?") and of the answer it got. Not of the one option it asks about
    ("Deploy to staging?": "Deploy to staging", "Not now")."""
    found = option_words([short_answer(ask.answer)]) if ask.answer else frozenset()
    options = telling_options(ask)
    if len(options) < 2:
        return found - topic(ask.text)
    every = frozenset().union(*options)
    words = topic(ask.text)
    named = [option for option in options if option & words]
    return found | (every - words if len(named) == 1 else every)


def both(new: Ask, old: Ask) -> frozenset[str]:
    """The words of the options two asks both give, when they give two of them or more: what is
    chosen on either."""
    shared = shared_options(new.options, old.options)
    return option_words(sorted(shared)) if len(shared) > 1 else frozenset()


def other_values(new: Ask, old: Ask) -> bool:
    """Two asks that each give values to choose among, none of them alike (an answer among the
    one's is none to the other), or one thing to agree to, each another ("Ask Alice", "Ask
    Bob")."""
    mine, theirs = telling_options(new), telling_options(old)
    if len(mine) == len(theirs) == 1:
        return bool(mine[0] & theirs[0]) and apart(mine[0], theirs[0])
    if len(mine) < 2 or len(theirs) < 2:
        return False
    return not (frozenset().union(*mine) & frozenset().union(*theirs))


# Words that say nothing of a decision's value. Not "no", "only", "not", "all": they are it
# ("email only" is not "email and SMS"); nor one letter (rule A is not rule B).
VALUE_STOP = frozenset(
    "an as at be by for from in into is it its of on so that the their them then this to use "
    "using we with".split()
)


def value_words(text: str) -> frozenset[str]:
    text = unicodedata.normalize("NFKC", heuristic_view(text)).casefold()
    found = {stem(word) for word in LATIN.findall(text) if word not in VALUE_STOP}
    for run in catalog.CJK.findall(text):
        pairs = [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]
        found.update(pair for pair in pairs if pair not in CJK_STOP)
    return frozenset(found)


def same_value(old: str, new: str) -> bool:
    """Whether a decision recorded on a choice says what the one in force on it says, in other
    words ("Which k? → 1.11", then "The ranker serves k 1.11"): every word of the old answer is
    in it (numbers whole: 1.11 is not 1.12), and it says nothing the old one (its question with
    its answer) did not. When unsure, not the same: its workers hear it."""
    answer = old.partition(" \u2192 ")[2]
    said = value_words(new)
    return bool(said) and value_words(answer or old) <= said and said <= value_words(old)


def related(one: str | Ask, other: str | Ask, values: frozenset[str] = frozenset()) -> bool:
    """Whether a question is about what a decision of its own task settled: the same, or half
    the telling words of the shorter shared (R1: "Which tie rule, then?" of "Rule A or rule
    B?"), with nothing in each the other does not name (prod is not staging: QA 0.1.61 Q4). An
    unrelated one on that task is not (owner report 0.1.58: "already decided")."""
    if likeness(one, other, values)[0] == SAME:
        return True
    new, old = (ask if isinstance(ask, Ask) else Ask(ask) for ask in (one, other))
    verdict, a, b = weighed(new, old, values)
    shared = len(a & b)
    return bool(shared) and shared / min(len(a), len(b)) >= 0.5 and verdict == Verdict.ALIKE


def alike_options(new: Ask, old: Ask) -> bool:
    """Two asks offering two or more of the same options (not yes, no and the like), about
    nothing the other does not name (live D2: "Which file format does the export use?" with CSV
    and JSON, after "CSV or JSON?"; not the metrics server's port, after the API's: QA 0.1.61
    Q3)."""
    if len(shared_options(new.options, old.options)) < 2:
        return False
    verdict, a, b = weighed(new, old)
    # (Options that only agree or decline are any question's: "Allow once", "Do not run".)
    return verdict == Verdict.ALIKE and bool(a & b or len(telling_options(new)) > 1)


def filed(text: str) -> str:
    """An ask's words as they are filed."""
    return clip(" ".join(text.split()), 2000)


def subject_id() -> str:
    return "sub" + uuid4().hex[:6]


# A report's last words that ask the owner to choose (E152: "Want me to open a PR?"), or say
# it still waits on them (live D6: "I'm blocked: I asked you for three things").
ASKS_TO_CHOOSE = re.compile(
    r"\b(?:should|shall) (?:i|we)\b|\bdo you (?:want|prefer)\b|\bwould you (?:like|prefer)\b|"
    r"\bwant me to\b|\bwhich\b|\bprefer\b|\bor\b|\bok(?:ay)? (?:to|with)\b|\bconfirm\b|"
    r"要不要|是否|还是|哪个|哪一|哪种|选哪|你想|您想|需不需要|可以吗|行吗|好吗",
    re.IGNORECASE,
)
ASKS_PLAINLY = re.compile(
    r"\b(?:please|pls) (?:choose|decide|confirm|pick|let me know|tell me)\b|"
    r"\blet me know (?:which|whether|if)\b|\byour call\b|\bup to you\b|"
    r"请(?:你|您)?(?:选择|决定|确认|告诉|回复|定)",
    re.IGNORECASE,
)
STILL_WAITS = re.compile(
    r"\bblocked\b|\bwaiting (?:on|for) (?:you|your)\b|\bneeds? (?:from )?you\b|\bneed your\b|"
    r"\bfrom you\b|\buntil you\b|卡住|等你|等您|需要你|需要您|差你|差您",
    re.IGNORECASE,
)
SENTENCE = re.compile("(?<=[.!?\u3002\uff01\uff1f])\\s*|\n+")


def tail(text: str) -> str:
    """A report's last words: its last paragraph (or the last 400 characters of it)."""
    parts = [part.strip() for part in re.split(r"\n\s*\n", text.strip()) if part.strip()]
    return parts[-1][-400:] if parts else ""


def embedded_ask(text: str) -> str:
    """The ask a report ends with, for the owner to choose ("" for none): a question to them
    among its last sentences, or a plain request to decide."""
    sentences = [s.strip() for s in SENTENCE.split(tail(text)) if s and s.strip()]
    for sentence in reversed(sentences[-3:]):
        asking = sentence.endswith(("?", "\uff1f")) and ASKS_TO_CHOOSE.search(sentence)
        if asking or ASKS_PLAINLY.search(sentence):
            return clip(sentence, 500)
    return ""


def still_waits(text: str) -> bool:
    """A report's last words say it still waits on the owner."""
    return bool(STILL_WAITS.search(tail(text)))


class Ledger:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store

    # Filing

    def anchor(self, session_id: str, task_id: str = "") -> str:
        """Where an ask joins others by itself: the owner request its task was made for (a team
        is a request's tasks), else its worker's own tasks; "" for the Router's (it joins any)."""
        row = self.store.find_session(session_id) if session_id else None
        if not row or row["role"] == ROUTER:
            return ""
        if task_id and (request := self.store.get(f"req:{task_id}")):
            return f"req:{request}"
        return f"worker:{session_id}"

    def candidates(self) -> list[dict]:
        """Subjects an ask may be about: those with an open ask, or a decision in force."""
        return self.store.all(
            """SELECT * FROM subjects WHERE merged_into='' AND (
            id IN (SELECT subject_id FROM asks WHERE status='open')
            OR decision_id IN (SELECT id FROM decisions WHERE status='active'))
            ORDER BY updated_at DESC LIMIT 300"""
        )

    def asked(self, subject: dict, decision: dict | None = None) -> list[Ask]:
        """What a subject was asked as: its first words, its open asks', and the question of the
        decision on it (`decision`: that one), each with the options it gave and the answer it
        got. One cut short (a title, a long question kept with its answer) is whole here."""
        rows = self.store.all(
            "SELECT text, options, status FROM asks WHERE subject_id=? AND "
            "status IN ('open', 'settled') ORDER BY created_at, id",
            (subject["id"],),
        )
        given = {row["text"]: json.loads(row["options"] or "[]") for row in rows}
        every = tuple(dict.fromkeys(option for options in given.values() for option in options))
        question, arrow, answer = "", "", ""
        if decision := decision or self.decided(subject):
            question, arrow, answer = decision["text"].partition(" \u2192 ")
        said = [subject["title"], *(row["text"] for row in rows if row["status"] == "open")]
        found: dict[str, Ask] = {}
        for text in filter(None, [*said, question]):
            start = text.removesuffix("\u2026").rstrip()
            whole = next(
                (t for t in given if t == text or (start != text and t.startswith(start))), text
            )
            found[whole] = Ask(whole, tuple(given.get(whole) or every), answer if arrow else "")
        return list(found.values())

    def anchors(self, subject: dict) -> set[str]:
        rows = self.store.all(
            "SELECT DISTINCT session_id, task_id FROM asks WHERE subject_id=?", (subject["id"],)
        )
        found = {self.anchor(row["session_id"], row["task_id"]) for row in rows}
        return (found | {subject["anchor"]}) - {""}

    def joins(self, subject: dict, anchor: str) -> bool:
        """Whether an ask from `anchor` joins a subject by itself: never across requests."""
        theirs = self.anchors(subject)
        return not anchor or not theirs or theirs == {anchor}

    def decided_asks(self, decision: dict) -> list[Ask]:
        """What a decision was asked as (its subject's asks), with its answer."""
        subject = self.of_decision(decision)
        return self.asked(subject, decision) if subject else []

    def match(
        self,
        text: str,
        anchor: str,
        exclude: str = "",
        options: Sequence[str] = (),
        names: frozenset[str] = frozenset(),
        session_id: str = "",
        stated: bool = False,
    ) -> list[dict]:
        """The subjects an ask is about, best first: {subject, level, joins}. `options`: the
        choices it gives; `names`: words it may use only to say whom it is about (the Router's
        note names the worker); `session_id`: the worker asking; `stated`: not an ask but a
        decision as the Router says it, its value in it."""
        found = []
        ask = Ask(filed(text), tuple(options))
        waits = self.waits_with(session_id) if anchor.startswith("req:") else set()
        for subject in self.candidates():
            if subject["id"] == exclude:
                continue
            levels = [likeness(ask, said, names, stated) for said in self.asked(subject)]
            level, score = max(levels, key=lambda pair: (pair[0] == SAME, pair[1]))
            if (
                level == POSSIBLY
                and waits
                and self.joins(subject, anchor)
                and self.open_from(subject["id"], waits)
            ):
                # Two parts of a team each waiting for the other, both asking the owner: one
                # choice, whatever words each found for it (QA 0.1.61 teamwork T11).
                level = SAME
            if level:
                found.append(
                    {
                        "subject": subject,
                        "level": level,
                        "score": score,
                        "joins": level == SAME and self.joins(subject, anchor),
                    }
                )
        found.sort(key=lambda item: (not item["joins"], item["level"] != SAME, -item["score"]))
        return found

    def same(
        self, text: str, anchor: str, options: Sequence[str] = (), session_id: str = ""
    ) -> dict | None:
        """The subject an ask from `anchor` joins by itself, if one."""
        found = self.match(text, anchor, options=options, session_id=session_id)
        return found[0]["subject"] if found and found[0]["joins"] else None

    def waits_with(self, session_id: str) -> set[str]:
        """The workers it asked (ask_session) that asked it too, since its task began: each
        waits for the other, so what both ask the owner then is how to settle it."""
        task = self.runtime.tasks.current(session_id) if session_id else None
        if not task:
            return set()
        since = datetime.fromisoformat(task["created_at"]).timestamp()
        rows = self.store.all(
            "SELECT asker, target FROM questions WHERE asked>=? AND (asker=? OR target=?)",
            (since, session_id, session_id),
        )
        asked = {row["target"] for row in rows if row["asker"] == session_id}
        return asked & {row["asker"] for row in rows if row["target"] == session_id}

    def open_from(self, subject: str, sessions: set[str]) -> bool:
        """Whether one of these workers has an open ask on a subject."""
        marks = ",".join("?" * len(sessions))
        return bool(
            self.store.one(
                f"SELECT 1 FROM asks WHERE subject_id=? AND status='open' "  # noqa: S608
                f"AND session_id IN ({marks})",
                (subject, *sessions),
            )
        )

    def names(self) -> frozenset[str]:
        """The words of open workers' names and their tasks' titles, and what those name."""
        found: set[str] = set()
        for row in self.store.open_sessions():
            title = self.runtime.display_title(row)
            found |= topic(title) | keys(title)
        for task in self.runtime.tasks.listed():
            found |= topic(task["title"]) | keys(task["title"])
        return frozenset(found)

    def file(
        self,
        channel: str,
        ref: str,
        session_id: str,
        task_id: str,
        text: str,
        *,
        options: list[str] | None = None,
        subject: str = "",
        join: bool = True,
    ) -> dict:
        """An ask, filed under its subject: `subject` when it joined one, else the one it is
        the same as (`join`), else a new one. Asked again on the same card or question (still
        open), it is that ask, its words as they stand now. `options`: the choices it gives
        (None: not a choice, e.g. a question for a file or a token)."""
        text = filed(text)
        given = json.dumps(options) if options is not None else ""
        found = self.store.one(
            "SELECT * FROM asks WHERE channel=? AND ref=? AND session_id=? AND status='open'",
            (channel, ref, session_id),
        )
        if found:
            self.store.execute(
                "UPDATE asks SET text=?, options=? WHERE id=?", (text, given, found["id"])
            )
            now_asked = Ask(text, tuple(options or ()))
            before = Ask(found["text"], tuple(json.loads(found["options"] or "[]")))
            if verdict := compare(now_asked, before):
                found["subject_id"] = self.asks_else(found, text, verdict)
            return {**found, "text": text, "options": given}
        anchor = self.anchor(session_id, task_id)
        if not subject and join:
            subject = (self.same(text, anchor, options or (), session_id) or {}).get("id", "")
        stamp = now()
        if subject:
            self.store.execute(
                "UPDATE subjects SET updated_at=?, anchor=CASE WHEN anchor='' THEN ? ELSE anchor "
                "END WHERE id=?",
                (stamp, anchor, subject),
            )
        else:
            subject = subject_id()
            self.store.execute(
                """INSERT INTO subjects(id, anchor, title, created_at, updated_at)
                VALUES (?,?,?,?,?)""",
                (subject, anchor, clip(text, 300), stamp, stamp),
            )
        identifier = "ask" + uuid4().hex[:8]
        self.store.execute(
            """INSERT INTO asks(id, subject_id, channel, ref, session_id, task_id, text, options,
            created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (identifier, subject, channel, ref, session_id, task_id, text, given, stamp),
        )
        self.changed()
        return self.store.row("SELECT * FROM asks WHERE id=?", (identifier,))

    def asks_else(self, ask: dict, text: str, verdict: Verdict) -> str:
        """An open ask updated to name more, or something else ("Run `make`?", then "Run `make
        install`?"): its subject is what it asks now, so its answer is never kept as the first
        one's. A subject others asked too, or decided already, stays as it is: an ask of
        something else gets one of its own."""
        subject = self.subject(ask["subject_id"])
        others = self.store.one(
            "SELECT 1 FROM asks WHERE subject_id=? AND id!=?", (ask["subject_id"], ask["id"])
        )
        if subject and not others and not subject["decision_id"]:
            self.store.execute(
                "UPDATE subjects SET title=?, updated_at=? WHERE id=?",
                (clip(text, 300), now(), subject["id"]),
            )
            return subject["id"]
        return self.split(ask["id"])["id"] if verdict > Verdict.MORE else ask["subject_id"]

    def changed(self):
        """An ask filed or settled: a Slack thread it is asked in says so at once
        (conversations.py)."""
        if conversations := getattr(self.runtime, "conversations", None):
            conversations.wake()

    def subject_of(self, channel: str, ref: str) -> dict | None:
        row = self.store.one(
            "SELECT subject_id FROM asks WHERE channel=? AND ref=? ORDER BY created_at DESC",
            (channel, ref),
        )
        return self.subject(row["subject_id"]) if row else None

    def subject(self, identifier: str) -> dict | None:
        found = self.store.one("SELECT * FROM subjects WHERE id=?", (identifier,))
        seen = set()
        while found and found["merged_into"] and found["id"] not in seen:
            seen.add(found["id"])
            found = self.store.one("SELECT * FROM subjects WHERE id=?", (found["merged_into"],))
        return found

    def decided(self, subject: dict | None) -> dict | None:
        """The decision in force on a subject (as it stands now), if one."""
        if not subject or not subject["decision_id"]:
            return None
        try:
            found = self.runtime.decisions.current(subject["decision_id"])
        except ValueError:
            return None
        return found if found["status"] == "active" else None

    def of_decision(self, decision: dict) -> dict | None:
        """The subject a decision (as it stands now) settles: its own, made for it if it had
        none (one from before the ledger)."""
        if found := self.store.one(
            "SELECT * FROM subjects WHERE decision_id=? AND merged_into=''", (decision["id"],)
        ):
            return found
        stamp, identifier = now(), subject_id()
        tasks = self.runtime.decisions.linked(decision["id"])
        task = self.runtime.tasks.find(tasks[0]) if tasks else None
        self.store.execute(
            """INSERT INTO subjects(id, anchor, title, decision_id, created_at, updated_at)
            VALUES (?,?,?,?,?,?)""",
            (
                identifier,
                self.anchor(task["session_id"], task["id"]) if task else "",
                clip(decision["text"].partition(" \u2192 ")[0], 300),
                decision["id"],
                stamp,
                stamp,
            ),
        )
        return self.subject(identifier)

    def decided_as(self, text: str, tasks: list[str]) -> tuple[dict | None, list[dict]]:
        """What a decision of the Router's (replacing none it named) changes: the one in force on
        the same choice (in its tasks' request; any, for none), which it replaces (one value for
        one choice: E151, E153), and those only possibly the same, which stay."""
        task = self.runtime.tasks.find(tasks[0]) if tasks else None
        anchor = self.anchor(task["session_id"], task["id"]) if task else ""
        same: dict | None = None
        possibly: list[dict] = []
        question, arrow, _ = text.partition(" \u2192 ")
        for match in self.match(question, anchor, stated=not arrow):
            decision = self.decided(match["subject"])
            if not decision:
                continue
            if match["joins"] and not same:
                same = decision
            elif decision["id"] not in {d["id"] for d in [*possibly, *([same] if same else [])]}:
                possibly.append(decision)
        return same, possibly[:2]

    def recorded(self, decision: dict, tasks: list[str]):
        """A decision the Router recorded (replacing none): the subject it settles is the one
        asked the same (within its tasks' request), else one of its own. The asks open on it
        stay open (the Router says when its decision answers them: answers_question)."""
        if self.store.one("SELECT id FROM subjects WHERE decision_id=?", (decision["id"],)):
            return
        task = self.runtime.tasks.find(tasks[0]) if tasks else None
        anchor = self.anchor(task["session_id"], task["id"]) if task else ""
        question, arrow, _ = decision["text"].partition(" \u2192 ")
        found = [
            match
            for match in self.match(question, anchor, stated=not arrow)
            if match["joins"] and not self.decided(match["subject"])
        ]
        if found:
            self.decide(found[0]["subject"]["id"], decision["id"])
        else:
            self.of_decision(decision)

    def decide(self, subject: str, decision: str):
        self.store.execute(
            "UPDATE subjects SET decision_id=?, updated_at=? WHERE id=?", (decision, now(), subject)
        )

    def carry(self, old: list[str], new: str):
        """A decision replaced: the subjects it settled are settled by the new one."""
        for identifier in old:
            self.store.execute(
                "UPDATE subjects SET decision_id=? WHERE decision_id=?", (new, identifier)
            )

    # What is open

    def alive(self, ask: dict, updates: set[str] | None = None) -> bool:
        """Whether an ask still waits for the owner where it was asked (`updates`: the ids of
        the Router's notes under Needs you, when read already)."""
        channel, ref = ask["channel"], ask["ref"]
        if channel in {"decision", "ask_user"}:
            try:
                draft = self.store.draft(ref)
            except LookupError:
                return False
            if draft["status"] != "pending":
                return False
            if channel == "decision":
                askers = draft["target"].get("askers") or []
                return any(a["session_id"] == ask["session_id"] for a in askers)
            return True
        if channel == "question":
            return bool(self.store.get(f"ownerq:{ref}"))
        if channel == "notify":
            if not ref.isdigit():
                return ask["created_at"] > hours_ago(ROUTER_ASK_HOURS)
            if updates is None:
                updates = {str(update["id"]) for update in self.runtime.owner_updates()}
            return ref in updates
        return False

    def live(self, subject: str = "") -> list[dict]:
        """Open asks, oldest first (those no longer waiting where they were asked are closed)."""
        rows = self.store.all(
            "SELECT * FROM asks WHERE status='open' AND (?='' OR subject_id=?) "
            "ORDER BY created_at, id",
            (subject, subject),
        )
        found, gone = [], []
        updates = (
            {str(update["id"]) for update in self.runtime.owner_updates()}
            if any(row["channel"] == "notify" and row["ref"].isdigit() for row in rows)
            else set()
        )
        for row in rows:
            (found if self.alive(row, updates) else gone).append(row)
        for row in gone:
            self.store.execute(
                "UPDATE asks SET status='closed', settled_at=? WHERE id=? AND status='open'",
                (now(), row["id"]),
            )
        return found

    def shared(self, channel: str, ref: str, session_id: str = "") -> bool:
        """Whether an ask is not alone: several askers on it, or another open on its subject
        (Autopilot leaves those to the owner: claim's `alone`)."""
        rows = self.store.all(
            "SELECT id, subject_id FROM asks WHERE channel=? AND ref=? AND status='open' "
            "AND (?='' OR session_id=?)",
            (channel, ref, session_id, session_id),
        )
        if len(rows) > 1:
            return True
        return any(ask["id"] != row["id"] for row in rows for ask in self.live(row["subject_id"]))

    def drop(self, channel: str, ref: str, session_id: str = ""):
        """An ask withdrawn (its worker went on, its task ended): no longer open."""
        self.store.execute(
            "UPDATE asks SET status='withdrawn', settled_at=? WHERE channel=? AND ref=? "
            "AND status='open' AND (?='' OR session_id=?)",
            (now(), channel, ref, session_id, session_id),
        )

    def unjoin(self, session_id: str, text: str):
        """A note of the Router's joined to an ask, sent again as about something else: not
        that ask's."""
        self.store.execute(
            "UPDATE asks SET status='withdrawn', settled_at=? WHERE channel='notify' "
            "AND session_id=? AND text=? AND ref LIKE 'r:%' AND status='open'",
            (now(), session_id, filed(text)),
        )

    def choices(self, asks: list[dict]) -> list[str] | None:
        """The options asked on a subject (None: none of its asks is a choice)."""
        found: list[str] = []
        choice = False
        for ask in asks:
            if ask["options"]:
                choice = True
                found += json.loads(ask["options"])
        return list(dict.fromkeys(found)) if choice else None

    # Settling

    async def settle(
        self,
        channel: str,
        ref: str,
        answer: str,
        *,
        session_id: str = "",
        decision: dict | None = None,
        by: str = "owner",
        declined: bool = False,
        note: bool = False,
    ) -> list[dict]:
        """The owner answered an ask (or the Router did for them: `by`): every other open ask on
        its subject is answered with the same words where it was asked, and closes; each worker
        hears it once. A choice answered elsewhere than on a decision card is kept as the
        decision on the subject (`decision`: the one the answer made or kept; `note`: their words
        picked no option of a decision in force, which stays). `declined`: Not now. The asks
        answered so."""
        claimed = self.claim(channel, ref, answer, session_id)
        return await self.pass_on(
            claimed, answer, decision=decision, by=by, declined=declined, note=note
        )

    def claim(
        self, channel: str, ref: str, answer: str, session_id: str = "", *, alone: bool = False
    ) -> tuple[list[dict], list[dict]]:
        """settle's first step, at once (before what was asked leaves where it was): the asks
        answered, and the others on their subjects, all settled now. `alone`: only if it is one
        ask, the only one open on its subject (else SharedAskError, nothing settled)."""
        rows = self.store.all(
            "SELECT * FROM asks WHERE channel=? AND ref=? AND status='open' "
            "AND (?='' OR session_id=?)",
            (channel, ref, session_id, session_id),
        )
        if not rows:
            return [], []
        mine = {row["id"] for row in rows}
        others = [
            ask
            for subject in {row["subject_id"] for row in rows}
            for ask in self.live(subject)
            if ask["id"] not in mine
        ]
        if alone and (others or len(rows) > 1):
            raise SharedAskError(f"{len(rows) + len(others)} asks of one choice")
        stamp = now()
        for ask in [*rows, *others]:
            self.store.execute(
                "UPDATE asks SET status='settled', answer=?, settled_at=? WHERE id=?",
                (answer.strip()[:2000], stamp, ask["id"]),
            )
        self.changed()
        return rows, others

    async def pass_on(
        self,
        claimed: tuple[list[dict], list[dict]],
        answer: str,
        *,
        decision: dict | None = None,
        by: str = "owner",
        declined: bool = False,
        note: bool = False,
    ) -> list[dict]:
        """settle's second step: the decision kept, the other asks answered."""
        rows, others = claimed
        if not rows:
            return []
        answer = answer.strip()
        channel, ref = rows[0]["channel"], rows[0]["ref"]
        subjects = {row["subject_id"] for row in rows}
        subject = self.subject(rows[0]["subject_id"])
        every = [*rows, *others]
        if (
            decision is None
            and by == "owner"
            and not declined
            and answer
            and channel != "decision"
            and (options := self.choices(every)) is not None
        ):
            decision, note = await self.keep_choice(subject, every, options, answer, channel, ref)
        if decision and not note and subject:
            for identifier in subjects:
                self.decide(identifier, decision["id"])
            # Every asker's task relies on it now.
            for ask in every:
                if ask["task_id"]:
                    self.store.execute(
                        "INSERT OR IGNORE INTO task_decisions(task_id, decision_id) VALUES (?,?)",
                        (ask["task_id"], decision["id"]),
                    )
        if restated := self.restating(subjects, every):
            # The Router's notes saying this choice again, apart (only possibly the same):
            # answered with it, as on its subject (RC4 live L5: one stayed under Needs you).
            stamp = now()
            for ask in restated:
                self.store.execute(
                    "UPDATE asks SET status='settled', answer=?, settled_at=? WHERE id=? "
                    "AND status='open'",
                    (answer[:2000], stamp, ask["id"]),
                )
            others = [*others, *restated]
        if not others:
            self.runtime.publish_state()
            return []
        told = {row["session_id"] for row in rows}
        if channel in {"question", "ask_user"} and by == "owner":
            # The Router heard this answer already (Asks.tell_router_answer).
            told.add(self.store.get("router_id") or "")
        asked_by = self.who(rows)
        for ask in others:
            try:
                await self.answer_ask(
                    ask, answer, decision, by, declined, note, told, asked_by, subject
                )
            except Exception:
                logger.warning("Could not pass the answer to ask %s on.", ask["id"], exc_info=True)
            told.add(ask["session_id"])
        self.runtime.publish_state()
        return others

    async def keep_choice(
        self,
        subject: dict | None,
        asks: list[dict],
        options: list[str],
        answer: str,
        channel: str,
        ref: str,
    ) -> tuple[dict | None, bool]:
        """The owner answered a choice outside a decision card: their pick, or their words on a
        first ask, is the decision on its subject (replacing the one in force); words that pick
        none of the options of a subject decided already are a note, the decision stays."""
        decisions = self.runtime.decisions
        kept = self.decided(subject)
        named = decisions.named({"options": [{"choice": o} for o in options]}, answer)
        if kept and not named:
            return kept, True
        question = clip(" ".join((subject or asks[0])["title" if subject else "text"].split()), 300)
        tasks = list(dict.fromkeys(ask["task_id"] for ask in asks if ask["task_id"]))
        try:
            recorded = await decisions.record(
                f"{question} \u2192 {named or answer}",
                tasks,
                [kept["id"]] if kept else [],
                f"ask:{channel}:{ref}",
            )
        except Exception:
            logger.warning("Could not keep the owner's answer as a decision.", exc_info=True)
            return None, False
        return recorded["decision"], False

    def who(self, asks: list[dict]) -> str:
        """Who asked, as the owner reads it: “Login API”, the Router."""
        names = []
        for ask in asks:
            row = self.store.find_session(ask["session_id"])
            if not row:
                continue
            name = "the Router" if row["role"] == ROUTER else f"“{self.runtime.display_title(row)}”"
            if name not in names:
                names.append(name)
        return " and ".join(names) or "another worker"

    async def answer_ask(
        self,
        ask: dict,
        answer: str,
        decision: dict | None,
        by: str,
        declined: bool,
        note: bool,
        told: set[str],
        asked_by: str,
        subject: dict | None,
    ):
        """One other ask on a settled subject, answered where it was asked."""
        runtime = self.runtime
        quiet = ask["session_id"] in told  # It heard the answer already: closed without a word.
        where = f"where {asked_by} asked the same"
        if declined:
            said = f"The owner did not decide this now ({where})" + (
                f": {answer}" if answer else "."
            )
        elif note and decision:
            said = (
                f"The owner picked none of the options ({where}): {answer}\nTheir decision stays "
                f"in force: {decision['text']}."
            )
        elif decision and by == "owner":
            said = f"The owner decided ({where}): {decision['text'].partition(' → ')[2] or answer}"
        elif by == "router":
            said = f"The Router answered for the owner ({where}): {answer}"
        else:
            said = f"The owner answered ({where}): {answer}"
        if ask["channel"] == "decision":
            card = self.store.draft(ask["ref"])
            if card["status"] != "pending":
                return
            short = answer if len(answer) <= 80 else answer[:79].rstrip() + "\u2026"
            status = "rejected" if declined else "answered"
            outcome = "Not decided" if declined else f"Answered {where}: {short}"
            card = runtime.decisions.close(card["id"], status, outcome)
            if not quiet:
                await runtime.decisions.tell_askers(
                    card,
                    said,
                    "Not decided" if declined else f"Decision: {short}",
                    decision["id"] if decision else "",
                    "Not decided by you" if declined else f"Decided: {short}",
                )
            return
        if ask["channel"] == "ask_user":
            draft = self.store.draft(ask["ref"])
            if draft["status"] != "pending":
                return
            action = (
                DraftDecision(action="reject", reason=answer)
                if declined
                else DraftDecision(action="answer", text=said if not quiet else answer)
            )
            with suppress(ValueError):  # No longer waited on: closed as such.
                runtime.asks.answer_request(draft, action, settle=False)
            return
        if ask["channel"] == "question":
            question = runtime.asks.owner_question(ask["ref"])
            if not question:
                return
            if declined or quiet or by == "router":
                runtime.asks.dismiss(ask["ref"], "")  # (The Router heard it with the first.)
                task = runtime.tasks.find(question.get("task_id") or "")
                if task and not quiet:
                    runtime.asks.go_on(task)
                if not quiet:
                    await runtime.delivery.deliver(
                        ask["session_id"],
                        wrap("router", "message", said, task=task["id"] if task else None),
                        kind="router",
                        display=clip(said, 200),
                        meta={"task_id": task["id"]} if task else None,
                        steer=True,
                    )
                return
            asked = clip(" ".join(question["text"].split()), 300)
            # The Router hears one answer once (not again for each question it closes).
            if (router := self.store.get("router_id") or "") in told:
                runtime.asks.router_heard.add(ask["ref"])
            told.add(router)
            runtime.delivery.hold(
                ask["session_id"],
                wrap(
                    "system",
                    "context",
                    f"The owner's next message answers your question “{asked}”: they answered "
                    f"it {where}.",
                ),
                kind="notice",
                display=f"Answered {where}",
            )
            await runtime.task_actions.answer_question(ask["ref"], answer, tell_router=False)
            return
        if ask["channel"] == "notify":
            if ask["ref"].isdigit():
                with suppress(LookupError, ValueError):
                    runtime.update_seen(int(ask["ref"]))
            if (router := self.store.get("router_id")) and subject and not quiet:
                runtime.delivery.hold(
                    router,
                    wrap(
                        "system",
                        "question-closed",
                        f"Your note to the owner about “{clip(subject['title'], 200)}” is "
                        f"answered: {said}",
                    ),
                    kind="notice",
                    display=f"Answered: {clip(subject['title'], 120)}",
                )

    # The owner's own word on sameness

    async def merge(self, identifier: str, into: str) -> dict:
        """The owner says two subjects are one (Merge on "possibly the same as"): the asks of
        one join the other's. Merged into one decided already, they are answered with that
        decision."""
        subject, other = self.subject(identifier), self.subject(into)
        if not subject or not other or subject["id"] == other["id"]:
            raise ValueError("Nothing to merge.")
        moved = self.live(subject["id"])
        self.store.execute(
            "UPDATE asks SET subject_id=? WHERE subject_id=?", (other["id"], subject["id"])
        )
        self.store.execute(
            "UPDATE subjects SET merged_into=?, updated_at=? WHERE id=?",
            (other["id"], now(), subject["id"]),
        )
        decision = self.decided(other)
        if decision and moved and not self.live_others(other["id"], moved):
            # The same as a choice decided already: that decision is its answer.
            value = decision["text"].partition(" \u2192 ")[2] or decision["text"]
            first = moved[0]
            await self.settle_merged(moved, value, decision)
            logger.info("Merged %s into decided %s (%s)", subject["id"], other["id"], first["id"])
        self.runtime.publish_state()
        return self.subject(other["id"]) or other

    def live_others(self, subject: str, moved: list[dict]) -> list[dict]:
        ids = {ask["id"] for ask in moved}
        return [ask for ask in self.live(subject) if ask["id"] not in ids]

    async def settle_merged(self, asks: list[dict], value: str, decision: dict):
        stamp = now()
        for ask in asks:
            self.store.execute(
                "UPDATE asks SET status='settled', answer=?, settled_at=? WHERE id=?",
                (value, stamp, ask["id"]),
            )
            if ask["task_id"]:
                self.store.execute(
                    "INSERT OR IGNORE INTO task_decisions(task_id, decision_id) VALUES (?,?)",
                    (ask["task_id"], decision["id"]),
                )
        told: set[str] = set()
        for ask in asks:
            try:
                await self.answer_ask(
                    ask, value, decision, "owner", False, False, told, "you decided before",
                    None,
                )  # fmt: skip
            except Exception:
                logger.warning("Could not answer ask %s.", ask["id"], exc_info=True)
            told.add(ask["session_id"])

    def split(self, ask_id: str) -> dict:
        """The owner says an ask is not the same as the others on its subject: a subject of its
        own."""
        ask = self.store.one("SELECT * FROM asks WHERE id=?", (ask_id,))
        if not ask:
            raise ValueError("No such ask.")
        stamp = now()
        identifier = subject_id()
        self.store.execute(
            """INSERT INTO subjects(id, anchor, title, created_at, updated_at)
            VALUES (?,?,?,?,?)""",
            (
                identifier,
                self.anchor(ask["session_id"], ask["task_id"]),
                clip(ask["text"], 300),
                stamp,
                stamp,
            ),
        )
        # Kept apart: never joined to the other one again by itself.
        self.store.execute(
            "UPDATE asks SET subject_id=? WHERE channel=? AND ref=? AND session_id=?",
            (identifier, ask["channel"], ask["ref"], ask["session_id"]),
        )
        self.store.set(f"apart:{identifier}", ask["subject_id"])
        self.runtime.publish_state()
        return self.subject(identifier) or {}

    # Views

    @staticmethod
    def keys(ask: dict) -> list[str]:
        """Its item under Home's Needs you, as one of these: a question its task's row shows,
        or by itself."""
        channel, ref = ask["channel"], ask["ref"]
        if channel in {"decision", "ask_user"}:
            return [f"draft:{ref}"]
        if channel == "question":
            return [f"task:{ask['task_id']}"] * bool(ask["task_id"]) + [f"question:{ref}"]
        if channel == "notify" and ref.isdigit():
            return [f"update:{ref}"]
        return []

    def folded(self, present: set[str]) -> dict[str, dict]:
        """One item for each subject asked more than once (E158): the items under Needs you
        (`present`, by key) folded into another's, by key, with the subject they are in; the
        one shown first: a decision card, a question card, a question, a note of the Router's,
        the oldest of a kind."""
        found: dict[str, dict] = {}
        for subject in self.view():
            items = []
            for ask in sorted(subject["asks"], key=lambda a: CHANNELS.index(a["channel"])):
                key = next((k for k in ask["keys"] if k in present), "")
                if key and key not in items:
                    items.append(key)
            for key in items[1:]:
                found[key] = {"subject": subject["id"], "into": items[0]}
        return found

    def ask_view(self, ask: dict) -> dict:
        row = self.store.find_session(ask["session_id"])
        task = self.runtime.tasks.find(ask["task_id"]) if ask["task_id"] else None
        router = bool(row and row["role"] == ROUTER)
        return {
            "id": ask["id"],
            "channel": ask["channel"],
            "keys": self.keys(ask),
            "router": router,
            "worker": "the Router" if router else (self.runtime.display_title(row) if row else ""),
            "session_id": ask["session_id"],
            "task_id": task["id"] if task else "",
            "task_title": task["title"] if task else "",
            "text": self.runtime.drafts.owner_text(ask["text"]),
            "at": ask["created_at"],
        }

    def asked_by(self, asks: list[dict]) -> str:
        """ "asked by 2 workers + the Router"."""
        workers = {a["session_id"] for a in asks if not a.get("router")}
        router = any(a.get("router") for a in asks)
        parts = []
        if workers:
            parts.append(f"{len(workers)} worker{'s' if len(workers) > 1 else ''}")
        if router:
            parts.append("the Router")
        return "asked by " + " + ".join(parts)

    def view(self) -> list[dict]:
        """Subjects with an open ask, for Home's Needs you: those asked more than once (one
        card), decided before, or possibly the same as another (Merge)."""
        live = self.live()
        if not live:
            return []
        grouped: dict[str, list[dict]] = {}
        for ask in live:
            subject = self.subject(ask["subject_id"])
            if subject:
                grouped.setdefault(subject["id"], []).append(ask)
        subjects = {key: self.subject(key) for key in grouped}
        decided = [
            subject
            for subject in self.store.all(
                """SELECT * FROM subjects WHERE merged_into='' AND decision_id IN
                (SELECT id FROM decisions WHERE status='active') ORDER BY updated_at DESC
                LIMIT ?""",
                (COMPARED,),
            )
            if subject["id"] not in grouped
        ]
        shown = []
        said: dict[str, list[Ask]] = {}  # Each subject's words, read once.
        for key, asks in list(grouped.items())[:COMPARED]:
            subject = subjects[key]
            if not subject:
                continue
            decision = self.decided(subject) or self.last_decision(subject)
            others = [subjects[k] for k in grouped if k != key]
            possibly = self.possibly(subject, [*others, *decided], said)
            if len(asks) < 2 and not decision and not possibly:
                continue
            views = [self.ask_view(ask) for ask in asks]
            for view, ask in zip(views, asks, strict=True):
                # The Router's note that only says again what a worker asked: nothing to read.
                mine = plain(ask["text"])
                if view["router"] and any(
                    other is not ask
                    and (plain(other["text"]) in mine or mine in plain(other["text"]))
                    for other in asks
                ):
                    view["restates"] = True
            shown.append(
                {
                    "id": subject["id"],
                    "title": self.runtime.drafts.owner_text(subject["title"]),
                    "asks": views,
                    "asked_by": self.asked_by(views),
                    **(
                        {
                            "decided": {
                                "id": decision["id"],
                                "text": decision["text"],
                                "value": decision["text"].partition(" \u2192 ")[2]
                                or decision["text"],
                                "at": decision["created_at"],
                                "in_force": decision["status"] == "active",
                            }
                        }
                        if decision
                        else {}
                    ),
                    **({"possibly": possibly} if possibly else {}),
                }
            )
        return shown

    def last_decision(self, subject: dict) -> dict | None:
        if not subject["decision_id"]:
            return None
        try:
            return self.runtime.decisions.current(subject["decision_id"])
        except ValueError:
            return None

    def possibly(
        self,
        subject: dict,
        others: Sequence[dict | None],
        said: dict[str, list[Ask]] | None = None,
    ) -> list[dict]:
        """Other subjects this one is possibly the same as: the same words across requests, or
        some of them. Never one the owner kept apart."""
        found = []
        apart = {self.store.get(f"apart:{subject['id']}") or ""}
        mine = self.asked(subject)
        for other in others:
            if (
                not other
                or other["id"] in apart
                or self.store.get(f"apart:{other['id']}") == (subject["id"])
            ):
                continue
            if said is None or other["id"] not in said:
                theirs = self.asked(other)
                if said is not None:
                    said[other["id"]] = theirs
            else:
                theirs = said[other["id"]]
            levels = [likeness(one, two)[0] for one in mine for two in theirs]
            if not any(levels):
                continue
            decision = self.decided(other)
            found.append(
                {
                    "id": other["id"],
                    "title": self.runtime.drafts.owner_text(other["title"]),
                    **(
                        {"decided": decision["text"].partition(" \u2192 ")[2] or decision["text"]}
                        if decision
                        else {}
                    ),
                }
            )
        return found[:3]

    def restating(self, subjects: set[str], asks: list[dict]) -> list[dict]:
        """The Router's notes open on a subject of their own that say again a worker's choice
        answered now ("Packing list worker needs an answer on its card: Paris or Rome?" of its
        "Which city …: Paris or Rome?"): possibly the same, naming every option of it and its
        asker (two words of its name or task, not the options'). Never a note of a choice of
        no telling options (Yes or No), nor one that only shares words (another server's port) or
        names something else (another command, PR, version).
        """
        options = self.choices(asks)
        named = [topic(option) for option in options or []]
        if not named or not all(named):
            return []
        router = self.store.get("router_id") or ""
        values = option_words(options or [])
        askers: set[str] = set()
        for ask in asks:
            row = self.store.find_session(ask["session_id"]) if ask["session_id"] else None
            if not row or row["id"] == router:
                continue
            task = self.runtime.tasks.find(ask["task_id"]) if ask["task_id"] else None
            for name in (self.runtime.display_title(row), row["title"], (task or {}).get("title")):
                askers |= topic(name or "")
        askers -= values
        texts = [found["title"] for key in subjects if (found := self.subject(key))]
        said = [Ask(text, tuple(options or [])) for text in (*texts, *(a["text"] for a in asks))]
        restated = []
        for ask in self.live():
            if (
                ask["subject_id"] in subjects
                or ask["channel"] != "notify"
                or ask["session_id"] != router
                or not ask["ref"].isdigit()
            ):
                continue
            words = topic(ask["text"])
            if (
                all(option <= words for option in named)
                and len(words & askers) >= 2
                and any(
                    likeness(ask["text"], one, values)[0]
                    and compare(Ask(ask["text"]), one) < Verdict.UNSURE
                    for one in said
                )
            ):
                restated.append(ask)
        return restated

    def router_lines(self) -> list[str]:
        """Open asks by subject, for the Router: only those asked more than once."""
        lines = []
        for subject in self.view():
            if len(subject["asks"]) < 2:
                continue
            names = ", ".join(
                dict.fromkeys(
                    ask["worker"] + (f" ({ask['task_id']})" if ask["task_id"] else "")
                    for ask in subject["asks"]
                )
            )
            lines.append(
                f"- “{clip(subject['title'], 160)}”: {subject['asked_by']} ({names}); one "
                "answer reaches them all"
            )
        return lines

    # Workers keep up

    def in_force(self, session_id: str, text: str) -> tuple[str, list[str]]:
        """Decisions in force for a worker's open tasks that it was not given yet (nor is in
        `text`, the prompt it gets now): a short line, with their ids ("" when none)."""
        rows = self.store.all(
            """SELECT d.id, d.text, l.task_id FROM task_decisions l
            JOIN decisions d ON d.id=l.decision_id JOIN tasks t ON t.id=l.task_id
            WHERE t.session_id=? AND d.status='active' AND t.status IN ({})
            ORDER BY d.created_at""".format(",".join("?" * len(OPEN))),  # noqa: S608
            (session_id, *sorted(OPEN)),
        )
        if not rows:
            return "", []
        given = set(json.loads(self.store.get(f"dgiven:{session_id}") or "[]"))
        fresh: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["id"] in given:
                continue
            fresh.setdefault(row["id"], {"text": row["text"], "tasks": []})["tasks"].append(
                row["task_id"]
            )
        mentioned = [identifier for identifier in fresh if identifier in text]
        listed = [(k, v) for k, v in fresh.items() if k not in mentioned][-5:]
        if not listed:
            return "", mentioned
        lines = "\n".join(
            f"- {key} ({', '.join(value['tasks'])}): {clip(value['text'], 240)}"
            for key, value in listed
        )
        line = wrap(
            "system",
            "context",
            f"Decisions in force for your tasks (work to them; to question one, ask_decision "
            f"with replaces=its id):\n{lines}",
        )
        return line, [key for key, _ in listed] + mentioned

    def given(self, session_id: str, identifiers: list[str]):
        if not identifiers:
            return
        key = f"dgiven:{session_id}"
        seen = json.loads(self.store.get(key) or "[]")
        self.store.set(key, json.dumps(list(dict.fromkeys([*seen, *identifiers]))[-200:]))

    # Migration

    def migrate(self):
        """Once: every decision in force gets a subject, and every open decision card and
        question is filed under its own."""
        if self.store.get("migrated:ledger"):
            return
        stamp = now()
        for decision in self.store.all("SELECT * FROM decisions WHERE status='active'"):
            if self.store.one("SELECT id FROM subjects WHERE decision_id=?", (decision["id"],)):
                continue
            tasks = self.runtime.decisions.linked(decision["id"])
            task = self.runtime.tasks.find(tasks[0]) if tasks else None
            anchor = self.anchor(task["session_id"], task["id"]) if task else ""
            self.store.execute(
                """INSERT INTO subjects(id, anchor, title, decision_id, created_at, updated_at)
                VALUES (?,?,?,?,?,?)""",
                (
                    subject_id(),
                    anchor,
                    clip(decision["text"].partition(" \u2192 ")[0], 300),
                    decision["id"],
                    decision["created_at"],
                    stamp,
                ),
            )
        for card in self.store.drafts():
            if card["kind"] == "decision":
                target = card["target"]
                options = [o["choice"] for o in target.get("options") or []]
                for asker in target.get("askers") or []:
                    self.file(
                        "decision",
                        card["id"],
                        asker["session_id"],
                        asker.get("task_id") or "",
                        target["question"],
                        options=options,
                    )
        for key in self.store.keys("ownerq:"):
            question = json.loads(self.store.get(key) or "null")
            if not question:
                continue
            ref = key.removeprefix("ownerq:")
            self.file(
                "question",
                ref,
                ref.split(":", 1)[0],
                question.get("task_id") or "",
                question.get("text") or "",
                options=question.get("options") or None,
            )
        self.store.set("migrated:ledger", "1")
