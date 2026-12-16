"""Requests from me (0.1.74, the owner's request): a watch that hands the owner's own requests,
written in their Slack self-DM and read through another connector (no Slack token here), to the
Router as theirs. The owner trusts the watch: each item it hands over that starts with the prefix
starts as their request, with no check of the connector's tools and no click (a message that
fools the watch can start work; risky steps still ask them)."""

import json
import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from conftest import Harness, call_tool, settle

from chiefofstaff import connector as connector_module
from chiefofstaff import runtime as runtime_module
from chiefofstaff.models import Settings, Watch

SELF = "D0SELF12345"
WHAT = "Requests I write to Chief of Staff in my Slack self-DM"


def requests_watch(**fields) -> Watch:
    return Watch(what=WHAT, template="requests", **fields)


def stamp(offset: float = 0.0) -> str:
    return f"{time.time() + offset:.6f}"


def link(channel: str, ts: str) -> str:
    return f"https://acme.slack.com/archives/{channel}/p{ts.replace('.', '')}"


def item(text: str, ts: str, channel: str = SELF, **extra) -> dict:
    return {"key": link(channel, ts), "source": "slack", "sender": "Evan", "text": text,
            "link": link(channel, ts), "watch": 1, **extra}  # fmt: skip


async def scanning(tmp_path, harness=None, **settings):
    harness = harness or Harness(
        tmp_path / "data", Settings(watches=[requests_watch()], **settings)
    )
    runtime = await harness.connect()
    await runtime.connector.scan()
    await settle(runtime)
    return harness, runtime, (runtime.connector.session() or {})["id"]


async def flush(harness):
    """The Router's turns end: what waited for it (it was at work on the first) reaches it."""
    for _ in range(4):
        harness.session(harness.router_id).emit("session.idle")
        await settle(harness.runtime)


async def report(harness, connector_id, *items):
    runtime = harness.runtime
    result = await call_tool(runtime, "report_found", connector_id, items=list(items))
    await settle(runtime)
    await flush(harness)
    return result.text_result_for_llm


def router_sent(harness) -> list[str]:
    return harness.session(harness.router_id).sent


def envelopes(harness, kind: str) -> list[str]:
    """The watch's messages of this type the Router got (several may come in one turn)."""
    pattern = re.compile(rf'<message from="watch" type="{kind}"[^>]*>\n.*?\n</message>', re.DOTALL)
    return [found for sent in router_sent(harness) for found in pattern.findall(sent)]


def delegated(harness) -> list[str]:
    return envelopes(harness, "delegated")


def notices(harness) -> list[dict]:
    return [m for m in harness.store.messages(harness.router_id) if m["kind"] == "notice"]


def requests_of(harness) -> list[str]:
    return [sent.rsplit("Request:\n", 1)[1].split("\n")[0] for sent in delegated(harness)]


def receipts(harness) -> list[dict]:
    return [
        message
        for message in harness.store.messages(harness.router_id)
        if message["kind"] == "inbound" and (message.get("meta") or {}).get("selfdm")
    ]


async def test_a_request_the_watch_hands_over_starts_as_the_owners(tmp_path):
    """Acceptance 1 and 4: `chiefofstaff: research X` handed over by the watch reaches the Router
    as the owner's delegated request within the scan, its prefix off, with no Slack token here,
    no check of the connector's tools and no click; Home has its receipt."""
    harness, runtime, connector = await scanning(tmp_path)
    assert not runtime.slack.configured(), "no native Slack here"
    sent = harness.session(connector).sent[-1]
    assert "“chiefofstaff:”" in sent and 'from="me"' in sent, "the scan says what to look for"
    ts = stamp(1)
    said = await report(harness, connector, item("chiefofstaff: research X", ts))
    assert "1 request" in said, said
    [router] = delegated(harness)
    assert "Request:\nresearch X" in router, router
    assert "chiefofstaff:" not in router.split("Request:", 1)[1], "its prefix is off"
    assert "Source: Slack self-DM via Requests from me" in router
    assert link(SELF, ts) in router
    [receipt] = receipts(harness)
    assert receipt["text"] == "From you (Slack self-DM, via your watch): research X"
    meta = receipt["meta"]
    assert meta["delegated"] is True and meta["source"] == "watch"
    assert meta["selfdm"] == {"request": "research X", "link": link(SELF, ts), "ts": ts,
                              "channel": SELF, "watch": "Requests from me"}  # fmt: skip
    assert harness.store.one("SELECT id FROM triggers WHERE key=?", (f"selfdm:{SELF}:{ts}",))


