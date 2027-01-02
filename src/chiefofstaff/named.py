"""What an ask of the owner names: the command, file, branch, repository, PR or issue, link,
person, channel, version, amount or day it is about. Two asks that name different ones are two
decisions, however many words and options they share (`compare`; the ledger reads their other
words): an answer to "Run `npm test`?" is none to "Run `npm publish`?".

Read from the words, English and Chinese, with no model call: code between backticks, a command
after "run" or that starts as one ("git push …"), and names as they are written ("#12", "v1.2",
"src/a.py"). A rule reads a text once, from its start on: its time grows with the text's length.
When it can't tell, the asks are not the same: the owner sees one card more, never an answer they
gave to something else."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal
from enum import IntEnum
from functools import lru_cache
from typing import NamedTuple


class Verdict(IntEnum):
    """How what one ask names compares with another's (`compare`)."""

    ALIKE = 0  # Nothing either names tells them apart.
    MORE = 1  # One names what the other does not say ("Merge the PR?", "Merge PR 13?").
    UNSURE = 2  # Other options offered, or other counts, letters or places.
    OTHER = 3  # Each names another command, file, PR, version, amount, day…


class Ask(NamedTuple):
    """An ask as compared: its words, the options it gave, and the answer it got, if any."""

    text: str
    options: tuple[str, ...] = ()
    answer: str = ""


class Thing(NamedTuple):
    """What a text names: its kind, its value as compared, what more says which (a number's
    unit, a PR's repository, a day's year: compared when both say it), and where it stands."""

    kind: str
    value: str
    unit: str = ""
    start: int = 0
    end: int = 0

    @property
    def key(self) -> tuple[str, str]:
        return FAMILY.get(self.kind, self.kind), self.value


class Named(NamedTuple):
    found: tuple[Thing, ...]
    text: str  # As read (plain_text): `found` stands in it.
    words: frozenset[str]


# Kinds compared with one another: `src/a` in code and in words, "20" and "v20".
FAMILY = {"slash": "name", "said": "run", "version": "number", "money": "number"}
# What an ask is about even when the other does not say it. Not a count, a version, a letter or
# "a/b": reworded, those are often left out ("SMS login in v1?", "SMS login?").
FIRM = frozenset("run name link ref who channel money day time place".split())
# Two different ones are two decisions for sure. (A count or a letter may be only a detail.)
SURE = (FIRM - {"place"}) | {"slash", "version"}
# What a decision the Router states says rather than asks about: its value, as a rule ("The
# ranker serves k 1.12", "Launch on May 10").
STATED = frozenset("number version letter day time money place".split())

CJK = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
TAKEN = "\x00"  # In place of what an earlier rule read: no rule reads it, or across it.
QUOTED = str.maketrans(dict.fromkeys("\u201c\u201d\u201e\u00ab\u00bb\u300c\u300d\u300e\u300f", '"')
                       | dict.fromkeys("\u2018\u2019\u201a", "'"))  # fmt: skip
QUOTES = re.compile("[\"'`\u2018\u2019\u201c\u201d\u300c\u300d\u300e\u300f()\\[\\]]")


def plain_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(QUOTED).replace(TAKEN, " ")


def same_key(text: str) -> str:
    """An option as compared: case, spacing, quotes and final punctuation aside."""
    return " ".join(QUOTES.sub(" ", text.casefold()).split()).rstrip(".!?\u3002\uff01\uff1f")


# Options any choice may offer: two of them in common say nothing.
TRIVIAL = frozenset({"", "yes", "no", "ok", "skip", "none", "other", "neither", "both", "later"})
# An option that only says no to what is asked ("Do not run", "Skip the review", 先不): not
# another value to choose.
DECLINES = re.compile(
    r"\s*(?:no|not|don'?t|do not|never|skip|cancel|stop|leave|keep|wait|hold|later|none|neither|"
    r"deny|reject|decline|abort)(?![A-Za-z])|\s*(?:不|先不|暂不|暂时不|别|跳过|取消|保留|拒绝|稍后|以后)",
    re.IGNORECASE,
)


# Commands

