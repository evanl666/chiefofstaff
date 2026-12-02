"""A permitted release edit must not cover an adjacent, missing or wrong-mode edit."""

import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    module = importlib.import_module("differential")
    # A shallow CI checkout need not contain the release tag for these synthetic controls.
    monkeypatch.setattr(module.launch, "schema", lambda *_args: {})
    return module


async def test_first_request_poll_does_not_consume_the_collection_tick(driver, monkeypatch):
    from chiefofstaff.habits import FIRST_COLLECT_DELAY, FIRST_REQUEST_EVERY, Habits

    now, asked = 0, False
    reads, checks = [], []

    def owner_asked():
        checks.append(now)
        return asked

    async def collect():
        reads.append(now)

    periodic = driver.Periodic()
    monkeypatch.setattr(driver, "time", SimpleNamespace(time=lambda: now))
    periodic.install()
    habits = SimpleNamespace(owner_asked=owner_asked, catch_up=collect)
    job = asyncio.create_task(Habits.loop(habits))
    other = asyncio.create_task(periodic.wait(None))
    try:
        await periodic.real(0)
        now = FIRST_REQUEST_EVERY
        periodic.tick(polls_only=True)
        await periodic.real(0)
        assert checks == [0, now] and reads == [] and not other.done()
        asked = True
        now += FIRST_REQUEST_EVERY
        periodic.tick(polls_only=True)
        await periodic.real(0)
        assert checks[-1] == now and reads == [] and not other.done()
        now += FIRST_COLLECT_DELAY - 1
        periodic.tick()
        await periodic.real(0)
        assert reads == [] and other.done()
        now += 1
        periodic.tick()
        await periodic.real(0)
        assert reads == [now]
    finally:
        asyncio.sleep = periodic.real
        job.cancel()
        other.cancel()
        await asyncio.gather(job, other, return_exceptions=True)


def baseline():
    settings = {"proactive": False, "autopilot": False, "fork_busy": True}
    return {
        "steps": {
            step: {
                "api": {"/api/state": {"settings": dict(settings)}},
                "db": {"settings": {"1": {"value": dict(settings)}}, "kv": {}, "_schema": {}},
            }
            for step in ("boot", "tick")
        },
        "page": {
            "settings": {
                "fields": {"proactive": "input:checkbox:false", "fork_busy": "input:checkbox:true"},
                "sent": dict(settings),
            }
        },
        "backend": {"sessions": {}},
        "slack": {"ask": []},
        "gh": [],
    }


def failed(driver, before, actual, settings, *, upgrade=True):
    sides = [
        driver.Side("baseline" if upgrade else "off", Path(), {}),
        driver.Side("current" if upgrade else "on", Path(), settings),
    ]
    # Even an old declaration on exactly this path must not overrule the release contract.
    allowances = {"obsolete": driver.Allow("obsolete", data=".*")}
    return {
        d.path
        for d in driver.compare_data(before, actual, allowances, launch_contract=True, sides=sides)
        if not d.allowed
    }


def test_off_retains_independent_pr_choices_no_scan_or_late_migration(driver):
    before = baseline()
    settings = {
        "proactive": False,
        "pr_changes": "automatic",
        "pr_reviews": "confirm",
        "pr_review_repos": ["example/two", "example/one"],
    }
    after = driver.launch.expected_data(
        before, settings=settings, upgrade=True, action="", git=driver.git
    )
    assert not failed(driver, before, after, settings)
    assert not after["gh"]
    after["page"]["settings"]["fields"]["pr_changes"] = "select:select-one:confirm"
    after["page"]["settings"]["sent"]["pr_review_repos"] = list(
        reversed(settings["pr_review_repos"])
    )
    after["steps"]["boot"]["api"]["/api/state"]["settings"]["pr_reviews"] = "automatic"
    after["steps"]["tick"]["db"]["settings"]["1"]["value"]["proactive"] = 0  # JSON number, not off.
    del after["steps"]["tick"]["db"]["kv"]["pullrequests:upgraded"]
    after["gh"].append("auth status --json hosts")
    assert failed(driver, before, after, settings) == {
        "page.settings.fields.pr_changes",
        "page.settings.sent.pr_review_repos[0]",
        "page.settings.sent.pr_review_repos[1]",
        "steps.boot.api./api/state.settings.pr_reviews",
        "steps.tick.db.settings.1.value.proactive",
        "steps.tick.db.kv.pullrequests:upgraded",
        "gh[0]",
    }