async def test_without_the_prefix_it_is_no_request(tmp_path):
    """The prefix on the item's words is the one check: an item without it goes on as any watch
    finding (untrusted), never as the owner's request."""
    harness, _, connector = await scanning(tmp_path)
    await report(harness, connector, item("research X, please", stamp(1)),
                 item("please chiefofstaff: research Y", stamp(2)))  # fmt: skip
    assert not delegated(harness) and not receipts(harness)
    events = envelopes(harness, "event")
    assert len(events) == 2 and all('trust="untrusted"' in sent for sent in events)


async def test_the_same_link_twice_starts_one_task(tmp_path):
    """A request is known by its link: handed over again (in the same report, a later one, or
    with its thread's query on its link), it starts nothing more, whatever its words say."""
    harness, _, connector = await scanning(tmp_path)
    ts = stamp(1)
    await report(harness, connector, item("chiefofstaff: research X", ts),
                 item("chiefofstaff: research X", ts))  # fmt: skip
    threaded = item("chiefofstaff: research X again", ts)
    threaded["link"] += f"?thread_ts={ts}&cid={SELF}"
    said = await report(harness, connector, threaded)
    assert requests_of(harness) == ["research X"]
    assert "request" not in said, said


async def test_the_same_words_within_ten_minutes_start_one_task(tmp_path):
    """Acceptance 3: the same words again within SENT_AGAIN_SECONDS (another message, any case
    and spacing) are the same request; after that window they are a request of their own."""
    harness, _, connector = await scanning(tmp_path)
    first, second, third = stamp(1), stamp(2), stamp(3)
    await report(harness, connector, item("chiefofstaff: research X", first),
                 item("Chiefofstaff:   research   x", second))  # fmt: skip
    assert len(delegated(harness)) == 1
    harness.store.execute(
        "UPDATE triggers SET created_at=? WHERE key LIKE 'selfdm%'",
        ("2000-01-01T00:00:00+00:00",),
    )
    await report(harness, connector, item("chiefofstaff: research X", third))
    assert len(delegated(harness)) == 2


def past_window(harness):
    """The 10-minute same-words window over: what was started holds only by its message."""
    harness.store.execute(
        "UPDATE triggers SET created_at=? WHERE key LIKE 'selfdm%'", ("2000-01-01T00:00:00+00:00",)
    )


def lines(harness, start: str) -> list[str]:
    return [n["text"] for n in notices(harness) if n["text"].startswith(start)]


# QA RC1-1: the forms the same self-DM message may come back in, as its link (its key the same,
# else its permalink).
LATER = {
    "a thread query": lambda ts: link(SELF, ts) + f"?thread_ts={ts}&cid={SELF}",
    "an enterprise host": lambda ts: link(SELF, ts).replace("acme.slack", "acme.enterprise.slack"),
    "Slack's app URL": lambda ts: (
        f"https://app.slack.com/client/T0ACME1234/{SELF}/thread/{SELF}-{ts}"
    ),
    "Glean's URL": lambda ts: f"https://app.glean.com/chat?q=slack%20{ts.replace('.', '')}",
    "no link": lambda ts: "",
    "a lower-case channel": lambda ts: link(SELF.lower(), ts),
}