# One piece of a command as a shell reads it.
PIECE = re.compile(
    r"'(?P<single>[^']*)'"
    r'|"(?P<double>(?:[^"\\]|\\.)*+)"'
    r"|\\(?P<escaped>.)"
    r"|(?P<space>\s+)"
    r"|(?P<op>&&|\|\||\|&|[0-9]*(?:>>|>&|<<<|<<|<&|>|<)|[|;&()])"
    rf"|(?P<bare>[^\s'\"\\|;&()<>{TAKEN}\u3000-\u303f{CJK}]+)"
    r"|(?P<odd>.)",
    re.DOTALL,
)
FLAG = re.compile(r"--?[A-Za-z]")
# Programs a command starts with; those that are words too are read as one only after "run", or
# with an option, a pipe or a redirect.
TOOLS = frozenset(
    "git gh npm npx pnpm yarn bun deno pip pip3 pipx uv uvx poetry conda python python3 pytest "
    "ruff mypy tox nox cargo rustc rustup docker podman kubectl helm terraform ansible aws gcloud "
    "az brew apt apt-get dnf yum pacman curl wget ssh scp sftp rsync nc ncat rm mv cp ln mkdir "
    "rmdir chmod chown sudo doas su bash zsh sh printf sed awk grep rg tar unzip zip gzip openssl "
    "psql mysql sqlite3 redis-cli mongosh ffmpeg xcodebuild gradle mvn javac bundle php composer "
    "dotnet launchctl systemctl crontab osascript caffeinate nohup xargs pkill killall lsof ps df "
    "du tee chflags defaults diskutil dd mkfs alembic prisma eslint prettier tsc jest vitest "
    "playwright cmake".split()
)
WORDY = frozenset(
    "make go node find cat head tail open watch kill touch sort cut source export eval echo env "
    "swift java ruby rails gem code test".split()
)
SUBCOMMANDS = frozenset(
    "add api apply audit auth branch build checkout cherry-pick ci clean clone commit compose "
    "create delete deploy deprecate destroy down exec fetch fmt get init install issue kill link "
    "merge migrate mod pack plan pr prune publish pull push rebase release remove repo reset "
    "restart restore revert rm rmi rollout run set start stash stop switch sync tag tap test "
    "uninstall unpublish up update upgrade vet".split()
)
# Where a command written without backticks ends and the question goes on.
GOES_ON = frozenset(
    "a again after against and are as at because before but by can could do does fails failed for "
    "from here how i if in instead is it next now ok okay on once or please should since so "
    "that the then this to today tomorrow too until was we when while will with without would "
    "you your yourself".split()
)
NOT_ONE = re.compile(
    r"(?:the|a|an|it|its|this|that|these|those|all|any|both|my|our|your|their|another|one|some|"
    r"every|each|out|into|on|of|in|at|for|by|to|again|now|and|or|as)(?![\w./-])",
    re.IGNORECASE,
)
NAMES_ONE = re.compile(
    r"(?:\b(?:the|a|an|this|that|our|your|which|what|my|another) |哪个|这个|那个)$", re.IGNORECASE
)
STARTS = re.compile(
    r"(?<![A-Za-z0-9_.@#/$~-])(?:(?P<verb>(?i:re-?run|running|run|executing|execute|exec))|"
    rf"(?P<tool>{'|'.join(sorted(TOOLS | WORDY, key=len, reverse=True))})|"
    rf"(?P<first>{'|'.join(sorted(map(str.capitalize, TOOLS), key=len, reverse=True))}))"
    r"(?![A-Za-z0-9_.@/-])"
    r"|(?P<do>运行|执行|跑一下|跑)"
)
AFTER_RUN = re.compile(
    r"\s*(?:一下)?\s*(?:(?:the |this )?(?:shell )?(?:command|cmd|line)\b|这?[条个]?命令)?\s*:?\s*",
    re.IGNORECASE,
)
# (A quote that closes before more of the command is one of its words: 'my tool' --help.)
IN_QUOTES = re.compile(r"""(?:"([^"\n]+)"|'([^'\n]+)')(?!\s*[-/.\w|&<>])""", re.ASCII)
NEXT_WORD = re.compile(r"\s+([^\s]{1,80})")
SHELL_AHEAD = re.compile(r"\s--?[A-Za-z]|(?<![-=])[|<>]|&&")
RUN_WORDS = re.compile(
    r"(?<![A-Za-z0-9_-])(?:re-?run|running|run|executing|execute|exec)(?![A-Za-z0-9_-])|"
    "运行|执行|跑一下|跑",
    re.IGNORECASE,
)


class Word(NamedTuple):
    value: str
    end: int
    bare: bool  # Written plainly: no quotes, no operator.


def dashed(word: str) -> str:
    """A flag whose dashes were made one long one as it was typed ("—force")."""
    if word[:1] in "\u2014\u2015":
        return "--" + word[1:]
    if word[:1] in "\u2013\u2212" and word[1:2].isalpha():
        return ("--" if word[2:3].isalpha() else "-") + word[1:]
    return word


def shell_words(text: str, start: int = 0, prose: bool = False) -> list[Word]:
    """The words of a command as a shell reads them (`a|b` as `a | b`, 'x' as "x"; what single
    quotes keep from being expanded stays marked). `prose`: written in a sentence, so it ends
    where the sentence or its command does."""
    words: list[Word] = []
    piece, bare, end = "", True, start
    open_word = False

    def close() -> bool:
        """The word read so far, kept; False when the command ended before or with it."""
        nonlocal piece, bare, open_word
        value, plain, going = piece, bare, open_word
        piece, bare, open_word = "", True, False
        if not going:
            return True
        stops = False
        if prose and plain:
            cut = value.rstrip("?!,.:")
            if words and cut.casefold() in GOES_ON:
                return False
            if cut and cut != value:
                value, stops = cut, True
            elif not cut and "?" in value:
                value, stops = value.rstrip("?!"), True
        if value or not plain:
            words.append(Word(dashed(value) if plain else value, end, plain))
        return not stops

    for found in PIECE.finditer(text, start):
        kind = found.lastgroup
        if kind == "space":
            if not close() or (prose and "\n" in found[0]):
                return words
            continue
        if kind == "op":
            alone = not open_word
            if prose and found[0] == "(" and alone and words:
                return words
            if not close():
                return words
            words.append(Word(found[0], found.end(), False))
            continue
        if kind == "odd" and prose and found[0] not in "'\"\\":
            close()
            return words
        if prose and len(words) >= 400:
            return words
        open_word, end = True, found.end()
        if kind == "single":
            piece += found["single"].replace("$", "\\$").replace("`", "\\`")
        elif kind == "double":
            piece += re.sub(r'\\(["\\])', r"\1", found["double"])
        elif kind == "escaped":
            piece += f"\\{found['escaped']}" if found["escaped"] in "$`" else found["escaped"]
        else:
            piece += found[0]
            bare = bare and kind == "bare"
            continue
        bare = False
    close()
    return words


