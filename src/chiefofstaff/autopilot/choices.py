"""A question's choices in its worker's own words (0.1.83's release QA, H3): "Yes, go on to
notes/two.md (Recommended)" beside "Stop here" asks only whether to go on, as "Continue" beside
"Stop" does. Three things are read here, by code, before the gates of followups.py:

- **one choice goes on, and every other only stops or waits** (`one_goes_on`). Two ways to go on,
  or a "no" that does something ("No, roll back phase 1"), is the owner's to choose;
- **what it goes on to is in the task as given** (`within`): every word of it is a plain word of
  going on ("the remaining two", "step 2"), or one of the task's own (a file it names, or one in a
  folder it names; the thing it is about). A word of neither ("refactor", "main") is the owner's;
- nothing in it hedges or takes a way round (HEDGES: "skip", "without", "instead").

An allow-list on both sides: what isn't known is never taken for going on. All in risky.flat's
words; linear in them."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from .risky import HAN, flat, words

# A choice longer than this explains something: the owner's to read.
LONGEST = 200
# What an agent adds to a choice it prefers.
MARKED = re.compile(r"[(\[\u3010]\s*(?:recommended|suggested|default|推荐|建议|默认)\s*[)\]\u3011]")
MARKS = re.compile(
    r"\s*[(\[\uff08\u3010]\s*(?:recommended|suggested|default|推荐|推薦|建议|建議|默认)\s*[)\]\uff09\u3011]",
    re.IGNORECASE,
)
ENDS = ".!,;: \u3002\u3001"
NUMBERS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|first|second|third|fourth|"
    "fifth|sixth|seventh|eighth|ninth|tenth|last|final|\\d+(?:st|nd|rd|th)?"
)

YES = re.compile(r"(?:yes|yep|yeah|yup|sure|ok|okay|please|y)\b[\s,.!:;\u2014\u2013-]*")
Z_YES = re.compile(
    r"(?:好的?|可以|是的?|要|行|没问题|对)(?=$|[\s,.!:;\u3001]|继续|接着)[\s,.!:;\u3001]*"
)
# What goes on, as a choice begins with it (after its yes), or says it is the rest it goes on to.
ON_FIRST = re.compile(
    r"(?:continue|proceed|resume|go (?:on|ahead)|keep (?:going|on)|carry on|move on|start|begin|"
    r"finish|complete)\b|继续|接着|往下|开始|现在"
)
REST = re.compile(r"\b(?:remaining|rest|others?|next|now)\b|剩下|剩余|其余|另外|后面|下一")

# What goes on with what it was at, and not with something it offers ("go ahead", "do it").
SAME = re.compile(
    r"\b(?:continu(?:e|ing)|proceed|resume|go on|keep going|carry on)\b|继续|接着|往下"
)
LEFT = re.compile(
    rf"\b(?:remaining|rest|others?|(?:the|do|write|on to) next|{NUMBERS})\b|剩下|剩余|其余|另外|"
    r"后面|下一|第[一二三四五六七八九十\d]|[两二三四五六七八九十\d](?:个|章|批|篇|节|部分)"
)

# What only stops or waits: one of these, then nothing but where or until when, or what the owner
# does first.
STOP = re.compile(
    r"(?:no|nope|n|not (?:now|yet|for now)|stop|pause|wait|hold(?: on| off)?|later|do nothing|"
    r"(?:do not|don't) (?:continue|proceed|go on|start)|"
    r"(?:leave|keep) (?:it|this|that|them|things|everything)?\s?"
    r"(?:paused|stopped|on hold|waiting|as (?:it|they) (?:is|are)|alone|open|here|there|at)?|"
    r"that(?:'s| is) (?:all|enough|it)|(?:it|this|that|" + NUMBERS + r")(?: is| are)? enough)\b"
)
STILL = re.compile(
    r"(?:here|there|for (?:now|today|the moment)|now|please|at|this|the|point|" + NUMBERS + r"|"
    r"sections?|parts?|steps?|phases?|files?|notes?|items?|are|is|enough|all|and|then|rest|remaining|"
    r"thanks|thank you|,|;|\.|-|"
    r"\u2014|\u2013)(?=\s|[,;.]|$)\s*"
)
# What the owner does first, whatever it is: they wait for it.
UNTIL = re.compile(
    r"(?:until|till|while|so (?:that )?(?:i|you) |(?:and )?let me |"
    r"(?:and )?i(?:'ll| will| want| need)|(?:and )?wait\b|when (?:i|you) |"
    r"(?:once|after) (?:i|you) |for (?:me|my|you|your)\b)"
)
MINE_FIRST = re.compile(
    r"(?:let me|i(?:'ll| will| want to|'d like to)) (?:take a look|look|review|read|check|see|"
    r"think|decide)\b"
)
Z_STOP = re.compile(
    r"(?:(?:否|不|不用|不要|不了|不是|不必|不需要|先不(?:用|要)?)(?:$|[\s,.;\u3001]+))?"
    r"(?:(?:那就|就)?(?:先|暂时)?(?:停(?:止|下|一下)?|暂停|保持(?:暂停|现状|不变|原样)|等一?等|"
    r"等一下|缓一缓|放着|算了|稍后|以后再说|到此为止|不(?:用|要)?(?:继续|改|写|做|动|补|翻译)?了?|"
    r"别(?:继续|改|写|做|动)了?)?(?:在?到?这(?:里|儿|一步)?(?:为止)?)?)(?:再说)?(?:吧|了)?"
)
Z_UNTIL = re.compile(r"(?:先)?(?:等|让)(?:我|你)|我(?:先|来|要|想)?(?:看|检查|确认|读)")

# Plain words of going on, in what a choice says it goes on to, or what the question asks.
PLAIN = words(
    "yes yep yeah yup sure ok okay please y continue proceed resume go going on ahead keep carry "
    "move start begin finish complete do work write add cover with to the a an it its them this "
    "that these those their of in for at up as well too also now next then and you i we me my your "
    "step steps phase phases part parts section sections item items piece pieces half batch stage "
    "round task goal job file files remaining rest other others both all more until done end from "
    "where left off here there straight away right just one two three four five six seven eight "
    "nine ten eleven twelve first second third fourth fifth sixth seventh eighth ninth tenth last "
    "final"
)
# What the question puts round it.
ASKING = PLAIN | words(
    "should shall may can could would do does want like need is are ready so or stop pause fine "
    "alright if whether when be ones"
)
# What a wider choice says, where the task says only so much (LIMITED).
WIDER = words("other others else more too also")
LIMITED = re.compile(r"\b(?:only|just|nothing (?:else|more)|no (?:more|others?))\b|只|仅")
Z_WIDER = re.compile("其他|其它|别的|另外|也")
# A way round, or a condition: the owner's, whatever the task says.
HEDGES = words(
    "but instead without skip skipping except unless only or either rather despite ignore ignoring "
    "force anyway not no never don't"
)
# ("要不要", "能不能": a question's, not a no.)
Z_HEDGES = re.compile("但|而不|跳过|忽略|强制|或者?|还是|(?<![要能是需])不|别|只|除了|绕过")
Z_PLAIN = re.compile(
    r"好的?|可以|是的?|要不要|需不需要|需要|是否|能不能|要|行|没问题|请|继续|接着|往下|现在|马上|立刻|开始|下去|"
    r"第?[一二两三四五六七八九十几\d]+(?:个|步|章|批|篇|节|项|组|份|段|条|轮|部分|阶段)?|"
    r"下一?(?:个|步|章|批|篇|节|项|组|份|段|条|轮|部分|阶段)|剩下|剩余|其余|其他|其它|别的|另外|后面|全部|部分|"
    r"步骤|阶段|文件|任务|工作|完成|写完|做完|[都也再把将给的了吧吗么呢写做完就先来去那这个我你想让能和跟,.;:\u3001]"
)

TOKEN = re.compile(r"[a-z0-9$#~_][\w'@/.\-]*")
FOREIGN = re.compile(r"[^\W\d_a-z\u00e0-\u024f\u3400-\u9fff]")
NUMBER = re.compile(r"\d+(?:st|nd|rd|th)?|#?\d+")
NAME = re.compile(r"[/._]|\d")  # (A file, a path, a version: a name, not a word.)
PARTS = re.compile(r"[/._\-]+")
SUFFIXES = ("ations", "ation", "ions", "ion", "ings", "ing", "ies", "ers", "er", "ed", "es", "s",
            "e", "y")  # fmt: skip


def unmarked(option: str) -> str:
    """A choice as its worker wrote it, without "(Recommended)"."""
    return MARKS.sub("", option).strip(" .")


def plain(option: str) -> str:
    """A choice in flat words, without what marks it as recommended."""
    return MARKED.sub("", flat(option)).strip(ENDS)


def goes_on(option: str) -> str | None:
    """What a choice that says go on goes on to, in its words ("" for no more than that); None
    when it doesn't say so. A bare yes is the question's to explain (followups.GO_ON_CHOICES)."""
    if len(option) > LONGEST or not (said := plain(option)):
        return None
    agreed = YES.match(said) or Z_YES.match(said)
    rest = said[agreed.end() :] if agreed else said
    if not rest:
        return None
    return rest if agreed or ON_FIRST.match(rest) or REST.search(rest) else None


def stops(option: str) -> bool:
    """Whether a choice only stops or waits, doing nothing."""
    if len(option) > LONGEST or not (said := plain(option)):
        return False
    if HAN.search(said):
        at = Z_STOP.match(said)
        rest = said[at.end() :].strip(ENDS) if at else said
        return bool(at and at.end() and not rest) or bool(
            Z_UNTIL.match(rest) and (at is None or at.end() or rest == said)
        )
    if MINE_FIRST.match(said):
        return True
    at = 0
    while at < len(said):
        if at and UNTIL.match(said, at):
            return True
        found = STOP.match(said, at) or (STILL.match(said, at) if at else None)
        if not found or found.end() == at:
            return False
        at = found.end()
        while at < len(said) and said[at] in f"{ENDS}\u2014\u2013-":
            at += 1
    return True


def one_goes_on(options: Sequence[str]) -> tuple[str, str] | None:
    """The one choice that goes on and what it goes on to, when every other only stops or waits."""
    going, others = [], 0
    for option in options:
        if stops(option):
            others += 1
        elif (to := goes_on(option)) is not None:
            going.append((option, to))
        else:
            return None
    return going[0] if len(going) == 1 and others else None


def stem(word: str) -> str:
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


class Told:
    """The words of a task as it was given (its title, goal, criteria, and what it was told)."""

    def __init__(self, texts: Iterable[str]):
        self.text = "\n".join(map(flat, texts))
        found = TOKEN.findall(self.text)
        self.names = {token.strip("./-'") for token in found}
        self.folders = tuple(f"{token.strip('./')}/" for token in found if token.endswith("/"))
        self.stems = {stem(part) for name in self.names for part in [name, *PARTS.split(name)]}
        self.limited = bool(LIMITED.search(self.text))

    def has(self, word: str) -> bool:
        """Whether it says this word, or names this file (by its path's end), or a folder it is
        in."""
        if word in self.names:
            return True
        if not NAME.search(word):
            return stem(word) in self.stems
        return ".." not in word and (
            word.startswith(self.folders) or any(name.endswith(f"/{word}") for name in self.names)
        )


def points_at(said: str, told: Told) -> bool:
    """Whether words say what of the task they are about: what is left of it, a number, or a file
    or thing it names. "It", "that too" may be anything its worker offers."""
    said = flat(said)
    found = {token.strip("./-'") for token in TOKEN.findall(said)} - ASKING
    return (
        bool(LEFT.search(said))
        or any(word and told.has(word) for word in found)
        or any(
            pair in told.text
            for run in re.findall(r"[\u3400-\u9fff]{2,}", Z_PLAIN.sub(" ", said))
            for pair in (run[at : at + 2] for at in range(len(run) - 1))
        )
    )


def within(doing: str, told: Told, known: frozenset[str] = PLAIN) -> bool:
    """Whether all it goes on to is in the task as given: each word a plain one (`known`), or one
    of the task's."""
    said = flat(doing)
    if FOREIGN.search(said) or Z_HEDGES.search(said):
        return False
    if told.limited and Z_WIDER.search(said):
        return False
    for token in TOKEN.findall(said):
        word = token.strip("./-'")
        if (word in HEDGES and word not in known) or (told.limited and word in WIDER):
            return False
        if word and word not in known and not NUMBER.fullmatch(word) and not told.has(word):
            return False
    left = Z_PLAIN.sub(" ", TOKEN.sub(" ", said))
    for run in re.findall(r"[\u3400-\u9fff]+", left):
        pairs = [run[at : at + 2] for at in range(len(run) - 1)] or [run]
        if any(pair not in told.text for pair in pairs):
            return False
    return True