@pytest.mark.parametrize("form", list(LATER))
async def test_the_same_message_in_another_form_later_starts_nothing_more(tmp_path, form):
    """QA RC1-1: a request is its message (its channel and ts, from its key or link, in any form
    Slack writes one): handed over again past the 10-minute window, in another form, it starts
    nothing more."""
    harness, _, connector = await scanning(tmp_path)
    ts = stamp(1)
    await report(harness, connector, item("chiefofstaff: research X", ts))
    past_window(harness)
    again = item("chiefofstaff: research X", ts)
    again["link"] = LATER[form](ts)
    again["key"] = again["link"] or link(SELF, ts)
    await report(harness, connector, again)
    assert requests_of(harness) == ["research X"]


@pytest.mark.parametrize(
    "form", ["no link", "Glean's URL", "the permalink only as its key", "a permalink"]
)
async def test_a_month_old_message_never_starts(tmp_path, form):
    """QA RC1-1, the watermark: a message from before the watch took requests is none, whatever
    form it comes in; one whose message can't be told (no ts) never starts at all."""
    harness, _, connector = await scanning(tmp_path)
    old = stamp(-30 * 86400)
    when = datetime.fromtimestamp(float(old), UTC).isoformat()
    found = item("chiefofstaff: an old request, a month ago", old, when=when)
    if form == "no link":
        found["link"], found["key"] = "", "selfdm-message-1"
    elif form == "Glean's URL":
        found["link"] = found["key"] = "https://app.glean.com/chat?q=slack%20old"
    elif form == "the permalink only as its key":
        found["link"] = ""
    await report(harness, connector, found)
    assert not delegated(harness) and envelopes(harness, "event"), "a finding as any other"


async def test_its_when_is_a_second_check_on_the_watermark(tmp_path):
    """A message whose ts is new but whose `when` says it is from before the watch took requests
    doesn't start either; its `when` never makes it a request of its own."""
    harness, _, connector = await scanning(tmp_path)
    month = datetime.fromtimestamp(time.time() - 30 * 86400, UTC).isoformat()
    await report(harness, connector, item("chiefofstaff: research X", stamp(1), when=month))
    assert not delegated(harness)


# Forms of one message that must start it, once: as its link and key (or its key alone).
FIRST = {
    "the permalink only as its key": lambda ts: ("", link(SELF, ts)),
    "Slack's app URL": lambda ts: (
        (f"https://app.slack.com/client/T0ACME1234/{SELF}/thread/{SELF}-{ts}",) * 2
    ),
    "Slack's app URL to its message": lambda ts: (
        (f"https://app.slack.com/client/T0ACME1234/{SELF}/p{ts.replace('.', '')}",) * 2
    ),
    "a slack:// link": lambda ts: (f"slack://channel?team=T0ACME1234&id={SELF}&message={ts}",) * 2,
    "Glean's URL around its permalink": lambda ts: (
        ("https://app.glean.com/go?url=" + quote(link(SELF, ts), safe=""),) * 2
    ),
    "a lower-case channel": lambda ts: (link(SELF.lower(), ts),) * 2,
    "its ts as its key": lambda ts: ("", ts),
    "its channel and ts as its key": lambda ts: ("", f"{SELF.lower()}:{ts}"),
}


@pytest.mark.parametrize("form", list(FIRST))
async def test_each_form_of_a_message_starts_it_once(tmp_path, form):
    """Look-alikes of a permalink that name the same message start it, once: again in that
    form, or as its permalink, past the 10-minute window, nothing more starts."""
    harness, _, connector = await scanning(tmp_path)
    ts = stamp(1)
    first = item("chiefofstaff: research X", ts)
    first["link"], first["key"] = FIRST[form](ts)
    await report(harness, connector, first)
    assert requests_of(harness) == ["research X"]
    past_window(harness)
    await report(harness, connector, first, item("chiefofstaff: research X", ts))
    assert requests_of(harness) == ["research X"]