def path_like(word: str) -> bool:
    return word.startswith(("/", "./", "../", "~/")) or bool(FILE.search(word))


def command_value(words: Sequence[Word]) -> str:
    values = [word.value for word in words]
    if values[0] == "$" and len(values) > 1:
        values = values[1:]  # (A prompt's.)
    return "\x1f".join([values[0].casefold(), *values[1:]])


def commands(text: str) -> tuple[list[Thing], str]:
    """The commands written in a sentence without backticks, and the text with them taken."""
    found: list[Thing] = []
    at = 0
    while start := STARTS.search(text, at):
        at = start.end()
        first = start.start()
        run, tool = start["verb"] or start["do"], (start["tool"] or start["first"] or "").lower()
        if run:
            ahead = AFTER_RUN.match(text, at)
            first = ahead.end() if ahead else at
            if quoted := IN_QUOTES.match(text, first):
                if thing := code_thing(quoted[1] or quoted[2], first, quoted.end()):
                    found.append(thing)
                    at = quoted.end()
                continue
            if NOT_ONE.match(text, first):
                continue
        else:
            after = NEXT_WORD.match(text, at)
            if not after:
                continue
            second = after[1].rstrip("?!,.:")
            sure = tool in TOOLS and (second in SUBCOMMANDS or path_like(second))
            if not sure and not SHELL_AHEAD.search(text, at, at + 60):
                continue
        words = shell_words(text, first, prose=True)
        if not words:
            continue
        name = words[0].value.casefold()
        shell = any(FLAG.match(w.value) or (not w.bare and w.value in OPERATORS) for w in words[1:])
        if run and not (shell or name in TOOLS | WORDY or path_like(words[0].value)):
            if len(words) > 1:
                found.append(Thing("said", command_value(words), "", first, words[-1].end))
                at = words[-1].end
            continue
        if not run and len(words) < 3 and NAMES_ONE.search(text, max(0, first - 12), first):
            continue  # ("Which git branch …?")
        if not run and not shell and not (tool in TOOLS and len(words) > 1):
            continue
        found.append(Thing("run", command_value(words), "", first, words[-1].end))
        at = words[-1].end
    return found, taken(text, [thing for thing in found if thing.kind == "run"])


OPERATORS = frozenset("&& || |& | ; & ( ) > >> < << <<< >& <& 2> 2>> 2>& 1> &>".split())
TICKS = re.compile("`+")


def code_spans(text: str) -> list[tuple[int, int, int, int]]:
    """Where code stands between backticks: its start, its text's start and end, its end."""
    runs = [(found.start(), found.end()) for found in TICKS.finditer(text)]
    closes: list[int] = [0] * len(runs)
    later: dict[int, int] = {}
    for at in range(len(runs) - 1, -1, -1):
        size = runs[at][1] - runs[at][0]
        closes[at] = later.get(size, 0)
        later[size] = at
    spans, at = [], 0
    while at < len(runs):
        if close := closes[at]:
            spans.append((*runs[at], *runs[close]))
            at = close
        at += 1
    return spans


def code_thing(code: str, start: int, end: int) -> Thing | None:
    """What code between backticks (or quotes after "run") names: what it is written as (`#12`,
    `v1.2`, `src/a.py`), one name, or a command."""
    code = code.replace("`", " ").strip()
    if "\n" in code and re.fullmatch(r"[\w+-]*", code.partition("\n")[0]):
        code = code.partition("\n")[2].strip() or code  # (```bash)
    if not code:
        return None
    if len(code) <= 200:
        inside = things(code).found
        if len(inside) == 1 and (inside[0].start, inside[0].end) == (0, len(code)):
            return inside[0]._replace(start=start, end=end)
    words = shell_words(code)
    if not words:
        return None
    if len(words) == 1:
        return Thing("name", name_value(words[0].value), "", start, end)
    return Thing("run", command_value(words), "", start, end)


def name_value(name: str) -> str:
    """A name as compared: a path's in its own case, one word's in any."""
    name = name.removeprefix("./")
    name = name.rstrip("/") or name
    return name if re.search(r"[/\\.]", name) else name.casefold()


def taken(text: str, spans: Iterable[Thing]) -> str:
    """The text with what was read of it out of the way, each where it stood."""
    parts, at = [], 0
    for span in sorted(spans, key=lambda thing: thing.start):
        if span.start < at:
            continue
        parts += [text[at : span.start], TAKEN * (span.end - span.start)]
        at = span.end
    return "".join([*parts, text[at:]])


