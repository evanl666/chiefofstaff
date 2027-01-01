"""The next steps the owner usually gives a worker (followups.py): run the tests, open a PR,
address the review comments. Autopilot adds one to "go on" in its own fixed words, only where it
applies.

- **Learned only from plain orders** (`taught`): what the owner typed to workers in the page, a
  message counting only when it is read whole, every part of it a step, a courtesy, or a work order
  with nothing in it that waits, asks, denies or speaks of the owner. It is a closed grammar, not a
  list of conditions to look for: "Get my sign-off, then open a PR", "Open a PR, pending my review",
  若测试通过就提PR and whatever else it can't read teach nothing.
- **Never against what the task was told** (`ruled_out`): a goal, or a later message to its worker,
  that says no to a step, says when, or says the owner does it, rules that step out. For the tests
  the "no" must be about running them: "fix the test helper; don't touch the API" keeps them."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..ingress import PAGE
from .basis import says_no
from .risky import flat

# A step the owner usually gives: in this many of their messages to workers or more, of the
# latest READ, each no longer than PLAIN_LENGTH.
USUAL = 2
READ = 500
PLAIN_LENGTH = 400

# Each step in Autopilot's words, in the order given.
SAY = {
    "review": "address the review comments on its PR",
    "tests": "run the tests",
    "pr": "open a PR",
}

# As the owner orders each (flat: no case, simplified Chinese).
ORDERS = {
    "review": re.compile(
        r"(?:address|fix|handle|resolve|answer|reply to|respond to) (?:all |the |those |these )*"
        r"(?:pr |pull request |code )?(?:review(?:er)?(?:'?s)?|pr) (?:comments?|feedback|notes|"
        r"suggestions)\b"
        r"|(?:处理|回复|修改|解决|改)(?:一下|下)?\s*(?:pr\s*(?:上|里)?的?)?\s*(?:所有|全部)?(?:的)?\s*"
        r"(?:review|评审|审查)\s*(?:的)?(?:意见|评论|反馈|comments?)?"
    ),
    "tests": re.compile(
        r"(?:re-?)?run (?:all |the |your |full |whole |unit )*(?:tests?|test suite)\b"
        r"|(?:跑|运行|执行)(?:一下|一遍|下|个|遍)?\s*(?:全部|所有|整个|单元|完整)?(?:的)?\s*"
        r"(?:测试|单测|tests?(?![a-z]))"
        r"|(?:把)?(?:全部|所有|单元)?(?:测试|单测)(?:跑|运行)(?:一下|一遍|下|了)?"
    ),
    "pr": re.compile(
        r"(?:open|create|make|raise|file|submit|put up|send) (?:a |an |the |your )?"
        r"(?:pr|pull request)\b"
        r"|(?:提|开|发|建|创建|提交)(?:一个|个|一下|下)?\s*(?:pr|pull request)(?![a-z])"
    ),
}
# What may stand around a step and changes nothing: courtesies, what joins, where, thanks.
AROUND = re.compile(
    r"(?:okay|ok|(?:great|good|nice)(?: (?:job|work|stuff|one))?|perfect|awesome|"
    r"cool|excellent|thank you|thanks|thx|looks good(?: to me)?|looks great|lgtm|yes|yep|yeah|"
    r"sure|alright|right|please|pls|and then|and|then|also|next|now|again|too|as well|"
    r"go ahead(?: and)?|can you|could you|would you|will you|you can|let's|just|hi|hey|so|"
    r"for (?:this|it|that|these|me|the fix|the change|your changes?|your branch)|"
    r"(?:to|against|into) (?:main|master|develop)|with (?:this|it|that|the fix|your changes?)|"
    r"in your (?:checkout|worktree|folder|branch)|on your branch|"
    r"(?:tell|show|give|send) me the (?:results?|output|outcome|link)|"
    r"report(?: back)?(?: the results?)?|in (?:one|a) (?:line|sentence)|&|\+)(?![\w'])"
    r"|(?:好的|好|可以|不错|很好|挺好|请|麻烦你?|辛苦了?|帮我|帮忙|那就|那|然后|接着|先|再|现在|继续|"
    r"没问题|谢谢|直接|就|并且|并|和|吧|一下|了|哈|啊|哦|你|也|、)"
    r"|[\s,:()\-\u2013\u2014~\U0001f300-\U0001faff\u2600-\u27bf\ufe0f]"
)
# A work order: its first word, and what must be nowhere in it: a condition, what comes first, a
# doubt, the owner or their word. (A "no" is read too: basis.says_no.)
WORK = re.compile(
    r"(?:fix|add|update|write|rename|refactor|implement|change|move|commit|push|use|"
    r"document|clean up|format|lint|rebase|squash|bump|build|finish|convert|replace|remove|"
    r"simplify|split|extract|improve|handle|cover)(?![\w'-])"
    r"|(?:修复|修改|修|改|添加|加|补|写|更新|重构|实现|优化|整理|提交|推|把|去掉|换成)"
)
GATES = re.compile(
    r"\b(?:if|iff|when|whenever|unless|until|till|before|after|once|only|first|wait\w*|hold|"
    r"pending|subject|assum\w*|provided|providing|depend\w*|otherwise|but|except|case|event|"
    r"long as|soon as|maybe|perhaps|might|may|should|could|would|i|i'm|i'll|i've|i'd|me|my|mine|"
    r"we|us|our|approv\w*|sign\w*|okay|ok|ok'?d|green|confirm\w*|agree\w*|permission|ask\w*|"
    r"check\w*|review\w*|ready|happy|later|tomorrow|tonight|monday|friday|weekend|go-ahead|"
    r"following|upon|given|says?|said|whether)\b"
    r"|如果|若|倘|假设|假如|要是|万一|除非|等|时候|的时|之后|以后|之前|以前|后|前|先|才|只|仅|我|咱|"
    r"批准|同意|审|确认|点头|一声|通过|过了|问|明天|今晚|稍后|晚点|可能|也许|应该|是否|能否"
)
# Where a sentence ends, and where a work order does.
SENTENCE = re.compile("[;!?\n\u3002]|[.](?=\\s|$)")
WORK_END = re.compile(r",|\band\b|\bthen\b|\u3001|然后|接着|并|再")


def taught(text: str) -> list[str]:
    """The steps a message of the owner's orders plainly ([] when any part of it is more than a
    step, a courtesy or a plain work order)."""
    if len(text) > 4 * PLAIN_LENGTH:
        return []  # (Not read at all: its spaces are made one in reading it.)
    said = flat(text)
    if not said.strip() or len(said) > PLAIN_LENGTH:
        return []
    found: list[str] = []
    for sentence in SENTENCE.split(said):
        at = 0
        while at < len(sentence):
            if step := next((kind for kind, order in ORDERS.items()
                             if order.match(sentence, at)), None):  # fmt: skip
                match = ORDERS[step].match(sentence, at)
                found.append(step)
            elif not (match := AROUND.match(sentence, at)):
                if not WORK.match(sentence, at):
                    return []
                end = WORK_END.search(sentence, at + 1)
                order = sentence[at : end.start() if end else len(sentence)]
                if GATES.search(order) or says_no(order):
                    return []
                at += len(order)
                continue
            at = match.end() if match else len(sentence)
    return list(dict.fromkeys(found))


def owner_steps(store: Any) -> dict[str, dict]:
    """The next steps the owner usually gives, by kind: in USUAL of their latest READ messages
    to workers or more, typed in the page (not an Autopilot command), each ordering it plainly
    (taught). Each with how often, and their latest such message (its id, quoted)."""
    rows = store.all(
        "SELECT m.id, m.text FROM messages m JOIN sessions s ON s.id=m.session_id WHERE "
        "m.kind='owner' AND s.role='worker' AND json_extract(m.meta, '$.ingress')=? AND "
        "json_extract(m.meta, '$.autopilot_command') IS NULL ORDER BY m.id DESC LIMIT ?",
        (PAGE, READ),
    )
    found: dict[str, dict] = {}
    for row in rows:
        text = " ".join(str(row["text"] or "").split())
        for kind in taught(str(row["text"] or "")):
            step = found.setdefault(kind, {"count": 0, "id": row["id"], "quote": text[:300]})
            step["count"] += 1
    return {kind: found[kind] for kind in SAY if found.get(kind, {}).get("count", 0) >= USUAL}


# What the task was told about a step.
ABOUT_PR = re.compile(r"(?<![a-z0-9])prs?(?![a-z0-9])|pull requests?|合并请求")
ABOUT_REVIEW = re.compile(r"(?<![a-z])review|评审|审查")
# Kept on this computer: no PR of it.
KEPT_HOME = re.compile(r"\bpush\w*|\bgithub\b|\bremote\b|\bupstream\b|推送|推到|推上去|远端|远程")
LOCAL_ONLY = re.compile(
    r"\b(?:only|just) commit\b|\bcommit(?:s|ted)? (?:it |them )?(?:only|locally)\b|\blocal(?:ly)? "
    r"only\b|\bkeep (?:it|this|them|everything|the (?:changes?|work|branch)) local\b"
    r"|(?:只|仅)(?:需要?|要)?(?:提交|commit|在本地)|本地(?:就行|即可|就好)"
)
THEIRS = re.compile(
    r"\b(?:i'll|i will|i'm going to|i am going to|i can|let me|to me|myself|by me|mine)\b"
    r"|我来|我自己|我会|我去|留给我|由我|交给我|我提|我开"
)
CLAUSE = re.compile("[,;!?\n\u3002]|[.:](?=\\s|$)|\\bbut\\b|但是?|不过")
RUN = r"(?:re-?)?(?:run(?:ning)?|execut(?:e|ing))"
NO_RUN = re.compile(
    rf"\b(?:don't|do not|never|not|no need to|needn't|without|avoid|"
    rf"stop|can't|cannot|shouldn't|mustn't|refrain from)\s+(?:(?!skip|forget)\w+\s+){{0,2}}?{RUN}\b"
)
# "the tests that don't run on Windows": what is, not what to do.
WHAT_IS = frozenset(["that", "which", "who", "it", "they", "test", "tests", "suite", "still",
                     "sometimes", "often", "cases", "checks", "ones", "currently"])  # fmt: skip
NO_TESTS = re.compile(
    r"(?<!don't )(?<!not )(?<!never )\b(?:no|without|skip(?:ping)?|omit)\s+(?:the |any |all |unit |"
    r"integration |e2e |running |full ){0,3}(?:tests?|test suite|testing)\b"
    r"(?!\s+(?:changes?|fail\w*|files?|edits?|should|may|can|break\w*|regress\w*|coverage|names?))"
    r"|\btest(?:s|ing)?\s+(?:(?:are|is|should|must|need|do)\s+not|aren't|isn't|shouldn't|mustn't|"
    r"needn't)\s+(?:to\s+)?(?:be\s+)?(?:needed|necessary|required|run|wanted|executed)\b"
    r"|(?:不要|别|不用|不必|无需|不需要|没必要|勿|禁止|不许|先不|不)(?:再|去|先|用|要)?(?:跑|运行|执行|做)"
    r"(?:一下|任何|单元|全部|所有|完整|的)*(?:测试|单测|tests?|代码|命令|脚本|东西)"
    r"|(?:不要|别|不用|不必|无需|不需要|没必要|跳过|省略)(?:任何|单元|全部|所有|完整|的)*(?:测试|单测)"
    r"(?!文件|用例|代码|数据|名)"
    r"|(?:测试|单测)(?:就|都|也)?(?:不用|不要|别|不必|先别|先不|不)(?:再)?(?:跑|运行|做|执行)?(?![过通])"
)
TESTS = re.compile(r"\btest(?:s|ing)?\b|\btest suite\b|测试|单测")
RUNS = re.compile(rf"\b{RUN}\b|跑|运行|执行")
ANYTHING = re.compile(rf"{RUN}\s+(?:anything|(?:any|it|them|code|commands?|scripts?|this)\b)")


def ruled_out(kind: str, told: Iterable[str]) -> bool:
    """Whether what the task was told (its title, goal, later messages, the owner's habits)
    says no to a step, says when it comes, or that the owner does it."""
    return any(rules_out(kind, flat(text)) for text in told if text)


def rules_out(kind: str, said: str) -> bool:
    if kind == "tests":
        return any(no_tests(clause) for clause in CLAUSE.split(said))
    about = ABOUT_PR if kind == "pr" else ABOUT_REVIEW
    for sentence in SENTENCE.split(said):
        if kind == "pr" and (
            LOCAL_ONLY.search(sentence) or (KEPT_HOME.search(sentence) and says_no(sentence))
        ):
            return True
        if about.search(sentence) and (
            says_no(sentence) or THEIRS.search(sentence) or gated(kind, sentence)
        ):
            return True
    return False


def gated(kind: str, sentence: str) -> bool:
    """A sentence about a step that says when it comes (GATES), its own words set apart."""
    return bool(GATES.search(ORDERS[kind].sub(" ", sentence)))


def no_tests(clause: str) -> bool:
    """A clause that says not to run the tests (or anything), when to, or that the owner does."""
    if NO_TESTS.search(clause):
        return True
    named = bool(TESTS.search(clause))
    if named or ANYTHING.search(clause):
        for found in NO_RUN.finditer(clause):
            before = clause[max(0, found.start() - 20) : found.start()].split()
            if not before or before[-1] not in WHAT_IS:
                return True
    if not named or not (runs := RUNS.search(clause)) or not TESTS.search(clause, runs.end()):
        return False
    return bool(THEIRS.search(clause)) or gated("tests", clause)