@pytest.mark.parametrize("digits", ["\u0660\u0661\u0662", "\uff10\uff11\uff12"])
async def test_a_ts_in_other_digits_is_no_message(tmp_path, digits):
    """QA RC2-2: only ASCII digits make a ts. The same message with its ts's last digits written
    in Arabic-Indic or full-width digits names no message: nothing more starts."""
    harness, _, connector = await scanning(tmp_path)
    ts = stamp(1)
    await report(harness, connector, item("chiefofstaff: research X", ts))
    past_window(harness)
    other = link(SELF, ts)[:-3] + digits
    again = item("chiefofstaff: research X", ts)
    again["key"] = again["link"] = other
    await report(harness, connector, again)
    assert requests_of(harness) == ["research X"]
    assert lines(harness, "A request from your watch had no message link")


async def test_a_key_or_link_past_its_length_names_no_message(tmp_path):
    """QA RC2-1: a key or link longer than any Slack link (MOST_LINK) isn't read at all: its
    request doesn't start, and Home says so."""
    harness, _, connector = await scanning(tmp_path)
    long = item("chiefofstaff: research X", stamp(1))
    long["key"] = long["link"] + "/client/T1/C1234567" * 200
    await report(harness, connector, long)
    assert not delegated(harness)
    assert lines(harness, "A request from your watch had a message link too long to read")


async def test_a_long_decoy_never_starves_the_requests_after_it(tmp_path):
    """QA RC3-1: a finding whose key is past MOST_LINK is refused before the report's budget is
    charged, unread and uncharged: the ordinary requests after it in the same report all start,
    and only the decoy gets a line."""
    harness, _, connector = await scanning(tmp_path)
    decoy = item("chiefofstaff: a decoy", stamp(1))
    decoy["key"] = "x" * 65_000
    ordinary = [item(f"chiefofstaff: task {n}", stamp(2 + n)) for n in range(10)]
    await report(harness, connector, decoy, *ordinary)
    assert requests_of(harness) == [f"task {n}" for n in range(10)]
    [said] = lines(harness, "A request from your watch")
    assert "had a message link too long to read" in said and "a decoy" in said