# Names as they are written

EXTENSIONS = (
    "py|pyi|ipynb|js|jsx|mjs|cjs|ts|tsx|json|jsonl|yaml|yml|toml|ini|cfg|conf|env|lock|md|mdx|rst|"
    "txt|csv|tsv|log|html|css|scss|xml|svg|png|jpe?g|gif|pdf|docx?|xlsx?|pptx?|sh|bash|zsh|ps1|"
    "bat|sql|db|sqlite|go|rs|rb|php|java|kt|swift|cs?|h|cpp|hpp|lua|vue|svelte|proto|tf|plist|"
    "zip|gz|tgz|tar|bz2|7z|dmg|pkg|whl|key|pem|crt|bak|old|orig|tmp|diff|patch"
)
FILE = re.compile(rf"[A-Za-z0-9_~+-]\.(?:{EXTENSIONS})(?![A-Za-z0-9_])$", re.IGNORECASE)
# Words that end as a file does, and are none.
NOT_FILES = frozenset(
    "node.js next.js vue.js nuxt.js react.js three.js d3.js express.js socket.io asp.net".split()
)
HOST = re.compile(
    r"(?:localhost|\d{1,3}(?:\.\d{1,3}){3}|(?:[a-z0-9-]+\.)+"
    r"(?:com|org|net|io|dev|ai|app|cn|co|edu|gov|xyz|local|internal|test|example|me|cloud|site))"
    r"(?::\d+)?(?:/.*)?",
    re.IGNORECASE,
)
LINK = re.compile(
    rf"(?<![A-Za-z0-9])(?:https?://|www\.)[^\s\"'<>{TAKEN}\u3000-\u303f{CJK}]+", re.IGNORECASE
)
FORGE = re.compile(
    r"(?:github\.com|gitlab\.com)/([\w.-]+/[\w.-]+)"
    r"(?:(?:/-)?/(?:pull|pulls|issues|merge_requests)/(\d+)(?:[/?#].*)?)?",
    re.IGNORECASE,
)
REPO_REF = re.compile(
    r"(?<![A-Za-z0-9_./-])([A-Za-z0-9_.-]++/[A-Za-z0-9_.-]++)#(\d+)(?![A-Za-z0-9_])"
)
REF = re.compile(
    r"(?<![A-Za-z0-9_])(?:(?:pull[ -]requests?|merge[ -]requests?|prs?|mrs?|issues?|tickets?|bugs?)"
    r"\s?(?:#|no\. ?|number )?\s?|#)([A-Z]{2,10}-\d+|\d+)(?![A-Za-z0-9_]|\.\d)|"
    r"(?:工单|议题|合并请求|缺陷)\s?(?:#|号)?\s?(\d+)|"
    r"(?:第\s?(\d+)\s?[号个]?|(?<![A-Za-z0-9_])(\d+)\s?号)\s?(?:的\s?)?"
    r"(?:pr|mr|issue|工单|议题|合并请求|缺陷)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
# (Capitalised: "may" and "march" are words too.)
MONTH = (
    r"(?P<{}>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
DAY = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})"
    + rf"|{MONTH.format('m1')}\.? (?P<d1>\d{{1,2}})(?:st|nd|rd|th)?(?:,? (?P<y1>20\d\d))?"
    + rf"|(?P<d2>\d{{1,2}})(?:st|nd|rd|th)? (?:of )?{MONTH.format('m2')}\.?(?:,? (?P<y2>20\d\d))?"
    + r")(?![A-Za-z0-9_]|[.:]\d)"
    r"|(?:(?P<y3>\d{4})\s?年\s?)?(?<!\d)(?P<m3>\d{1,2})\s?月\s?(?P<d3>\d{1,2})\s?[日号]"
)
MONTH_ALONE = re.compile(
    r"(?<![A-Za-z])(?:in|by|until|before|after|since|from|to|for|of|or|and|early|mid|late|next|"
    rf"this)[ -]{MONTH.format('month')}(?![A-Za-z0-9_])"
)
WEEKDAY = re.compile(
    r"(?<![A-Za-z])(?i:(mon|tues|wednes|thurs|fri|satur|sun)days?)(?![A-Za-z])|"
    r"(?:周|星期|礼拜)([一二三四五六日天])"
)
WEEK = "mon tues wednes thurs fri satur sun".split()
HOUR = re.compile(
    r"(?<![A-Za-z0-9_:.])(\d{1,2})(?::(\d{2}))?\s?([ap])\.?m(?![A-Za-z0-9_])\.?|"
    r"(?<![A-Za-z0-9_:.])(\d{1,2}):(\d{2})(?![A-Za-z0-9_:])|"
    r"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s?(?<![\d.])(\d{1,2})\s?[点时](?![建意要需改疑问])(半|\s?\d{1,2}\s?分)?",
    re.IGNORECASE,
)
SCALES = {
    "k": 1_000,
    "m": 1_000_000,
    "bn": 10**9,
    "百": 100,
    "千": 1_000,
    "万": 10_000,
    "亿": 10**8,
}
MONEY = re.compile(
    r"(?:US)?([$€£¥])\s?(\d[\d,]*+(?:\.\d+)?)\s?(k|m|bn|万|亿)?(?![A-Za-z0-9_])|"
    r"(?<![A-Za-z0-9_.,])(\d[\d,]*+(?:\.\d+)?)\s?(k|m|百|千|万|亿)?\s?"
    r"(?:(usd|us dollars?|dollars?|bucks|美元|美金)|(eur|euros?|欧元)|(gbp|pounds?|英镑)|"
    r"(cny|rmb|yuan|人民币|元|块钱|块)|(credits?))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
SIGNS = {"$": "usd", "€": "eur", "£": "gbp", "¥": "cny"}
CURRENCIES = ("usd", "eur", "gbp", "cny", "credits")
TAGGED = re.compile(rf"([@#])([{CJK}]{{1,20}})")
TAG_ENDS = re.compile("频道|群|吗|呢|吧|来|审|看|里")
TOKEN = re.compile(r"[A-Za-z0-9_.@%+~/:#$\\-]+")
VERSION = re.compile(
    r"v?\d+(?:\.\d+)+(?:[-+.]?[A-Za-z][A-Za-z0-9.+-]*)?|v\d+(?:[-+.][A-Za-z0-9.+-]+)?",
    re.IGNORECASE,
)
SAYS_VERSION = re.compile(r"(?:version|release|版本)\s?$", re.IGNORECASE)
SHA = re.compile(r"(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}")
TICKET = re.compile(r"[A-Z][A-Z0-9]{1,9}-\d+")
NOT_TICKETS = re.compile(r"(?:UTF|SHA|ISO|GPT|RFC|PEP|AES|RSA|TLS|IPV|COVID|ES|MP|H)-")
SLASHED_WORDS = frozenset("and/or yes/no either/or n/a w/o ci/cd tcp/ip i/o on/off he/she".split())
BRANCHES = re.compile(
    r"(?:feature|feat|fix|bugfix|hotfix|release|chore|docs|chief|dev|user|users|refactor|"
    r"dependabot|renovate|origin|upstream)/",
    re.IGNORECASE,
)
SAYS_PLACE = re.compile(
    r"(?:branch|repo|repository|fork|into|onto|from|分支|仓库)\s?\"?$", re.IGNORECASE
)
PLACE_SAID = re.compile(r"\"?\s?(?:branch|repo|repository|分支|仓库)", re.IGNORECASE)
UNITS = {
    name: unit
    for unit, names in {
        "%": "% percent", "kb": "kb", "mb": "mb", "gb": "gb", "tb": "tb", "ms": "ms",
        "s": "s sec secs second seconds 秒 秒钟", "min": "min mins minute minutes 分钟",
        "h": "h hr hrs hour hours 小时", "d": "d day days 天", "w": "week weeks 周",
        "mo": "month months 个月", "y": "year years 年", "px": "px", "x": "x 倍",
    }.items()
    for name in names.split()
}  # fmt: skip
NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.,/:])(\d{1,3}(?:,\d{3})++|\d++(?:\.\d++)?)"
    rf"(?:\s?({'|'.join(sorted(map(re.escape, UNITS), key=len, reverse=True))}))?"
    r"(?:st|nd|rd|th)?(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
