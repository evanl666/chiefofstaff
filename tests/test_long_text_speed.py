"""0.1.72 RC1 QA, HX-1: what the owner writes may hold 200,000 characters (MAX_OWNER_TEXT), and
Chief of Staff scans it (regexes, splits) on its event loop. A scan that is super-linear on some
shape of text froze the whole app: envelope.language() took 80 s on one unbroken run of letters
(a hex or base64url blob, a token, a line of dots), every request waited, and the owner's next
message took as long again. RC2 QA, R2-1: so did a loop (threads.links: a link before 200,000
")" took two minutes, again for each state of the page, after a restart too). RC3 QA: Slack's
attribution (a dozen "*Sent using* x" then "*": seconds, more of them minutes), the PRs a
task acts on (200,000 unclosed quotes, a minute), work asked in place (177 s); each guess from
a text now reads at most its start and end (limits.heuristic_view). RC4 QA: any Slack member's
message whose last line is "Reactions: " and one word (two of 39,000 characters: 90-213 s at
every poll), or of open labelled mentions (seconds a poll), and a worker's report with a run of
spaces (3,000: 21 s).

On each adversarial shape here, each scan of the words, and each step of a message's life
through the app (sent each way, passed on by its ref, read back, published, the page's state, a
restart), grows with the text, not faster: ten times the characters take at most RATIO times
the CPU time (about 10 when it grows with the text, 100 with its square), whatever the machine
(RC2's CI: a runner several times slower than the machine these were written on). And none takes
more than a ceiling a slow machine meets with room to spare, which a super-linear one passes by
far. Every run reads a sample of the shapes at 5,000 and 50,000 characters (QUICK); every shape,
and seeded random ones, at 20,000 and 200,000 (FULL) are read with CHIEFOFSTAFF_TEST_SLOW=1
(CI's job "Long texts at full size"). So are Slack's reads of a member's message (SLACK: at
most 40,000 characters there) and what a worker writes (WORDS: a report holds 30,000), in every
run for the shapes of their rules, at full size for every shape."""

import contextlib
import fnmatch
import gc
import json
import math
import os
import random
import re
import sys
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest
from conftest import (
    FakeClient,
    FakeSession,
    FakeSlackMcp,
    FakeTokens,
    Harness,
    call_tool,
    settle,
    slack_tool,
)
from copilot.tools import ToolInvocation
from fastapi.testclient import TestClient
from test_round5_drafts import TS, draft, entry, slack_harness
from test_slack_threads import OWNER, SELF_DM, make_world
from test_web import ORIGIN, TOKEN, sign_in

from chiefofstaff import (
    approvals,
    asks,
    catalog,
    connector,
    conversations,
    drafts,
    envelope,
    integrity,
    ledger,
    models,
    named,
    peers,
    policy,
    provenance,
    receipts,
    selfdm,
    settings_guard,
    sharing,
    task_actions,
    team_names,
    threads,
    tools,
    workers,
)
from chiefofstaff.autopilot import choices, consent, followups, grammar, risky, steps
from chiefofstaff.autopilot.addressed import addressed
from chiefofstaff.decisions import Decisions
from chiefofstaff.limits import MAX_OWNER_TEXT
from chiefofstaff.runtime import REF_SAID, Runtime
from chiefofstaff.sources import slack
from chiefofstaff.sources.github import GitHubSource
from chiefofstaff.sources.slack import SlackSource
from chiefofstaff.web import create_app


class Tier(NamedTuple):
    """Each shape at two sizes ten times apart, and the CPU seconds at the larger below which
    growth is not read (timer and scheduler noise, and nothing that fast hurts) and that none
    may pass on any machine: of a scan, of a step of a message's life (Slack's reads and a
    worker's words: in the step's fastest round, grows_with_the_text)."""

    small: int
    size: int
    scan_floor: float
    scan_ceiling: float
    step_floor: float
    step_ceiling: float


# In every run: ten times the text takes ten times as long, or a hundred with its square, as
# well at 5,000 and 50,000 characters, at a fraction of the cost (RC3's CI on macOS: its runners
# about three times slower than this machine, the job past its 90 minutes).
QUICK = Tier(5_000, 50_000, 0.005, 1.0, 0.05, 3.0)
# At the most the owner may write, every shape (FULL_SIZE).
FULL = Tier(20_000, MAX_OWNER_TEXT, 0.02, 2.0, 0.1, 3.0)
RATIO = 25
# What a drawn shape repeats: what one size holds, the other holds too, so both read it alike.
SAMPLE = QUICK.small
FULL_SIZE = [
    pytest.mark.slow,
    pytest.mark.skipif(
        os.environ.get("CHIEFOFSTAFF_TEST_SLOW") != "1",
        reason="At full size: set CHIEFOFSTAFF_TEST_SLOW=1 (CI's job Long texts at full size).",
    ),
]