def test_router_allowed_rule_does_not_cover_wrong_parameters_or_other_instructions(driver):
    before = baseline()
    before["backend"]["sessions"]["router:Router"] = [
        {
            "options": {
                "system_message": {"content": "Keep the original rule.\n</chiefofstaff_role>"},
                "tools": [
                    {"name": t, "parameters": {"properties": {"ack": {"type": "string"}}}}
                    for t in ("spawn_worker", "message_session")
                ],
            },
        }
    ]
    settings = {"proactive": True}
    # These are both candidate sides, PR off vs on. No release-to-release edits may apply.
    after = driver.launch.expected_data(
        before, settings=settings, upgrade=False, action="", git=driver.git
    )
    assert not failed(driver, before, after, settings, upgrade=False)
    opts = after["backend"]["sessions"]["router:Router"][0]["options"]
    opts["system_message"]["content"] = opts["system_message"]["content"].replace(
        "workers never publish them", "workers publish them"
    )
    opts["tools"][0]["parameters"]["properties"]["ack"]["type"] = "number"
    del opts["tools"][1]["parameters"]["properties"]["shepherd"]
    after["slack"]["ask"].append({"method": "post", "channel": "shared"})
    assert failed(driver, before, after, settings, upgrade=False) == {
        "backend.sessions.router:Router[0].options.system_message.content",
        "backend.sessions.router:Router[0].options.tools[0].parameters.properties.ack.type",
        "backend.sessions.router:Router[0].options.tools[1].parameters.properties.shepherd",
        "slack.ask[0]",
    }


def test_worker_schema_and_artifacts_markup_are_not_wildcards(driver):
    contract = driver.launch
    old = baseline()
    opts = {
        "system_message": {
            "content": "- Never merge PRs, force-push, push to the default branch, or delete work."
        },
        "tools": [
            {
                "name": "report",
                "parameters": {
                    "properties": {
                        "artifacts": {
                            "description": "outputs, each with a short name and its status now; "
                            "whenever made",
                            "items": {
                                "required": ["url", "name", "status"],
                                "properties": {
                                    "name": {},
                                    "status": {"description": "Known state"},
                                },
                            },
                        }
                    }
                },
            },
            {"name": "draft_github_review", "parameters": {}},
        ],
        "tool_search": {"defer_threshold": 45},
    }
    old["backend"]["sessions"]["worker:sample"] = [{"options": opts}]
    settings = {"proactive": False}
    after = contract.expected_data(old, settings=settings, upgrade=True, action="", git=driver.git)
    actual = after["backend"]["sessions"]["worker:sample"][0]["options"]
    assert not failed(driver, old, after, settings)
    actual["tools"][-1]["parameters"]["properties"]["repo"]["maxLength"] = 9999
    actual["tools"][0]["parameters"]["properties"]["artifacts"]["items"]["required"] = []
    actual["tool_search"]["defer_threshold"] = 45
    assert len(failed(driver, old, after, settings)) == 3
    base_dom = {
        "home-800": "\n".join("          " + line for line in contract.ARTIFACT_REGION.splitlines())
        + "\nfooter"
    }
    expected = contract.expected_dom(base_dom)
    for changed in (
        expected["home-800"].replace('data-filter="owner"', 'data-filter="status"'),
        expected["home-800"].replace("footer", "hidden-footer"),
    ):
        diffs = []
        driver.compare(expected, {"home-800": changed}, "", diffs)
        assert len(diffs) == 1