ONES = (
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
).split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
IN_WORDS = {word: at + 1 for at, word in enumerate(ONES)} | {
    word: 10 * at + 20 for at, word in enumerate(TENS)
} | {"dozen": 12, "hundred": 100, "thousand": 1000}  # fmt: skip
COUNT = re.compile(
    rf"(?<![A-Za-z-])(?:({'|'.join(TENS)})[- ]({'|'.join(ONES[:9])})|({'|'.join(ONES[1:] + TENS)}|"
    r"dozen|hundred|thousand))(?![A-Za-z-])",
    re.IGNORECASE,
)
DIGITS = {char: at for at, char in enumerate("零一二三四五六七八九")} | {"两": 2}
HAN_COUNT = re.compile(
    r"([一二两三四五六七八九十百千万]{1,8})\s?(次|个月|个|天|周|年|号|条|份|台|块|秒|分钟|小时|倍|版|章|节|页|步|名|位|张|件|封|行)"
)
LETTER = re.compile(
    r"(?<![A-Za-z0-9_'&.@#/$-])[B-HJ-Z](?![A-Za-z0-9_'&+#/-]|\.\w)|"
    rf"(?:(?<=[a-z] )|(?<=[{CJK}])|(?<=[{CJK}] ))A(?![A-Za-z0-9_'&+#/-]|\.\w)"
)
PLACE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(?P<prod>prod|production)|(?P<staging>staging|pre-?prod))(?![A-Za-z0-9_-])|"
    r"(?P<prod_zh>生产|线上)(?:环境)?|(?P<staging_zh>预发布?)(?:环境)?|"
    r"(?P<test>(?<![A-Za-z])(?:test|qa) env(?:ironment)?(?![A-Za-z])|测试环境)",
    re.IGNORECASE,
)
SIMPLE = re.compile(r"[a-z0-9_-]+")
HAN = re.compile(rf"[{CJK}]+")