def repeated(unit: str, n: int) -> str:
    return (unit * (n // len(unit) + 1))[:n]


def distinct_words(n: int) -> str:
    """n characters of plain words, none given twice (`aaaa aaab aaac` …)."""
    letters = "abcdefghijklmnopqrstuvwxyz"
    words = (
        "".join(letters[at // 26**place % 26] for place in (3, 2, 1, 0)) for at in range(n // 5 + 1)
    )
    return " ".join(words)[:n]


def drawn(alphabet: str, n: int) -> str:
    """Characters drawn at random, SAMPLE of them, again and again."""
    rnd = random.Random(7)  # noqa: S311  (a fixed sample, not a secret)
    return repeated("".join(rnd.choice(alphabet) for _ in range(SAMPLE)), n)


SHAPES = {
    "one long word": lambda n: "a" * n,
    "a hex blob": lambda n: drawn("0123456789abcdef", n),
    "base64url": lambda n: drawn(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", n
    ),
    "a.a.a.": lambda n: repeated("a.", n),
    "a line of dots": lambda n: "." * n,
    "a line of dashes": lambda n: "-" * n,
    "digits": lambda n: "7" * n,
    "spaces between two words": lambda n: "x" + " " * (n - 2) + "x",
    "tabs": lambda n: "x" + "\t" * (n - 2) + "x",
    "blank lines": lambda n: "x" + "\n" * (n - 2) + "x",
    "Windows line ends": lambda n: "x" + repeated("\r\n", n - 2) + "x",
    "many short lines": lambda n: repeated("a\n", n),
    "short lines after a copy": lambda n: "Don't make a copy.\n" + repeated("a\n", n - 19),
    "one line of words": lambda n: repeated("word ", n),
    "punctuation": lambda n: repeated("?!.,;:-_*#@[](){}|/\\'\"`~=+<>", n),
    "a tag before spaces": lambda n: "<" + " " * (n - 1),
    "a question mark before spaces": lambda n: "Why?" + " " * (n - 5) + "x",
    "a colon before spaces": lambda n: "Note:" + " " * (n - 6) + "x",
    "a bracket before spaces": lambda n: "(see" + " " * (n - 5) + "x",
    "backticks": lambda n: "`" * n,
    "a code fence never closed": lambda n: "```" + repeated("x ", n - 3),
    # (0.1.75 RC1's CI: the Router's code spans read by a regex tried again at each backquote,
    # 0.28 s at 20,000 backticks: what tools.code_lines reads, linear.)
    "fences in a row": lambda n: repeated("```", n),
    "a code span never closed": lambda n: "`" + "a" * (n - 1),
    "a code block never closed": lambda n: "```\n" + repeated("word ", n - 4),
    "code spans": lambda n: repeated("`a` ", n),
    "backticks in a code block": lambda n: "```\na" + "`" * (n - 10) + "\n```\n",
    "Chinese": lambda n: repeated("帮我看看这个日志", n),
    "Chinese with spaces": lambda n: repeated("中 ", n),
    "CJK punctuation": lambda n: repeated("\uff0c\u3002\uff01\uff1f\uff1b\uff1a", n),
    "emoji": lambda n: repeated("😀", n),
    "a long link": lambda n: "https://example.com/" + "a" * (n - 20),
    "headings": lambda n: repeated("# a\n", n),
    "refs": lambda n: repeated("{owner:o1a2b3c} ", n),
    "envelopes": lambda n: repeated('<message from="owner" type="message">', n),
    "tags": lambda n: repeated("<tag", n),
    "a CSV row of a link": lambda n: "https://x.io/a" + "," * (n - 14),
    "many links": lambda n: repeated("https://x.io/a/b?c=d ", n),
    "many different links": lambda n: repeated(
        " ".join(f"https://x.io/{k}" for k in range(n // 10)), n
    ),
    "links it made, a line each": lambda n: repeated(
        "".join(f"Created https://x.io/{k}\n" for k in range(n // 20)), n
    ),
    "words that may not end a name": lambda n: "Update " + repeated("of the ", n - 7),
    "named links after a ticket": lambda n: (
        "https://x.atlassian.net/browse/AB-1\n" + repeated("[a](https://", n - 36)
    ),
    "open links": lambda n: repeated("[a](https://", n),
    "marks alone on lines": lambda n: repeated("## \n\n", n),
    "empty items": lambda n: repeated("- \n", n),
    "empty quotes": lambda n: repeated("> \n", n),
    "table rules": lambda n: repeated("|---", n),
    "bold marks": lambda n: repeated("**a", n),
    "old Mac line ends": lambda n: repeated("a\r", n),
    "line separators": lambda n: repeated("a\u2028", n),
    # RC3 QA's, as they wrote them (R3-1, R3-2, R3-3).
    "Slack's attribution, a name each": lambda n: repeated("*Sent using* x ", n - 1) + "*",
    "Slack's attribution, a mention each": lambda n: (
        repeated(" *Sent using* <@U0BOB0001>", n - 1) + "x"
    ),
    "unclosed curly quotes": lambda n: "“" * n,
    "unclosed corner brackets": lambda n: "「" * n,
    "one line of PR links, a verb before": lambda n: (
        "Read it and say what fails: " + repeated("https://github.com/acme/app/pull/1 ", n - 28)
    ),
    "one line of different PR links": lambda n: (
        "Fix these: " + " ".join(f"https://github.com/acme/app/pull/{k}" for k in range(n // 30))
    )[:n],
    "PRs to review, as keys": lambda n: (
        "Review these PRs: " + repeated("acme/app#12 github:acme/app#3 ", n - 18)
    ),
    # RC4 QA's (R4-1, R4-2): any Slack member's message of labelled mentions no ">" closes,
    # alone or after "Sent using", or whose last line is "Reactions: " and one word.
    "open labelled mentions": lambda n: repeated("<@U0ALICE1|", n),
    "Slack's attribution, open labels": lambda n: repeated("*Sent using* <@U0BOB0001|", n),
    "a reactions line of one word": lambda n: "See below.\nReactions: " + "a" * (n - 22),
    "a reactions line of marks": lambda n: "See below.\nReactions: " + repeated("'-", n - 22),
    # What else Slack's reads found (RC5): a line of Slack's channel block again and again,
    # and a message that starts with spaces or with blank lines.
    "a Slack block's line, again and again": lambda n: (
        "=== Message from " + repeated("a (U01) at ", n - 17)
    ),
    "spaces, then a word": lambda n: " " * (n - 1) + "x",
    "blank lines, then a word": lambda n: "\n" * (n - 1) + "x",
    # And a message of what a yes's end may hold, then a word (0.1.73: a bare yes read whole).
    "end marks, then a word": lambda n: repeated(". ! ~ \u2026 \u3002 \uff01 \uff5e ", n - 1) + "x",
    "open brackets": lambda n: "(" * n,
    "open square brackets": lambda n: "[" * n,
    # A share's scan of a result (0.1.72 RC5 QA, R5-1): links with no space between them, read
    # again from each by "a signed link" (a run of 40,000 characters: 0.9 s), and a result of
    # many small private values, each looked up against each taken before it (10 s at 200,000).
    "links without spaces": lambda n: repeated("https://", n),
    "PRs after marks": lambda n: repeated("!!!!!!!!!!https://github.com/acme/app/pull/1", n),
    "email addresses": lambda n: repeated("a@b.co ", n),
}
# A link, then a long run of what its end drops (threads.links, the page's trimUrl): each mark,
# each entity (RC2 QA, R2-1).
for mark in (")", ",", "?", ";", ":", "!", ".", "&quot;", "&#39;", "&amp;"):
    SHAPES[f"a link before {mark}"] = lambda n, mark=mark: (
        "https://x.io/" + mark * ((n - 13) // len(mark))
    )
# Work asked in place, again and again in one clause (RC3 QA, R3-3: each judged with the whole
# clause again).
for phrase in (
    "work it in place", "edit it in place", "directly in my folder", "no worktree", "use a copy",
    "directly in my own project directory", "原地修改", "就地做", "在原目录",
):  # fmt: skip
    SHAPES[f"{phrase}, one clause"] = lambda n, phrase=phrase: repeated(f"{phrase} ", n)

# A word a follow-up's rules look for, then a run of spaces (and tabs): each rule that let spaces
# stand in several places tried every way to share the run among them (an independent review of
# 0.1.83: 0.5 s on 2,000 for a step of the owner's, 5 s on 1,000 for one a goal rules out).
TRIGGERS = (
    "删除数据库", "通知客户", "发布", "review 处理", "review 修改", "跑", "提", "drop the table",
    "run the", "open a", "should i",
)  # fmt: skip
for word in TRIGGERS:
    SHAPES[f"{word}, then spaces"] = lambda n, word=word: (
        word + repeated(" \t", n - len(word) - 1) + "x"
    )

# Steps of the owner's in Chinese with nothing between them, each excused by the words of its own
# part (over, in code, at home), which were read again for each (0.1.83 N10).
EXCUSED = ("已经删除数据库", "实现删除数据库", "清空测试库", "用户表清空本地")
for words in EXCUSED:
    SHAPES[f"{words}, again and again"] = lambda n, words=words: repeated(words, n)
# What asks for the owner's word in Slack, each begun and never ended.
ASKING = ("if i don't ", "take that ", "我就先看看", "要我看看", "tell me if you ")
for words in ASKING:
    SHAPES[f"{words}, again and again"] = lambda n, words=words: repeated(words, n)

# The words of random texts (seeded: the same in every run), a group at a time, and a word
# sometimes in a run of hundreds: what each rule here looks for, what ends one, and what it
# skips over.
GRAMMAR = {
    "quotes": ['"', "“", "”", "「", "」", "'", "\u2018", "\u2019", "`", "```"],
    "brackets": ["(", ")", "[", "]", "{", "}", "<", ">", "\uff08", "\uff09", "<b>", "</b>"],
    "links": [
        "https://x.io/a", "https://github.com/acme/app/pull/12", "acme/app#9",
        "github:acme/app#7", "[a](https://x.io/b)", "https://x.atlassian.net/browse/AB-1",
        "https://acme.slack.com/archives/C0DEPLOYS/p1700000000000100", "AB-12",
    ],
    "Slack": ["*Sent using*", "_Sent using_", "Sent using", "<@U0BOB0001>", "<@U12|Bob>", "<#C12>"],
    "in place": [
        "work it in place", "directly in my folder", "no worktree", "not a copy", "use a copy",
        "原地修改", "就地做", "在原目录", "不要用副本", "use a worktree",
    ],
    "acting": [
        "Review these PRs:", "review", "fix", "merge", "see", "like", "similar to", "not",
        "don't", "never", "it", "this", "合并", "跟进", "once", "waiting for", "keep it open",
    ],
    "Markdown": ["#", "##", "-", "*", "**", "_", "|", "|---", ">", "1.", "    ", "---"],
    "spaces": [" ", " ", "  ", "\t", "\n", "\n\n", "\r\n", "\r", "\u2028", "\u00a0", "\u3000"],
    "CJK": ["中文", "日志", "\uff0c", "\u3002", "\uff01", "\uff1f", "\uff1a", "的", "了", "😀"],
    "words": ["the", "of", "a", "and", "from", "to", "into", "fix-tool", "x", "word", "Yes", "ok"],
    "marks": [".", ",", ";", ":", "!", "?", "&quot;", "&#39;", "&amp;", "~", "=", "+", "/", "\\"],
    "refs": [
        "{owner:o1a2b3c}", "ref o1a2b3c", "(o1a2b3c)", '<message from="owner">', "</message>",
        "</parameter>", '<parameter name="status">', "0123456789abcdef", "w1a2b3c4",
    ],
}  # fmt: skip
LINE_ENDS = {"\n", "\n\n", "\r\n", "\r", "\u2028"}


def grammar_text(seed: int, groups: list[str], n: int, one_line: bool = False) -> str:
    """A random text of these groups' words, SAMPLE characters again and again (`one_line`:
    without line ends, a line as long as the text)."""
    rnd = random.Random(seed)  # noqa: S311  (seeded: the same text in every run)
    words = [
        word for group in groups for word in GRAMMAR[group] if not (one_line and word in LINE_ENDS)
    ]
    parts, size = [], 0
    while size < SAMPLE:
        word = rnd.choice(words)
        if rnd.random() < 0.1:
            word *= rnd.randint(2, 400)  # A run of it.
        elif rnd.random() < 0.5:
            word += " "
        parts.append(word)
        size += len(word)
    return repeated("".join(parts)[:SAMPLE], n)


ALL = list(GRAMMAR)
RANDOM = {
    "random: all of them": (1, ALL, False),
    "random: all, one line": (2, ALL, True),
    "random: links and marks, one line": (3, ["links", "marks", "brackets", "words"], True),
    "random: quotes and links": (4, ["quotes", "brackets", "links", "words", "spaces"], False),
    "random: quotes, one line": (5, ["quotes", "brackets", "links", "acting", "words"], True),
    "random: in place and PRs": (6, ["in place", "acting", "links", "words", "marks"], False),
    "random: in place, one clause": (7, ["in place", "acting", "words", "CJK"], True),
    "random: Slack": (8, ["Slack", "words", "spaces", "marks", "links"], False),
    "random: Markdown": (9, ["Markdown", "words", "spaces", "links", "quotes"], False),
    "random: CJK": (10, ["CJK", "in place", "quotes", "spaces", "acting"], False),
    "random: refs and markup": (11, ["refs", "brackets", "spaces", "words", "marks"], False),
    "random: everything once more": (12, ALL, False),
}
for name, (seed, groups, one_line) in RANDOM.items():
    SHAPES[name] = lambda n, seed=seed, groups=groups, one_line=one_line: grammar_text(
        seed, groups, n, one_line
    )

# What every run reads (QUICK): those that once took minutes, each kind of what a rule looks
# for, and a fixed draw of the others.
KNOWN = [
    "one long word", "spaces between two words", "blank lines", "many short lines",
    "a tag before spaces", "a link before )", "a link before &quot;", "a CSV row of a link",
    "many different links", "links it made, a line each", "words that may not end a name",
    "named links after a ticket", "marks alone on lines", "Chinese", "emoji",
    "Slack's attribution, a name each", "Slack's attribution, a mention each",
    "unclosed curly quotes", "unclosed corner brackets", "one line of PR links, a verb before",
    "PRs to review, as keys", "work it in place, one clause", "原地修改, one clause",
    "random: all of them", "random: all, one line", "random: quotes, one line",
    "random: in place, one clause", "open labelled mentions", "Slack's attribution, open labels",
    "a reactions line of one word", "a reactions line of marks",
    "a Slack block's line, again and again", "spaces, then a word", "blank lines, then a word",
    "tabs", "a.a.a.", "end marks, then a word", "links without spaces", "PRs after marks",
    "email addresses", *(f"{word}, then spaces" for word in TRIGGERS),
    *(f"{words}, again and again" for words in (*EXCUSED, *ASKING)),
]  # fmt: skip
QUICK_SCANS = KNOWN + random.Random(72).sample(sorted(set(SHAPES) - set(KNOWN)), 12)  # noqa: S311
QUICK_LIVES = [
    "one long word", "blank lines", "a link before )", "many different links",
    "words that may not end a name", "unclosed curly quotes",
    "one line of PR links, a verb before", "work it in place, one clause",
    "原地修改, one clause", "random: all, one line",
]  # fmt: skip

# Workers the owner's words are ranked against (catalog.rank), and a decision's options.
DOCS = {
    f"w{n}": {"title": f"Fix the build {n}", "task": "Fix the failing build step",
              "messages": "Read the log"}
    for n in range(50)
}  # fmt: skip
OPTIONS = {"options": [{"choice": "Use 8080"}, {"choice": "Use 9090"}, {"choice": "A"}]}
MORNING = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
# The scans that read the owner's words on their way, one by one: their language, their
# envelope, a title from them, whether they ask back, ask for work in place or for something
# risky, name pull requests to act on or a share link alone, quote a message, name a decision's
# option or a worker, say what they wait for, are an Autopilot command, an acknowledgement or a
# bare yes to a command waiting for their OK (0.1.73: the whole message read), the workers they
# are related to, a worker's id in them, a team's name, the Router's excerpt, what
# a question or a decision in them is about, and the links and tickets they give. And those of
# what agents and Slack write (RC2 QA, R2-3; RC3 QA, R3-1): a tool call's markup leaked into its
# arguments, the Router's refs to the owner's messages, Slack's attribution and lines made to
# look like its own; a Slack member's message as Slack lists it, in a thread and in a channel
# (its lines read as Slack's own blocks where they could be, its last as Slack's reactions
# line), the people it mentions, Chief of Staff's own header (RC4 QA, R4-1, R4-2); a worker's
# report as the owner reads it, whether it says its tests pass, its result without what only a
# follow-up's reader needs, and a reply it drafts that may not read like the owner (R4-5).
SCANS = {
    "language": envelope.language,
    "wrap": lambda text: envelope.wrap("owner", "message", text, ref="o1a2b3c"),
    "inert": envelope.inert,
    "owner_text": lambda text: envelope.owner_text(envelope.wrap("owner", "message", text)),
    "a title": envelope.clean_title,
    "a question back": asks.asks_back,
    "in place": tools.in_place_words,
    "risky": tools.risky,
    # (Its code read whole, not by its ends as risky reads it: heuristic_parts hid a regex's
    # square, 0.1.75 RC1.)
    "the code risky reads": lambda text: list(tools.code_lines(text)),
    "pull requests to act on": lambda text: tools.acted_pulls(text, "Read the paste"),
    "pull requests to act on, a verb before": lambda text: tools.acted_pulls(
        f"Review these: https://github.com/acme/app/pull/1 {text}", "Read the paste"
    ),
    "a share link alone": sharing.link_alone,
    "a quote of a message": lambda text: tools.quotes(text, text),
    "the same Slack conversation": lambda text: tools.same_conversation(text, text),
    "a decision's option": lambda text: Decisions.named(OPTIONS, text),
    "a worker named": lambda text: peers.mentions(text, "Fix the build step"),
    "a worker named as waited for": lambda text: peers.named_as(text, "Build check worker"),
    "what it waits for": workers.waited_for,
    "an Autopilot command": lambda text: grammar.parse(text, MORNING),
    # A worker's words before Autopilot tells it to go on, and what its task was told.
    "a step only the owner says go on to": risky.step,
    "a question to go on": followups.asks_to_go_on,
    "a question to go on, its choices and its task": lambda text: followups.asks_to_go_on(
        "Should I continue?", [f"Yes, {text[:180]}", "Stop here", "No, stop"], [text]
    ),
    "a question's choices": lambda text: choices.one_goes_on(
        [text, f"Continue {text[:180]}", f"Stop here {text[:180]}"]
    ),
    "last words that ask": workers.ends_asking,
    "a Slack message that waits on the owner's word": consent.asks,
    "whom a message is for": lambda text: addressed(
        f"Tell Alice the {text}", {"U0ALICE1": "Alice Chen"}
    ),
    "a step the owner orders": steps.taught,
    "a step its goal rules out": lambda text: [steps.ruled_out(k, [text]) for k in steps.SAY],
    "a step its goal rules out, about it": lambda text: [
        steps.ruled_out(k, [f"Run the tests, open a PR, answer the review {text}"])
        for k in steps.SAY
    ],
    "an acknowledgement": tools.acknowledgement,
    "a bare yes to a command waiting": approvals.said_yes,
    "related workers": lambda text: catalog.rank(text, DOCS),
    "a worker's id": lambda text: peers.RAW_ID.sub("", text),
    "a team's name": lambda text: team_names.goal_name(text, ["Read the log", "Fix the build"]),
    "a team's name from it alone": lambda text: team_names.goal_name(text, []),
    "the Router's excerpt": lambda text: Runtime.router_reads(text, "o1a2b3c"),
    "what a question is about": ledger.topic,
    "what a decision chose": ledger.value_words,
    "what an ask names": lambda text: named.things.__wrapped__(text),
    "two asks of one choice": lambda text: ledger.likeness(f"{text} a", f"{text} b"),
    "links": threads.links,
    "named links": threads.named_links,
    "links it made": threads.made_links,
    "tickets": lambda text: threads.assigned_tickets(
        f"https://x.atlassian.net/browse/AB-1\n{text}"
    ),
    "leaked markup": lambda text: models.repair_leaked({"summary": text}, {"summary", "status"}),
    "the Router's refs": lambda text: REF_SAID.sub("", text),
    "Slack's attribution": slack.unattributed,
    "Slack's lines": lambda text: [found.search(text) for found in slack.LOOKALIKES],
    "a Slack thread's reply": lambda text: slack.parse(slack_listing(text, thread=True)),
    "a Slack channel's message": lambda text: slack.parse(slack_listing(text, thread=False)),
    "the people it mentions": slack.MENTION.findall,
    "Chief of Staff's own header": conversations.HEADED.match,
    "a report as the owner reads it": lambda text: tools.owner_words(text, {"d4d31ea2f"}),
    "a report saying its tests pass": receipts.says_tests_pass,
    "a result for a follow-up's reader": task_actions.without_follow_up,
    "a reply that may not read like the owner": drafts.not_like_the_owner,
    "a reply without its dashes": drafts.undashed,
    # And its commands and files, as RC5's growth check found them read (a sed script's writes,
    # where a command goes, what its inline code imports, a pyproject.toml line's table; 0.1.73: a
    # file it names that keeps credentials), and the owner's answer to a code of the messenger's
    # (connector), which may be a Slack message.
    "a sed script's writes": policy.SED_WRITES.search,
    "where a command goes": lambda text: provenance.places(text, "/w"),
    "a file that keeps credentials": lambda text: policy.credential_files(text, "/w/task"),
    "what inline code imports": lambda text: list(settings_guard.IMPORTED.finditer(text)),
    "an answer to a code": lambda text: connector.answer_part(f"{text} ABCDE", "ABCDE", {"ABCDE"}),
    "the TOML table of a line": lambda text: integrity.section_at(text, [1], integrity.TOML_TABLE),
    # And what a task's share shows as private in its result (sharing.hits_in).
    "a result's private values": sharing.hits_in,
    # And the message a Requests from me finding names, read whole (selfdm.places_in).
    "a self-DM message's place": selfdm.places_in,
}


def slack_listing(text: str, thread: bool) -> str:
    """A Slack member's message of `text` as Slack's MCP server lists it: the reply in a thread,
    or the newest message of a channel after a blank line of its own (where Slack's blocks are
    looked for)."""
    if thread:
        lines = [
            "=== THREAD PARENT MESSAGE ===", "From: Bob Li <bob@acme.com> (U0BOB001)",
            "Time: 2026-11-21 09:16:40 PST", "Message TS: 1795201000.100100", "Look at this", "",
            "=== THREAD REPLIES (1 total) ===", "", "--- Reply 1 of 1 ---",
            "From: Alice (U0ALICE1)", "Time: 2026-11-21 09:17:40 PST",
            "Message TS: 1795201060.100100", text,
        ]  # fmt: skip
    else:
        lines = [
            "Channel: #deploys (C0DEPLOYS)", "",
            "=== Message from Alice (U0ALICE1) at 2026-11-21 09:17:40 PST ===",
            "Message TS: 1795201060.100100", "Look at this", "", text, "",
            "=== Message from Bob Li (U0BOB001) at 2026-11-21 09:16:40 PST ===",
            "Message TS: 1795201000.100100", "Older",
        ]  # fmt: skip
    return json.dumps({"messages": "\n".join(lines)})


def cpu_time(run) -> float:
    """The CPU seconds of one run (this process's threads: unlike its wall time, not slowed by
    what else this machine runs), the garbage collector held off meanwhile."""
    gc.collect(0)
    gc.disable()
    try:
        began = time.process_time()
        run()
        return time.process_time() - began
    finally:
        gc.enable()


def scans_stay_linear(shape: str, tier: Tier):
    """Each scan of the owner's words of this shape, its reads within the tier's ceiling and
    growing no faster than the text (read_growth)."""
    small, large = SHAPES[shape](tier.small), SHAPES[shape](tier.size)
    grew = {}
    for name, scan in SCANS.items():
        most, least = read_growth((shape, name), scan, small, large, tier)
        if most > tier.scan_floor and least > RATIO:
            grew[name] = (round(least, 1), round(most, 4))
    assert not grew, (shape, grew)


def read_growth(where: tuple, scan, small: str, large: str, tier: Tier) -> tuple[float, float]:
    """A scan's least read of the tier's larger text (`most`), within the tier's ceiling, and
    its least growth (`least`): once on the larger text, then ten times on the smaller (as much
    text each, one right after the other: a busy machine, or one that moves the work to a slower
    core, slows both alike), up to five rounds, ten times the text in how many times the CPU
    time, read past the tier's floor at the larger size (one under it is not timed again). Each
    read judged by its least of several: a first one's work done once (0.1.79 RC2: `a decision's
    option` makes a regex of the owner's words, 0.1 s the first time traced for coverage on
    Python 3.12, under 0.001 s after) or a busy machine's slowing is not the scan's. A read
    ONE_ROUND times over the ceiling, at the larger size or as ten times the least at the smaller
    (were it only linear, the larger's; a reading capped whatever the text's size costs less
    there), is said at once: a super-linear scan takes minutes there."""
    times = tier.size // tier.small
    once = math.inf
    for _ in range(3):
        once = min(once, cpu_time(lambda: scan(small)))
        if once * times <= tier.scan_ceiling:
            break
    assert once * times <= ONE_ROUND * tier.scan_ceiling, (*where, tier.small, round(once, 3))
    most = least = math.inf
    for _ in range(5):
        took = cpu_time(lambda: scan(large))
        assert took <= ONE_ROUND * tier.scan_ceiling, (*where, tier.size, round(took, 3))
        most = min(most, took)
        if most <= tier.scan_floor:
            break  # (Too fast for its growth to be read: nothing to judge, nor time again.)
        many = cpu_time(lambda: [scan(small) for _ in range(times)])
        least = min(least, took * times / max(many, 1e-6))
        if least <= RATIO and most <= tier.scan_ceiling:
            break
    assert most <= tier.scan_ceiling, (*where, tier.size, round(most, 3))
    return most, least


def test_slacks_attribution_after_a_dozen_names_ends_at_once():
    """RC3 QA, R3-1, as they wrote it: "*Sent using* x " again and again, then a "*" that ends
    no attribution. 0.1.71's rule tried each way to split each name and the spaces after it: 3 s
    for 12 of them, over 20 for 16, any Slack message read; each "Sent using" is read once now
    (slack.unattributed), and the message is as it was."""
    for unit in ("*Sent using* x ", "*Sent using* ab ", " *Sent using* x"):
        text = unit * 16 + "*"
        took = cpu_time(lambda text=text: slack.unattributed(text))
        assert slack.unattributed(text) == text and took < 0.05, (unit, round(took, 3))


@pytest.mark.parametrize("shape", QUICK_SCANS)
def test_each_scan_of_the_owners_words_stays_linear(shape):
    """Each scan, at 5,000 and 50,000 characters (QUICK) of each shape every run reads."""
    scans_stay_linear(shape, QUICK)


@pytest.mark.parametrize("shape", [pytest.param(s, marks=FULL_SIZE) for s in SHAPES])
def test_each_scan_at_the_most_the_owner_may_write(shape):
    """Each scan, at 20,000 and 200,000 characters (FULL) of every shape."""
    scans_stay_linear(shape, FULL)


async def no_github(*arguments, payload=None, token=""):
    """GitHub in these tests: none (a task that follows a PR asks it; RC3 QA, R3-5)."""
    raise RuntimeError(f"No GitHub in these tests ({' '.join(arguments)[:80]}).")


@pytest.fixture
def no_real_gh(tmp_path, monkeypatch):
    """The real gh is never run: one first on the PATH notes each run of it, which fails the
    test (RC3 QA, R3-5: a step followed a PR with the real one)."""
    shim, called = tmp_path / "gh-shim", tmp_path / "gh-called.txt"
    shim.mkdir()
    (shim / "gh").write_text(f"#!/bin/sh\necho \"$*\" >> '{called}'\nexit 1\n")
    (shim / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ.get('PATH', '')}")
    yield
    assert not called.exists(), f"the real gh was run: {called.read_text()}"


@contextmanager
def served(directory, client: FakeClient):
    """Chief of Staff on this data folder (as the page's tests have it: test_web.app_client),
    with no GitHub (no_github), signed in; started again on the same folder, it is a restart."""

    def factory(store, bus):
        async def notifier(title, text):
            pass

        runtime = Runtime(store, bus, backend_factory=lambda settings: client, notifier=notifier)
        runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
        runtime.github = GitHubSource(store, runtime, gh_command=no_github)
        return runtime

    app = create_app(directory, TOKEN, 8765, runtime_factory=factory)
    with TestClient(app, base_url="http://127.0.0.1:8765") as http:
        http.fake = client
        sign_in(http)
        yield http


def life(directory, text: str, tier: Tier) -> dict[str, float]:
    """The owner's message of `text` through the whole app, each step's CPU seconds (with what it
    set going, settled): sent on Home, in a worker's chat, to @worker, as a follow-up, changes
    asked, an answer (on its card and in the chat), a decision in the chat, Tell the team, a
    cancel's and a retry's words, a rename, a label, a session continued here; the Router handing
    it on by its ref during its turn, to a new worker and as new work for one (its PRs, work in
    place); the turns that read it; each chat read back, the page's state and each task published
    (the best of three past the tier's floor); Chief of Staff stopped, and started again on the
    same data (its state rebuilt). A step over the tier's ceiling fails at once, by name and
    size."""
    client = FakeClient()
    steps: dict[str, float] = {}
    stack = ExitStack()
    http = stack.enter_context(served(directory, client))
    runtime = http.app.state.runtime
    router = runtime.router_id()

    def settled():
        http.portal.call(lambda: settle(runtime))

    def step(name, run, again=False):
        result = None

        def once():
            nonlocal result
            result = run()
            settled()

        took = cpu_time(once)
        for _ in range(2 if again else 0):
            if took <= tier.step_floor or took > tier.step_ceiling:
                break  # (Too fast for its growth to be read, or too slow: not timed again.)
            took = min(took, cpu_time(once))
        assert took <= tier.step_ceiling, (name, len(text), round(took, 3))
        steps[name] = took
        return result

    def post(path, refused=False, **body):
        """`refused`: a title it may refuse (one that says nothing it delivers), its answer as
        fast."""
        answer = http.post(path, json=body, headers=ORIGIN)
        assert answer.status_code == 200 or (refused and answer.status_code < 500), (
            path, answer.status_code, answer.text[:300]
        )  # fmt: skip
        return answer.json()

    def read(path):
        answer = http.get(path)
        assert answer.status_code == 200, (path, answer.status_code, answer.text[:300])
        return answer.json()

    def tool(name, caller, refused=False, **arguments):
        """`refused`: it may refuse (work asked in place, or said both ways), its answer as
        fast."""
        found = next(t for t in runtime.options(runtime.store.session(caller))["tools"]
                     if t.name == name)  # fmt: skip
        invocation = ToolInvocation(session_id=caller, tool_call_id="t1", tool_name=name,
                                    arguments=arguments)  # fmt: skip
        result = http.portal.call(lambda: found.handler(invocation))
        assert refused or result.result_type != "failure", (name, result.error)
        return result

    def turn(session_id, ends=True, starts=True):
        """Its agent's turn on what it was sent: its start, a reply, its end."""
        session = client.sessions[runtime.store.get(f"copilot:{session_id}") or session_id]

        async def run():
            if starts:
                session.emit("user.message", content=session.raw_sent[-1])
            if ends:
                session.emit("assistant.message", content="On it.")
                session.emit("session.idle")
            await settle(runtime)

        http.portal.call(run)

    def report(worker, task, **said):
        http.portal.call(lambda: call_tool(runtime, "report", worker, task_id=task, **said))

    ref = step("Home", lambda: post(f"/api/sessions/{router}/messages", text=text))["meta"]["ref"]
    # The Router's turn on it: what it hands on, during it (the owner's words it answers).
    step("the Router's turn", lambda: turn(router, ends=False))
    made = step("handed to a worker by ref", lambda: tool(
        "spawn_worker", router, title="Read the paste", why_new="t",
        instructions=f"Read it and say what fails: {{owner:{ref}}}"))  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    task = runtime.tasks.for_session(worker)[-1]["id"]
    step("new work for it by ref", lambda: tool(
        "message_session", router, refused=True, session_id=worker[:8], task="new",
        title="Review the pasted PRs", why_new="Another deliverable.",
        text=f"Review these PRs and fix them: {{owner:{ref}}}"))  # fmt: skip
    step("the Router's turn ends", lambda: turn(router, starts=False))
    step("the worker's turn", lambda: turn(worker))
    step("message_session by ref", lambda: tool(
        "message_session", router, session_id=worker[:8], text=f"Also: {{owner:{ref}}}",
        task="note"))  # fmt: skip
    turn(worker)
    step("a worker's chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    step("its turn on the chat", lambda: turn(worker))
    step("its chat read back", lambda: read(f"/api/sessions/{worker}/messages?limit=400"), True)
    step("the state", lambda: read("/api/state"), True)
    step("@worker on Home", lambda: post(f"/api/sessions/{router}/messages", text=text, to=worker))
    turn(worker)
    report(worker, task, status="done", summary="Done.")
    step("a follow-up", lambda: post(f"/api/tasks/{task}/follow-up", text=text))
    turn(worker)
    report(worker, task, status="done", summary="Done again.")
    step("changes asked", lambda: post(f"/api/tasks/{task}/request-changes", text=text))
    turn(worker)
    report(worker, task, status="question", summary="8080 or 9090?")
    [question] = [key.removeprefix("ownerq:") for key in runtime.store.keys("ownerq:")]
    step("an answer", lambda: post(f"/api/questions/{question}/answer", text=text))
    turn(worker)
    report(worker, task, status="question", summary="Which port, then?")
    step("an answer in its chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    turn(worker)
    http.portal.call(lambda: call_tool(runtime, "ask_decision", worker,
                                       question="Symbol before or after?"))  # fmt: skip
    step("a decision in its chat", lambda: post(f"/api/sessions/{worker}/messages", text=text))
    turn(worker)
    made = tool("spawn_worker", router, title="Use the token", why_new="t",
                instructions="Use the token", works_with=[task])  # fmt: skip
    other = json.loads(made.text_result_for_llm)
    [team] = read("/api/state")["teams"]
    step("Tell the team", lambda: post(f"/api/teams/{team['id']}/tell", text=text,
                                       to=[other["task_id"]], key="k1"))  # fmt: skip
    step("a team's page", lambda: read(f"/api/teams/{team['id']}"), True)
    step("a cancel's reason", lambda: post(f"/api/tasks/{other['task_id']}/cancel", text=text))
    step("a retry's words", lambda: post(f"/api/tasks/{other['task_id']}/retry", text=text))
    step("a rename", lambda: post(f"/api/tasks/{task}/rename", refused=True, text=text))
    step("a label", lambda: post(f"/api/sessions/{worker}/label", refused=True, text=text))
    client.sessions["ext-9"] = FakeSession("ext-9", {})
    client.metas = [external()]
    step("a session continued here", lambda: post("/api/external/ext-9/messages", text=text))
    step("Home read back", lambda: read(f"/api/sessions/{router}/messages?limit=400"), True)
    step("the state, after all", lambda: read("/api/state"), True)
    listed = runtime.tasks.listed(include_ended_since="0")
    assert len(listed) >= 2, listed
    step("each task published", lambda: [runtime.task_actions.publish(t) for t in listed], True)
    steps["a stop"] = cpu_time(stack.close)
    assert steps["a stop"] <= tier.step_ceiling, ("a stop", len(text), round(steps["a stop"], 3))
    again, started = ExitStack(), {}
    took = cpu_time(lambda: started.update(http=again.enter_context(served(directory, client))))
    assert took <= tier.step_ceiling, ("a restart", len(text), round(took, 3))
    steps["a restart"] = took
    with again:
        http = started["http"]
        runtime = http.app.state.runtime
        step("the state, after a restart", lambda: read("/api/state"), True)
        step("Home, after a restart", lambda: read(f"/api/sessions/{router}/messages?limit=400"),
             True)  # fmt: skip
        step("its chat, after a restart", lambda: read(f"/api/sessions/{worker}/messages"), True)
    return steps


def lives_stay_linear(directory, shape: str, tier: Tier):
    """Each step of the owner's message's life (see life), at the tier's two sizes of this
    shape: ten times the text in at most RATIO times the CPU time, and none over its ceiling
    (said at once)."""
    small = life(directory / "small", SHAPES[shape](tier.small), tier)
    large = life(directory / "large", SHAPES[shape](tier.size), tier)
    grew = {
        name: (round(small[name], 3), round(took, 3))
        for name, took in large.items()
        if took > tier.step_floor and took > RATIO * small[name]
    }
    assert not grew, (shape, grew)


@pytest.mark.parametrize("shape", QUICK_LIVES)
def test_each_step_of_a_long_messages_life_stays_linear(tmp_path, no_real_gh, shape):
    """Each step of a message's life, at 5,000 and 50,000 characters (QUICK)."""
    lives_stay_linear(tmp_path, shape, QUICK)


@pytest.mark.parametrize("shape", [pytest.param(s, marks=FULL_SIZE) for s in SHAPES])
def test_each_step_of_a_life_at_the_most_the_owner_may_write(tmp_path, no_real_gh, shape):
    """Each step of a message's life, at 20,000 and 200,000 characters (FULL) of every shape."""
    lives_stay_linear(tmp_path, shape, FULL)


# Slack keeps at most 40,000 characters of a message: Slack's reads of one at a tenth of that
# and at it. As each scan: ten times the text in at most RATIO times the CPU time past the
# floor; and no step's fastest round over the quick tier's 3 s (RC4 QA: two messages of 39,000
# characters whose last line was "Reactions: " and one word held every poll 90-213 s, longer
# than the poll's minute). A second was too tight under coverage: there, CI's runner took
# 1.18 s for a poll by Slack's MCP server, about 0.47 s on this machine (CI of 93959f50).
SLACK = Tier(3_900, 39_000, 0.005, 1.0, 0.05, 3.0)
# A worker's report holds at most 30,000 characters (tools.MAX_RESULT), a reply it drafts for
# Slack under 39,000: what it writes at a tenth of that and at it.
WORDS = Tier(3_000, 30_000, 0.005, 1.0, 0.05, 3.0)
# A single round of a step this many times over its tier's ceiling fails at once, at the larger
# size or as ten times its time at the smaller (were it only linear, the larger's): no runner
# is that much slower (CI's, under coverage, was about 2.5 times this machine), and RC4's holds,
# a minute and more per poll, would otherwise run past the test's timeout before they are said.
ONE_ROUND = 3
# Read in every run: the shapes of Slack's own rules and blocks, and the runs of spaces and
# lines and the quotes that read a worker's report again from each of their characters.
SLACK_SHAPES = [
    "open labelled mentions", "Slack's attribution, open labels", "a reactions line of one word",
    "a reactions line of marks", "a Slack block's line, again and again",
    "blank lines, then a word", "spaces, then a word", "Slack's attribution, a mention each",
]  # fmt: skip
WORDS_SHAPES = [
    "spaces between two words", "tabs", "blank lines", "unclosed curly quotes",
    "spaces, then a word", "blank lines, then a word", "a link before )", "random: all of them",
]  # fmt: skip


class Steps:
    """Each step's CPU seconds (what it set going included). Its fastest round is held to the
    tier's ceiling (grows_with_the_text); one round ONE_ROUND times over it (at the smaller size,
    ten times its time) fails at once, by name and size."""

    def __init__(self, tier: Tier, size: int):
        self.tier, self.size, self.took = tier, size, {}

    async def __call__(self, name: str, run):
        gc.collect(0)
        gc.disable()
        try:
            began = time.process_time()
            result = await run()
            took = time.process_time() - began
        finally:
            gc.enable()
        # (At the smaller size, as the larger's would be at the least: ten times as long.)
        assert took * self.tier.size / self.size <= ONE_ROUND * self.tier.step_ceiling, (
            name, self.size, round(took, 3)
        )  # fmt: skip
        self.took[name] = took
        return result


async def slack_life(directory, text: str, tier: Tier) -> dict[str, float]:
    """A Slack member's message of `text` through Slack's reads: in their DM and as their
    reply in the owner's own DM thread, read by the Web API and by Slack's MCP server, at a poll
    and the next (nothing new; read again all the same); four of them in a conversation a reply
    card is drafted on (whom they mention looked up: learn_mentions), as listed and as typed
    (Slack's "&lt;"), and as a followed thread's news."""
    step = Steps(tier, len(text))
    for web in (True, False):
        how = "the Web API" if web else "Slack's MCP server"
        world = await make_world(directory / f"web-{web}", web=web)
        await world.runtime.slack.poll_once()
        note = world.workspace.post(SELF_DM, OWNER, "Look into the export")
        world.workspace.post("D0ALICE01", "U0ALICE1", text)
        world.workspace.post(SELF_DM, "U0ALICE1", text, thread_ts=note["ts"])

        async def poll(world=world):
            await world.runtime.slack.poll_once()
            await world.round()

        await step(f"a poll, by {how}", poll)
        await step(f"the next poll, by {how}", poll)
    stamps = [f"{float(TS) + n:.6f}" for n in range(4)]
    for typed in (False, True):
        said = text.replace("<", "&lt;") if typed else text
        harness, runtime, session = await slack_harness(directory / f"card-{typed}")
        harness.mcp.tools.append(slack_tool("slack_read_user_profile"))
        await runtime.slack.discover()
        harness.mcp.reads["C0DEPLOYS"] = "\n\n".join(
            entry("C0DEPLOYS", "U0BOB0001", "Bob", stamp, said) for stamp in stamps
        )
        await step(
            "a reply card" + (", typed" if typed else ""),
            lambda runtime=runtime, harness=harness, session=session: draft(
                runtime, harness, session, "C0DEPLOYS", TS, "Noted."
            ),
        )
    harness, runtime, session = await slack_harness(directory / "followed")
    harness.mcp.tools.append(slack_tool("slack_read_user_profile"))
    await runtime.slack.discover()
    runtime.follow(session, [f"slack:C0DEPLOYS:{TS}"])
    now = time.time()
    harness.mcp.reads["C0DEPLOYS"] = "\n\n".join(
        [entry("C0DEPLOYS", "U0BOB0001", "Bob", TS, "When is the merge?")]
        + [entry("C0DEPLOYS", "U0BOB0001", "Bob", f"{now + n:.6f}", text) for n in range(1, 5)]
    )
    await step("a followed thread's news", runtime.slack.poll_followed)
    return step.took


async def words_life(directory, text: str, tier: Tier) -> dict[str, float]:
    """A worker's words of `text` through the app: its report done (its result as the owner
    reads it, its receipts), a question in a report, each with the page's state after it, and a
    reply it drafts for Slack."""
    step = Steps(tier, len(text))
    harness = Harness(directory / "data", models.Settings())
    runtime = await harness.connect()
    for status in ("done", "question"):
        made = await call_tool(
            runtime, "spawn_worker", harness.router_id, why_new="t", title="Clean the table",
            instructions="Clean the table.",
        )  # fmt: skip
        worker = json.loads(made.text_result_for_llm)["session_id"]
        await settle(runtime)

        async def report(worker=worker, status=status):
            await call_tool(runtime, "report", worker, status=status, summary=text)
            await settle(runtime)
            runtime.snapshot()

        await step(f"a report, {status}", report)
    harness, runtime, session = await slack_harness(directory / "drafts")
    harness.mcp.reads["C0DEPLOYS"] = entry("C0DEPLOYS", "U0BOB0001", "Bob", TS, "When?")

    async def drafted():
        await call_tool(runtime, "draft_slack_reply", session, channel_id="C0DEPLOYS",
                        thread_ts=TS, text=text)  # fmt: skip
        await settle(runtime)
        runtime.snapshot()

    await step("a reply drafted", drafted)
    return step.took


async def grows_with_the_text(directory, shape: str, tier: Tier, life) -> None:
    """Each step of `life` at the tier's two sizes of this shape: ten times the text in at most
    RATIO times the CPU time past its floor, and within the tier's ceiling at each size, in one
    of up to three rounds (each step's least at each size so far: one round slowed by what else
    this machine ran reads as no growth, and as no step over the ceiling)."""
    small_text, large_text = SHAPES[shape](tier.small), SHAPES[shape](tier.size)
    small: dict[str, float] = {}
    large: dict[str, float] = {}
    grew = over = {}
    for round_ in range(3):
        for kept, text, size in ((small, small_text, "small"), (large, large_text, "large")):
            took = await life(directory / f"{size}{round_}", text, tier)
            for name, seconds in took.items():
                kept[name] = min(kept.get(name, math.inf), seconds)
        grew = {
            name: (round(small[name], 4), round(took, 4))
            for name, took in large.items()
            if took > tier.step_floor and took > RATIO * small[name]
        }
        over = {
            (name, size): round(took, 3)
            for size, kept in ((tier.small, small), (tier.size, large))
            for name, took in kept.items()
            if took > tier.step_ceiling
        }
        if not grew and not over:
            return
    assert not over, (shape, over)
    assert not grew, (shape, grew)


@pytest.mark.parametrize("shape", SLACK_SHAPES)
async def test_slacks_reads_of_a_members_message_grow_with_it(tmp_path, shape):
    """RC4 QA, R4-1 and R4-2: a Slack member's message of open labelled mentions (after "Sent
    using" too), or whose last line is "Reactions: " and one word, held each poll for seconds
    to minutes; a reply card or a followed thread's news over four of them, 10 s. Each of
    Slack's reads of the shapes of its own rules, at 3,900 and 39,000 characters (SLACK)."""
    await grows_with_the_text(tmp_path, shape, SLACK, slack_life)


@pytest.mark.parametrize("shape", [pytest.param(s, marks=FULL_SIZE) for s in SHAPES])
async def test_slacks_reads_of_a_message_of_any_shape_grow_with_it(tmp_path, shape):
    """Each of Slack's reads of every shape, at 3,900 and 39,000 characters (SLACK)."""
    await grows_with_the_text(tmp_path, shape, SLACK, slack_life)


@pytest.mark.parametrize("shape", WORDS_SHAPES)
async def test_a_workers_words_grow_with_them(tmp_path, shape):
    """RC4 QA, R4-5: a worker's report with a run of 2,000 spaces held the app 6.4 s (3,000:
    21.5 s), SLACK_FIELDS splitting the run every way at each of its places; a report's quotes
    and blank lines, its follow-up's marks and a draft's lines and dashes were read again from
    each of theirs. At 3,000 and 30,000 characters (WORDS)."""
    await grows_with_the_text(tmp_path, shape, WORDS, words_life)


@pytest.mark.parametrize("shape", [pytest.param(s, marks=FULL_SIZE) for s in SHAPES])
async def test_a_workers_words_of_any_shape_grow_with_them(tmp_path, shape):
    """A worker's words of every shape, at 3,000 and 30,000 characters (WORDS)."""
    await grows_with_the_text(tmp_path, shape, WORDS, words_life)


def external():
    return SimpleNamespace(session_id="ext-9", summary="Read the log", is_remote=False,
                           modified_time=datetime(2026, 12, 1, tzinfo=UTC),
                           context=None)  # fmt: skip


# A worker's command line, as the app reads it on its loop at each of its commands (0.1.73 RC3
# QA): the floor's check for files that keep credentials gave each word with a glob to fnmatch,
# which compiled a regex of the whole word, about 4 µs a character, and kept it (RC3-1: a line
# of `*.` held the loop 1.28 s at 200,000 characters, 3.2 s at 450,000); the command's record
# read it with shlex, which copies a word at each of its characters (RC3-2: one word of 450,000,
# 1.5 s); the floor looked each of a line's commands up on disk again (thousands of `find`s). A
# line may hold policy.MOST_LINE characters. Each read grows with the line (RATIO), never passes
# the tier's ceiling, and takes at most LINE_COST times what plain words as long take (each word
# read once; a regex made of a word takes a hundred times more).
LINE_SHAPES = {
    "plain words": lambda n: "echo " + repeated("ab ", n - 5),
    "globs, a quote at its end": lambda n: "echo " + repeated("*.", n - 8) + "'b'",
    "a dot, then globs of a letter": lambda n: "echo ." + repeated("*n", n - 6),
    "globs of any character": lambda n: "echo " + repeated("*?", n - 5),
    "globs of a letter": lambda n: "echo " + repeated("*a", n - 5),
    "open square brackets": lambda n: "echo " + "[" * (n - 5),
    "a dotfile's stars": lambda n: "cat ~/." + "*" * (n - 12) + "netrc",
    "a set of ranges": lambda n: "cat ~/.n[" + repeated("a-e", n - 13) + "]trc",
    # (0.1.82: a regex told from a shell's pattern: the text a line gives grep, sed or Python
    # taken out of it, and the line read again.)
    "regexes given to grep": lambda n: "grep x " + repeated("'(a|b).*' ", n - 7),
    "greps of a regex each": lambda n: repeated("grep '(a|b).*' x; ", n),
    "a regex in escaped quotes": lambda n: 'grep "' + '\\"' * ((n - 12) // 2) + '|.*" x',
    "a sed of a run of spaces": lambda n: "sed 's/.*x//;" + " " * (n - 16) + "' x",
    "a script's regexes in a heredoc": lambda n: (
        "python3 - <<'EOF'\n" + repeated("re.sub('.*/', '', x); glob\n", n - 22) + "\nEOF"
    ),
    "a sed of many commands": lambda n: "sed '" + repeated("s/.*x/y/;", n - 8) + "' x",
    "an awk of many regexes": lambda n: "awk '" + repeated("/.*/ {x=1} ", n - 8) + "' x",
    "a script's quotes, none closed": lambda n: "node -e '" + repeated('/.*"/;(', n - 12) + "'",
    "Pythons of a regex each": lambda n: repeated("python3 -c \"re.sub('.*','',x)\"; ", n),
    "cats of a pattern needing a dot": lambda n: repeated("cat src/*/*; ", n - 10) + "grep '.*' x",
    "heredocs of a regex each": lambda n: repeated("python3 - <<'E'\n" + "(.*) x\n" * 9 + "E\n", n),
    "a regex, then words the check looks for": lambda n: (
        "grep '.*' x; echo '" + repeated("cd env~ spawn ", n - 21) + "'"
    ),
    # (0.1.83: where a line runs, each `cd` of it followed, and a folder's dot names there.)
    "cds, then a folder's dot names": lambda n: repeated("cd a; ", n - 6) + "ls .*",
    "a folder's dot names": lambda n: "ls " + repeated("assets/icons/.* .github/* ", n - 3),
    "finds by a dot name": lambda n: repeated("find . -name '.*'; ", n),
    "moves of a pattern each": lambda n: repeated("mv src/*/* a; ", n),
    # (0.1.83: an id not in quotes, git's settings by variables, the environment's names.)
    "ids in a list, each given gh api": lambda n: (
        "for j in $(gh run list --json number -q '.[].number'); "
        "do gh api repos/o/r/x/$j; done; echo " + repeated("ab ", n - 94)
    ),
    "variables set, one given gh api": lambda n: (
        repeated("b=1; c=2; ", n - 22) + "gh api repos/o/r/x/$b"
    ),
    "git settings by variables, then gits": lambda n: (
        "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=color.ui GIT_CONFIG_VALUE_0=never; "
        + repeated("git status; ", n - 79)
    ),
    "names of the environment": lambda n: repeated("env | grep '^AB=' | cut -d= -f1; ", n),
    "names of the environment, open brackets": lambda n: (
        "env | grep '^" + "[" * (n - 32) + "AB=' | cut -d= -f1"
    ),
    "names of the environment, cut at once": lambda n: repeated("env | cut -d= -f1; ", n),
    "names of the environment, sorted over and over": lambda n: (
        "env " + repeated("| sort ", n - 19) + "| cut -d= -f1"
    ),
    "names of the environment, a cut of spaces": lambda n: "env | awk -F= '" + " " * (n - 16) + "'",
    "dot names, a word between": lambda n: repeated("ls -d .*; echo; ", n),
    "dot names, sorted over and over": lambda n: "ls -d .* " + repeated("| sort ", n - 9),
    "dot names, a long sed": lambda n: "ls -d .* | sed 's/" + repeated(r"a\/", n - 23) + "/b/'",
    "dot names, open braces": lambda n: 'ls -d .*; echo "' + repeated("${", n - 17) + '"',
    "one long word": lambda n: "echo " + "a" * (n - 5),
    "one quoted word": lambda n: "echo '" + "a" * (n - 7) + "'",
    "a line of finds": lambda n: repeated("find . -name x; ", n),
    # (RC3-3's readers: braces written out, the folder `cd` took a line to.)
    "an open brace, then commas": lambda n: "echo {" + "," * (n - 6),
    "words of brace groups": lambda n: (
        "cat " + repeated("{a,b}{c,d}{e,f}{g,h}{i,j}{k,l}{m,n} ", n - 4)
    ),
    "a cd ever deeper": lambda n: "cd ~; " + repeated("cd a; ", n - 6),
    # (0.1.81 RC1, QA's E-1: code a line feeds a shell, read for Ask first's sudo check, as for a
    # Slack reader's, in a line naming one: fed_code, each process substitution's code found in
    # place, not in a copy of the rest of the line.)
    "process substitutions, then a name of su": lambda n: (
        "bash <(echo ls); " * ((n - 9) // 17) + "; type su"
    ),
    "pipes into a shell, then which sudo": lambda n: (
        "echo ls | sh; " * ((n - 10) // 14) + "which sudo"
    ),
    "here-strings, then a name of doas": lambda n: "sh <<< ls; " * ((n - 8) // 11) + "man doas",
    # (0.1.81 RC2's fix-0181-rc2-fed: Ask first's first look at a line naming a variable, for code
    # it gives a shell (may_feed, FED_GIVEN), read an option's word of c's back from each letter
    # when what ends it isn't a word's end: the word's square.)
    "an option of c's, then a dot, in a line naming a variable": lambda n: (
        "$X -" + "c" * (n - 5) + "."
    ),
    # (0.1.81 RC3, QA's P-1: a process substitution a shell runs or sources, one in another, each
    # read for its commands on to the innermost one's `)`, again at each: the nest's square.)
    "process substitutions sourced, one in another": lambda n: (
        ". <(" * ((n - 7) // 5) + "echo ls" + ")" * ((n - 7) // 5)
    ),
    "process substitutions a shell runs, one in another": lambda n: (
        "sh <(" * ((n - 7) // 6) + "echo ls" + ")" * ((n - 7) // 6)
    ),
    # (HC7-1's: the parts of a line that wait for the owner's OK, read for its card.)
    "words, then what waits for the OK": lambda n: (
        "echo " + repeated("ab ", n - 37) + "; gh repo delete acme/prod --yes"
    ),
    "eight parts, the last waiting for the OK": lambda n: "; ".join(
        ["echo " + repeated("ab ", n // 8 - 7)] * 7 + ["gh repo delete acme/prod --yes"]
    ),
    # (RC4-2's: a wrapper each word, read past one at a time, the words after it copied each time:
    # the command's record and a read-only checkout's reading, 2.4 s at 200,000.)
    "a run of prefix words": lambda n: repeated("env ", n - 4) + "true",
    # (0.1.73 RC6, QA's RC6-4: gh's switches in a row, the rest of the word copied at each of
    # them: a review of 450,000 characters, 5.8 s on the real path.)
    "a cluster of gh's switches": lambda n: "gh pr review 7 -b x -" + repeated("cr", n - 21),
    # (RC6-3's: each function's head and each alias's value a command of its own, each looked up
    # on disk again where a checkout is read-only: 0.9 s on the real path at 200,000.)
    "a run of functions defined": lambda n: repeated("function f { ls; }; ", n - 1) + "f",
    "an alias of aliases": lambda n: "alias a='" + repeated("alias b=x; ", n - 10) + "'",
    # (0.1.75, QA's M3 on 3ec680a8: each PATH a command gives read anew, its folders made each
    # time: 30,000 `PATH=/x:$PATH;` and a comment, 1.78 s at 450,000.)
    "a PATH set again and again": lambda n: (
        "PATH=/x:$PATH; " * ((n - 26) // 15) + "gh pr comment 7 --body 'x'"
    ),
    # (0.1.77: what an unread line names, read at each separator: QA's I6-1 widened its words.)
    "a run of separators": lambda n: "echo x" + ";" * (n - 6),
    # (0.1.77, the owner's cards: each path an `rm` names read for the home folder, each command
    # for what it publishes.)
    "an rm of paths in the home folder": lambda n: "rm -rf " + repeated("~/a ", n - 7),
    "a line of publishes": lambda n: repeated("npm publish; ", n),
    # (0.1.79: what a command's words a variable names may run, read from each of them, the words
    # after it copied each time, and read again: 14.8 s for `$a` words at 200,000 characters,
    # 4.4 s for a find's runs, 55 s for `$a api`, each read whole by gh's reader; and what a
    # find runs where a checkout is read-only, each run copied to its end: 27 s for `-exec sed`.)
    "an rm of variables' words": lambda n: "rm -rf " + repeated("$a ", n - 7),
    "variables' words, each an option's value": lambda n: "rm -rf $a " + repeated("-c $a ", n - 10),
    "variables' words, each before gh's api": lambda n: "rm -rf " + repeated("$a api ", n - 7),
    "a find's runs of a variable's command": lambda n: "find . " + repeated("-exec $a \\; ", n - 7),
    "a find's runs, none ended": lambda n: "find . " + repeated("-exec sed ", n - 7),
    # (0.1.80, QA's B-8 on RC4: what a runner runs, a launcher's command, what starts later, read
    # for a Slack reader through each runner word to the line's end, and again in what each ran.)
    "a run of runner words": lambda n: repeated("uv run ", n - 4) + "true",
    "a run of managers' runs": lambda n: repeated("mise exec -- ", n - 4) + "true",
    "a find's runs of finds, none ended": lambda n: "find . " + repeated("-exec find ", n - 7),
    "a run of launchers": lambda n: repeated("caffeinate -i ", n - 4) + "true",
    "tmux's commands, one after another": lambda n: "tmux " + repeated("new 'ls' \\; ", n - 5),
    # (0.1.81 RC4, QA's E-5r: a name read as macOS's file system finds it, each letter Unicode
    # folds to plain ones replaced through the line, folded; and what it then names read so.)
    "letters the file system folds, as words": lambda n: (
        "echo " + repeated("\u017f \ufb01 \u00df ", n - 5)
    ),
    "names the file system folds, as words": lambda n: (
        "echo " + repeated("\u017fudo \ufb01nd \u00dfh ", n - 5)
    ),
    "a line of finds spelled with a ligature": lambda n: repeated("\ufb01nd . -name x; ", n),
    # (0.1.83, QA's E-4r2 and H-1 on 0.1.81 RC5, their class: code a shell is given by eval, a
    # shell's `-c`, a group or what `exec` gave it, read with the input of what runs it; a
    # descriptor's path however spelled; eval's code a substitution makes; the home folder by
    # its other names, the folders a line's `cd` and `pushd` took it to, its variables' values.)
    "evals of a shell, piped into": lambda n: repeated("echo ls | eval sh; ", n),
    "evals in groups piped into": lambda n: repeated("echo ls | { true; eval sh; }; ", n),
    "shells of shells, piped into": lambda n: "echo ls | sh -c 'sh -c sh'; " * (n // 28),
    "a group given its input, then evals": lambda n: (
        "{ " + repeated("eval sh; ", n - 20) + "} <<< 'ls'"
    ),
    "descriptors' paths spelled otherwise": lambda n: repeated("bash < //DEV/./fd/3; ", n),
    "volumes' names, one in another": lambda n: (
        "rm -rf " + repeated("/Volumes/a/System/Volumes/Data/Volumes/b/x ", n - 7)
    ),
    "an eval of what one long echo prints": lambda n: (
        'eval "$(echo ' + "ab " * ((n - 16) // 3) + ')"'
    ),
    "evals of variables": lambda n: 'eval "$X"; ' * (n // 11),
    "pushds, then an rm of the stack": lambda n: repeated("pushd a; ", n - 10) + "rm -rf ~1",
    "variables set, then an rm of each": lambda n: 'X=~/a; rm -rf "$X"; ' * (n // 20),
    "an rm of the folder before, again and again": lambda n: (
        'cd a; rm -rf "$OLDPWD"/b; ' * (n // 26)
    ),
    "reads, then commands named by them": lambda n: "read -r c <<< ls; $c; " * (n // 23),
    "one read of many names, then one named by the last": lambda n: (
        "read " + "a " * ((n - 12) // 2) + "; $a"
    ),
    # (0.1.83, r82-floor-made-commands: a command named by what its line makes, each name worked out
    # from all the line gives it; what a line the floor can't read names, each place it names a
    # tool the floor holds something of read from there on; arithmetic's words, by its parentheses.)
    "names made and run, each set before": lambda n: "C=$(echo ls); $C a; " * (n // 20),
    "a name looked up, run again and again": lambda n: (
        "C=$(which python3); " + "$C -m pytest; " * ((n - 20) // 14)
    ),
    "a variable added to itself, then run": lambda n: 'C="$C a"; ' * ((n - 2) // 10) + "$C",
    "a loop's words, each run": lambda n: "for c in " + repeated("a b ", n - 23) + "; do $c; done",
    "expansions, one in another, run": lambda n: (
        "C=" + "${a:-" * ((n - 7) // 6) + "x" + "}" * ((n - 7) // 6) + "; $C"
    ),
    "a function's calls of what it is given": lambda n: (
        'f() { "$@"; }; ' + "f ls a; " * ((n - 15) // 8)
    ),
    "aliases, each used": lambda n: "alias a='ls b'; a c; " * (n // 21),
    "an alias table's places, each used": lambda n: "BASH_ALIASES+=([a]='ls b'); a c; " * (n // 34),
    "an unread line of commands, each its own": lambda n: (
        "./x | sh; " + "".join(f"ls a{i}; " for i in range((n - 10) // 11))
    ),
    "an unread line that names a publish": lambda n: (
        "$X; echo '" + "npm publish " * ((n - 15) // 12) + "' | sh"
    ),
    "an unread line of names of gh's": lambda n: (
        "$X; echo '" + "".join(f"gh pr view {i}; " for i in range((n - 15) // 18)) + "' | sh"
    ),
    "an unread line that decodes": lambda n: (
        "echo " + "Z2ggYXV0aCB0b2tlbg== " * ((n - 22) // 21) + "| base64 -d | sh"
    ),
    # (What such a line decodes, of any length; its `cd`s, each with what it deletes; what its text
    # reads, a reader of files in each word of one command.)
    "an unread line's short base64": lambda n: repeated("Y2F0 ", n - 18) + "| base64 -d | sh",
    "an unread line's base64, folded": lambda n: (
        "base64 -d <<E | sh\n" + "Y2F0IH4v\n" * ((n - 20) // 9) + "E"
    ),
    "an unread line's hex": lambda n: "echo " + repeated("6361 ", n - 20) + "| xxd -r -p | sh",
    "an unread line's hex, then a word that starts as hex does": lambda n: (
        "echo " + repeated("cd ", n - 24) + "\necho | xxd -r -p | sh"
    ),
    "an unread line's folders, each deleted in": lambda n: (
        "./x | sh; echo '" + "".join(f"cd a{i}; rm b; " for i in range((n - 22) // 15)) + "' | sh"
    ),
    "an unread line's readers, in one command": lambda n: (
        "./x | sh; echo '" + repeated("cat ~/ ", n - 22) + "' | sh"
    ),
    "a read loop's many lines, each run": lambda n: (
        "while read C; do $C a; done <<E\n" + "ls b c\n" * ((n - 36) // 7) + "E"
    ),
    "a read loop's many tools, each run": lambda n: (
        "while read C; do $C a; done <<E\n" + "git log git\n" * ((n - 36) // 12) + "E"
    ),
    "folders made, then an rm of each": lambda n: 'T=$(mktemp -d); rm -rf "$T"; ' * (n // 29),
    "shifts in arithmetic": lambda n: "((1<<2)); " * (n // 10),
    "arithmetic, one in another": lambda n: "((1<2+ " * (n // 10) + "1" + " ))" * (n // 10),
}
WORKER_ROW = {"role": "worker", "slack": 0, "cwd": ""}
KEPT = str(Path(__file__).resolve().parent)
OWN_FOLDER = str(Path(__file__).resolve().parent.parent / "src")
POLICY_CACHES = [found for found in vars(policy).values() if hasattr(found, "cache_clear")]
# A Slack reader's shell request, with no address reported (its line read for one).
SLACK_REQUEST = SimpleNamespace(kind="shell", possible_urls=[], reports_addresses=True)


def slack_read(line: str) -> str | None:
    """A Slack reader's line read as permission_denial reads it: one too complex to read is
    refused (past MOST_TOKENS words, on RC3 as since)."""
    try:
        return policy.shell_denial(line, KEPT, True, SLACK_REQUEST)
    except policy.TooComplexError:
        return policy.TOO_COMPLEX


def anew(read):
    """`read`, each time as of a line never read before, as a worker's next line is: the floor
    keeps its last readings of a line, and fnmatch and re each regex made (RC3-1: of a word of
    200,000 characters, 12 MB), so that a read again looked fast."""

    def reading(line: str):
        for cached in POLICY_CACHES:
            cached.cache_clear()
        fnmatch._compile_pattern.cache_clear()
        re.purge()
        return read(line)

    return reading


LINE_SCANS = {
    "a file that keeps credentials": anew(lambda line: policy.credential_files(line, "/w/task")),
    "the floor": anew(
        lambda line: policy.floor_denial(
            WORKER_ROW, SimpleNamespace(kind="shell", full_command_text=line)
        )
    ),
    "the command's kind": receipts.kind,
    # (0.1.77: what a line too long to read names, read past MOST_LINE: QA's I6-1; what any line
    # the floor can't read names, 0.1.83.)
    "what an unread line names": anew(lambda line: policy.unread_held(line, lambda _: None)),
    # (A worker given the owner's checkout to read: what its line would write there, run in the
    # checkout, and from a folder of its own, where each folder a command runs in is looked up on
    # disk to tell whether it's in the checkout: 0.1.73 Round 9.)
    "a read-only checkout's writes": anew(lambda line: policy.checkout_write(line, KEPT, (KEPT,))),
    "a read-only checkout's writes, from a folder of its own": anew(
        lambda line: policy.checkout_write(line, OWN_FOLDER, (KEPT,))
    ),
    # (0.1.80: a Slack reader's line read for the network past what the floor reads, through its
    # runners, launchers and what starts later. RC4 read each runner word's command to the line's
    # end, and again in each: QA's B-8, 30 `uv run`s 11.8 s, and `find . -exec sed -exec sed …`
    # 49 s at 160,000 characters.)
    "a Slack reader's network check": anew(slack_read),
}
# Plain words as a read reads them: credential_files reads only a line that may name such a file
# (policy.CREDENTIAL_HINTS), so its plain words name one that keeps none (a last word of them);
# none given twice, each read in full (0.1.79: since bd8fa02b a word given again is read once, and
# `ab` 16,000 times over read four times faster than plain words; traced for coverage, `an open
# brace, then commas`, a path read at each comma, then took seven times that on RC1's CI).
PLAIN_READ = {
    "a file that keeps credentials": lambda n: "echo " + distinct_words(n - 15) + " hosts.yml"
}
LINE_COST = 5
LINE_200K = Tier(20_000, 200_000, 0.02, 2.0, 0.1, 3.0)
LINE_450K = Tier(45_000, 450_000, 0.02, 2.0, 0.1, 3.0)


def lines_read_in_time(shape: str, tier: Tier):
    """Each read of a worker's line of this shape, as scans_stay_linear reads the owner's words
    (its growth past the tier's floor, its ceiling), and past the floor at most LINE_COST times
    plain words as long (PLAIN_READ): line_reads."""
    grew, costly = line_reads(shape, tier)
    assert not grew and not costly, (shape, grew, costly)


def line_reads(shape: str, tier: Tier) -> tuple[dict, dict]:
    """The scans whose reads of a line of this shape grow faster than it (by RATIO, past the
    tier's floor: read_growth, which holds them within its ceiling), and those that cost more
    than LINE_COST times plain words' read of a line as long. Each cost is its reads' least, the
    shape's and plain words' in turn, read again while the shape's costs more (QA's R1-6 on
    0.1.79 RC1: a busy machine slows a read at random, two times over at a load of 17; the
    shape's read was taken once, its growth read at once, against the least of three of plain
    words', and `a set of ranges`, three times plain words' cost since bd8fa02b's cache made those
    faster, failed once). One that costs so much costs so each time."""
    small, large = LINE_SHAPES[shape](tier.small), LINE_SHAPES[shape](tier.size)
    grew, costly = {}, {}
    for name, scan in LINE_SCANS.items():
        plain = PLAIN_READ.get(name, LINE_SHAPES["plain words"])(tier.size)
        most, least = read_growth((shape, name), scan, small, large, tier)
        if most > tier.scan_floor and least > RATIO:
            grew[name] = (round(least, 1), round(most, 4))
        if most > tier.scan_floor:
            base = min(cpu_time(lambda scan=scan, plain=plain: scan(plain)) for _ in range(3))
            for _ in range(4):
                if most <= LINE_COST * base:
                    break
                most = min(most, cpu_time(lambda scan=scan: scan(large)))
                base = min(base, cpu_time(lambda scan=scan, plain=plain: scan(plain)))
            if most > LINE_COST * base:
                costly[name] = (round(most, 4), round(base, 4))
    return grew, costly


# 0.1.77 (QA's I6-1): what a line too long to read names (policy.unread_held) is read
# past MOST_LINE, before any reader of the floor: in time linear in the line, whatever it repeats
# (a separator, a new line, the start of a word it looks for).
UNREAD_UNITS = [";", "\n", "|", "`", " \n", ";a/", "ps ", "npx ", "export ", "env\t", "cat ~/ ",
                "2>a ", "sh -c ", "cd a;rm b;", "x(y", "\\\n"]  # fmt: skip


def too_long_read(line: str) -> str | None:
    """What a line too long to read names, as the floor asks it (none of it held by itself)."""
    token = policy.UNREAD.set({policy.TOO_LONG: None})
    try:
        return policy.unread_held(line, lambda _: None)
    finally:
        policy.UNREAD.reset(token)


@pytest.mark.parametrize("unit", UNREAD_UNITS)
def test_what_an_unread_line_names_is_read_in_time(unit):
    small, large = repeated(unit, QUICK.small), repeated(unit, QUICK.size)
    times = QUICK.size // QUICK.small
    least = math.inf
    for _ in range(5):
        took = cpu_time(lambda: too_long_read(large))
        assert took <= QUICK.scan_ceiling, (unit, round(took, 3))
        if took <= QUICK.scan_floor:
            return
        many = cpu_time(lambda: [too_long_read(small) for _ in range(times)])
        least = min(least, took * times / max(many, 1e-6))
        if least <= RATIO:
            return
    assert least <= RATIO, (unit, least)


@pytest.mark.parametrize("shape", LINE_SHAPES)
def test_a_workers_command_line_is_read_in_time(shape):
    """Every run: at 5,000 and 50,000 characters (QUICK)."""
    lines_read_in_time(shape, QUICK)


# QA's B-8 on 0.1.80 RC4 (r180d_blowup): a Slack reader's check followed each runner word's
# command to the line's end, and again in each, MOST_NESTED deep: 30 `uv run`s took 11.8 s, the
# time three times as long every four words. Each of QA's shapes, at 30 and 1,000 words, at once.
RUNNER_WORDS = {
    "uv run": lambda n: " ".join(["uv run"] * n) + " make test",
    "npx": lambda n: " ".join(["npx"] * n) + " jest",
    "find's runs, ended": lambda n: "find . -name x " + " ".join(["-exec echo {} \\;"] * n),
    "mise exec --": lambda n: " ".join(["mise exec --"] * n) + " make",
    "parallel": lambda n: " ".join(["parallel"] * n) + " echo ::: a",
    "a launcher, then a runner": lambda n: " ".join(["caffeinate -i uv run"] * n) + " make test",
    "a runner's words after its command": lambda n: "uv run python -c 'print(1)' " + "run " * n,
    "npm exec --": lambda n: " ".join(["npm exec --"] * n) + " jest",
}
# And QA's long lines (r180d_perf_cases), each read at once.
SLACK_LONG_LINES = {
    "2,000 commands joined": " && ".join(["echo hi"] * 2000),
    "2,000 pipes": " | ".join(["cat"] * 2000),
    "500 launchers": "caffeinate -i " * 500 + "make test",
    "a 50 KB heredoc": "bash <<'EOF'\n" + "echo hi\n" * 6000 + "EOF",
    "a 50 KB here-string": "bash <<< '" + "echo hi; " * 5000 + "'",
    "1,000 assignments and arithmetic": "; ".join(f"v{i}=$((i+1))" for i in range(1000))
    + "; (( v1 > 0 ))",
    "500 values kept for arithmetic": "; ".join(f"v{i}='a[$(date)]'" for i in range(500))
    + "; (( v1 ))",
    "300 tmux commands": "; ".join(["tmux send-keys -t qa 'npm test' Enter"] * 300),
    "300 git configs": " && ".join(["git config user.email x@y.z"] * 300),
    "300 settings": " ".join(f"GIT_PAGER=cat{i}" for i in range(300)) + " git log -1",
}


@pytest.mark.parametrize("shape", RUNNER_WORDS)
def test_a_slack_readers_runner_words_are_read_at_once(shape):
    for words in (30, 1000):
        line = RUNNER_WORDS[shape](words)
        took = min(cpu_time(lambda line=line: policy.networked(line)) for _ in range(2))
        assert took < 0.25, (shape, words, round(took, 3))


@pytest.mark.parametrize("name", SLACK_LONG_LINES)
def test_a_slack_readers_long_lines_are_read_at_once(name):
    line = SLACK_LONG_LINES[name]
    took = min(cpu_time(lambda: policy.networked(line)) for _ in range(2))
    assert took < 1.0, (name, round(took, 3))


# What line_reads finds of a scan whose reads cost what a clock says (a tenth of a microsecond a
# character of plain words; of the shape's, `cost`), on a machine that slows every other read by
# `slowed` (QA's R1-6): a read three times plain words' passes, busy or not; one that grows with
# the square of the line, or costs twenty times plain words', is found, busy or not.
CLOCKED = [
    pytest.param(lambda n: 3e-7 * n, 1.0, (False, False), id="three times plain words, quiet"),
    pytest.param(lambda n: 3e-7 * n, 2.0, (False, False), id="three times plain words, busy"),
    pytest.param(lambda n: 2e-11 * n * n, 1.0, (True, True), id="the line's square, quiet"),
    pytest.param(lambda n: 2e-11 * n * n, 2.0, (True, True), id="the line's square, busy"),
    pytest.param(lambda n: 2e-6 * n, 1.0, (False, True), id="twenty times plain words, quiet"),
    pytest.param(lambda n: 2e-6 * n, 2.0, (False, True), id="twenty times plain words, busy"),
]


@pytest.mark.parametrize(("cost", "slowed", "found"), CLOCKED)
def test_a_lines_reads_are_judged_by_their_least_on_a_busy_machine(
    cost, slowed, found, monkeypatch
):
    clock, reads = [0.0], [0]

    def scan(line):
        clock[0] += cost(len(line)) if line[:1] == "x" else 1e-7 * len(line)

    def timed(run):
        began = clock[0]
        run()
        reads[0] += 1
        return (clock[0] - began) * (slowed if reads[0] % 2 == 0 else 1.0)

    monkeypatch.setitem(globals(), "cpu_time", timed)
    monkeypatch.setitem(globals(), "LINE_SCANS", {"a clocked scan": scan})
    monkeypatch.setitem(LINE_SHAPES, "clocked", lambda n: "x" * n)
    grew, costly = line_reads("clocked", QUICK)
    assert (bool(grew), bool(costly)) == found, (grew, costly)


# What read_growth holds a scan to, timed by a clock (QUICK: its ceiling 1 s at 50,000 characters,
# a tenth of it at 5,000): a first read's work done once (0.1.79 RC2: `a decision's option` made
# a regex of the owner's words, 0.1 s traced for coverage on Python 3.12), as much work whatever
# the text's size (a line's reading capped: `$a api` words, 0.05 s traced at 5,000 and 0.1 at
# 50,000), or a first larger read slowed twice over, passes; a read that grows with the text's
# square, or a linear one over the ceiling, fails.
TIMED = [
    pytest.param(lambda n: 1e-7 * n, 0.15, 1.0, "", id="a first read's work done once"),
    pytest.param(lambda n: 0.12, 0.0, 1.0, "", id="as much work whatever its size"),
    pytest.param(lambda n: 1.2e-5 * n, 0.0, 2.0, "", id="a larger read slowed twice over"),
    pytest.param(lambda n: 2e-11 * n * n, 0.0, 1.0, "grew", id="the text's square"),
    pytest.param(lambda n: 4e-9 * n * n, 0.0, 1.0, "ceiling", id="the text's square, slow"),
    pytest.param(lambda n: 3e-5 * n, 0.0, 1.0, "ceiling", id="linear, over the ceiling"),
]


@pytest.mark.parametrize(("cost", "first", "slowed", "found"), TIMED)
def test_a_scans_reads_are_held_to_its_ceiling_by_their_least(
    cost, first, slowed, found, monkeypatch
):
    clock, done, reads = [0.0], [False], [0]

    def scan(text):
        clock[0] += cost(len(text)) + (0.0 if done[0] else first)
        done[0] = True

    def timed(run):
        began = clock[0]
        run()
        reads[0] += 1
        return (clock[0] - began) * (slowed if reads[0] == 2 else 1.0)

    monkeypatch.setitem(globals(), "cpu_time", timed)
    small, large = "x" * QUICK.small, "x" * QUICK.size
    try:
        most, least = read_growth(("a clocked scan",), scan, small, large, QUICK)
    except AssertionError:
        assert found == "ceiling", found
        return
    grew = most > QUICK.scan_floor and least > RATIO
    assert ("grew" if grew else "") == found, (most, least)


def test_plain_words_a_credential_scan_is_measured_by_are_each_read(monkeypatch):
    """0.1.79 (RC1's CI, the suite traced for coverage): `an open brace, then commas` took the
    credential scan 0.0679 s against plain words' 0.0094 s (LINE_COST 5), every time: since
    bd8fa02b a word given again is read once, and plain words of `ab` over and over were read once,
    their line split and little else, against the shape's path read at each of its commas. Plain
    words as long are each read, none given again, as before. Counted, whatever the machine."""
    counted = 0
    brace_forms = policy.brace_forms

    def writing(word, room):
        nonlocal counted
        counted += 1
        return brace_forms(word, room)

    monkeypatch.setattr(policy, "brace_forms", writing)
    line = PLAIN_READ["a file that keeps credentials"](QUICK.size)
    assert not LINE_SCANS["a file that keeps credentials"](line)
    assert counted >= len(line.split()) - 2, (counted, len(line.split()))


def test_a_run_of_functions_is_read_once_a_kind_of_its_parts(monkeypatch):
    """0.1.75 (RC3's speed note on 0.1.74): a run of functions defined took the floor 4.3 times
    what plain words took, 5.4 on CI's slow macOS (LINE_COST 5), each of its stretches read anew
    and each command's scripts asked anew. A stretch the line holds again is read once, as are a
    kind of command's scripts: counted, whatever the machine."""
    line = repeated("function f { ls; }; ", 50_000 - 1) + "f"
    counted = {"read": 0, "scripts": 0}
    words_read, words_scripts = policy.words_read, policy.words_scripts

    def reading(text):
        counted["read"] += 1
        return words_read(text)

    def scripts(words, places=False):
        counted["scripts"] += 1
        return words_scripts(words, places)

    monkeypatch.setattr(policy, "words_read", reading)
    monkeypatch.setattr(policy, "words_scripts", scripts)
    LINE_SCANS["the floor"](line)
    assert counted["read"] <= 8 and counted["scripts"] <= 8, counted


# What the floor's readers ask of each command of a line (its name, its assignments, what it
# runs past env or xargs, the code it defines, whether it changes which program runs).
COMMAND_READS = (
    "command_name", "assigned", "unwrapped", "defined_values", "programs_changed",
    "redirection_free",
)  # fmt: skip


def test_a_run_of_the_same_command_is_read_once_a_reader(monkeypatch):
    """0.1.76 (v0.1.75's CI, Long texts at full size): a PATH set again and again took the floor
    5.96 times what plain words took at 450,000 characters (LINE_COST 5), each of its 30,000
    commands read anew by each of the floor's readers. A command that repeats the one before it
    (its very words: a stretch the line repeats, read once) is read once a reader: counted,
    whatever the machine."""
    line = LINE_SHAPES["a PATH set again and again"](50_000)
    counted = dict.fromkeys(COMMAND_READS, 0)

    def counting(name, read):
        def reading(*given, **options):
            counted[name] += 1
            return read(*given, **options)

        return reading

    for name in COMMAND_READS:
        monkeypatch.setattr(policy, name, counting(name, getattr(policy, name)))
    LINE_SCANS["the floor"](line)
    assert all(count <= 32 for count in counted.values()), counted


def test_a_word_given_again_is_read_once(monkeypatch):
    """0.1.76: words of brace groups took the floor 3.2 times what plain words took at 450,000
    characters, each of `cat`'s 12,500 words looked up on disk (gh_copied) and the place each of
    its forms reaches read (credential_paths) anew. A word read already, with as much room left
    for its braces, is read once: counted, whatever the machine."""
    line = LINE_SHAPES["words of brace groups"](50_000)
    counted = {"tool_of": 0, "path_reached": 0}
    tool_of, path_reached = policy.tool_of, policy.path_reached

    def looking(place):
        counted["tool_of"] += 1
        return tool_of(place)

    def reaching(word, here):
        counted["path_reached"] += 1
        return path_reached(word, here)

    monkeypatch.setattr(policy, "tool_of", looking)
    monkeypatch.setattr(policy, "path_reached", reaching)
    LINE_SCANS["the floor"](line)
    assert counted["tool_of"] <= 8 and counted["path_reached"] <= 32, counted


def test_a_run_of_separators_or_blanks_is_read_at_once():
    """0.1.77 RC1's CI, full size: "a read-only checkout's writes" of `echo x` and a run of
    `;` grew 39 times between 20,000 and 200,000 characters. Past MOST_TOKENS separators a
    line is read whole by words_read, which went over a run of them, or of blanks, a
    character at a time; below, a stretch at a time, at once. Counted in lines of words_read
    run, whatever the machine."""
    counted = 0

    def tracing(frame, event, _):
        nonlocal counted
        if frame.f_code is not policy.words_read.__code__:
            return None
        counted += event == "line"
        return tracing

    before = sys.gettrace()
    sys.settrace(tracing)
    try:
        policy.words_read("echo x" + ";" * 5_000 + "\n" * 5_000 + " " * 5_000 + "y")
    finally:
        sys.settrace(before)
    assert counted < 200, counted


@pytest.mark.parametrize("unit", ["{a,b,c} ", ".g{i,}t ", "a{b,c} ", "build ", "~/a "])
def test_an_rms_words_are_read_for_the_home_folder_only_where_they_may_reach_it(unit, monkeypatch):
    """0.1.77 (QA's S-1 on 201f7d9f): an `rm` of 499,000 characters, from a folder below the
    home folder, held the loop up to 0.98 s, each of its words' forms read for where it reaches
    and the home folder's path made anew for each (Path.home()). A name there, or a folder in the
    home folder, can't be it: none is read, and the home folder's path is made once. Counted,
    whatever the machine."""
    counted = {"path_reached": 0, "home": 0}
    path_reached, home = policy.path_reached, Path.home

    def reaching(word, here):
        counted["path_reached"] += 1
        return path_reached(word, here)

    def homing():
        counted["home"] += 1
        return home()

    monkeypatch.setattr(policy, "path_reached", reaching)
    monkeypatch.setattr(Path, "home", staticmethod(homing))
    line = "rm -rf " + repeated(unit, 50_000)
    assert policy.home_deleted(line, "/private/var/empty/build") is None
    assert counted["path_reached"] <= 2 and counted["home"] <= 2, (unit, counted)


@pytest.mark.parametrize("unit", ["x/../{a,b} ", "../../../../a ", "a/../{.,..}/b "])
def test_an_rms_word_given_again_is_read_once(unit, monkeypatch):
    """0.1.79: an `rm` of words that may climb (`..`), from a folder below the home folder, had
    each of its words' forms read for where it reaches, and for a credential's file, anew:
    `x/../{a,b}` the slowest of the brace and path shapes at 499,000 characters. A word read
    already, with as much room left for its braces, is read once, as credential_paths reads
    one: ten times the words, no more read. Counted, whatever the machine."""
    counted = {"path_reached": 0, "brace_forms": 0}
    path_reached, brace_forms = policy.path_reached, policy.brace_forms

    def reaching(word, here):
        counted["path_reached"] += 1
        return path_reached(word, here)

    def writing(word, room):
        counted["brace_forms"] += 1
        return brace_forms(word, room)

    monkeypatch.setattr(policy, "path_reached", reaching)
    monkeypatch.setattr(policy, "brace_forms", writing)

    def reads(times: int) -> dict[str, int]:
        counted.update(dict.fromkeys(counted, 0))
        line = "rm -rf " + unit * times
        assert policy.home_deleted(line, "/private/var/empty/build/x") is None
        assert not policy.credential_files(line)
        return dict(counted)

    assert reads(5_000) == reads(500), unit


@pytest.mark.parametrize("shape", [pytest.param(s, marks=FULL_SIZE) for s in LINE_SHAPES])
def test_a_workers_command_line_at_200k_and_450k(shape):
    """At 20,000 and 200,000 characters, then 45,000 and 450,000 (a line may hold 500,000)."""
    for tier in (LINE_200K, LINE_450K):
        lines_read_in_time(shape, tier)


@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("CHIEFOFSTAFF_TEST_SLOW") != "1",
    reason="Makes a folder of 20,000: set CHIEFOFSTAFF_TEST_SLOW=1 (Long texts at full size).",
)
def test_a_line_of_finds_is_read_in_time_whatever_the_paths_folders_hold(tmp_path, monkeypatch):
    """0.1.73 RC5's CI (ubuntu, the newest SDK's job): a line of finds took the floor 5.5 times
    what plain words did. To tell a stub other names run (macOS's /usr/bin/git), each check
    looked through every folder of the PATH holding gh or git, all of its entries: a runner's
    /usr/bin holds both, among thousands. As QUICK, with gh and git first on the PATH in a
    folder of 20,000 more (links of one file; making them takes seconds, so with the full-size
    reads: test_floor_branches has the quick check of what changed)."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for tool in ("gh", "git"):
        (folder / tool).write_text(f"#!/bin/sh\n# a stand-in {tool}\nexit 0\n")
        (folder / tool).chmod(0o755)
    one = tmp_path / "tool"
    one.write_text("#!/bin/sh\nexit 0\n")
    for at in range(20_000):
        os.link(one, folder / f"tool{at}")
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ.get('PATH', '')}")
    lines_read_in_time("a line of finds", QUICK)


# RC2 QA, RC2-1: the message a Requests from me finding names (selfdm.places_in, its key and its
# link) was read in time that grew with the square of a run of Slack app paths with no p<ts>:
# 6 s at 200,000 characters, on the loop, for each of up to 30 items. Each form of a Slack link
# it reads, and that run, at 200,000 and 450,000 characters, read whole (a finding's own fields
# are cut at selfdm.MOST_LINK first).
LINK_SHAPES = {
    "Slack app paths, no ts": lambda n: repeated("/client/T1/C1234567/", n),
    "Slack app paths, segments": lambda n: repeated("/client/T1/C1234567/a/b/c/d/e/", n),
    "Slack app paths, almost a ts": lambda n: repeated("/client/T1/C1234567/p179700000000010/", n),
    "archive paths, no ts": lambda n: repeated("/archives/D0SELF12345/", n),
    "archive paths, almost a ts": lambda n: repeated("/archives/D0SELF12345/p179700000000010", n),
    "a channel id's run": lambda n: "/archives/D" + "A" * n,
    "thread paths": lambda n: repeated("/thread/D0SELF12345-", n),
    "slack:// links": lambda n: repeated("slack://channel?id=D0SELF12345&message=", n),
    "percent runs": lambda n: repeated("%25", n),
    "digits": lambda n: "1" * n,
    "ids and colons": lambda n: repeated("D0SELF12345:", n),
}


@pytest.mark.parametrize("shape", list(LINK_SHAPES))
def test_each_form_of_a_slack_link_reads_in_linear_time(shape):
    """Each form, read whole at 200,000 and 450,000 characters: well under a second each (RC2's
    took 6 and 31 s), and the larger in at most RATIO times the smaller's time per character."""
    took = {}
    for size in (200_000, 450_000):
        text = LINK_SHAPES[shape](size)
        took[size] = min(cpu_time(lambda text=text: selfdm.places_in(text)) for _ in range(2))
        assert took[size] < 1.0, (shape, size, round(took[size], 3))
    assert took[450_000] <= max(took[200_000], 0.01) * 2.25 * 3, (shape, took)


def test_a_whole_report_of_findings_reads_their_messages_at_once():
    """A report's findings (30 a call), each key and link at the most read (selfdm.MOST_LINK)
    in the slowest shapes: under 0.05 s for them all; past it, each is not read at all."""
    keys = [shape(selfdm.MOST_LINK)[: selfdm.MOST_LINK] for shape in LINK_SHAPES.values()]
    pairs = [(keys[n % len(keys)], keys[(n + 1) % len(keys)]) for n in range(30)]

    def read_all():
        for key, link in pairs:
            with contextlib.suppress(ValueError):
                selfdm.message_of(key, link)

    assert min(cpu_time(read_all) for _ in range(3)) < 0.05
    with pytest.raises(selfdm.LinkTooLongError):
        selfdm.message_of(keys[0] + "/", "")


async def test_a_report_of_long_keys_holds_the_loop_no_longer(tmp_path):
    """On the real path (report_found, a Requests from me watch): 30 findings whose key and link
    are RC2's run of app paths, at 200,000 characters each, start nothing and take the loop a
    moment, not seconds."""
    from test_watch_delegate import report, scanning

    harness, _, connector = await scanning(tmp_path)
    run = LINK_SHAPES["Slack app paths, no ts"](200_000)
    found = [{"key": run, "link": run, "source": "slack", "watch": 1,
              "text": f"chiefofstaff: research {n}"} for n in range(30)]  # fmt: skip
    began = time.process_time()
    await report(harness, connector, *found)
    assert time.process_time() - began < 1.0
    started = [
        m for m in harness.store.messages(harness.router_id) if (m["meta"] or {}).get("selfdm")
    ]
    assert not started, "each a finding as any other, none a request"