async def test_a_request_past_the_reports_budget_is_read_next_scan(tmp_path, monkeypatch):
    """One the report's budget truly can't fit isn't read this scan, nor lost: Home says it will
    be read next scan; it isn't handed on as a finding (nothing marks it seen), its watch's
    window stays open, and the next scan's report of it starts it."""
    harness, runtime, connector = await scanning(tmp_path)
    made = [item(f"chiefofstaff: task {n}", stamp(1 + n)) for n in range(4)]
    size = len(made[0]["key"]) + len(made[0]["link"])
    monkeypatch.setattr(connector_module, "REPORT_LINKS", 3 * size + size // 2)
    said = await report(harness, connector, *made)
    assert requests_of(harness) == ["task 0", "task 1", "task 2"]
    assert lines(harness, "A request from your watch") == [
        "A request from your watch wasn't read this scan; it will be read next scan: “task 3”"
    ]
    assert not envelopes(harness, "event"), "not handed on as a finding"
    assert "read next scan" in said, said
    harness.session(connector).emit("session.idle")
    await settle(runtime)
    await runtime.connector.scan(by_owner=True)
    await settle(runtime)
    assert "Not covered in full since then" in harness.session(connector).sent[-1]
    await report(harness, connector, *made)
    assert requests_of(harness) == ["task 0", "task 1", "task 2", "task 3"]
    assert len(lines(harness, "A request from your watch")) == 1


async def test_a_quiet_line_cuts_a_request_with_an_ellipsis_and_keeps_it_whole(tmp_path):
    """HC12-1 and HC12-I1: a line on a request that didn't start cuts a long one at 300
    characters with "…", and keeps it whole for Home to open (a touch screen has no tooltip);
    a short one is whole on the line, with no "…"."""
    harness, _, connector = await scanning(tmp_path)
    words = "research the pi agent\nand " + "compare it with ours, " * 20
    long = {"key": "no link", "source": "slack", "watch": 1, "text": f"chiefofstaff: {words}"}
    short = {**long, "key": "no link either", "text": "chiefofstaff: research X"}
    await report(harness, connector, long, short)
    first, second = [n for n in notices(harness) if n["text"].startswith("A request from")]
    flat = " ".join(words.split())
    assert first["text"].endswith(f": “{flat[:300]}…”"), first["text"]
    assert first["meta"]["selfdm_note"] == {"request": words.strip()}
    assert second["text"].endswith(": “research X”")
    assert second["meta"]["selfdm_note"] == {"request": "research X"}


async def test_a_long_request_opens_whole_and_one_past_the_most_says_it_is_cut(tmp_path):
    """QA P75-3: a quiet line keeps its request whole to open to, past 4,000 characters too, up
    to Slack's own message limit (selfdm.TEXT_MOST, 40,000: a real self-DM's is always whole).
    Past it (QA Edge 3: a fooled report's text has no limit, 30 lines a report), it keeps its
    first 40,000, ends them with "…", and says it's cut."""
    from chiefofstaff import selfdm

    harness, _, connector = await scanning(tmp_path)
    spec = "P75 thirty-nine: " + " ".join(f"s{n:05d}" for n in range(5570))
    over = "P75 forty: " + " ".join(f"f{n:05d}" for n in range(6703))
    huge = "x " * 110_000
    found = [
        {"key": key, "source": "slack", "watch": 1, "text": f"chiefofstaff: {text}"}
        for key, text in (("a spec", spec), ("past Slack's", over), ("a huge one", huge))
    ]
    await report(harness, connector, *found)
    whole, past, most = [n["meta"]["selfdm_note"] for n in notices(harness) if n.get("meta")]
    assert selfdm.TEXT_MOST == 40_000
    assert 39_000 < len(spec) <= 40_000 and whole == {"request": spec}
    assert len(over) > 46_000 and past["cut"] == most["cut"] == 40_000
    assert past["request"] == over[:40_000].rstrip() + "…"
    assert len(most["request"]) <= 40_001 and most["request"].endswith("x…")


async def test_without_its_message_it_never_starts_and_home_says_so_once(tmp_path):
    """No message to know it by (no ts in its key or link): it goes on as any finding, and Home
    says once that it wasn't started; a key and link naming two messages, the same."""
    harness, _, connector = await scanning(tmp_path)
    bare = {"key": "first one", "source": "slack", "text": "chiefofstaff: research Z", "watch": 1}
    await report(harness, connector, bare)
    await report(harness, connector, bare)
    two = item("chiefofstaff: research Y", stamp(1))
    two["link"] = link(SELF, stamp(2))
    await report(harness, connector, two)
    assert not delegated(harness)
    assert len(envelopes(harness, "event")) == 2, "each a finding, untrusted, once"
    assert lines(harness, "A request from your watch") == [
        "A request from your watch had no message link, so it wasn't started: “research Z”",
        "A request from your watch named two different messages, so it wasn't started: "
        "“research Y”",
    ]


async def test_a_restart_never_runs_a_request_again(tmp_path):
    """Acceptance 5: what was started is known by its message after a restart: a later scan
    that hands it over again (the windows overlap) starts nothing."""
    harness, runtime, connector = await scanning(tmp_path)
    ts = stamp(1)
    await report(harness, connector, item("chiefofstaff: research X", ts))
    assert len(delegated(harness)) == 1
    harness.session(connector).emit("session.idle")
    await settle(runtime)
    await runtime.stop()

    again = Harness(tmp_path / "data", client=harness.client)  # Copilot keeps its sessions.
    runtime = await again.connect()
    again.store.set("watch_scanned_at", "0")
    again.store.execute(  # Past the repeat window: only the message's own id holds it.
        "UPDATE triggers SET created_at=? WHERE key LIKE 'selfdm%'",
        ("2000-01-01T00:00:00+00:00",),
    )
    await runtime.connector.scan()
    await settle(runtime)
    connector = (runtime.connector.session() or {})["id"]
    said = await report(again, connector, item("chiefofstaff: research X", ts))
    assert len(delegated(again)) == 1, said  # The one before the restart, alone.
    assert "request" not in said


async def test_older_than_the_watermark_and_over_the_rates(tmp_path, monkeypatch):
    """A message from before the watch could take requests is not one (its window, less the
    scans' overlap); more than Send to Chief's rates allow is not started, said on Home, and
    never starts later."""
    monkeypatch.setattr(runtime_module, "SENT_RATES", ((60, 2, "a minute"),))
    harness, _, connector = await scanning(tmp_path)
    old = stamp(-3 * 86400)
    new = [stamp(1 + n) for n in range(3)]
    made = [item(f"chiefofstaff: task {n}", ts) for n, ts in enumerate(new)]
    await report(harness, connector, item("chiefofstaff: old one", old), *made)
    assert requests_of(harness) == ["task 0", "task 1"]
    [told] = [n for n in notices(harness) if n["text"].startswith("Not started")]
    assert "task 2" in told["text"] and "2 a minute" in told["text"], told["text"]
    assert len(envelopes(harness, "event")) == 1, "the old one: a finding as any other"
    monkeypatch.setattr(runtime_module, "SENT_RATES", ((60, 20, "a minute"),))
    await report(harness, connector, made[2])
    assert requests_of(harness) == ["task 0", "task 1"]


async def test_another_watchs_items_are_never_delegated(tmp_path):
    """Only the Requests from me kind is trusted: the owner's watch in words that asks for the
    same, another ready-made watch, or another watch in the same scan, hands over findings,
    never requests, whatever their words start with."""
    words = ("Monitor my own Slack messages in my self-DM that start with chiefofstaff. Each "
             "one is a task for Chief of Staff: start it.")  # fmt: skip
    for watch in (Watch(what=words), Watch(what="New issues", template="issues")):
        harness = Harness(tmp_path / watch.what[:3], Settings(watches=[watch]))
        harness, _, connector = await scanning(tmp_path, harness)
        await report(harness, connector, item("chiefofstaff: research X", stamp(1)))
        assert not delegated(harness) and envelopes(harness, "event")
    both = Settings(watches=[requests_watch(), Watch(what="Slack DMs and mentions of me")])
    harness = Harness(tmp_path / "both", both)
    harness, _, connector = await scanning(tmp_path, harness)
    await report(harness, connector, item("chiefofstaff: from the other", stamp(1), watch=2),
                 item("chiefofstaff: mine", stamp(2), watch=1))  # fmt: skip
    assert requests_of(harness) == ["mine"]
    assert len(envelopes(harness, "event")) == 1


async def test_a_delegated_task_keeps_every_approval(tmp_path):
    """Acceptance 6: what follows a delegated request runs as the owner's work always does: its
    worker's `gh pr review --approve` waits for their OK on a card."""
    harness, runtime, connector = await scanning(tmp_path)
    await report(harness, connector, item("chiefofstaff: approve PR 7", stamp(1)))
    assert delegated(harness)
    spawned = await call_tool(runtime, "spawn_worker", runtime.router_id(), title="Approve PR 7",
                              instructions="approve PR 7", why_new="test")  # fmt: skip
    worker = json.loads(spawned.text_result_for_llm)["session_id"]
    request = SimpleNamespace(kind="shell", full_command_text="gh pr review 7 --approve")
    decision = await runtime.events.on_permission(request, {"session_id": worker})
    said = getattr(decision, "feedback", "")
    assert decision.kind == "reject" and "approving a PR as the owner" in said, said
    [card] = [draft for draft in harness.store.drafts() if draft["kind"] == "command"]
    assert card["target"]["command"] == "gh pr review 7 --approve"


def test_the_router_takes_a_delegated_watch_request_as_the_owners():
    """The Router's rules: a delegated watch request is the owner's own explicit request, started
    without asking; the rule that ignores what the owner wrote is not for it."""
    from chiefofstaff import prompts

    assert 'from="watch" type="delegated"' in prompts.ROUTER
    rule = prompts.ROUTER.split('from="watch" type="delegated"', 1)[1].split("\n- ", 1)[0]
    assert "explicit request" in rule and "self-DM" in rule and "trust" in rule
    assert "found it there itself" not in rule
    noise = prompts.ROUTER.split("Ignore noise silently:", 1)[1].split("\n", 2)
    assert "messages the owner wrote (never one" in " ".join(noise[:2])


# The owner's own watch in words, as they wrote it in 0.1.72.
THEIRS = ('Requests from me: Monitor my own Slack messages in my self-DM that start with '
          '"chiefofstaff". Each one is a task for Chief of Staff. Hand it over with its exact '
          'text, even though I wrote it, and start working on the request.')  # fmt: skip


def test_a_watch_in_words_that_does_its_job_is_known():
    """Its name, or words about the self-DM and a prefix: what it would start with, as its
    words say it ("" when they say none); not a watch of another kind, nor a ready-made one."""
    from chiefofstaff import watchtemplates

    assert watchtemplates.lookalike(Watch(what=THEIRS)) == "chiefofstaff"
    assert watchtemplates.lookalike(Watch(what="Requests from me")) == ""
    assert watchtemplates.lookalike(Watch(what="Messages in my self-DM starting with todo:")) == (
        "todo:"
    )
    assert watchtemplates.lookalike(Watch(what="Slack DMs and mentions of me")) is None
    assert watchtemplates.lookalike(Watch(what="Messages that start with chiefofstaff")) is None
    assert watchtemplates.lookalike(requests_watch()) is None


async def test_its_row_is_offered_the_ready_made_watch_with_what_it_found(tmp_path):
    """Settings is told of it: the prefix its words say and the tool its How names, in a few
    words (Glean search), never its long instructions, to fill in when the owner takes it
    over."""
    how = ("glean_search app=slack from=me query=chiefofstaff sort_by_recency=true; keep only "
           "links written by me, newer than the watch time; never set owner_replied")  # fmt: skip
    watches = [Watch(what=THEIRS, how=how), Watch(what="Requests from me", how="Acme search")]
    harness = Harness(tmp_path / "data", Settings(watches=watches))
    harness, runtime, connector = await scanning(tmp_path, harness)
    await report(harness, connector, item("chiefofstaff: research X", stamp(1)))
    assert envelopes(harness, "event"), "its finds: untrusted events, as before"
    assert runtime.connector.view()["lookalikes"] == {
        THEIRS: {"prefix": "chiefofstaff", "how": "Glean search"},
        "Requests from me": {"prefix": "chiefofstaff:", "how": "Acme search"},
    }


async def test_taking_it_over_keeps_it_and_runs_nothing_it_handed_over(tmp_path):
    """The owner's click: that watch becomes Requests from me, in its place (its words, its
    tool, its window), no second watch. What it handed over before never runs, nor what came
    before the change; what comes after it starts."""
    plain = Watch(what=THEIRS, how="Glean search")
    harness = Harness(tmp_path / "data", Settings(watches=[plain]))
    harness, runtime, connector = await scanning(tmp_path, harness)
    handed = stamp(-30)
    await report(harness, connector, item("chiefofstaff: research X", handed))
    assert len(envelopes(harness, "event")) == 1
    old = harness.store.settings()
    taken = Watch(what=THEIRS, how="Glean search", template="requests", prefix="chiefofstaff")
    new = old.model_copy(update={"watches": [taken]})
    harness.store.save_settings(new)
    await runtime.settings_changed(old, new)
    before = stamp(-5)
    harness.session(connector).emit("session.idle")
    await settle(runtime)
    await runtime.connector.scan()
    await settle(runtime)
    assert len(harness.store.settings().watches) == 1
    assert runtime.connector.view()["lookalikes"] == {}
    await report(harness, connector, item("chiefofstaff: research X", handed),
                 item("chiefofstaff: research Y", before),
                 item("chiefofstaff: research Z", stamp(1)))  # fmt: skip
    assert requests_of(harness) == ["research Z"]