def amount(digits: str, scale: str | None = "") -> str:
    """A number as compared: 1,500 as 1500, 1.5k too, 2.50 as 2.5."""
    value = Decimal(digits.replace(",", "")) * SCALES.get((scale or "").casefold(), 1)
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def han_number(text: str) -> int:
    total, last = 0, 0
    for char in text:
        if (scale := {"十": 10, "百": 100, "千": 1000, "万": 10_000}.get(char)) is None:
            last = DIGITS[char]
        elif scale == 10_000:
            total, last = (total + last or 1) * scale, 0
        else:
            total, last = total + (last or 1) * scale, 0
    return total + last


def link_thing(found: re.Match) -> Thing:
    link = found[0].rstrip(".,;:!?)]'\"")
    rest = re.sub(r"^(?:https?://)?(?:www\.)?", "", link, flags=re.IGNORECASE)
    if forge := FORGE.fullmatch(rest.rstrip("/")):
        repo = forge[1].casefold()
        return Thing("ref", forge[2], repo) if forge[2] else Thing("name", repo)
    return Thing("link", link_value(rest))


def link_value(link: str) -> str:
    host, slash, path = link.partition("/")
    return host.casefold() + (slash + path).rstrip("/")


def ref_thing(found: re.Match) -> Thing:
    number = next(group for group in found.groups() if group)
    return Thing("ref", number.upper())


def day_thing(found: re.Match) -> Thing:
    for year, month, day in (("y", "m", "d"), ("y1", "m1", "d1"), ("y2", "m2", "d2"),
                             ("y3", "m3", "d3")):  # fmt: skip
        if found[day]:
            said = found[month]
            number = int(said) if said.isdigit() else MONTHS.index(said[:3].casefold()) + 1
            return Thing("day", f"{number}-{int(found[day])}", found[year] or "")
    raise AssertionError(found[0])


def month_thing(found: re.Match) -> Thing:
    return Thing("day", f"month {MONTHS.index(found['month'][:3].casefold()) + 1}")


def weekday_thing(found: re.Match) -> Thing:
    at = WEEK.index(found[1].casefold()) if found[1] else "一二三四五六日天".index(found[2])
    return Thing("day", f"weekday {min(at, 6)}")


def hour_thing(found: re.Match) -> Thing:
    if found[1]:
        hour, minute = int(found[1]) % 12 + 12 * (found[3].casefold() == "p"), found[2] or "00"
    elif found[4]:
        hour, minute = int(found[4]), found[5]
    else:
        hour = int(found[7])
        if found[6] in {"下午", "傍晚", "晚上"} and hour < 12:
            hour += 12
        half = (found[8] or "").strip()
        minute = "30" if half == "半" else re.sub(r"\D", "", half) or "00"
    return Thing("time", f"{hour}:{int(minute):02}")


def money_thing(found: re.Match) -> Thing:
    if found[1]:
        return Thing("money", amount(found[2], found[3]), SIGNS[found[1]])
    unit = next(u for u, said in zip(CURRENCIES, found.groups()[5:], strict=True) if said)
    return Thing("money", amount(found[4], found[5]), unit)


def token_thing(found: re.Match) -> Thing | None:
    """What one token names, if anything."""
    text, start = found.string, found.start()
    token = found[0].rstrip(".:-") or found[0]
    lowered = token.casefold()
    if token.startswith(("-", "$")) or lowered in NOT_FILES | SLASHED_WORDS:
        return None
    if token[0] == "@" and len(token) > 1:
        return Thing("who", lowered[1:])
    if token[0] == "#":
        return Thing("channel", lowered[1:]) if token[1:2].isalpha() else None
    name, at, rest = token.partition("@")
    if at and name and rest:
        return Thing("name" if rest[0].isdigit() else "who", lowered)
    version = VERSION.fullmatch(token)
    if version and HOST.fullmatch(token) is None:
        dots = token.count(".")
        said = token[0] in "vV" or dots > 1 or not token.replace(".", "").isdigit()
        said = said or bool(SAYS_VERSION.search(text, max(0, start - 10), start))
        said = said or text.startswith(("版本", " 版本"), start + len(token))
        if said or dots:
            return Thing("version" if said else "number", lowered.removeprefix("v"))
    if path_like(token) or re.match(r"\.[a-z][\w-]", token) or re.match(r"[A-Za-z]:\\", token):
        return Thing("name", name_value(token))
    if HOST.fullmatch(token) and (":" in token or "." in token):
        return Thing("link", link_value(token))
    if text.startswith("()", start + len(token)) or ("_" in token.strip("_") and "/" not in token):
        return Thing("name", lowered)
    if SHA.fullmatch(token):
        return Thing("name", lowered)
    if TICKET.fullmatch(token) and not NOT_TICKETS.match(token):
        return Thing("ref", token)
    if "/" in token.strip("/"):
        parts = token.strip("/").split("/")
        if all(part.isdigit() for part in parts):
            return Thing("number", token)
        firm = (
            len(parts) > 2
            or BRANCHES.match(token)
            or SAYS_PLACE.search(text, max(0, start - 14), start)
            or PLACE_SAID.match(text, start + len(token))
        )
        return Thing("name" if firm else "slash", lowered.strip("/"))
    if ":" in token and not token.replace(":", "").isdigit():
        return Thing("slash", lowered)
    if re.search(r"\d", token) and re.search(r"[A-Za-z]", token) and not NUMBER.fullmatch(token):
        return Thing("number", lowered)  # (web1, us-east-2)
    return None


