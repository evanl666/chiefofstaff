"""Thread keys name a conversation that sessions can follow.

slack:<channel>:<thread_ts>   a Slack thread (a top-level message is the root of its own thread)
slack:<D…>                    a Slack DM conversation
github:<owner/repo>#<number>  a pull request
"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit

SLACK_THREAD = re.compile(r"slack:([CDG][A-Z0-9]{2,}):(\d{10}\.\d{6})")
SLACK_CONVERSATION = re.compile(r"slack:(D[A-Z0-9]{2,})")
GITHUB_PR = re.compile(r"github:([a-z0-9_.-]+/[a-z0-9_.-]+)#(\d+)")
PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)")
# A link in a report: up to whitespace, brackets, quotes, markup or punctuation (Western or CJK),
# as the page reads them (static/text.js URL_CHARS).
LINK = re.compile(
    "https?://[^\\s<>\\[\\]{}`'\"*|\uff0c\u3002\u3001\uff1b\uff1a\uff01\uff1f\uff08\uff09\u300c\u300d\u300e\u300f\u3010\u3011\u201c\u201d\u2018\u2019\u300a\u300b\u3008\u3009\u2026]+"
)
# What a link's end may hold that is the sentence's: a mark or its entity, one after another.
LINK_MARKS = frozenset(".,;:!?'\"]")
FENCE = re.compile(r"```[\s\S]*?(?:```|$)")


CODE_SPAN = re.compile(r"`[^`\n]*`")
# A link cut short for display ("https://docs.google.com/…"): no link at all.
CUT = re.compile("(?:\u2026|\\.\\.\\.)")


def links(text: str) -> list[str]:
    """The links a text gives (not those in its code, nor ones cut short with "…"), each once,
    in order."""
    found, seen = [], set()
    plain = CODE_SPAN.sub(" ", FENCE.sub(" ", text or ""))
    for match in LINK.finditer(plain):
        if CUT.match(plain, match.end()) or match.group(0).endswith("..."):
            continue  # Cut short ("…" or "..."): not the whole address.
        url = link_end(match.group(0).replace("&amp;", "&"))
        if (re.match(r"https?://[^/\s]+\.[^/\s]", url) or jira_issue(url)) and url not in seen:
            seen.add(url)
            found.append(url)
    return found


def link_end(url: str) -> str:
    """A link without what ends the sentence after it: its marks and their entities ("&quot;"),
    and a ")" while the link has more of them than "(" (wiki/Foo_(bar) keeps its own). Read
    once, from its end: it took a mark off and read the link whole again, two minutes for a link
    before 200,000 ")", for each state of the page (0.1.72 RC2 QA, R2-1)."""
    end = len(url)
    opened, closed = url.count("("), url.count(")")
    while end:
        if url.endswith("&quot;", 0, end):
            end -= 6
        elif url.endswith("&#39;", 0, end):
            end -= 5
        elif url[end - 1] in LINK_MARKS:
            end -= 1
        elif url[end - 1] == ")" and closed > opened:
            closed -= 1
            end -= 1
        else:
            break
    return url[:end]


# [the plan](https://…): what the report calls a link. (Its address up to a "[", as a link's
# is (LINK): from each "[" of thousands, it read the line to its end again, RC2 QA.)
NAMED_LINK = re.compile(r"\[([^\]\n]{1,120})\]\((https?://[^\s)\[]+)\)")
# A line saying it made what it links: created, wrote, opened, published, started… Whole
# words ("product spec" is not "produced"), and not someone else's ("the doc you shared").
MADE = re.compile(
    r"(?<!\byou )(?<!\bthey )(?<!\bhe )(?<!\bshe )\b(?:creat(?:e|ed|es|ing)|wrote|written|"
    r"made|opened|published|started|launched|drafted|added|uploaded|generated|produced|"
    r"delivered|built|kicked off|submitted|posted|filed|set up)\b|"
    "\u521b\u5efa|\u65b0\u5efa|\u5199\u4e86|\u5199\u597d|\u4ea7\u51fa|\u751f\u6210|"
    "\u542f\u52a8|\u53d1\u5e03|\u63d0\u4ea4|\u8d77\u8349",
    re.IGNORECASE,
)
# Words that only point at a link ("[here](…)"): not its name.
GENERIC_NAME = re.compile(
    r"^(?:here|link|this link|the link|this|this doc|the doc|doc|document|click here|source|url|"
    r"page|this page|"
    "\u8fd9\u91cc|\u94fe\u63a5|\u6b64\u5904|\u6587\u6863|\u8fd9\u4e2a)[.:!]?$",
    re.IGNORECASE,
)


def named_links(text: str) -> dict[str, str]:
    """The text a report gives its links ([text](url)), by link; not words that only point at
    it ("here")."""
    plain = CODE_SPAN.sub(" ", FENCE.sub(" ", text or ""))
    found = {}
    for name, url in NAMED_LINK.findall(plain):
        words = " ".join(name.split())
        if not GENERIC_NAME.match(words):
            found[url] = words
    return found


def made_links(text: str) -> list[str]:
    """Links a report says it made: on a line that says so ("Created [the plan](…)", "the run:
    …" after "Started a run"). Not those it only mentions or was given."""
    found: dict[str, None] = {}  # (In order, each once.)
    for line in FENCE.sub(" ", text or "").splitlines():
        if MADE.search(CODE_SPAN.sub(" ", NAMED_LINK.sub(r"\1", line))):
            found.update(dict.fromkeys(links(line)))
    return list(found)


# Also as a JSON answer escapes it ("\/archives\/C0DEPLOYS\/p…").
PERMALINK = re.compile(
    r"\\?/archives\\?/([A-Z0-9]+)\\?/p(\d{10})(\d{6})(?:\?thread_ts=(\d{10}\.\d{6}))?"
)


GOOGLE_DOC = re.compile(r"^https://docs\.google\.com/.*?/d/(?:e/)?([\w-]{6,})")
SHARING = re.compile(
    r"^(usp|utm_\w+|ref|ref_src|fbclid|gclid|si|authuser|ouid|rtpof|sd)$", re.IGNORECASE
)
JIRA_PATH = re.compile(r"((?:/[\w-]+)*)/browse/([A-Z][A-Z0-9_]*-[1-9][0-9]*)/?$", re.ASCII)
NOT_JIRA = (
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "docs.google.com",
    "slack.com",
    "notion.so",
    "notion.site",
    "quip.com",
)
TICKET_REFERENCE = re.compile(
    r"(?:^|[.;]\s+)(?:see also\b|for (?:background|reference|example)\b|"
    r"(?:references?|examples?|logs?|background|unrelated)\s*:)",
    re.IGNORECASE,
)


def jira_issue(url: str) -> str:
    """Canonical Jira issue link, not a search, board, wiki page, nested log or quoted URL.
    Self-hosted Jira can run at the host root or under a context path (e.g. /tools/jira)."""
    if "/browse/" not in url:
        return ""
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return ""
    if (
        parts.scheme not in {"https", "http"}
        or not re.fullmatch(r"[a-z0-9._:-]+", host, re.ASCII)
        or parts.username is not None
        or "\\" in url
        or not (path := JIRA_PATH.fullmatch(parts.path))
    ):
        return ""
    if any(host == site or host.endswith("." + site) for site in NOT_JIRA):
        return ""
    if "atlassian.net" in host and (not host.endswith(".atlassian.net") or path[1]):
        return ""  # Cloud issues are at the tenant's root, not in a wiki or a lookalike host.
    context = path[1].lower().split("/")
    if (
        host.startswith("confluence")
        or (host.split(".")[0] in {"log", "logs"} and not host.endswith(".atlassian.net"))
        or any(part in {"wiki", "confluence", "logs", "log"} for part in context)
    ):
        return ""
    if path[1] and not (
        "jira" in context or host.split(".")[0] in {"jira", "issues", "tickets", "tracker", "bugs"}
    ):
        return ""  # A browse route nested under some other application.
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"


def assigned_tickets(text: str) -> dict[str, str]:
    """Issue links in the task's instructions (not quoted examples, code or reference lists)."""
    found = {}
    if "/browse/" not in text:
        return found
    references = False
    for raw in CODE_SPAN.sub(" ", FENCE.sub(" ", text)).splitlines():
        line = raw.strip()
        if not line:
            references = False
            continue
        if references or line.startswith(">"):
            continue
        if ref := TICKET_REFERENCE.search(line):
            references = not line[ref.end() :].strip(" :")
            line = line[: ref.start()]
        names = named_links(line)
        for url in links(line):
            if issue := jira_issue(url):
                found[issue] = names.get(url) or found.get(issue, "")
    return found


def link_key(url: str) -> str:
    """One key for one thing linked in different ways (as the UI's linkKey): a Google document
    by its id; else the address without what only says how it was shared ("?usp=sharing") or a
    place in the page ("#L10"). What tells runs apart stays ("?dag_id=a", "#job/2/run/3")."""
    if match := GOOGLE_DOC.match(url):
        return f"gdoc:{match.group(1)}"
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = sorted(
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if not SHARING.match(name)
    )
    host = (parts.hostname or "").removeprefix("www.")
    route = f"#{parts.fragment}" if "/" in parts.fragment else ""
    search = f"?{urlencode(query)}" if query else ""
    return f"{host}{parts.path.rstrip('/')}{search}{route}"


def normalize(key: str) -> str:
    key = key.strip()
    if key.startswith("github:"):
        key = key.lower()
    if any(p.fullmatch(key) for p in (SLACK_THREAD, SLACK_CONVERSATION, GITHUB_PR)):
        return key
    raise ValueError(
        f"Unknown thread key {key!r}. Use slack:<channel_id>:<thread_ts> for a Slack thread, "
        "slack:<D…> for a DM conversation, or github:<owner/repo>#<number> for a PR."
    )


# The owner's DM with themself, by the name it is known by (Slack lists only them in it).
SELF_DM = "your notes to yourself"


def dm_with(name: str) -> str:
    """A DM by its name: "DM with Bob"; a name that already says DM ("DM with Bob") as it is,
    and the owner's own DM as their notes to themself."""
    if name == SELF_DM or re.search(r"\bDM\b|direct", name, re.IGNORECASE):
        return name
    return f"DM with {name.lstrip('@')}"


def your_dm(name: str) -> str:
    """A DM of the owner's by its name: "your DM with Bob", "your notes to yourself"."""
    return name if name == SELF_DM else f"your {dm_with(name)}"


def label(key: str, names: dict[str, str] | None = None) -> str:
    """A thread as the owner reads it; Slack conversations by name when known (`names`)."""
    names = names or {}
    if match := SLACK_THREAD.fullmatch(key):
        channel = match.group(1)
        if name := names.get(channel):
            where = dm_with(name) if channel.startswith("D") else f"#{name.lstrip('#')}"
            return f"Slack thread in {where}"
        return f"Slack thread in {channel}"
    if match := SLACK_CONVERSATION.fullmatch(key):
        if (name := names.get(match.group(1))) == SELF_DM:
            return f"your Slack {SELF_DM.removeprefix('your ')}"
        if name:
            return f"Slack {dm_with(name)}"
        return f"Slack DM {match.group(1)}"
    if match := GITHUB_PR.fullmatch(key):
        return f"{match.group(1)}#{match.group(2)}"
    return key


def pull_requests(text: str) -> list[str]:
    return list(dict.fromkeys(f"github:{repo.lower()}#{n}" for repo, n in PR_URL.findall(text)))


def slack_messages(text: str) -> dict[str, list[str]]:
    """ts -> the thread keys it belongs to, for every Slack permalink in a tool result."""
    found: dict[str, list[str]] = {}
    for channel, seconds, micros, root in PERMALINK.findall(text):
        stamp = f"{seconds}.{micros}"
        keys = [f"slack:{channel}:{root or stamp}"]
        if channel.startswith("D"):
            keys.append(f"slack:{channel}")
        found[stamp] = keys
    return found


# The first line of a Slack event (SlackSource.poll_once): the ts of each new message in it.
NEW_TS = re.compile(r"\(new ts: ([\d., ]+)\)")
SLACK_EVENT = re.compile(r'<message from="slack" type="event"[^>]*>\n(.*?)\n</message>', re.DOTALL)
# The messages the owner handed over with their delegate emoji (SlackSource.poll_delegated).
SLACK_DELEGATED = re.compile(
    r'<message from="slack" type="delegated"[^>]*>\n(.*?)\n</message>', re.DOTALL
)


def slack_asked(prompt: str, delegated: bool = False) -> list[dict]:
    """The new Slack messages of the Slack events in what the Router received, in order: each
    one's channel, ts, thread ("" for none) and quoted text. Each by its own permalink line, not
    one written in a message's text (quoted there with "> "): one whose ts is linked to two
    places (Slack's earlier format did not quote it) is left out. `delegated`: those the owner
    handed over instead."""
    found: dict[str, dict] = {}
    unsure: set[str] = set()
    for body in (SLACK_DELEGATED if delegated else SLACK_EVENT).findall(prompt):
        first = NEW_TS.search(body.split("\n", 1)[0])
        stamps = {stamp.strip() for stamp in first.group(1).split(",")} if first else set()
        current: dict | None = None
        for line in body.splitlines()[1:]:
            if line.startswith(">"):
                if current is not None:
                    current["text"] += line[1:].strip() + "\n"
                continue
            for channel, seconds, micros, root in PERMALINK.findall(line):
                stamp = f"{seconds}.{micros}"
                if stamp not in stamps:
                    continue
                place = {"channel": channel, "ts": stamp, "root": root or "", "text": ""}
                if stamp in found and found[stamp]["channel"] != channel:
                    unsure.add(stamp)
                current = found.setdefault(stamp, place)
    return [place for stamp, place in found.items() if stamp not in unsure]


def slack_entries(text: str, stamps: set[str]) -> str:
    """Only the entries of a Slack search result whose permalink is one of these messages
    ("1712345700.000400"): each entry ends with its permalink line."""
    entries: list[list[str]] = [[]]
    for line in text.splitlines():
        entries[-1].append(line)
        if PERMALINK.search(line):
            entries.append([])
    kept = []
    for entry in entries:
        found = {
            f"{seconds}.{micros}" for _, seconds, micros, _ in PERMALINK.findall("\n".join(entry))
        }
        if found & stamps:
            kept.append("\n".join(entry).strip())
    return "\n".join(kept)


def slack_follow_key(channel: str, thread_ts: str, sent: str) -> str | None:
    """What to follow after replying: the thread, the DM, or the thread under the reply."""
    links = slack_messages(sent)
    stamp, keys = next(iter(links.items()), ("", []))
    channel = keys[0].split(":")[1] if keys else channel
    if thread_ts:
        return f"slack:{channel}:{thread_ts}"
    if channel.startswith("D"):
        return f"slack:{channel}"
    return f"slack:{channel}:{stamp}" if stamp else None