def number_thing(found: re.Match) -> Thing:
    return Thing("number", amount(found[1]), UNITS.get((found[2] or "").casefold(), ""))


def count_thing(found: re.Match) -> Thing:
    if found[1]:
        return Thing("number", str(IN_WORDS[found[1].casefold()] + IN_WORDS[found[2].casefold()]))
    return Thing("number", str(IN_WORDS[found[3].casefold()]))


def han_count_thing(found: re.Match) -> Thing | None:
    number = han_number(found[1])
    return Thing("number", str(number), UNITS.get(found[2], "")) if number > 1 else None


def tag_thing(found: re.Match) -> Thing | None:
    name = TAG_ENDS.split(found[2])[0]
    return Thing("who" if found[1] == "@" else "channel", name) if name else None


def place_thing(found: re.Match) -> Thing:
    return Thing("place", (found.lastgroup or "").removesuffix("_zh"))


# Each reads what those before it left.
RULES: tuple[tuple[re.Pattern[str], Callable[[re.Match], Thing | None]], ...] = (
    (LINK, link_thing),
    (REPO_REF, lambda found: Thing("ref", found[2], found[1].casefold())),
    (REF, ref_thing),
    (DAY, day_thing),
    (MONTH_ALONE, month_thing),
    (WEEKDAY, weekday_thing),
    (HOUR, hour_thing),
    (MONEY, money_thing),
    (TAGGED, tag_thing),
    (TOKEN, token_thing),
    (NUMBER, number_thing),
    (COUNT, count_thing),
    (HAN_COUNT, han_count_thing),
    (PLACE, place_thing),
    (LETTER, lambda found: Thing("letter", found[0])),
)


@lru_cache(maxsize=1024)
def things(text: str) -> Named:
    """What a text names, in its order."""
    text = plain_text(text)
    found = [
        thing
        for start, first, last, end in code_spans(text)
        if (thing := code_thing(text[first:last], start, end))
    ]
    left = taken(text, found)
    run, left = commands(left)
    found += run
    for pattern, read in RULES:
        spans = [
            thing._replace(start=match.start(), end=match.end())
            for match in pattern.finditer(left)
            if (thing := read(match))
        ]
        if spans:
            found += spans
            left = taken(left, spans)
    words = frozenset(word.casefold() for word in re.findall(r"[A-Za-z0-9_-]+", text))
    return Named(tuple(sorted(found, key=lambda thing: thing.start)), text, words)


def keys(text: str) -> frozenset[str]:
    """What a text names, as `compare`'s `names`."""
    return frozenset("\x1f".join(thing.key) for thing in things(text).found)


# Comparing two asks

OR = re.compile(r"\bor\b(?! not)|\bvs\b|或|还是", re.IGNORECASE)


def either(named: Named) -> list[Thing]:
    """What a question asks to choose among ("8080 or 9090", "a.txt、b.txt 还是 c.txt")."""
    found: list[Thing] = []
    group, chosen = list(named.found[:1]), False
    for before, thing in zip(named.found, named.found[1:], strict=False):
        gap = named.text[before.end : thing.start]
        joins = len(gap) <= 24 and bool(OR.search(gap))
        if joins or gap.strip() in {",", "\u3001", "/"}:
            group.append(thing)
            chosen = chosen or joins
            continue
        found += group if chosen else []
        group, chosen = [thing], False
    return found + (group if chosen else [])


# What several things are looked up in: the units each value was said with.
Index = dict[tuple[str, str], set[str]]


def index(named: Iterable[Thing]) -> Index:
    found: Index = {}
    for thing in named:
        found.setdefault(thing.key, set()).add(thing.unit)
    return found


def among(thing: Thing, others: Index) -> bool:
    """Whether it is one of these (one said with no unit, repository or year is any's)."""
    units = others.get(thing.key)
    return units is not None and (not thing.unit or "" in units or thing.unit in units)


class Side(NamedTuple):
    named: Named
    subject: list[Thing]  # What it is about.
    choice: list[Thing]  # What it asks to choose among, and what was chosen.


def option_things(option: str) -> list[Thing]:
    """What an option names: a number in brackets is a note on it ("Email only (2 days)")."""
    named = things(option)
    notes = [found.span() for found in re.finditer(r"\([^()]*\)", named.text)]
    return [
        thing
        for thing in named.found
        if thing.kind in SURE or not any(a <= thing.start < b for a, b in notes)
    ]


def short_answer(answer: str) -> str:
    """An answer that is what was chosen; a message that also says other things is not (the
    owner's next request in the worker's chat, which answered its card: 0.1.81's live run)."""
    return answer if len(answer) <= 120 else ""


def side(ask: Ask) -> Side:
    named = things(ask.text)
    offered = [option_things(option) for option in ask.options]
    known = [index(option) for option in offered]
    common = [t for t in offered[0] if all(among(t, o) for o in known[1:])] if offered else []
    shared = index(common)
    telling = [rest for option in offered if (rest := [t for t in option if not among(t, shared)])]
    told = [thing for option in telling for thing in option]
    asked = index(named.found)
    choice = either(named)
    offered_there = set(choice)
    subject = [thing for thing in named.found if thing not in offered_there]
    if len(telling) < 2:
        subject += [*common, *told]  # ("Allow `npm test`", "Do not run".)
    else:
        subject += common
        if sum(any(among(t, asked) for t in option) for option in telling) == 1:
            # It asks about one of them: "Serve k 1.12 instead?"
            told = [thing for thing in told if not among(thing, asked)]
        else:
            values = index(told)
            subject = [thing for thing in subject if not among(thing, values)]
        choice += told
    about = index(subject)
    choice += [t for t in things(short_answer(ask.answer)).found if not among(t, about)]
    return Side(named, subject, choice)


def unsaid(subject: list[Thing], other: Side, others: list[Thing]) -> list[Thing]:
    """What an ask is about that another does not name: as such (`others`), or as a plain word
    of it (`main` in backticks, main without; @alice, Alice)."""
    known = index(others)
    left = [thing for thing in subject if not among(thing, known)]
    if len(left) > 200:
        return left  # (A paste, no question: its words are not looked through for each.)
    return [
        thing
        for thing in left
        if thing.key[0] not in {"name", "who", "channel"}
        or not (
            thing.value in other.named.words
            if SIMPLE.fullmatch(thing.value)
            else HAN.fullmatch(thing.value) and thing.value in other.named.text
        )
    ]


def names_subject(text: str, ask: Ask) -> bool:
    """Whether words name what an ask is about ("npm test: yes", of "Run `npm test`?")."""
    named = things(text)
    subject = [thing for thing in side(ask).subject if thing.kind in SURE]
    found = [*named.found]
    return len(unsaid(subject, Side(named, found, []), found)) < len(subject)


def shared_options(new: Sequence[str], old: Sequence[str]) -> set[str]:
    """The options two asks both give (as compared), but those any choice may offer."""

    def known(options: Sequence[str]) -> dict[str, set[tuple[str, str]]]:
        return {same_key(o): {t.key for t in things(o).found} for o in options}

    mine, theirs = known(new), known(old)
    return {key for key in mine.keys() & theirs.keys() - TRIVIAL if mine[key] == theirs[key]}


def compare(
    new: Ask, old: Ask, names: frozenset[str] = frozenset(), stated: bool = False
) -> Verdict:
    """How what `new` names compares with what `old` does, its answer or the card it would join.
    `names`: what one may name only to say whom it is about (`keys`: a worker's task in the
    Router's note). `stated`: one of them is a decision as the Router says it, its value in it."""
    one, two = side(new), side(old)
    mine, theirs = one.choice, two.choice
    if len(shared_options(new.options, old.options)) > 1:
        mine = theirs = [*mine, *theirs]
    elif mine and theirs and not index(mine).keys() & index(theirs).keys():
        return Verdict.UNSURE
    elif mine and index(mine).keys() & index(two.subject).keys():
        return Verdict.UNSURE  # Asked about one of them only, the owner chose among none.
    left = unsaid(one.subject, two, [*two.subject, *theirs])
    right = unsaid(two.subject, one, [*one.subject, *mine])
    if stated:
        labelled = label(new.text) and label(new.text) == label(old.text)
        value = STATED | (FIRM - {"run", "ref"}) if labelled else STATED
        left = [thing for thing in left if thing.kind not in value]
        right = [thing for thing in right if thing.kind not in value]
    if left and right:
        sure = [{t.key[0] for t in named if t.kind in SURE} for named in (left, right)]
        return Verdict.OTHER if sure[0] & sure[1] and not stated else Verdict.UNSURE
    if any(t.kind in FIRM and "\x1f".join(t.key) not in names for t in [*left, *right]):
        return Verdict.MORE
    return Verdict.ALIKE


def label(text: str) -> str:
    """What a decision is on, said before its value ("Docs domain: docs.example.org")."""
    head, colon, _ = text.partition(":")
    return same_key(head) if colon and len(head.split()) <= 6 else ""


def without(text: str, others: Ask) -> tuple[str, frozenset[str]]:
    """An ask's words but what the other names too, and those as one word each: a command or a
    file they share is one thing shared, not each of its words. Names of one plain word stay as
    they are written."""
    named = things(text)
    theirs = index(
        thing
        for part in (others.text, *others.options)
        for thing in things(part).found
        if thing.kind != "said"
    )
    shared = [
        thing
        for thing in named.found
        if thing.kind in FIRM
        and among(thing, theirs)
        and not (thing.key[0] in {"name", "who", "channel"} and thing.value.isalnum())
    ]
    if not shared:
        return text, frozenset()
    left = taken(named.text, shared).replace(TAKEN, " ")
    if any(thing.kind == "run" for thing in shared):
        left = RUN_WORDS.sub(" run ", left)
    return left, frozenset("\x1f".join(thing.key) for thing in shared)
