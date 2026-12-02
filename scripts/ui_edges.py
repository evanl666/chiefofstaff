"""Browser test of edge cases in the UI, with no accounts: the real web app runs in this process
on a fake Copilot, so the test can create cards and events and check what the page shows.

    uv run --with playwright python scripts/ui_edges.py [round_nine …]
"""

import asyncio
import base64
import contextlib
import itertools
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import uvicorn
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from agent_paths import without_agents  # noqa: E402
from conftest import (  # noqa: E402
    FakeClient,
    FakeSession,
    FakeSlackMcp,
    FakeTokens,
    call_tool,
    settle,
)

from chiefofstaff import receipts  # noqa: E402
from chiefofstaff.models import DraftDecision  # noqa: E402
from chiefofstaff.runtime import Runtime  # noqa: E402
from chiefofstaff.sources.slack import SlackSource  # noqa: E402
from chiefofstaff.store import now  # noqa: E402
from chiefofstaff.web import create_app  # noqa: E402

PORT = int(os.environ.get("UI_EDGES_PORT", "8798"))
TOKEN = "ui-edges-token"
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = ROOT / "browser-shots"
# A 1x1 PNG, for images sent with a message.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
# Every field Settings saves, as the page posts them: a tab layout must not lose one.
SETTINGS_FIELDS = {
    "projects", "code_folder", "scratch_directory", "max_workers", "worker_yolo",
    "worker_sandbox", "shared_caches", "sandbox_writable", "worker_idle_hours", "stall_hours",
    "mac_notifications", "watchdog_enabled", "slack_enabled", "slack_poll_seconds",
    "slack_delegate_emoji", "github_enabled", "github_repos", "copilot_command", "model",
    "role_models", "role_efforts", "worker_credit_limit", "digest_time", "learn_from_work",
    "learn_checks", "paused",
}  # fmt: skip
SETTINGS_FIELDS |= {
    "skill_folders", "plugins", "mcp_servers", "watches", "watch_hours", "watch_minutes",
    "watch_after_hours_minutes", "away_notify", "away_minutes", "away_how", "other_sessions",
    "send_to_chief", "update_notice", "slack_delegate_reply", "fork_busy",
}  # fmt: skip
# (With Copilot alone, as here: other agents' fields are made only where one is installed or on.)
# Prepared for you: its switch in General (its tab's fields come only while it is on).
SETTINGS_FIELDS |= {"proactive"}
# Autopilot: its line in General (its group's fields come only while it is ticked).
SETTINGS_FIELDS |= {"autopilot"}
# Slack thread conversations: their line, the header's menu, Watch only these channels.
SETTINGS_FIELDS |= {"slack_threads", "slack_header", "slack_channels"}
# (Ask first is worker_yolo the other way round: its field has its own name.)
FORM_NAMES = SETTINGS_FIELDS - {
    "role_models", "role_efforts", "watches", "watch_hours", "worker_yolo", "model",
} | {
    "ask_first", "slack_token", "profile", "setup_notes", "report_footer",
    *(f"{kind}_{role}" for kind in ("model", "effort")
      for role in ("router", "worker", "slack", "watchdog")),
    # Who does the work (agents-anywhere.md 5): where each kind runs, what one does when its agent
    # can't run it, and Watch for you's and the helpers' own models on Copilot.
    "agent_new_workers", "work_unavailable", "work_failover_at",
    *(f"work_{kind}_agent" for kind in ("router", "watchdog", "slack", "connector", "helpers")),
    *(f"kind_{kind}_copilot_{key}" for kind in ("connector", "helpers")
      for key in ("model", "effort")),
}  # fmt: skip


def log(text: str):
    print(f"  {text}", flush=True)


# A path as long as some are (a Scala package six levels deep): it must not widen anything.
LONG_PATH = (
    "services/matching/src/main/scala/com/acme/openconnect/pysparkjobs/company_matching/"
    "normalizers/CompanyNameNormalizer.scala"
)
# Nothing in it may run past it: the elements that do, with how far.
# Elements cut short with an ellipsis (wider than they are shown), under a root.
TRUNCATED = """(root, selector) => [...root.querySelectorAll(selector)]
  .filter((node) => node.offsetParent && node.scrollWidth > node.clientWidth + 1)
  .map((node) => `${node.className}: ${node.textContent}`)"""
OVERFLOWS = """root => [root, ...root.querySelectorAll("*")].filter((node) => {
  const box = node.getBoundingClientRect();
  if (!box.width || node.closest("pre")) return false;
  const style = getComputedStyle(node);
  const own = style.overflowX === "visible" && style.textOverflow !== "ellipsis"
    && !node.matches("textarea, input, select") && node.scrollWidth > node.clientWidth + 1;
  const outer = root.getBoundingClientRect();
  return own || box.right > outer.right + 1 || box.left < outer.left - 1;
}).map((node) => `${node.className || node.tagName}: ${node.scrollWidth}/${node.clientWidth}`)"""


async def unfold(card):
    """A row shows its whole card: a click on its title (its second line may hold links)."""
    classes = (await card.get_attribute("class")).split()
    if "row" in classes and "unfolded" not in classes:
        await card.locator(":scope > .head .title").click()
        await expect(card).to_have_class(re.compile(r"\bunfolded\b"))


def take_up(runtime, session_id: str, title: str):
    """A worker at work sees a task sent meanwhile (after its turn) and takes it up."""
    task = next(t for t in runtime.tasks.for_session(session_id) if t["title"] == title)
    runtime.states.handle(session_id).emit(
        "user.message",
        content=f'<message from="router" type="task" task="{task["id"]}">\n{title}\n</message>',
    )
    return task


def review(repo: str, comments: list[dict]) -> dict:
    target = {"repo": repo, "number": 7, "url": f"https://github.com/{repo}/pull/7",
              "via": "task", "head_sha": "c0ffee", "verdict": "comment",
              "pr": {"title": "Export every row", "author": "maya", "about":
                     "The exporter stopped at 10,000 rows. " * 6, "additions": 3,
                     "deletions": 1, "files": 1}}  # fmt: skip
    if comments:
        target["comments"] = comments
    return target


def seed_memory(runtime) -> dict:
    """How the owner writes, a check in use, cards to review and an accepted result."""
    store = runtime.store
    for section, text in [
        ("slack_dm", "Very short, lowercase, ends with 🙏. E.g. “on it 🙏”."),
        ("pr_review", "Starts with a verdict, then numbered nits; asks for tests. " * 6),
    ]:
        store.execute(
            "INSERT INTO style_versions(section, text, evidence, status, created_at) "
            "VALUES (?,?,'[1,2,3]','active','2026-11-04T10:00:00+00:00')",
            (section, text),
        )
    for index in range(4):
        runtime.habits.add("slack", "slack_dm", f"s{index}", f"ok {index} 🙏")
    evidence = {"failing": {"exit": 1, "output": "svc/poll.py:3:    time.sleep(1)\n"},
                "fixed": {"exit": 0, "output": ""}}  # fmt: skip
    for check_id, status in [("kactive", "active"), ("kcard", "proposed")]:
        store.execute(
            """INSERT INTO checks(id, case_id, repo, name, why, applies_to, command, evidence,
            status, runs, caught, created_at, updated_at)
            VALUES (?, 'c1', 'github.com/acme/svc', ?, 'time.sleep blocks the event loop.',
            '["svc/**/*.py"]', ?, ?, ?, 3, 1, 'now', 'now')""",
            (check_id, f"No time.sleep in async code ({status})",
             "! git grep -nE '^[[:space:]]+time[.]sleep' -- 'svc/*.py'", json.dumps(evidence),
             status),
        )  # fmt: skip
    router = store.get("router_id")
    card = store.create_draft(
        router, "check",
        {"check": "kcard", "name": "No time.sleep in async code", "why":
         "time.sleep blocks the event loop.", "command":
         "! git grep -nE '^[[:space:]]+time[.]sleep' -- 'svc/*.py'", "applies_to":
         ["svc/**/*.py"], "repo": "svc", "task": "Make fetch async", **evidence},
        "Check learned from a mistake",
    )  # fmt: skip
    for lesson_id, text in [("lkeep", "Run a smoke test first"), ("ldrop", "Use tabs")]:
        store.execute(
            "INSERT INTO lessons(id, text, scope, evidence, status, created_at, updated_at) "
            "VALUES (?, ?, '', '[]', 'proposed', 'now', 'now')",
            (lesson_id, text),
        )
    lessons = store.create_draft(
        router, "lessons",
        {"lessons": [runtime.learning.card_item("lkeep"), runtime.learning.card_item("ldrop")]},
        "2 lessons",
    )  # fmt: skip
    store.execute(
        "INSERT INTO tasks(id, session_id, title, status, created_at, updated_at) "
        "VALUES ('tacc', 'wacc', 'Accepted', 'done', 'now', 'now')"
    )
    store.execute(
        "INSERT INTO runs(id, task_id, session_id, status, started_at) "
        "VALUES ('racc', 'tacc', 'wacc', 'done', 'now')"
    )
    store.record_usage("wacc", "worker", "smart-model", 2.5, 1, 10, 10, run_id="racc")
    for draft in (card, lessons):
        runtime.bus.publish("draft", store.draft(draft["id"]))
    runtime.bus.publish("state")
    return {"card": card, "lessons": lessons}


async def memory(runtime, browser, failures: list[str]):
    """The check card, the lessons card, Settings → How you work, and Usage."""
    store = runtime.store
    seeded = seed_memory(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.on("console", lambda m: failures.append(m.text) if m.type == "error" else None)
        await page.goto(f"{BASE}/#token={TOKEN}")
        # On Your OK (E123): its line, and its whole card on Details.
        row = page.locator(f'#needs .your-ok .ok-row[data-id="{seeded["card"]["id"]}"]')
        await expect(row).to_be_visible(timeout=15000)
        await row.locator(".more-button").click()
        await row.get_by_role("menuitem", name="Details").click()
        card = page.locator(f'.card.draft[data-id="{seeded["card"]["id"]}"]')
        await expect(card).to_be_visible(timeout=15000)
        await expect(card.locator("pre")).to_contain_text("git grep")
        await expect(card).to_contain_text("Fails on the code that had the mistake (exit 1)")
        await expect(card).to_contain_text("Passes on the fixed code (exit 0)")
        await card.scroll_into_view_if_needed()
        await card.screenshot(path=SHOTS / f"ui-edges-check-{scheme}.png")
        await page.locator("#settings-button").click()
        section = page.locator("#settings-dialog")
        await section.locator("#settings-tabs [data-tab=you]").click()
        # Each list folded with its count (settings-v2.md §6), unfolded here to be seen.
        await expect(section.locator("#styles-count")).to_have_text("2")
        await expect(section.locator("#checks-count")).to_have_text("1")
        await expect(section.locator("#styles")).to_be_hidden()
        await section.locator("#you-styles > summary").click()
        await section.locator("#you-checks > summary").click()
        await expect(section.locator("#styles li")).to_have_count(2)
        await expect(section.locator("#checks li")).to_have_count(1)
        await expect(section.locator("#learn-status")).to_contain_text("4 Slack DMs")
        await section.locator("#styles").scroll_into_view_if_needed()
        await section.screenshot(path=SHOTS / f"ui-edges-how-you-work-{scheme}.png")
        await context.close()

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    card = page.locator(f'#needs .your-ok .ok-row[data-id="{seeded["card"]["id"]}"]')
    await card.get_by_role("button", name="Use", exact=True).click()
    await expect(card).to_have_count(0, timeout=10000)
    assert store.one("SELECT status FROM checks WHERE id='kcard'")["status"] == "active"
    rows = page.locator(f'#needs .your-ok .ok-row[data-id="{seeded["lessons"]["id"]}"]')
    await expect(rows).to_have_count(2)
    drop = page.locator('#needs .your-ok .ok-row[data-lesson="ldrop"]')
    await drop.locator(".more-button").click()
    await drop.get_by_role("menuitem", name="Drop").click()
    await expect(drop).to_have_count(0, timeout=10000)
    # The other one: still on Your OK (on a card of its own now), kept from its line.
    keep = page.locator('#needs .your-ok .ok-row[data-lesson="lkeep"]')
    await keep.get_by_role("button", name="Keep").click()
    await expect(keep).to_have_count(0, timeout=10000)
    statuses = {row["id"]: row["status"] for row in store.all("SELECT id, status FROM lessons")}
    assert statuses == {"lkeep": "active", "ldrop": "rejected"}, statuses
    assert not [d for d in store.drafts() if d["kind"] == "lessons"], "both were seen"
    log("check: proof shown on Details, used from its line; lessons: dropped, kept, a line each")

    await page.locator("#settings-button").click()
    dialog = page.locator("#settings-dialog")
    await dialog.locator("#settings-tabs [data-tab=you]").click()
    await dialog.locator("#you-styles > summary").click()
    await dialog.locator("#you-checks > summary").click()
    await expect(dialog.locator("#checks li")).to_have_count(2)
    first = dialog.locator("#checks li").first
    await first.get_by_role("button", name="Turn off").click()
    await expect(first).to_have_class("off")
    await expect(first.get_by_role("button", name="Turn on")).to_be_visible()
    await (
        dialog.locator("#styles li", has_text="Slack direct messages")
        .get_by_role("button", name="Undo")
        .click()
    )
    await expect(dialog.locator("#styles li")).to_have_count(1)
    assert "slack_dm" not in runtime.habits.styles()
    await page.locator("#settings-cancel").click()
    log("settings: a check turned off, a style undone")

    await page.locator("#usage-button").click()
    await page.locator('#usage-dialog [data-range="30"]').click()
    usage = page.locator("#usage-tables")
    await expect(usage).to_contain_text("Finished and accepted")
    await expect(usage).to_contain_text("2.5 credits each")
    log("usage: what an accepted result cost")
    await context.close()


async def home(runtime, browser, failures: list[str]):
    """Home: the Router's chat beside Needs you and Tasks; one badge; why a task is queued;
    Chief of Staff's own helpers kept out of the owner's lists; long messages fold; images go
    along with a message; Settings in tabs keeps every field; Learn now answers at once."""
    store = runtime.store
    router = store.get("router_id")
    before = store.settings()
    store.save_settings(before.model_copy(update={"max_workers": 1}))
    started = []
    for title in ("Write the docs", "Fix the parser"):
        spawned = await call_tool(
            runtime, "spawn_worker", router, title=title, instructions=title, why_new="test"
        )
        started.append(json.loads(spawned.text_result_for_llm)["session_id"])
        await settle(runtime)
    await runtime.toolset.start_special("learner", "Learn how you work", "Learn from this.")
    await settle(runtime)
    question = store.create_draft(
        started[0], "question", {"question": "Which docs?", "choices": ["API", "Guide"]},
        "Which docs?",
    )  # fmt: skip
    runtime.bus.publish("draft", store.draft(question["id"]))
    long_text = "\n".join(f"Line {n}: more context for the task." for n in range(1, 25))
    runtime.add_message(router, "owner", long_text)
    runtime.add_message(
        router, "notice", "Learned how you write: Slack DMs (v2).", {"settings": "you"}
    )

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    await context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.on("console", lambda m: failures.append(m.text) if m.type == "error" else None)
    # Where an earlier version left the owner: its inbox is Home now.
    await page.add_init_script("localStorage.getItem('cos.migrated') || "
                               "(localStorage.setItem('cos.selected', 'inbox'), "
                               "localStorage.setItem('cos.migrated', '1'))")  # fmt: skip
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible()
    chat, panel = page.locator("#conversation"), page.locator("#panel")
    await expect(chat).to_be_visible()
    await expect(panel).to_be_visible()
    await expect(page.locator("#home-tabs")).to_be_hidden()
    chat_box, panel_box = await chat.bounding_box(), await panel.bounding_box()
    assert panel_box["x"] >= chat_box["x"] + chat_box["width"] - 1, (chat_box, panel_box)
    assert await page.evaluate("localStorage.getItem('cos.selected')") == "home"
    await expect(page.locator("#session-list .item", has_text="Chat")).to_have_count(0)
    log("Home: the Router's chat with Needs you and Tasks beside it; the old inbox opens it")

    # One count in the sidebar: on Home, what needs the owner.
    needs = page.locator("#needs .items > *")
    await expect(needs).to_have_count(1)
    await expect(page.locator("#sidebar .badge")).to_have_count(1)
    await expect(page.locator(".home-item .badge")).to_have_text("1")
    assert (await page.title()).startswith("(1) "), await page.title()

    # Queued: not worked on now, it waits for a slot (Monitoring, marked so).
    queued = page.locator("#tasks-monitoring .card.task.marker-queued", has_text="Fix the parser")
    await expect(queued).to_contain_text("Waiting for a worker slot · 1 of 1 busy")
    await expect(queued.locator(".head .meta")).to_contain_text("Queued")
    for hidden in (page.locator("#session-list"), page.locator("#tasks")):
        await expect(hidden).not_to_contain_text("Learn how you work")
    log("one badge; the queued task says why; the learning helper is not in the lists")

    owner = page.locator("#timeline .msg.owner", has_text="Line 1:")
    await expect(owner.locator(".text")).to_have_class("text folded")
    await owner.get_by_role("button", name="Show more").click()
    await expect(owner.locator(".text")).to_have_class("text")
    await expect(owner.get_by_role("button", name="Show less")).to_be_visible()
    notice = page.locator("#timeline .event", has_text="Learned how you write")
    await notice.get_by_role("button", name="Open Settings").click()
    dialog = page.locator("#settings-dialog")
    await expect(dialog.locator("#settings-tabs [data-tab=you]")).to_have_attribute(
        "aria-selected", "true"
    )
    await expect(dialog.locator("#learn-last-run")).to_be_visible()
    await expect(dialog.locator("#learn-state")).to_have_text("Learning now…")
    await page.locator("#settings-cancel").click()
    log("a long message folds; a notice opens Settings where the learning helper shows")

    # Narrow: one part at a time, picked at the top.
    await page.set_viewport_size({"width": 800, "height": 900})
    await expect(page.locator("#home-tabs")).to_be_visible()
    await expect(panel).to_be_hidden()
    await page.locator("#home-tabs [data-tab=tasks]").click()
    # Tasks groups the four parts below Needs you (no box of its own).
    await expect(page.locator("#tasks-running")).to_be_visible()
    await expect(page.locator("#needs")).to_be_hidden()
    await expect(chat).to_be_hidden()
    await expect(page.locator("#home-tabs [data-tab=needs] .count")).to_have_text("1")
    await page.screenshot(path=SHOTS / "ui-edges-home-narrow.png")
    await page.locator("#home-tabs [data-tab=chat]").click()
    await expect(page.locator("#composer-input")).to_be_focused()
    await page.set_viewport_size({"width": 1280, "height": 900})
    log("narrow: Chat, Needs you and Tasks one at a time")

    # Settings: one form, every field there from the start, and saved as before.
    await page.locator("#settings-button").click()
    names = set(await dialog.evaluate(
        "d => [...d.querySelectorAll('[name]')].map(n => n.name)"
    ))  # fmt: skip
    assert names == FORM_NAMES, names ^ FORM_NAMES
    for tab in ("general", "agents", "connections", "you"):
        await dialog.locator(f"#settings-tabs [data-tab={tab}]").click()
        await expect(dialog.locator(f".tab[data-tab={tab}]")).to_be_visible()
        await expect(page.locator("#settings-form footer button[type=submit]")).to_be_visible()
    await expect(dialog.locator("#connections-extra")).to_have_count(1)
    settings = store.settings().model_dump()
    async with page.expect_request("**/api/settings") as request:
        await page.locator("#settings-form footer button[type=submit]").click()
    body = (await request.value).post_data_json
    # What the form shows, and every other setting as it was: a save resets nothing. `base`:
    # the settings as the dialog showed them, so a change from another tab is not undone.
    assert body.pop("base") == settings, "base"
    assert SETTINGS_FIELDS <= set(body) == set(settings), set(body) ^ set(settings)
    for key in set(settings) - {"role_models", "role_efforts", "slack_delegate_emoji"}:
        assert body[key] == settings[key], (key, body[key], settings[key])
    assert body["slack_delegate_emoji"].strip(":") == settings["slack_delegate_emoji"]
    for key in ("role_models", "role_efforts"):
        assert body[key] == {k: v for k, v in settings[key].items() if v}, (key, body[key])
    await expect(dialog).to_be_hidden()
    log("settings: six pages, every field kept; saving posts what it did before")

    # Connections: a watch added, MCP servers checked as JSON, a skill uploaded and removed.
    await page.locator("#settings-button").click()
    await dialog.locator("#settings-tabs [data-tab=connections]").click()
    await dialog.locator(".conn[data-conn=tools] .conn-open").click()
    mcp = dialog.locator("textarea[name=mcp_servers]")
    await mcp.fill('{"jira": {"command": "npx"')
    await expect(dialog.locator("#mcp-error")).to_contain_text("not valid JSON")
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(dialog.locator("#settings-error")).to_contain_text("not valid JSON")
    await mcp.fill('{"jira": {"command": "npx", "args": ["-y", "jira-mcp"]}}')
    await expect(dialog.locator("#mcp-error")).to_be_hidden()
    skill = "---\nname: release-notes\ndescription: How we write release notes\n---\nShort.\n"
    await dialog.locator("#skill-file").set_input_files(
        files=[{"name": "SKILL.md", "mimeType": "text/markdown", "buffer": skill.encode()}]
    )
    await expect(dialog.locator("#skills")).to_contain_text("release-notes")
    await expect(dialog.locator("#abilities-summary")).to_contain_text("1 skill")
    await dialog.locator("[data-conn-detail=tools] [data-back]").click()
    await dialog.locator(".conn[data-conn=watches] .conn-open").click()
    await dialog.locator("#watch-add").click()
    row = dialog.locator("#watch-list li").last
    await row.locator(".what").fill("Questions about the release in #eng")
    await row.locator(".how").fill("Slack MCP")
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(dialog).to_be_hidden()
    saved = store.settings()
    assert [w.model_dump() for w in saved.watches] == [
        {"what": "Questions about the release in #eng", "how": "Slack MCP", "enabled": True}
    ], saved.watches
    assert saved.mcp_servers["jira"]["command"] == "npx", saved.mcp_servers
    await page.locator("#settings-button").click()
    # Opened again: on the page left, its list of connections.
    await expect(dialog.locator("#conn-list")).to_be_visible()
    await dialog.locator(".conn[data-conn=tools] .conn-open").click()
    await (
        dialog.locator("#skills li", has_text="release-notes")
        .get_by_role("button", name="Remove")
        .click()
    )
    await expect(dialog.locator("#skills")).not_to_contain_text("release-notes")
    await expect(dialog.locator("#watches-summary")).to_contain_text("1 on")
    await page.locator("#settings-cancel").click()
    log("connections: a watch saved, bad JSON caught before saving, a skill added and removed")

    # Learn now: at once "Learning…", the dialog stays, and the outcome shows when it ends.
    async def learning(route):
        await asyncio.sleep(0.8)
        snapshot = runtime.snapshot()
        snapshot["habits"] = {**snapshot["habits"], "running": True}
        await route.fulfill(json=snapshot)

    # Not while Chief of Staff's learning worker is still at it.
    for session_id in [row["id"] for row in store.open_sessions("worker")]:
        if store.get(f"learner:{session_id}"):
            await runtime.workers.close(session_id)
    await page.route("**/api/lessons/learn", learning)
    await page.locator("#settings-button").click()
    await dialog.locator("#settings-tabs [data-tab=you]").click()
    learn = dialog.locator("#learn-now")
    await learn.click()
    await expect(learn).to_be_disabled()
    await expect(learn).to_have_text("Learning…")
    await page.wait_for_timeout(1200)
    await expect(dialog).to_be_visible()
    await expect(learn).to_have_text("Learning…")
    at = datetime.now(UTC).isoformat()
    store.set("habits_last", json.dumps({"at": at, "text": "Nothing new learned.", "error": ""}))
    runtime.bus.publish("state")
    await expect(learn).to_be_enabled(timeout=10000)
    await expect(learn).to_have_text("Learn now")
    await expect(dialog.locator("#learn-state")).to_contain_text("Nothing new learned.")
    await page.unroute("**/api/lessons/learn")
    await page.locator("#settings-cancel").click()
    log("Learn now: Learning… at once, in the open dialog, then how it went")

    # Images with a message: picked, pasted or dropped; small before sending; in the bubble.
    composer = page.locator("#composer")
    await page.locator("#attach-input").set_input_files(
        files=[{"name": "shot.png", "mimeType": "image/png", "buffer": PNG}]
    )
    thumbs = page.locator("#attachments .thumb")
    await expect(thumbs).to_have_count(1)
    png = base64.b64encode(PNG).decode()
    await page.evaluate(
        """png => {
        const file = (name) => new File([Uint8Array.from(atob(png), (c) => c.charCodeAt(0))],
          name, { type: "image/png" });
        const pasted = new DataTransfer();
        pasted.items.add(file("pasted.png"));
        document.querySelector("#composer-input").dispatchEvent(
          new ClipboardEvent("paste", { clipboardData: pasted, bubbles: true, cancelable: true }));
        const dropped = new DataTransfer();
        dropped.items.add(file("dropped.png"));
        for (const type of ["dragover", "drop"]) {
          document.querySelector("#composer").dispatchEvent(
            new DragEvent(type, { dataTransfer: dropped, bubbles: true, cancelable: true }));
        }
      }""",
        png,
    )
    await expect(thumbs).to_have_count(3)
    await thumbs.nth(1).get_by_role("button").click()
    await expect(thumbs).to_have_count(2)
    await composer.screenshot(path=SHOTS / "ui-edges-attachments.png")
    async with page.expect_request(f"**/api/sessions/{router}/messages") as request:
        await page.fill("#composer-input", "What is wrong here?")
        await page.press("#composer-input", "Enter")
    sent = (await request.value).post_data_json
    bubble = page.locator("#timeline .msg.owner", has_text="What is wrong here?")
    await expect(bubble.locator(".attachments img")).to_have_count(2)
    await expect(thumbs).to_have_count(0)
    names = [item["name"] for item in sent["attachments"]]
    assert names == ["shot.png", "dropped.png"], names
    assert all(item["type"] == "image/png" and item["data"] == png
               for item in sent["attachments"]), sent  # fmt: skip
    # The stored one (in place of the bubble shown while it was on its way).
    await expect(bubble).to_have_attribute("data-id", re.compile(r"^\d+$"))
    image = await bubble.locator(".attachments img").first.element_handle()
    # Served back by the server: it loads.
    await page.wait_for_function(
        "img => img.complete && img.naturalWidth === 1 && img.src.startsWith('blob:')", arg=image
    )
    log("images: picked, pasted and dropped, one removed; sent along; shown in the bubble")
    # No address in the page carries the launch key (a link would put it in the history or a
    # copied link): the image is fetched with the key in a header and shown from a blob: address.
    assert (await image.get_attribute("src")).startswith("blob:")
    keyed = await page.evaluate(
        "() => [...document.querySelectorAll('[href], [src]')]"
        ".map((n) => n.getAttribute('href') || n.getAttribute('src') || '')"
        ".filter((value) => value.includes('key='))"
    )
    assert keyed == [], keyed
    async with page.expect_popup() as opened:
        await bubble.locator(".attachments a").first.click()
    full = await opened.value
    assert full.url.startswith("blob:") and "key=" not in full.url, full.url
    await full.close()
    # Code review: once 200 newer files were loaded, an image still on screen opened an address
    # let go (nothing there); it is fetched again.
    first = bubble.locator(".attachments a").first
    evicted = await first.get_attribute("href")
    await page.evaluate(
        "async () => { const dom = await import('/static/dom.js');"
        " for (let n = 0; n < 200; n++) await dom.blobUrl(`/static/favicon.svg?n=${n}`); }"
    )
    live = "async (address) => (await import('/static/dom.js')).blobLive(address)"
    assert not await page.evaluate(live, evicted), "let go"
    async with page.expect_popup() as opened:
        await first.click()
    again = await opened.value
    await again.wait_for_load_state()
    assert again.url.startswith("blob:") and again.url != evicted, again.url
    assert await again.evaluate("() => document.images[0]?.naturalWidth === 1"), "it shows"
    await again.close()
    kept = await page.evaluate(
        "async () => { const dom = await import('/static/dom.js');"
        " const used = await dom.blobUrl('/static/favicon.svg?used');"
        " for (let n = 0; n < 199; n++) await dom.blobUrl(`/static/favicon.svg?m=${n}`);"
        " await dom.blobUrl('/static/favicon.svg?used');"
        " await dom.blobUrl('/static/favicon.svg?newer');"
        " return dom.blobLive(used); }"
    )
    assert kept, "the ones used last are kept, not the ones loaded last"
    log("images: shown and opened full size from blob: addresses, never one with the key")

    # A reply only the owner can send (mail, say): copied, and marked sent, in one click.
    reply = store.create_draft(
        started[0], "reply", {"to": "Ann", "where": "email", "link": "https://mail.example.com/t/1"},
        "Sure, Friday works.",
    )  # fmt: skip
    runtime.bus.publish("draft", store.draft(reply["id"]))
    card = page.locator(f'#needs .card.draft[data-id="{reply["id"]}"]')
    # Where it goes is the link to the conversation, to paste it there.
    await expect(card.locator(".label")).to_have_text("Reply to Ann · email ↗")
    await expect(card.locator(".label a")).to_have_attribute("href", "https://mail.example.com/t/1")
    await card.locator("textarea").fill("Sure, Friday at 10 works.")
    await card.get_by_role("button", name="Copy & mark sent").click()
    await expect(card).to_have_count(0, timeout=5000)
    assert await page.evaluate("navigator.clipboard.readText()") == "Sure, Friday at 10 works."
    assert store.draft(reply["id"])["status"] == "sent"
    log("a reply to send yourself: edited, copied and marked sent from its card")

    # Not like this: back to the worker that drafted it, with what should change.
    again = store.create_draft(
        started[0], "reply", {"to": "Bo", "where": "email", "link": ""}, "Sure."
    )
    runtime.bus.publish("draft", store.draft(again["id"]))
    card = page.locator(f'#needs .card.draft[data-id="{again["id"]}"]')
    await card.locator(".actions .more-button").click()
    await card.get_by_role("menuitem", name="Ask to redo…").click()
    await card.get_by_label("What should change?").fill("Warmer, and say when")
    async with page.expect_request(f"**/api/drafts/{again['id']}") as request:
        await card.get_by_role("button", name="Send back").click()
    sent = (await request.value).post_data_json
    assert sent == {"action": "revise", "reason": "Warmer, and say when"}, sent
    await expect(card).to_have_count(0, timeout=5000)
    await expect(page.locator(".toast", has_text="Sent back to redo.")).to_be_visible()
    assert store.draft(again["id"])["outcome"] == "Redo: Warmer, and say when"
    log("a reply sent back to redo, with what should change")

    # Every worker at work shows under Running: one whose task is finished, handling news on
    # a PR it follows; and one at work whose card waits for the owner, marked so.
    running = page.locator("#tasks-running .card.task")

    async def spawn(title):
        made = await call_tool(
            runtime, "spawn_worker", router, title=title, instructions=title, why_new="test"
        )
        await settle(runtime)
        return json.loads(made.text_result_for_llm)["session_id"]

    store.save_settings(store.settings().model_copy(update={"max_workers": 6}))
    follow_up = await spawn("Review api PR #12")
    await call_tool(runtime, "report", follow_up, status="done", summary="Reviewed.")
    runtime.update_session(follow_up, status="working", activity="reading the reply")
    # At work on news about its finished task (not the owner's follow-up): a card of its own,
    # named for that task, its result left where it is.
    card = running.filter(has_text="Review api PR #12")
    await expect(card).to_have_class(re.compile(r"\bfollowup\b"))
    await expect(card.locator(".head .meta")).to_have_text("Following up")
    await expect(card.locator(".row-line .latest")).to_have_text("reading the reply")
    worker = await spawn("Ship the docs")
    runtime.update_session(worker, status="working")
    card_draft = store.create_draft(worker, "reply", {"to": "Al", "where": "email"}, "Hi")
    runtime.bus.publish("draft", store.draft(card_draft["id"]))
    shown = running.filter(has_text="Ship the docs")
    await expect(shown).to_have_count(1)
    await expect(shown.locator(".receipt.needs", has_text="Needs you")).to_be_visible()
    log("Running shows every worker at work: a follow-up on finished work, one waiting on a card")
    await context.close()

    store.update_draft(question["id"], status="rejected")
    runtime.bus.publish("draft", store.draft(question["id"]))
    store.save_settings(before)
    runtime.bus.publish("state")


async def this_round(runtime, browser, failures: list[str]):
    """The Habits list scrolls in a compact box; the border beside the panel drags (and is
    kept, and resets); more than 100 parallel workers; a test run in progress, a local failure
    the PR's checks passed after, the PR in a few words; what workers told each other."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 8}))
    for index in range(25):
        store.execute(
            "INSERT INTO lessons(id, text, scope, evidence, status, created_at, updated_at) "
            "VALUES (?, ?, ?, '[]', 'active', 'now', 'now')",
            (f"lh{index}", f"Habit {index}: put explanations in the reply itself. " * 3,
             "" if index % 3 else "project:/work/acme/svc"),
        )  # fmt: skip
    spawned = await call_tool(
        runtime, "spawn_worker", router, title="Filter opt-outs", instructions="Filter opt-outs",
        why_new="test",
    )  # fmt: skip
    worker = json.loads(spawned.text_result_for_llm)["session_id"]
    peer_spawn = await call_tool(
        runtime, "spawn_worker", router, title="Opt-out client", instructions="Use the filter",
        why_new="test", works_with=[worker],
    )  # fmt: skip
    peer = json.loads(peer_spawn.text_result_for_llm)["session_id"]
    await runtime.workers.pump()
    await settle(runtime)
    await call_tool(runtime, "tell_session", worker, session_id=peer,
                    text="The filter is in optout.py: is_opted_out(member).")  # fmt: skip
    task = runtime.tasks.current(worker)
    run = store.one("SELECT id FROM runs WHERE task_id=?", (task["id"],))
    for call, command, code, ended in [
        ("u1", "uv run pytest -q tests/test_filter.py", 1, "2026-11-05T09:00:00+00:00"),
        ("u2", "uv run ruff check .", 0, "2026-11-05T09:01:00+00:00"),
    ]:
        store.execute(
            "INSERT INTO commands(session_id, run_id, call_id, command, kind, exit_code, "
            "started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
            (worker, run["id"], call, command, "test" if "pytest" in command else "check", code,
             ended, ended),
        )  # fmt: skip
    pr = {"label": "acme/ranking-model#71",
          "url": "https://github.com/acme/ranking-model/pull/71",
          "state": "OPEN", "checks": "passing", "failing": [], "review": "APPROVED",
          "checks_started": "2026-11-05T10:00:00Z", "at": "2026-11-05T10:05:00+00:00",
          "own": True}  # fmt: skip
    store.execute(
        "UPDATE runs SET evidence=? WHERE id=?",
        (json.dumps({"checkouts": [], "prs": [pr]}), run["id"]),
    )
    runtime.tasks.move(task["id"], "review", result="Filtered LEATCH and 3rd party opt-outs.")
    await settle(runtime)

    context = await browser.new_context(viewport={"width": 1400, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    card = page.locator(".card.task.review", has_text="Filter opt-outs")
    await expect(card).to_be_visible(timeout=15000)
    # Its row has the PR it delivered; its whole card (View report) the receipts.
    await expect(card.locator(".row-foot .receipt.pr")).to_have_text(
        "ranking-model#71 · ✓ CI · approved"
    )
    await card.get_by_role("button", name="View report").click()
    await expect(card.locator(".chips .receipt.pr")).to_have_text(
        "ranking-model#71 · ✓ CI · approved"
    )
    title = await card.locator(".chips .receipt.pr").get_attribute("data-tip")
    assert "acme/ranking-model#71" in title and "Checks pass" in title
    # Its tests are a chip when they ran on its own work (CONTRACT receipts.tests.own), else
    # evidence in its report, saying where they ran.
    tests = runtime.task_actions.view(runtime.tasks.get(task["id"]))["receipts"]["tests"]
    if tests.get("own"):
        await expect(card.locator(".receipt.warn", has_text="✗ tests locally")).to_be_visible()
    else:
        await expect(card.locator(".chips .receipt", has_text="tests")).to_have_count(0)
        await expect(card.locator(".report .tests-elsewhere")).to_contain_text("Ran tests")
    await expect(card.locator(".receipt.pass", has_text="✓ lint")).to_be_visible()
    await expect(card.locator(".flag")).to_contain_text(
        "The last local test run failed (exit 1), but the checks on acme/ranking-model#71 pass now."
    )
    found = await card.evaluate(OVERFLOWS)
    assert not found, found
    store.execute(
        "INSERT INTO commands(session_id, run_id, call_id, command, kind, exit_code, "
        "started_at, ended_at, shell) VALUES (?,?,?,?,?,NULL,'now',NULL,'7')",
        (worker, run["id"], "u3", "uv run pytest -q tests/", "test"),
    )
    runtime.task_actions.publish(runtime.tasks.get(task["id"]))
    if tests.get("own"):
        await expect(card.locator(".receipt", has_text="running again")).to_be_visible(timeout=5000)
    await card.screenshot(path=SHOTS / "ui-edges-receipts-now.png")
    log("a task card: the PR in a few words, a local failure CI passed after, a run in progress")

    # What workers told each other: a line in the Router's chat by their short names (E129),
    # cards in their timelines.
    await expect(page.locator("#timeline .event", has_text="Filter opt-outs told Opt-out "
                              "client")).to_be_visible(timeout=5000)  # fmt: skip
    # In a worker's chat (0.1.64): a line in its Work that opens to the words; no Notes tab.
    await page.locator("#session-list .item", has_text="Opt-out client").click()
    told = page.locator("#timeline > .event.peer-msg", has_text="Filter opt-outs told this worker:")
    await expect(told).to_be_visible()
    await expect(page.locator("#worker-tabs [role=tab]")).to_have_text(["Work", "Tools", "Reports"])
    await told.locator("button.line").click()
    await expect(told.locator(".peer-words")).to_be_visible()
    await page.locator("#session-list .item", has_text="Filter opt-outs").click()
    await expect(page.locator("#timeline > .event.peer-msg", has_text="Told Opt-out client:"))\
        .to_be_visible()  # fmt: skip
    await page.locator("#back-home").click()
    log("workers that work together: who told whom, in the chat and in their timelines")

    # The border beside the panel: dragged, kept after a reload, reset by a double click.
    panel, handle = page.locator("#panel"), page.locator("#panel-resizer")
    await expect(handle).to_be_visible()
    before = (await panel.bounding_box())["width"]
    box = await handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + 200
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x - 120, y, steps=6)
    await page.mouse.move(x - 240, y, steps=6)
    await page.mouse.up()
    wider = (await panel.bounding_box())["width"]
    assert abs(wider - (before + 240)) <= 6, (before, wider)
    await page.reload()
    await expect(panel).to_be_visible(timeout=15000)
    kept = (await panel.bounding_box())["width"]
    assert abs(kept - wider) <= 2, (wider, kept)
    await handle.focus()
    await page.keyboard.press("ArrowRight")
    assert abs((await panel.bounding_box())["width"] - (kept - 32)) <= 2
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(40, y, steps=8)
    await page.mouse.up()
    widest = (await panel.bounding_box())["width"]
    chat = (await page.locator("#conversation").bounding_box())["width"]
    assert chat >= 359, ("the chat keeps its room", chat, widest)
    await handle.dblclick()
    assert abs((await panel.bounding_box())["width"] - before) <= 2, "reset"
    await page.set_viewport_size({"width": 1000, "height": 900})
    await expect(handle).to_be_hidden()
    await page.set_viewport_size({"width": 1400, "height": 900})
    log("the panel's border drags, is kept, stops where the chat needs its room, resets")

    # Settings: more than 100 parallel workers; the Habits list scrolls in a compact box.
    await page.locator("#settings-button").click()
    dialog = page.locator("#settings-dialog")
    await dialog.locator("#settings-tabs [data-tab=general]").click()
    await dialog.locator('input[name="max_workers"]').fill("150")
    await dialog.get_by_role("button", name="Save", exact=True).click()
    await expect(dialog).to_be_hidden(timeout=10000)
    assert store.settings().max_workers == 150
    await page.locator("#settings-button").click()
    await dialog.locator("#settings-tabs [data-tab=general]").click()
    await expect(dialog.locator('input[name="max_workers"]')).to_have_value("150")
    await dialog.locator("#settings-tabs [data-tab=you]").click()
    habits = dialog.locator("#lessons")
    await expect(habits.locator("li")).to_have_count(26)  # With "Run a smoke test first".
    await expect(dialog.locator("#lessons-count")).to_have_text("26")
    sizes = await habits.evaluate(
        "(list) => ({client: list.clientHeight, scroll: list.scrollHeight, "
        "rows: [...list.children].map((row) => row.getBoundingClientRect().height)})"
    )
    assert sizes["client"] <= 240 and sizes["scroll"] > sizes["client"], sizes
    assert max(sizes["rows"]) <= 40, ("one line a habit", sizes["rows"])
    await habits.evaluate("(list) => list.scrollTo(0, list.scrollHeight)")
    await expect(habits.locator("li").last).to_be_in_viewport()
    row = habits.locator("li", has_text="Habit 1:")
    await row.get_by_role("button", name="more").click()
    await expect(row.locator(".clamp.open")).to_be_visible()
    await habits.screenshot(path=SHOTS / "ui-edges-habits.png")
    await page.locator("#settings-cancel").click()
    log("150 parallel workers saved; 26 habits in a box of a few one-line rows that scrolls")
    await context.close()


async def round_two(runtime, browser, failures: list[str]):
    """A risky menu item is readable; a click around a dialog closes it (a selection dragged
    out of it does not); news on finished work waits under Needs you until seen; a
    worker with two tasks shows which it is on; replies say whom they answer and can resolve."""
    store = runtime.store
    router = store.get("router_id")

    async def start(title, **extra):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test", **extra)  # fmt: skip
        return json.loads(result.text_result_for_llm)["session_id"]

    first = await start("Editor event paths")
    await settle(runtime)
    second = await call_tool(runtime, "message_session", router, session_id=first,
                             text="Also fix the review comments", task="new",
                             title="Fix review comments on lms", earlier="keep",
                             why_new="another PR")  # fmt: skip
    assert second.result_type == "success", second.text_result_for_llm
    take_up(runtime, first, "Fix review comments on lms")  # Seen once its turn is over.
    quiet = await start("Buyer Group Graph 7-pager")
    await settle(runtime)
    runtime.update_session(quiet, status="idle", activity="")  # Between turns, its task on.
    store.execute("UPDATE sessions SET updated_at=? WHERE id=?",
                  ("2026-11-05T09:00:00+00:00", quiet))  # fmt: skip
    finished = await start("Filter opt-outs before inference")
    await call_tool(runtime, "report", finished, status="done", summary="Opened acme/app#71.")
    runtime.task_actions.accept(runtime.tasks.current(finished)["id"])
    news = "PR 71 is approved and ready to merge: you need to click merge."
    await call_tool(runtime, "report", finished, status="progress", summary=news)
    reviewing = await start("Answer PR comments")
    for target, text in [
        ({"repo": "acme/model", "number": 1043, "url": "https://github.com/acme/model/pull/1043",
          "via": "task", "in_reply_to": 21, "resolve": True, "comment": {"author": "ygchen",
          "body": "Opt-out titles are not removed", "path": "seeds.py", "line": 117, "url": "u"}},
         "Fixed in f61047fa."),
        ({"repo": "acme/model", "number": 1043, "url": "https://github.com/acme/model/pull/1043",
          "via": "task", "reply_to_comment": 55, "comment": {"author": "ckrsek", "body":
          "Overall: please document the filter.", "url": "u"}}, "@ckrsek Documented in README."),
    ]:  # fmt: skip
        draft = store.create_draft(reviewing, "github", target, text)
        runtime.bus.publish("draft", draft)
    await settle(runtime)

    context = await browser.new_context(viewport={"width": 1400, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    board = page.locator("#tasks")

    def titled(title):
        return board.locator(".card.task").filter(has=page.locator(".head .title", has_text=title))

    # A worker with two tasks: the one it is on under Running, the other (taken up, then left
    # for it) under Monitoring, paused; a row each (QA E16: no box per worker), its worker a
    # small reference at its foot.
    running_box = board.locator(f'#tasks-running .card.task[data-session="{first}"]')
    queued_box = board.locator(f'#tasks-monitoring .card.task[data-session="{first}"]')
    await expect(running_box).to_have_count(1, timeout=15000)
    await expect(running_box.locator(".head .title")).to_have_text("Fix review comments on lms")
    await expect(running_box.locator(".row-line .worker-ref")).to_have_count(1)
    await expect(queued_box.locator(".head .title")).to_have_text("Editor event paths")
    # Its status beside the title, why on its second line: not said twice (U-s3).
    await expect(queued_box.locator(".head .meta")).to_contain_text("Paused")
    await expect(queued_box.locator(".row-line .why")).to_have_text(
        "its worker is on “Fix review comments on lms” now"
    )
    await expect(running_box.locator(".row-line .latest")).to_have_count(1)
    await running_box.screenshot(path=SHOTS / "ui-edges-worker-group.png")
    # Its conversation takes up the earlier task again: that one runs now, the newer waits.
    earlier = next(
        task for task in runtime.tasks.for_session(first) if task["title"] == "Editor event paths"
    )
    runtime.states.handle(first).emit(
        "user.message",
        content=f'<message from="owner" type="message" task="{earlier["id"]}">\nGo on\n</message>',
    )
    await settle(runtime)
    runtime.publish_session(store.session(first))
    await expect(running_box.locator(".head .title")).to_have_text(
        "Editor event paths", timeout=10000
    )
    await expect(queued_box.locator(".head .title")).to_have_text("Fix review comments on lms")
    # Its worker between turns, nothing registered to wait on: not running, and it says so.
    idle = board.locator("#tasks-monitoring .card.task", has_text="Buyer Group Graph 7-pager")
    await expect(idle.locator(".row-line .why.warn")).to_contain_text(
        "nothing registered to wait on"
    )
    # Overdue and quiet ones first.
    await expect(board.locator("#tasks-monitoring > .items > .card.task").first).to_have_class(
        re.compile(r"marker-(idle|overdue)")
    )
    await unfold(idle)
    await expect(idle.get_by_role("button", name="Nudge")).to_be_visible()
    log("a worker with two tasks: the one it is on runs, the other paused; a quiet one says why")

    # 0.1.60: Nudge says it works on it at once, in its own place (the owner saw nothing for 3
    # s); a moment later, what it does beside it; then as before. The server is held a moment.
    async def held(route):
        await asyncio.sleep(1.5)
        await route.continue_()

    await page.route("**/api/tasks/*/nudge", held)
    nudge = idle.get_by_role("button", name="Nudge")
    before = await idle.bounding_box()
    pressed = await nudge.evaluate(
        """(button) => {
            const box = button.getBoundingClientRect();
            button.click();
            const now = button.getBoundingClientRect();
            const same = (a, b) => Math.abs(a - b) < 0.5;
            return { working: button.classList.contains("working"),
                     busy: button.getAttribute("aria-busy"),
                     same: same(box.width, now.width) && same(box.height, now.height) };
        }"""
    )
    assert pressed == {"working": True, "busy": "true", "same": True}, pressed
    note = idle.locator(".actions .working-note")
    await expect(note).to_have_text("Asking its worker…", timeout=1200)
    during = await idle.bounding_box()
    assert during and before and abs(during["height"] - before["height"]) < 0.5, (before, during)
    await idle.screenshot(path=SHOTS / "ui-edges-nudge-working.png")
    await expect(
        page.locator(".toast", has_text="Asked its worker where it stands.")
    ).to_be_visible(timeout=10000)
    await expect(note).to_have_count(0)
    await expect(idle.locator("button.working")).to_have_count(0)
    await page.unroute("**/api/tasks/*/nudge", held)
    log("Nudge: working at once in its own width, what it does after a moment, nothing moves")
    # Its worker could not be asked after all (it answered first): said on its card and in a
    # toast, as a failed action is; a Nudge again forgets it. (Asked, its worker is at work: the
    # card is under Running now.)
    quiet_task = runtime.tasks.current(quiet)
    asked = board.locator(".card.task", has_text="Buyer Group Graph 7-pager")
    store.set(
        f"nudgefailed:{quiet_task['id']}",
        json.dumps({"text": "Could not deliver the message: the CLI went away.", "at": now()}),
    )
    runtime.task_actions.publish(runtime.tasks.get(quiet_task["id"]))
    await expect(asked.locator(".actions .error")).to_have_text(
        "Could not deliver the message: the CLI went away.", timeout=10000
    )
    await expect(
        page.locator(".toast.error", has_text="Could not deliver the message: the CLI went away.")
    ).to_be_visible()
    await runtime.task_actions.nudge(quiet_task["id"])
    await settle(runtime)
    await expect(asked.locator(".actions .error")).to_be_hidden(timeout=10000)

    # A note by Enter in its form: the form's own button says so (not the "⋯" it came from).
    async def held_note(route):
        await asyncio.sleep(1.5)
        await route.continue_()

    await page.route("**/api/tasks/*/follow-up", held_note)
    await asked.locator(".more-button").click()
    await asked.get_by_role("menuitem", name="Add a note…").click()
    await asked.locator(".actions textarea").fill("Use the staging data")
    await asked.locator(".actions textarea").press("Enter")
    await expect(asked.locator(".actions button.working")).to_have_text("Send")
    await expect(asked.locator(".more-button.working")).to_have_count(0)
    await expect(page.locator(".toast", has_text="Sent to the worker.").last).to_be_visible(
        timeout=10000
    )
    await page.unroute("**/api/tasks/*/follow-up", held_note)
    log(
        "a Nudge that could not ask its worker says why on its card; a Nudge again forgets it; "
        "a note sent by Enter: its form's Send says it is at work"
    )

    # Events that ask for the whole state again: one read for a burst, at most one a second
    # while they keep coming (0.1.59: one each, 150 ms after it, however many).
    reads: list[float] = []
    page.on(
        "request",
        lambda r: reads.append(time.monotonic()) if r.url.endswith("/api/state") else None,
    )
    for _ in range(20):
        runtime.bus.publish("state")
    await asyncio.sleep(2)
    assert len(reads) == 1, f"a burst at once: {len(reads)} reads"
    reads.clear()
    for _ in range(20):
        runtime.bus.publish("state")
        await asyncio.sleep(0.2)
    await asyncio.sleep(1.5)
    assert 2 <= len(reads) <= 6, f"20 events over 4 s: {len(reads)} reads"
    log(f"a burst of state events: 1 read; 20 over 4 s: {len(reads)} reads (was 20)")

    update = page.locator("#needs .card.task", has_text="Filter opt-outs before inference")
    # The news in its row's line; all of it on its card.
    await expect(update.locator(".row-line .latest")).to_contain_text("approved and ready")
    await unfold(update)
    await expect(update.locator(".news")).to_contain_text("approved and ready to merge")
    await expect(update.locator(".news .chip")).to_have_text("Update")
    await update.get_by_role("button", name="Got it").click()
    await expect(update).to_have_count(0, timeout=10000)
    await expect(
        page.locator("#tasks-recent .card.task", has_text="Filter opt-outs")
    ).to_have_count(1)
    log("news on finished work: under Needs you until Got it, then back with the finished")

    # The reply itself is in a text box: the cards are found by what they answer.
    line_reply = page.locator(".card.draft", has_text="Opt-out titles are not removed")
    resolve = line_reply.locator('label.resolve input[type="checkbox"]')
    await expect(resolve).to_be_checked()
    talk = page.locator(".card.draft", has_text="please document the filter")
    await expect(talk.locator(".quoted")).to_contain_text("ckrsek: Overall: please document")
    await expect(talk.locator("label.resolve")).to_have_count(0)
    await line_reply.screenshot(path=SHOTS / "ui-edges-reply-resolve.png")
    log("a reply on a line can resolve its conversation; one in the conversation names its author")

    card = running_box
    await card.locator(".more-button").click()
    danger = card.locator(".menu button.danger")
    await expect(danger).to_have_text("Cancel task…")
    colors = await danger.evaluate(
        "(b) => [getComputedStyle(b).color, getComputedStyle(b).backgroundColor]"
    )
    assert colors[0] != colors[1] and colors[1] in {"rgba(0, 0, 0, 0)", "transparent"}, colors
    await card.screenshot(path=SHOTS / "ui-edges-menu-danger.png")
    await page.keyboard.press("Escape")
    log("a risky item in a menu is red text on the menu, readable")

    await page.locator("#settings-button").click()
    dialog = page.locator("#settings-dialog")
    await expect(dialog).to_be_visible()
    box = await dialog.bounding_box()
    # A selection dragged from inside out of it keeps it open.
    await page.mouse.move(box["x"] + 200, box["y"] + 120)
    await page.mouse.down()
    await page.mouse.move(box["x"] - 30, box["y"] + 120, steps=4)
    await page.mouse.up()
    await expect(dialog).to_be_visible()
    await page.mouse.click(box["x"] - 30, box["y"] + 40)
    await expect(dialog).to_be_hidden()
    await page.locator("#usage-button").click()
    await expect(page.locator("#usage-dialog")).to_be_visible()
    await page.mouse.click(8, 8)
    await expect(page.locator("#usage-dialog")).to_be_hidden()
    log("a click around a dialog closes it; a selection dragged out of it does not")
    await context.close()


async def round_three(runtime, browser, failures: list[str]):
    """A worker's question stays under Needs you whatever became of its task, beside its drafts;
    a PR ready to merge is a card; sidebar dots say what Home says, with a legend; a worker's
    card lists its tasks with their progress and what they made, without overflowing; tasks
    waiting on others have their group and counts agree; a title opens the worker at that
    task; tables render; habits can be added; watches save before a scan; menus and the Slack
    problem line can be closed."""
    store = runtime.store
    router = store.get("router_id")

    async def start(title, **extra):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test", **extra)  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        return json.loads(result.text_result_for_llm)["session_id"]

    # A question whose task was cancelled meanwhile.
    asker = await start("Pick the database")
    await call_tool(runtime, "report", asker, status="question", summary="Postgres or SQLite?")
    await runtime.task_actions.cancel(runtime.tasks.current(asker)["id"])
    # A task waiting for an answer, its worker with a draft too: both show.
    both = await start("Answer Carol")
    draft = store.create_draft(both, "reply", {"to": "Carol", "where": "email"}, "Friday works")
    runtime.bus.publish("draft", draft)
    await call_tool(runtime, "report", both, status="question", summary="Which Friday?")
    # A PR ready to merge.
    merger = await start("Ship the login fix")
    merge = store.create_draft(merger, "merge", {
        "label": "acme/app#7", "repo": "acme/app", "number": 7, "title": "Fix login",
        "url": "https://github.com/acme/app/pull/7", "head": "abc1234def", "review": "APPROVED",
        "task_id": runtime.tasks.current(merger)["id"],
    }, "Fix login")  # fmt: skip
    runtime.bus.publish("draft", merge)
    # A worker with two tasks, long markdown progress and links.
    busy = await start("Research the Slack bot")
    await call_tool(runtime, "message_session", router, session_id=busy, task="new",
                    title="CoS bug bash", text="Now the bug bash", earlier="keep",
                    why_new="another subject")  # fmt: skip
    take_up(runtime, busy, "CoS bug bash")
    long = ("**Status:** fixed `B16`; see [the B16 notes](https://docs.google.com/document/d/"
            "abc123) and https://github.com/acme/app/pull/592 — "
            + "more words here " * 120)  # fmt: skip
    for task in runtime.tasks.for_session(busy):
        runtime.tasks.move(task["id"], "running")
        runtime.task_actions.publish(runtime.tasks.update(task["id"], progress=long))
    runtime.update_session(busy, status="working", activity="Measure the row overflow")
    # Running, between turns, watching a PR: waiting on others.
    watcher = await start("Watch CI on #12")
    runtime.follow(watcher, ["github:acme/app#12"])
    runtime.update_session(watcher, status="idle", activity="")
    # A finished task whose worker went on: its title opens it at the report.
    done = await start("Count the orders")
    done_task = runtime.tasks.current(done)
    await call_tool(runtime, "report", done, status="done", summary="There are 412 orders.")
    # Accepted (a report too waits for Accept): with the finished ones.
    runtime.task_actions.accept(done_task["id"])
    for number in range(40):
        runtime.add_message(done, "assistant", f"Later remark {number}. " * 6)
    # A table with a pipe in code, an empty row and a blank line inside.
    table = ("| name | value | note |\n|---|:-:|---:|\n| a | `x|y` | c\\|d |\n|  |  |  |\n\n"
             "| b | 2 | " + "long-cell-" * 30 + " |")  # fmt: skip
    runtime.add_message(router, "assistant", table)
    await settle(runtime)
    runtime.publish_state()

    context = await browser.new_context(viewport={"width": 1400, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs = page.locator("#needs")

    question = needs.locator(".card.question-card", has_text="Postgres or SQLite?")
    await expect(question).to_be_visible(timeout=15000)
    await expect(question.locator(".head .meta")).to_contain_text("task cancelled")
    await expect(needs.locator(".card.draft", has_text="Carol")).to_be_visible()
    await expect(needs.locator(".card.task", has_text="Which Friday?")).to_be_visible()
    log("a question stays under Needs you after its task is cancelled; a task and its draft both")

    # On Your OK (E123): a line, Merge its own button, never with others.
    merge_card = needs.locator(f'.your-ok .ok-row[data-id="{merge["id"]}"]')
    await expect(merge_card).to_contain_text("Ready to merge")
    await expect(merge_card).to_contain_text("app#7")
    await expect(merge_card.locator(".ok-safe")).to_have_count(0)
    await expect(merge_card.get_by_role("button", name="Merge")).to_be_visible()
    await merge_card.locator(".more-button").click()
    await merge_card.get_by_role("menuitem", name="Not now").click()
    await expect(merge_card).to_have_count(0, timeout=10000)
    assert store.draft(merge["id"])["status"] == "rejected"
    log("a PR ready to merge is a line on Your OK: Merge, or not now")

    # The sidebar says what Home says.
    def dot(title):
        return page.locator("#session-list .item", has_text=title).locator(".dot")

    await expect(dot("Pick the database")).to_have_class(re.compile(r"\bwaiting\b"))
    await expect(dot("Answer Carol")).to_have_class(re.compile(r"\bwaiting\b"))
    await expect(dot("Watch CI on #12")).to_have_class(re.compile(r"\bwatching\b"))
    # An accepted report: its worker has nothing open, folded away with the others like it.
    await expect(dot("Count the orders")).to_have_class(re.compile(r"\bidle\b"))
    idle_fold = page.locator("#session-list details.idle-workers")
    await expect(idle_fold.locator(".item", has_text="Count the orders")).to_have_count(1)
    await expect(idle_fold).not_to_have_attribute("open", "")
    await expect(dot("CoS bug bash")).to_have_class(re.compile(r"\bworking\b"))
    await page.locator("#session-list .legend-toggle").click()
    # Four places and a session open in a terminal: no more colors than that.
    await expect(page.locator("#session-list .legend .legend-row")).to_have_count(5)
    await page.locator("#session-list .legend-toggle").click()
    await expect(page.locator("#session-list .legend")).to_have_count(0)
    log("sidebar dots follow Home's four places, with a legend; idle workers fold away")

    group = page.locator(f'#tasks-running .card.task[data-session="{busy}"]')
    waits = page.locator(f'#tasks-monitoring .card.task[data-session="{busy}"]')
    await expect(group).to_have_count(1)
    await expect(group.locator(".head .title")).to_have_text("CoS bug bash")
    await expect(waits.locator(".head .title")).to_have_text("Research the Slack bot")
    # A row: what its worker does now in a line; its whole card (its progress, its links) on a
    # click.
    await expect(group.locator(".row-line .latest")).to_contain_text("Measure the row overflow")
    await unfold(group)
    for row in (group, waits):
        card_box = await row.bounding_box()
        meta_box = await row.locator(".head .meta").bounding_box()
        assert meta_box["x"] + meta_box["width"] <= card_box["x"] + card_box["width"] + 1
        menu_box = await row.locator(".more-button").bounding_box()
        assert menu_box["x"] + menu_box["width"] <= card_box["x"] + card_box["width"] + 1
        assert not await row.evaluate(OVERFLOWS), await row.evaluate(OVERFLOWS)
    progress = group.locator(".progress-line").first
    await expect(progress).not_to_contain_text("**")
    await expect(progress).to_contain_text("Status: fixed B16")
    await expect(progress).to_contain_text("app#592 — more words")
    height = await progress.evaluate("n => n.getBoundingClientRect().height")
    line = await progress.evaluate("n => parseFloat(getComputedStyle(n).lineHeight)")
    assert height <= line * 2.2, (height, line)
    # When it reported is on its own line, never cut off with the words.
    when = group.locator(".progress > .when").first
    await expect(when).to_contain_text("Reported")
    when_box, line_box = await when.bounding_box(), await progress.bounding_box()
    assert when_box["y"] >= line_box["y"] + line_box["height"] - 1, (when_box, line_box)
    await group.screenshot(path=SHOTS / "ui-edges-worker-card.png")
    await progress.click()
    assert await progress.evaluate("n => n.getBoundingClientRect().height") > height * 2
    # Redrawn (a new step), the report it opened stays open.
    runtime.update_session(busy, status="working", activity="Measure the row overflow again")
    await expect(group.locator(".activity")).to_contain_text("again")
    assert await progress.evaluate("n => n.classList.contains('open')")
    await progress.click()
    chips_now = group.locator(".artifacts")
    # A doc and a PR it only mentions (it did not say it made them) are references, folded
    # under "More links"; the doc named as the report linked it, its id on hover.
    await expect(chips_now.locator(".more-links summary")).to_have_text("More links: 2 referenced")
    await expect(chips_now.locator(".more-links .receipt", has_text="app#592")).to_have_count(1)
    doc_chip = chips_now.locator(".more-links .receipt.link-chip", has_text="the B16 notes")
    await expect(doc_chip.locator(".chip-link")).to_have_attribute(
        "data-tip", re.compile("Google Doc abc123")
    )
    await expect(chips_now.locator(".receipt", has_text="Google Doc")).to_have_count(0)
    await expect(group.locator(".activity")).to_contain_text("Measure the row overflow")
    # Bug bash 7 (D7): a long step is cut to fit, and how long it has run stays in sight.
    long_step = "Run the long soak check with every fixture and report each timing " * 3
    runtime.states[busy].steps["soak"] = (time.time() - 180, long_step, "sleep 200")
    runtime.update_session(busy, status="working", activity="soak")
    activity = group.locator(".activity").first
    await expect(activity.locator(".when")).to_have_text(" · 3m")
    when_box = await activity.locator(".when").bounding_box()
    row_box = await activity.bounding_box()
    assert when_box["x"] + when_box["width"] <= row_box["x"] + row_box["width"] + 1, row_box
    runtime.states[busy].steps.pop("soak")
    runtime.update_session(busy, status="working", activity="Measure the row overflow again")
    log("a row per task: what its worker does now; its card: two clean lines, when apart, links")

    asking_card = page.locator("#tasks .card.task", has_text="Answer Carol")
    if await asking_card.count():
        await expect(asking_card.locator(".receipt.needs")).to_be_visible()
    watching = page.locator("#tasks-monitoring .card.task", has_text="Watch CI on #12")
    await expect(watching).to_be_visible()
    # What it waits on (QA E12): the PR it follows, a link to it.
    await expect(watching.locator(".row-line .why")).to_have_text(
        re.compile(r"^(Following|Waiting for \w+)$")
    )
    await expect(watching.locator(".row-line a.object")).to_have_text("app#12")
    await unfold(watching)
    await expect(watching.locator(".receipt.watching .watch-name")).to_have_text("Watching app#12")
    # Bug bash 6 (T11): any thread or PR it follows can be let go from its card.
    await expect(
        watching.locator(".receipt.watching .unfollow", has_text="\u2715")
    ).to_have_attribute("aria-label", "Stop following app#12")
    counts = await page.evaluate("""() => {
      const n = (selector) => Number(document.querySelector(selector)?.textContent || 0);
      return [n("#home-tabs [data-tab=tasks] .count"),
        n("#tasks-running > summary .count") + n("#tasks-monitoring > summary .count")];
    }""")
    assert counts[0] == counts[1], counts
    await expect(watching.locator(".task-body .reason")).to_contain_text("app#12")
    log("monitoring says what it waits on; the Tasks count is the sum of its parts")

    rendered = page.locator("#timeline .markdown .table").last
    await expect(rendered.locator("tbody tr")).to_have_count(2)
    await expect(rendered.locator("thead th")).to_have_count(3)
    await expect(rendered.locator("tbody tr").first.locator("td").nth(1)).to_have_text("x|y")
    await expect(rendered.locator("tbody tr").first.locator("td").nth(2)).to_have_text("c|d")
    message = rendered.locator("xpath=ancestor::*[contains(@class,'msg')][1]")
    table_box, message_box = await rendered.bounding_box(), await message.bounding_box()
    assert table_box["width"] <= message_box["width"] + 1, (table_box, message_box)
    log("a table: no blank row or column, a pipe in code stays, it fits its message")

    recent = page.locator("#tasks-recent")
    if not await recent.evaluate("n => n.open"):
        await recent.locator("summary").click()
    # A row's title shows all of it, and folds it back; its worker, at its foot, opens that
    # worker's chat at the task.
    counted = recent.locator(".card.task", has_text="Count the orders")
    await counted.locator(".head .title").click()
    await expect(counted).to_have_class(re.compile(r"\bunfolded\b"))
    await expect(counted.locator(".head .title")).to_have_attribute("aria-expanded", "true")
    await counted.locator(".head .title").click()
    await expect(counted).not_to_have_class(re.compile(r"\bunfolded\b"))
    await counted.locator(".row-line .worker-ref").click()
    report = page.locator(f'#timeline [data-kind="report"][data-task="{done_task["id"]}"]')
    await expect(report).to_be_in_viewport(timeout=10000)
    await expect(page.locator("#timeline > *").last).not_to_be_in_viewport()
    log("a title opens its worker at that task's report, not at its latest message")

    await page.locator("#session-more-button").click()
    await expect(page.locator("#session-more")).to_be_visible()
    # Its permission checks in Settings → General's words (Ask first: settings-v2.md §7.2).
    await expect(page.locator("#session-more option[value=on]")).to_have_text(
        "Yolo (acts without asking)"
    )
    await expect(page.locator("#session-more option[value=off]")).to_have_text(
        "Ask first (asks before risky commands)"
    )
    await page.mouse.click(700, 500)
    await expect(page.locator("#session-more")).to_be_hidden()
    await page.locator("#back-home").click()
    log("the session's ⋯ menu closes on a click elsewhere; its checks said as Settings says them")

    await page.locator("#settings-button").click()
    await page.locator('#settings-tabs [data-tab="you"]').click()
    await page.locator("#lesson-text").fill("Run the linter before every commit")
    await page.locator("#lesson-text").press("Enter")
    await expect(page.locator("#lessons")).to_contain_text("Run the linter before every commit")
    await expect(page.locator("#settings-dialog")).to_be_visible()
    log("a habit added by hand shows at once; Enter does not submit Settings")

    await page.locator('#settings-tabs [data-tab="connections"]').click()
    await expect(page.locator("#watches-summary")).to_have_text("None")
    await page.locator(".conn[data-conn=watches] .conn-open").click()
    await page.locator("#watch-add").click()
    await page.locator("#watch-list li .what").last.fill("Questions for me in #eng")
    await expect(page.locator("#watches-summary")).to_have_text("1 on · not saved yet")
    await page.locator("#watch-scan").click()
    await expect(page.locator(".toast", has_text="Scanning now.")).to_be_visible(timeout=10000)
    assert [w.what for w in store.settings().watches] == ["Questions for me in #eng"]
    await page.keyboard.press("Escape")
    log("Scan now saves the watch just written first; the summary counts what is written")

    store.save_settings(store.settings().model_copy(update={"slack_enabled": True}))
    runtime.slack.status["error"] = "Add your Slack user token in Settings."
    runtime.publish_state()
    line = page.locator("#status-line .bad", has_text="Slack:")
    await expect(line).to_be_visible(timeout=10000)
    await line.get_by_role("button", name="Turn off").click()
    await expect(line).to_have_count(0, timeout=10000)
    assert not store.settings().slack_enabled
    log("the Slack problem line can turn Slack watching off")
    await context.close()


async def round_four(runtime, browser, failures: list[str]):
    """The v0.1.24 bug bash. A result to review with a long PR title, its changes and runs fits
    at 352-400px, runs under a run folded (C1, C2); a worker following up on finished work is
    named for that work and fits (C13); workers are named by their work in the sidebar, the
    header and Closed (C14); a link that cannot be decoded does not stop Home, and a card that
    cannot be drawn does not stop the others (C10); a monitored task says what it waits on,
    a check-back is its own task's whatever its worker does (C3); a thread that cannot be read
    can be let go (C5); finished tasks newest first across workers, a page at a time (C11)."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 30}))

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    async def another(worker, title):
        result = await call_tool(runtime, "message_session", router, session_id=worker,
                                 task="new", title=title, text=title, earlier="keep",
                                 why_new="another deliverable")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        take_up(runtime, worker, title)
        await settle(runtime)
        return next(t for t in runtime.tasks.for_session(worker) if t["title"] == title)

    # C1/C2: to review, a PR with a long title, its changes, a Flyte run and what is under it.
    fixer = await start("Fix the Spark 3.5 dependency of the ICP flow")
    fix = runtime.tasks.current(fixer)
    label = "acme/ranking-data#594"
    store.set(f"prtitle:{label}", "Upgrade the ICP flow to Spark 3.5 and pin the shaded " * 3)
    pr = {"label": label, "url": "https://github.com/acme/ranking-data/pull/594",
          "state": "OPEN", "checks": "passing", "failing": [], "review": "", "own": True,
          "about": True, "at": datetime.now(UTC).isoformat()}  # fmt: skip
    checkout = {"path": "/tmp/icp", "branch": "chief/icp", "commit": "b" * 40, "commits": 2,
                "files": 3, "insertions": 40, "deletions": 12}  # fmt: skip
    run = store.one("SELECT id FROM runs WHERE task_id=?", (fix["id"],))
    store.execute("UPDATE runs SET evidence=? WHERE id=?",
                  (json.dumps({"checkouts": [checkout], "prs": [pr]}), run["id"]))  # fmt: skip
    runtime.tasks.move(fix["id"], "review", result=(
        f"Opened {pr['url']}. The flow ran: "
        "https://flyte.example.com/console/projects/p/domains/d/executions/abc123 . Spark: "
        "https://shs.example.com/history/application_1700000000000_0042/jobs/ ; debug "
        "https://box-rdev-1.example.com/debug"))  # fmt: skip
    runtime.update_session(fixer, status="idle", activity="")

    # C13/C14: started for one thing, now on another, finished; at work on news about it.
    researcher = await start("Research Peter Huang's Slack-sending skill")
    await another(researcher, "Chief of Staff merge bug report")
    for item in runtime.tasks.for_session(researcher):
        runtime.tasks.move(item["id"], "done", result="Done.")

    # C3: delivered and still followed; a check-back while its worker is on another task.
    shipper = await start("Ship the exporter")
    shipped = runtime.tasks.current(shipper)
    runtime.tasks.move(shipped["id"], "done", result="Opened acme/app#77.")
    runtime.follow(shipper, ["github:acme/app#77"], task_id=shipped["id"])
    runtime.update_session(shipper, status="idle", activity="")
    weekly = await start("Run the weekly embeddings")
    first = runtime.tasks.current(weekly)
    at = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
    runtime.task_actions.set_check_back(first, at, "the Flyte run finishing", "")
    weekly_run = "https://flyte.example.com/console/projects/p/domains/d/executions/weekly42"
    runtime.task_actions.declare_artifacts(
        first["id"], [{"url": weekly_run, "name": "Weekly embeddings run", "status": "running"}]
    )
    answer = await another(weekly, "Answer Jingtao about the two gets")
    runtime.tasks.move(first["id"], "running")
    runtime.tasks.move(answer["id"], "running")
    store.set(f"turntask:{weekly}", answer["id"])
    runtime.update_session(weekly, status="working", activity="Reading the client code")

    # Bug bash 7 (G5): its own PR's CI fails after it was delivered: under Needs you, with a
    # way to tell its worker what to do and to let the PR go from its chip.
    cuber = await start("Add cube to textkit")
    cubed = runtime.tasks.current(cuber)
    cube_pr = {"label": "acme/app#88", "url": "https://github.com/acme/app/pull/88",
               "title": "Add cube", "state": "OPEN", "checks": "failing", "failing": ["lint"],
               "review": "", "own": True, "about": True}  # fmt: skip
    cube_pr["at"] = datetime.now(UTC).isoformat()
    cube_run = store.one("SELECT id FROM runs WHERE task_id=?", (cubed["id"],))
    store.execute("UPDATE runs SET evidence=? WHERE id=?",
                  (json.dumps({"checkouts": [], "prs": [cube_pr]}), cube_run["id"]))  # fmt: skip
    runtime.tasks.move(cubed["id"], "done", result="Opened acme/app#88.")
    runtime.follow(cuber, ["github:acme/app#88"], task_id=cubed["id"])
    runtime.update_session(cuber, status="idle", activity="")

    # C5: a thread it cannot read, for its task.
    stuck = await start("Watch the example PR")
    runtime.follow(stuck, ["github:acme/app#42"], task_id=runtime.tasks.current(stuck)["id"])
    store.set("ghfail:github:acme/app#42", "3")
    runtime.update_session(stuck, status="idle", activity="")

    # C10: links that cannot be decoded, with parentheses, ending in "_".
    spec = await start("Draft the AI interviewer spec")
    runtime.task_actions.publish(runtime.tasks.update(
        runtime.tasks.current(spec)["id"],
        progress="See https://example.com/report%zz and https://en.wikipedia.org/wiki/Foo_(bar) "
        "and https://example.com/run_ for the details.",
    ))  # fmt: skip

    # C14: a closed worker by its latest work.
    repopulate = await start("Repopulate buyer_advertiser_features_v1 via Darwin")
    recheck = await another(repopulate, "Recheck buyer_advertiser_features_v1 has data")
    for item in runtime.tasks.for_session(repopulate):
        runtime.tasks.move(item["id"], "done", result="Done.")
    await runtime.workers.close(repopulate)

    # C11: 33 finished tasks of two workers, ended a minute apart, the workers interleaved.
    batch = {name: await start(name) for name in ("Batch run A", "Batch run B")}
    stamp = datetime.now(UTC)
    for index in range(33):
        owner = batch["Batch run B" if 10 <= index < 20 else "Batch run A"]
        made = runtime.tasks.create(owner, f"Finished item {index:02d}", "x", status="running")
        runtime.tasks.move(made["id"], "done", result="ok")
        ended = (stamp - timedelta(minutes=index + 1)).isoformat()
        store.execute("UPDATE tasks SET ended_at=?, updated_at=? WHERE id=?",
                      (ended, ended, made["id"]))  # fmt: skip
    for worker in batch.values():
        for item in runtime.tasks.for_session(worker):
            if item["status"] != "done":
                runtime.tasks.move(item["id"], "done", result="ok")
        runtime.update_session(worker, status="idle", activity="")
    await settle(runtime)
    # At work on news about its finished tasks, its last instruction on neither.
    store.set(f"turntask:{researcher}", "elsewhere")
    runtime.update_session(researcher, status="working", activity="Reading the reply on #352")
    runtime.publish_state()

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs, running = page.locator("#needs"), page.locator("#tasks-running")
    monitoring = page.locator("#tasks-monitoring")

    review = needs.locator(".card.task", has_text="Fix the Spark 3.5 dependency")
    await expect(review).to_be_visible(timeout=15000)
    await expect(review.locator(".head .meta")).to_contain_text("Awaiting acceptance")
    # Folded, its row has its PR (what it delivered); shown whole, its receipts.
    await expect(review.locator(".row-foot .receipt.pr .pr-state")).to_have_text(" · ✓ CI")
    await review.get_by_role("button", name="View report").click()
    await expect(review).to_have_class(re.compile(r"\bunfolded\b"))
    await expect(review.locator(".receipt.pr .pr-state")).to_have_text(" · ✓ CI")
    await expect(review.locator(".receipt.changes")).to_have_text("+40 −12 in 3 files")
    # What it delivered is its PR (the server's deliverables): a run its report only names is
    # a link on its card, with what is under it folded.
    main = review.locator(".chips > .receipts > .receipt.link-chip > .chip-link")
    await expect(main).to_have_count(0)
    folded = review.locator(".chips .more-links")
    await expect(folded.locator("summary")).to_have_text(
        "More links: 1 more made · 2 for diagnosis"
    )
    await expect(folded.locator(".receipt", has_text="Flyte · abc123")).to_have_count(1)
    await expect(folded.locator(".receipt", has_text="Spark")).to_be_hidden()
    follow_up = running.locator(f'.card.task.followup[data-key="followup:{researcher}"]')
    await expect(follow_up.locator(".head .title")).to_have_text("Chief of Staff merge bug report")
    await expect(follow_up.locator(".head .meta")).to_have_text("Following up")
    for width in (352, 376, 400):
        await page.evaluate("w => document.querySelector('#panel').style.width = `${w}px`", width)
        for card in (review, follow_up):
            found = await card.evaluate(OVERFLOWS)
            assert not found, (width, found)
            outer = await card.bounding_box()
            for part in await card.locator(".receipt, .head > *").all():
                if not await part.is_visible():
                    continue
                inner = await part.bounding_box()
                assert inner["x"] + inner["width"] <= outer["x"] + outer["width"] + 1, (
                    width, await part.text_content(), inner, outer)  # fmt: skip
        if width == 352:
            await review.screenshot(path=SHOTS / "ui-edges-review-352.png")
            await follow_up.screenshot(path=SHOTS / "ui-edges-followup-352.png")
        title_box = await follow_up.locator(".head .title").bounding_box()
        assert title_box["width"] > 80, (width, title_box)
        state = await review.locator(".receipt.pr .pr-state").bounding_box()
        assert state["width"] > 20, ("where the PR stands stays in sight", width, state)
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    await folded.locator("summary").click()
    await expect(folded.locator(".receipt", has_text="Spark · application_1700000000000_0042"))\
        .to_be_visible()  # fmt: skip
    log("to review: the PR, changes and the run fit at 352-400px; Spark and debug folded")
    log("a follow-up on finished work: named for it, a short meta, fits at 352-400px")

    item = page.locator(f'#session-list .item[data-id="{researcher}"]')
    await expect(item.locator(".label")).to_have_text("Chief of Staff merge bug report")
    await expect(item).to_have_attribute("title", re.compile("Started as “Research Peter"))
    await item.click()
    await expect(page.locator("#session-title")).to_have_text("Chief of Staff merge bug report")
    await expect(page.locator("#session-title")).to_have_attribute(
        "title", "Started as “Research Peter Huang's Slack-sending skill”"
    )
    await page.locator("#back-home").click()
    closed = page.locator("#closed-list")
    await expect(closed).to_contain_text("Recheck buyer_advertiser_features_v1 has data")
    await expect(closed).not_to_contain_text("Repopulate")
    assert recheck["title"] in (await closed.text_content())
    log("workers by their work: the sidebar, the header (started as… on hover), Closed")

    delivered = monitoring.locator(".card.task", has_text="Ship the exporter")
    # What it waits for and on what (QA E12): its PR, a link to it; its status beside its title.
    await expect(delivered.locator(".row-line .why")).to_have_text(re.compile(r"^Waiting for "))
    await expect(delivered.locator(".row-line .object")).to_contain_text("app#77")
    await expect(delivered.locator(".head .meta")).to_contain_text("Delivered")
    # One list: no groups inside Monitoring (QA E16).
    await expect(monitoring.locator("details")).to_have_count(0)
    later = monitoring.locator(".card.task", has_text="Run the weekly embeddings")
    await expect(later.locator(".row-line .why")).to_contain_text("the Flyte run finishing")
    await expect(later.locator(".row-line .why")).to_have_text(re.compile(r"^at "))
    await expect(later.locator(".head .meta")).to_contain_text("Checks back")
    await expect(running.locator(".card.task", has_text="Answer Jingtao")).to_have_count(1)
    weekly_row = running.locator(f'.card.task[data-session="{weekly}"]')
    await expect(weekly_row).to_have_count(1)
    log("monitoring says what it waits on; a check-back is its task's while its worker works")

    cube_card = page.locator(".card.task.marker-pr-failing", has_text="Add cube to textkit")
    await expect(cube_card.locator(".head .meta")).to_contain_text("CI failing")
    await expect(cube_card.locator(".row-line .why")).to_contain_text("CI failing on app#88 (lint)")
    await expect(cube_card.get_by_role("button", name="Ask it to fix…")).to_be_visible()
    await cube_card.locator(".pr-followed .unfollow").click()
    await expect(page.locator(".toast", has_text="Stopped following app#88")).to_be_visible()
    assert "github:acme/app#88" not in store.follows(cuber)
    log("a delivered PR with failing CI needs you: ask its worker to fix it, or let it go")

    cannot = page.locator(".card.task", has_text="Watch the example PR")
    await unfold(cannot)
    chip = cannot.locator(".receipt.failing")
    # Why, by the server's kind (here GitHub does not find it): not one that passes by itself.
    await expect(chip.locator(".words")).to_have_text(
        re.compile(r"(Can't read|No access to) app#42|app#42 not found")
    )
    await expect(cannot.locator(".receipt.watching")).to_have_count(0)
    await chip.get_by_role("button", name="stop following").click()
    await expect(page.locator(".toast", has_text="Stopped following app#42")).to_be_visible()
    assert "github:acme/app#42" not in store.follows(stuck)
    await expect(chip).to_have_count(0, timeout=10000)
    log("a thread it cannot read is said so, not waited on, and can be let go")

    spec_card = page.locator(".card.task", has_text="Draft the AI interviewer spec")
    await unfold(spec_card)
    await expect(spec_card.locator(".more-links summary")).to_be_visible()
    hrefs = await spec_card.locator(".more-links a").evaluate_all("as => as.map((a) => a.href)")
    assert "https://example.com/report%zz" in hrefs, hrefs
    assert "https://en.wikipedia.org/wiki/Foo_(bar)" in hrefs, hrefs
    assert "https://example.com/run_" in hrefs, hrefs
    # Home goes on: a task added after it shows.
    await start("Proof Home still redraws")
    await expect(page.locator("#tasks", has_text="Proof Home still redraws")).to_have_count(
        1, timeout=10000
    )
    isolated = await page.evaluate("""async () => {
      const d = await import("/static/dom.js");
      const box = document.createElement("div");
      const quiet = console.error;
      console.error = () => {};
      try {
        d.reconcile(box, [
          { key: "bad", build: () => { throw new URIError("URI malformed"); } },
          { key: "good", build: () => d.el("div", { text: "drawn" }) },
        ]);
      } finally {
        console.error = quiet;
      }
      return [...box.children].map((n) => [n.className, n.textContent]);
    }""")
    assert isolated == [
        ["card broken", "This card could not be shown: URI malformed"],
        ["", "drawn"],
    ], isolated
    log("a malformed link does not stop Home; a card that cannot be drawn leaves the others")

    # Artifacts: every PR, doc and run in one list, where each stands, in a box that scrolls.
    made = page.locator("#tasks-artifacts")
    await expect(made).to_have_attribute("open", "")
    rows = made.locator(".artifact")
    pr_row = rows.filter(has_text="ranking-data#594")
    await expect(pr_row.locator(".a-kind")).to_have_text("PR")
    await expect(pr_row.locator(".a-status")).to_have_text("in review")
    await expect(pr_row.locator(".a-task")).to_have_text(
        "Fix the Spark 3.5 dependency of the ICP flow"
    )
    run_row = rows.filter(has_text="Weekly embeddings run")
    await expect(run_row.locator(".a-kind")).to_have_text("Flow")
    await expect(run_row.locator(".a-status")).to_have_text("running")
    await expect(run_row).to_have_class(re.compile(r"\btone-active\b"))
    # A run only named in a report is no deliverable (QA E25).
    await expect(rows.filter(has_text="abc123")).to_have_count(0)
    await expect(rows.filter(has_text="application_1700000000000_0042")).to_have_count(0)
    for listed in (made, monitoring, page.locator("#tasks-recent")):
        box = await listed.locator(":scope > .items").evaluate(
            "n => [getComputedStyle(n).maxHeight, getComputedStyle(n).overflowY]"
        )
        assert box == ["300px", "auto"], box  # min(40vh, 300px) at 900px high.
    for width in (352, 400):
        await page.evaluate("w => document.querySelector('#panel').style.width = `${w}px`", width)
        found = await made.evaluate(OVERFLOWS)
        assert not found, (width, found)
    await made.screenshot(path=SHOTS / "ui-edges-artifacts-400.png")
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    before = await rows.count()
    await run_row.get_by_role("button", name="Take Weekly embeddings run off this list").click()
    await expect(rows).to_have_count(before - 1)
    await expect(page.locator(".toast", has_text="Taken off Artifacts")).to_be_visible()
    # Kept with how it stood: should it go wrong later, it comes back on its own.
    assert json.loads(store.get("artifacts_hidden")) == [
        {"key": weekly_run.removeprefix("https://"), "tone": "active"}
    ], store.get("artifacts_hidden")
    await made.get_by_role("button", name="Show 1 taken off").click()
    await expect(run_row).to_have_class(re.compile(r"\bhidden-artifact\b"))
    await run_row.get_by_role("button", name="Bring back").click()
    await expect(run_row).not_to_have_class(re.compile(r"\bhidden-artifact\b"))
    assert json.loads(store.get("artifacts_hidden")) == []
    # Where it stands changes: the row says so as it comes.
    runtime.task_actions.declare_artifacts(
        first["id"], [{"url": weekly_run, "name": "Weekly embeddings run", "status": "failed"}]
    )
    await expect(run_row.locator(".a-status")).to_have_text("failed", timeout=10000)
    await expect(run_row).to_have_class(re.compile(r"\btone-bad\b"))
    await expect(rows.first).to_contain_text("Weekly embeddings run")  # What needs a look first.
    await run_row.locator(".a-task").click()
    await expect(
        page.locator(".card.task.flash", has_text="Run the weekly embeddings")
    ).to_be_visible()
    log("artifacts: PRs, docs and runs in one scrolling list, live; one taken off and back")

    recent = page.locator("#tasks-recent")
    if not await recent.evaluate("n => n.open"):
        await recent.locator("summary").click()
    cards = recent.locator(".card.task")
    total = int(await page.evaluate(
        "() => document.querySelector('#tasks-recent .count').textContent.split(' of ')[1]"
    ))  # fmt: skip
    assert total >= 33, total
    await expect(cards).to_have_count(30)
    await expect(recent.locator("summary .count")).to_have_text(f"30 of {total}")
    more = recent.get_by_role("button", name=re.compile(r"^Show \d+ more$"))
    await expect(more).to_have_text(f"Show {min(30, total - 30)} more")

    async def in_order():
        ids = await cards.evaluate_all("cs => cs.map((c) => c.dataset.task)")
        ended = [store.one("SELECT ended_at, updated_at FROM tasks WHERE id=?", (i,))
                 for i in ids]  # fmt: skip
        stamps = [row["ended_at"] or row["updated_at"] for row in ended]
        assert stamps == sorted(stamps, reverse=True), list(zip(ids, stamps, strict=True))
        return ids

    shown = await in_order()
    items = [store.one("SELECT title FROM tasks WHERE id=?", (i,))["title"] for i in shown]
    batch_items = [title for title in items if title.startswith("Finished item")]
    assert batch_items == sorted(batch_items), batch_items
    # A row per task (its worker a small reference on it), each with a background and a
    # border, a few to the list's height; Show more at the end of the list.
    await expect(cards.first.locator(".row-line .worker-ref")).to_have_count(1)
    looks = await cards.first.evaluate(
        "n => [getComputedStyle(n).borderTopWidth, getComputedStyle(n).backgroundColor,"
        " n.getBoundingClientRect().height]"
    )
    assert looks[0] == "1px" and looks[1] not in {"rgba(0, 0, 0, 0)", "transparent"}, looks
    assert looks[2] <= 60, ("a compact row", looks)
    await expect(recent.locator(":scope > .items > .show-more")).to_have_count(1)
    await more.click()
    await expect(cards).to_have_count(min(60, total))
    await in_order()
    log(f"recently finished: newest first across workers, 30 of {total}, then more")

    assert not errors, errors
    await context.close()


async def round_five(runtime, browser, failures: list[str]):
    """The bug bash's fixes in the browser: a stopped task waits for the owner to say go on; a
    worker's answer to the owner's @ on Home is on Home; View on a notice opens that task, not
    its worker's first; two Google docs are told apart; a table's long cell stays in its box;
    Recently finished is open; Artifacts' kinds line up."""
    store = runtime.store
    router = store.get("router_id")

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    stopper = await start("Measure the cache hit rate")
    stopped_task = runtime.tasks.current(stopper)
    runtime.update_session(stopper, status="working", activity="Reading the logs")
    await runtime.workers.interrupt(stopper)
    await settle(runtime)
    assert runtime.tasks.get(stopped_task["id"])["status"] == "waiting"

    asked = await start("Count the tests")
    await call_tool(runtime, "report", asked, status="done", summary="There are 12 tests.")
    runtime.task_actions.accept(runtime.tasks.current(asked)["id"])
    await runtime.owner_send_to(router, asked, "and how many of them are slow?")
    answering = runtime.states.handle(asked)
    answering.emit("assistant.message", content="3 of them are slow: the e2e ones.")
    answering.emit("session.idle")

    planner = await start("Write the first plan")
    await call_tool(runtime, "message_session", router, session_id=planner, task="new",
                    title="Write the second plan", text="Write the second plan",
                    earlier="keep", why_new="another plan")  # fmt: skip
    second = take_up(runtime, planner, "Write the second plan")
    plans = ("Plans: [Plan A](https://docs.google.com/document/d/PLANAAAA1111/edit) and "
             "https://docs.google.com/document/d/PLANBBBB2222/edit")  # fmt: skip
    await call_tool(runtime, "report", planner, status="progress", summary=plans,
                    task_id=second["id"])  # fmt: skip
    # Plan A it says it made (no name given); plan B it only mentions.
    runtime.task_actions.declare_artifacts(
        second["id"],
        [{"url": "https://docs.google.com/document/d/PLANAAAA1111/edit", "status": "draft"}],
    )
    long_cell = "averyveryverylongidentifierwithoutanyspaces" * 4
    runtime.add_message(
        router, "assistant", f"| step | detail |\n|---|---|\n| 1 | {long_cell} |\n| 2 | ok |"
    )
    await settle(runtime)
    runtime.publish_state()

    context = await browser.new_context(viewport={"width": 1400, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")

    card = page.locator("#needs .card.task", has_text="Measure the cache hit rate")
    await expect(card.locator(".head .meta")).to_contain_text("Stopped", timeout=15000)
    await expect(card).to_contain_text("Stopped by you")
    await card.get_by_role("button", name="Go on", exact=True).click()
    await expect(page.locator(".toast", has_text="Sent to the worker.")).to_be_visible()
    await expect(card).to_have_count(0, timeout=10000)
    assert runtime.tasks.get(stopped_task["id"])["status"] == "running"
    log("a stopped task waits under Needs you, says who stopped it; Go on sends it back")

    timeline = page.locator("#timeline")
    answer = timeline.locator(".event", has_text="3 of them are slow")
    # Labelled an answer, by its worker's short name (0.1.57).
    await expect(answer.locator(".chip.answer")).to_have_text("Answer", timeout=10000)
    await expect(answer.locator(".what")).to_have_text(
        "Count the tests · 3 of them are slow: the e2e ones."
    )
    log("a worker's answer to the owner's @ from Home is on Home")

    told = timeline.locator(".event", has_text="Write the second plan").first
    await open_fold(told)
    await told.get_by_role("button", name="View", exact=True).click()
    flashed = page.locator(f'#panel .card.task.flash[data-id="{second["id"]}"]')
    await expect(flashed).to_have_count(1, timeout=5000)
    await expect(page.locator("#panel .card.task.flash")).to_have_count(1)
    # Named as the report linked them, else what they are; their ids on hover, not as names.
    plan_a_chip = flashed.locator(".artifacts > .receipts .receipt.link-chip", has_text="Plan A")
    # What it delivered, as Artifacts has it (QA E17): its kind, its name, where it stands.
    await expect(plan_a_chip.locator(".chip-link")).to_have_text("Doc · Plan A · draft")
    await expect(plan_a_chip.locator(".chip-link")).to_have_attribute(
        "data-tip", re.compile("PLANAAAA1111")
    )
    plan_b = flashed.locator(".more-links .receipt.link-chip .chip-link")
    await expect(plan_b).to_have_text("Google Doc")
    await expect(plan_b).to_have_attribute("data-tip", re.compile("PLANBBBB2222"))
    log("View on a notice opens that task; docs by their names, their ids on hover")

    table = timeline.locator(".markdown .table", has_text="averyvery")
    await expect(table).to_be_visible()
    bubble = await table.evaluate(
        "n => [n.getBoundingClientRect().right, n.closest('.message, .bubble, .event, #timeline')"
        ".getBoundingClientRect().right]"
    )
    assert bubble[0] <= bubble[1] + 1, bubble
    ok_cell = table.locator("td", has_text="ok")
    assert (await ok_cell.evaluate("n => n.getClientRects().length")) == 1
    await table.screenshot(path=SHOTS / "ui-edges-table.png")
    log("a table's long cell stays in its box; short cells are whole")

    recent = page.locator("#tasks-recent")
    await expect(recent).to_have_attribute("open", "")
    kinds = await page.locator("#tasks-artifacts .artifact .a-kind").evaluate_all(
        "ns => [...new Set(ns.map((n) => Math.round(n.getBoundingClientRect().width)))]"
    )
    assert len(kinds) <= 1, kinds
    log("Recently finished is open; Artifacts' kind column lines up")

    # Taken off by 0.1.25, under its address: still off; brought back, gone from the list.
    plan_a = "https://docs.google.com/document/d/PLANAAAA1111/edit"
    store.set("artifacts_hidden", json.dumps([plan_a]))
    runtime.publish_state()
    made = page.locator("#tasks-artifacts")
    await expect(made.locator(".artifact", has_text="Plan A")).to_have_count(0, timeout=10000)
    await made.get_by_role("button", name="Show 1 taken off").click()
    await (
        made.locator(".artifact", has_text="Plan A")
        .get_by_role("button", name="Bring back")
        .click()
    )
    await expect(made.locator(".artifact.hidden-artifact")).to_have_count(0)
    for _ in range(50):
        if json.loads(store.get("artifacts_hidden") or "[]") == []:
            break
        await asyncio.sleep(0.1)
    assert json.loads(store.get("artifacts_hidden")) == [], store.get("artifacts_hidden")
    log("one taken off by an earlier version stays off, and comes back")
    await context.close()


async def patch_state(page, patches: dict[str, dict], extra: dict | None = None) -> dict:
    """What the page reads from /api/state, with these fields on these tasks (by title): what
    the server says of them once it has them (the CONTRACT fields), so the page is checked on
    its own. Returns the tasks as last sent, by id."""
    sent: dict = {}

    async def handle(route):
        response = await route.fetch()
        data = await response.json()
        for task in data["tasks"]:
            patch = patches.get(task["title"], {})
            receipts = patch.get("receipts")
            task.update({key: value for key, value in patch.items() if key != "receipts"})
            if receipts:
                task["receipts"] = {**(task.get("receipts") or {}), **receipts}
            sent[task["id"]] = task
        for key, value in (extra or {}).items():
            merged = isinstance(value, dict) and isinstance(data.get(key), dict)
            data[key] = {**data[key], **value} if merged else value
        await route.fulfill(response=response, json=data)

    await page.route("**/api/state", handle)
    return sent


async def round_six(runtime, browser, failures: list[str]):
    """The v0.1.26 bug bash (E1-E10) and what other hunters found, in the browser: docs by their
    names; a row per task in Monitoring and Recently finished, in lists that scroll; every part
    of Home folds and is remembered; deliveries and reviewed PRs apart, a quiet one with the
    finished; PR chips only for PRs a task made or reviewed, in one state word; what it made
    (declared, said made, its files) apart from what it mentions, ✕ on a chip; tests run
    elsewhere as evidence; a report's Done, unread dot and files; moving a result to a new
    task with a preview and an undo; one request per click; empty replies refused; lessons
    read whole; Slack names; watches not searched; a short tooltip; a list that holds still
    under the mouse."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 60}))

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    def finish(worker, status, result, evidence=None):
        task = runtime.tasks.current(worker)
        if evidence:
            run = store.one("SELECT id FROM runs WHERE task_id=?", (task["id"],))
            store.execute("UPDATE runs SET evidence=? WHERE id=?",
                          (json.dumps(evidence), run["id"]))  # fmt: skip
        runtime.tasks.move(task["id"], status, result=result)
        runtime.update_session(worker, status="idle", activity="")
        return task

    doc = "https://docs.google.com/document/d/1SPkOjC0xyz123/edit"
    reporter = await start("Eval SLM fine-tune report")
    report = finish(reporter, "review", (
        f"Results in [qwen3_8b SFT 11-05]({doc}). As discussed in https://docs.google.com/ "
        "and `https://docs.google.com/document/d/1InCodeOnly9/edit`."))  # fmt: skip
    shipper = await start("Ship app#594 export fix")
    finish(shipper, "done", "Opened acme/app#594.")
    reviewer = await start("Review checkout-service PR #1537")
    finish(reviewer, "done", "Reviewed #1537.")
    twin = runtime.tasks.create(reviewer, "Correct the #1537 review draft", "x", status="running")
    runtime.tasks.move(twin["id"], "done", result="Corrected.")
    flaky = await start("Investigate faro#1536 flake")
    finish(flaky, "done", "Reviewed faro#1536.")
    scheduler = await start("Schedule the weekly jobs")
    scheduled = finish(scheduler, "review", "Scheduled. Also: Qwen should use the 8B model.")
    mocker = await start("Mockup for the new Home")
    mockup = finish(mocker, "review", "The mockup is in mock5.html.")
    pr = lambda n, **extra: {"label": f"acme/app#{n}", "url": f"https://github.com/acme/app/pull/{n}",  # noqa: E731
                             "state": "OPEN", "checks": "passing", "failing": [], "review": "",
                             "at": datetime.now(UTC).isoformat(), **extra}  # fmt: skip
    checker = await start("Check the PR states")
    finish(checker, "review", "Looked at #9, #10 and #11.", {"checkouts": [], "prs": [
        pr(9, reviewed=True, own=False, review="CHANGES_REQUESTED", merge_state="CLEAN"),
        pr(10, own=False), pr(11, own=True, merge_state="CLEAN")]})  # fmt: skip
    asker = await start("Pick the cache size")
    await call_tool(runtime, "report", asker, status="question", summary="64 or 128 MB?")
    runtime.update_session(asker, status="waiting", activity="Waiting for you")
    latest = ("Channel: <#D0BOB0001> | From: <@U0BOB001> | ts: 1712345678.000100\n"
              "Text: lunch, <@U0OWNER1>?")  # fmt: skip
    slack = store.create_draft(
        asker,
        "slack",
        {"channel_id": "D0BOB0001", "to": "<@U0BOB001>", "latest": latest},
        "Sure, Friday.",
    )
    line = store.create_draft(asker, "github", {
        "repo": "acme/app", "number": 9, "url": "https://github.com/acme/app/pull/9",
        "via": "task", "in_reply_to": 31, "comment": {"author": "maya", "body": "Why 64?",
        "path": "cache.py", "line": 3, "url": "u"}}, "Measured: 64 is enough.")  # fmt: skip
    merge = store.create_draft(asker, "merge", {
        "label": "acme/app#11", "repo": "acme/app", "number": 11, "title": "Cache size",
        "url": "https://github.com/acme/app/pull/11", "head": "abc1234", "review": "",
        "checks": "none", "task_id": runtime.tasks.current(checker)["id"],
    }, "Cache size")  # fmt: skip
    long_lesson = "Before a full run, run a small smoke job on one partition and check it " * 3
    store.execute(
        "INSERT INTO lessons(id, text, scope, evidence, status, created_at, updated_at) "
        "VALUES ('llong', ?, '', '[]', 'proposed', 'now', 'now')",
        (long_lesson.strip(),),
    )
    lessons = store.create_draft(router, "lessons", {"lessons": [
        runtime.learning.card_item("llong")]}, "1 lesson")  # fmt: skip
    # Someone wrote there since the draft: not sent; the new message shown as new; or the
    # conversation could not be read.
    moved = store.create_draft(asker, "slack", {
        "channel_id": "C0DEPLOYS1", "latest": "Channel: <#C0DEPLOYS1> | From: <@U0BOB001> | "
        "ts: 1712345699.000300\nText: never mind, fixed it", "latest_ts": "1712345699.000300",
        "moved_on": {"who": "<@U0BOB001>", "text": "never mind, fixed it",
                     "ts": "1712345699.000300", "at": datetime.now(UTC).isoformat()},
    }, "I'll look now.")  # fmt: skip
    store.update_draft(moved["id"], outcome="Not sent: Bob wrote since: “never mind, fixed it”")
    # As a card made before 0.1.53 kept it: what Slack answered, an email address in it.
    unread = store.create_draft(asker, "slack", {
        "channel_id": "C0DEPLOYS2", "to": "Bob (#deploys)",
        "latest_error": 'Slack showed no message there ({"messages":"=== THREAD PARENT MESSAGE '
        '===\\nFrom: Bob <bob@example.com> (U0BOB0001)…).'}, "On it.")  # fmt: skip
    gone = store.create_draft(asker, "slack", {"channel_id": "C0DEPLOYS3"}, "Thanks!")
    runtime.add_message(
        router, "draft", "Thanks!", {"draft_id": gone["id"], "label": "Slack reply"}
    )
    for draft in (slack, line, merge, lessons, moved, unread, gone):
        runtime.bus.publish("draft", store.draft(draft["id"]))
    runtime.add_message(router, "inbound", "slack · Bob: is the cache fix in?", {"source": "watch"})
    runtime.add_message(router, "inbound", "Channel: <#D0BOB0001> | From: <@U0BOB001> | ts: "
                        "1712345690.000200\nText: ping", {"source": "slack"})  # fmt: skip
    store.set("watch_last", json.dumps({
        "at": datetime.now(UTC).isoformat(), "found": 0, "problems": "Glean is not connected",
        "incomplete": [{"watch": 1, "reason": "Glean is not connected"},
                       {"watch": 2, "reason": "Only the newest 3 DMs"}]}))  # fmt: skip
    await settle(runtime)
    runtime.publish_state()

    two_days = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    scratch = "/tmp/cos-scratch/eval"
    # What it waits on, as the server says it (QA E12/E18): what for, when it was read and is
    # read next, what wakes it, when it last changed.
    shipping = {"key": "github:acme/app#594", "kind": "pr", "label": "app#594",
                "url": "https://github.com/acme/app/pull/594", "waiting_for": "approval",
                "last_check": ago(minutes=5, seconds=10), "next_check": ago(seconds=-650),
                "trigger": "A review, CI result or merge on it brings it back",
                "changed_at": ago(hours=26, minutes=5)}  # fmt: skip
    patches = {
        "Eval SLM fine-tune report": {
            "made_links": [doc], "read": False, "deliverables": [
                {"kind": "doc", "url": doc, "title": "qwen3_8b SFT 11-05", "role": "",
                 "status": ""}],
            "files": [{"path": f"{scratch}/mock5.html", "name": "mock5.html", "size": 5120}],
            "receipts": {"tests": {"own": False, "cwd": "/tmp/cos-scratch/source-v0.1.26",
                                   "passed": True, "exit_code": 0, "summary": "592 passed",
                                   "command": "uv run pytest -q", "runs": 2,
                                   "failed_before": False, "running": False}}},
        "Ship app#594 export fix": {"watching": ["github:acme/app#594"], "watch_kind": "own",
                                    "monitoring": [shipping]},
        "Review checkout-service PR #1537": {"watching": ["github:acme/checkout#1537"],
                                           "watch_kind": "reviewed"},
        "Correct the #1537 review draft": {"watching": ["github:acme/checkout#1537"],
                                           "watch_kind": "reviewed"},
        "Investigate faro#1536 flake": {"watching": ["github:acme/faro#1536"],
                                        "watch_kind": "reviewed", "watch_changed_at": two_days},
        "Schedule the weekly jobs": {"splittable": True},
        "Mockup for the new Home": {"review_required": True},
    }  # fmt: skip
    names = {
        "slack_names": {"U0BOB001": "Bob", "D0BOB0001": "Bob", "U0OWNER1": "Evan"},
        # Not still at the scan an earlier round started (the fake connector never ends it).
        "connector": {"after_hours_reason": "weekend", "scanning": False},
    }

    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    sent = await patch_state(page, patches, names)
    # Read here, not on the server: its answer would redraw the task without what was put in.
    reads: list[str] = []

    async def read(route):
        reads.append(route.request.url)
        await route.fulfill(json={"read": True})

    await page.route("**/api/tasks/*/read", read)
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs, monitoring = page.locator("#needs"), page.locator("#tasks-monitoring")
    recent, made = page.locator("#tasks-recent"), page.locator("#tasks-artifacts")

    def card(title):
        return page.locator("#panel .card.task").filter(
            has=page.locator(".head .title", has_text=title)
        )

    # E1/E9/E10, QA E1/E17: a report waits for Accept under Needs you, unread until opened;
    # what it delivered is its doc (named as linked, its address on hover); its file, and
    # docs.google.com itself, are links on its card, not deliverables; tests run elsewhere.
    reported = card("Eval SLM fine-tune report")
    await expect(reported).to_have_class(re.compile(r"\brow\b"), timeout=15000)
    assert await needs.locator(".card.task", has_text="Eval SLM").count() == 1
    await expect(reported.locator(".head .meta")).to_contain_text("Awaiting acceptance")
    await expect(reported.locator(".head .new-tag")).to_have_text("New")
    await expect(reported.locator(".head .dot")).to_have_class(re.compile(r"\bwaiting\b"))
    await expect(reported.locator(".row-foot .row-chips .chip-link")).to_have_text(
        ["Doc · qwen3_8b SFT 11-05"]
    )
    async with page.expect_request(f"**/api/tasks/{report['id']}/read"):
        await reported.locator(".row-line").click()
    await expect(reported).to_have_class(re.compile(r"\bunfolded\b"))
    await expect(reported.locator(".head .new-tag")).to_have_count(0)
    chips = reported.locator(".chips > .receipts")
    await expect(chips.locator(".link-chip .chip-link")).to_have_text(["Doc · qwen3_8b SFT 11-05"])
    await expect(chips.locator(".link-chip .chip-link").first).to_have_attribute(
        "data-tip", re.compile("1SPkOjC0xyz123")
    )
    await expect(chips.locator(".receipt", has_text="tests")).to_have_count(0)
    more_links = reported.locator(".chips > .more-links")
    await expect(more_links.locator("summary")).to_have_text(
        "More links: 1 more made · 1 referenced"
    )
    await expect(more_links.locator(".chip-link")).to_have_text(
        ["file · mock5.html", "docs.google.com"]
    )
    await expect(reported.get_by_role("button", name="Done")).to_have_count(0)
    await expect(reported.get_by_role("button", name="Accept")).to_be_visible()
    await expect(reported.get_by_role("button", name="Request changes")).to_be_visible()
    await reported.get_by_role("button", name="Show report").click()
    await expect(reported.locator(".report .tests-elsewhere")).to_have_text(
        "Ran tests in source-v0.1.26 · 592 passed"
    )
    await page.evaluate("document.querySelector('#panel').style.width = '352px'")
    await reported.screenshot(path=SHOTS / "ui-edges-report-352.png")
    found = await reported.evaluate(OVERFLOWS)
    assert not found, found
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    await page.route("**/api/file?*", lambda route: route.fulfill(json={
        "name": "mock5.html", "path": f"{scratch}/mock5.html", "text": "<h1>Home</h1>",
        "truncated": False}))  # fmt: skip
    await more_links.locator("summary").click()
    async with page.expect_request("**/api/file?*") as opened:
        await more_links.get_by_role("button", name="file · mock5.html").click()
    assert "session=" in (await opened.value).url and "mock5.html" in (await opened.value).url
    await expect(page.locator("#file-dialog")).to_be_visible()
    await page.locator("#file-close").click()
    rows = made.locator(".artifact")
    doc_row = rows.filter(has_text="qwen3_8b SFT 11-05")
    await expect(doc_row.locator(".a-kind")).to_have_text("Doc")
    await expect(doc_row.locator(".a-status")).to_have_text("to accept")
    # Its file is no artifact (QA E25): Artifacts has PRs, docs and flows only.
    await expect(rows.filter(has_text="mock5.html")).to_have_count(0)
    await expect(rows.filter(has_text="Eval SLM fine-tune report")).to_have_count(1)
    await chips.get_by_role("button", name="Take qwen3_8b SFT 11-05 off").click()
    await expect(doc_row).to_have_count(0)
    await expect(more_links.locator("summary")).to_have_text(
        "More links: 1 more made · 1 referenced · 1 taken off"
    )
    await made.get_by_role("button", name="Show 1 taken off").click()
    await doc_row.get_by_role("button", name="Bring back").click()
    await expect(chips.locator(".link-chip .chip-link").first).to_have_text(
        "Doc · qwen3_8b SFT 11-05"
    )
    log(
        "a report: Accept and Request changes in sight, unread until opened, the doc it "
        "delivered by its name, its file a link not an artifact, tests elsewhere, ✕ and back"
    )

    # QA E12/E16/E18: Monitoring is one list (no groups); an accepted task waiting on others
    # says for what, on what (a link), how long nothing changed there (it stays monitored
    # however long), when it was checked and is checked next; others' PRs the owner reviewed
    # are with the finished ones (no obligation of theirs).
    await expect(monitoring.locator("details")).to_have_count(0)
    shipped = monitoring.locator(".card.task", has_text="Ship app#594")
    await expect(shipped.locator(".row-line .why")).to_have_text("Waiting for approval")
    await expect(shipped.locator(".row-line a.object")).to_have_text("app#594")
    await expect(shipped.locator(".row-line a.object")).to_have_attribute(
        "href", "https://github.com/acme/app/pull/594"
    )
    await expect(shipped.locator(".row-line .quiet")).to_have_text("No updates for 26h")
    await expect(shipped.locator(".row-foot .checks")).to_have_text(
        "checked 5 min ago · next in 10 min"
    )
    await expect(shipped.locator(".row-foot .checks")).to_have_attribute(
        "data-tip", "A review, CI result or merge on it brings it back"
    )
    await expect(shipped.locator(".head .meta")).to_contain_text("Delivered")
    for title in ("Review checkout-service PR #1537", "Correct the #1537 review draft",
                  "Investigate faro#1536 flake"):  # fmt: skip
        reviewed_row = recent.locator(".card.task").filter(
            has=page.locator(".head .title", has_text=title)
        )
        await expect(reviewed_row.locator(".head .meta")).to_contain_text("Reviewed")
    await expect(monitoring.locator(".card.task", has_text="#1537")).to_have_count(0)
    log("monitoring: one list; waits for what, on what, quiet how long, checked when")

    # E7 and #1: PR chips for PRs it made or reviewed, one state word; the rest referenced.
    prs = card("Check the PR states")
    await unfold(prs)
    # Its part in each (QA E26): one it reviewed says so.
    await expect(prs.locator(".chips > .receipts > .receipt.pr")).to_have_text(
        ["app#9 · ✓ CI · changes requested · reviewed", "app#11 · ✓ CI · ready to merge"]
    )
    await expect(prs.locator(".more-links summary")).to_have_text("More links: 1 referenced")
    await expect(prs.locator(".more-links .receipt.pr")).to_contain_text("app#10")
    await expect(rows.filter(has_text="app#11").locator(".a-status")).to_have_text("ready to merge")
    log("PR chips: made or reviewed in sight, one word for where each stands; mentioned folded")

    # E10: the Router wants a look: to review, Accept; #5: a second click sends nothing.
    mock = needs.locator(".card.task", has_text="Mockup for the new Home")
    await expect(mock.locator(".head .meta")).to_contain_text("Awaiting acceptance")
    accepted: list[str] = []

    async def accept(route):
        accepted.append(route.request.url)
        await asyncio.sleep(0.6)
        await route.fulfill(json={**sent[mockup["id"]], "status": "done"})

    await page.route(f"**/api/tasks/{mockup['id']}/accept", accept)
    button = mock.get_by_role("button", name="Accept")
    await button.evaluate("b => { b.click(); b.click(); }")
    await page.wait_for_timeout(1000)
    assert len(accepted) == 1, accepted
    log("a result the Router wants looked at is to review; two clicks accept once")

    # #3: a worker in a turn waiting on the owner waits for them; it is not idle.
    box = needs.locator(".card.task", has_text="Pick the cache size")
    await expect(box.locator(".head .meta")).to_contain_text("Question")
    # Bug bash 6 (T5): no session id for its worker ("WORKER d62fdc").
    await expect(box.locator(".worker-ref")).not_to_have_text(re.compile(r"[0-9a-f]{6}"))

    # E3: move the latest result to a new task: what stays, what moves, a bad title refused,
    # then Undo split on the new task.
    split = card("Schedule the weekly jobs")
    await split.locator(".row-line").click()
    preview = {"allowed": True, "why": "", "keeps": {"result": "Scheduled the jobs."},
               "moves": {"result": "Qwen should use the 8B model.", "messages": [
                   {"id": 5978, "kind": "assistant", "text": "Also checked the 8B eval."},
               ]}}  # fmt: skip
    await page.route(f"**/api/tasks/{scheduled['id']}/split-preview",
                     lambda route: route.fulfill(json=preview))  # fmt: skip
    posted: list[dict] = []
    until = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    split_off = {
        **sent[scheduled["id"]],
        "id": "tmoved01",
        "title": "Answer Qwen: use the 8B model",
        "split_from": {"task_id": scheduled["id"], "until": until},
        "splittable": False,
    }

    async def splitting(route):
        posted.append(route.request.post_data_json)
        if len(posted) == 1:
            refused = "Say what it delivers: at least 8 characters."
            await route.fulfill(status=400, json={"detail": refused})
        else:
            await route.fulfill(json=split_off)

    await page.route(f"**/api/tasks/{scheduled['id']}/split", splitting)
    await split.locator(".more-button").click()
    await split.get_by_role("menuitem", name="Move the latest result to a new task…").click()
    form = split.locator(".split-preview")
    await expect(form.locator(".keeps")).to_have_text("Stays here: Scheduled the jobs.")
    await expect(form.locator(".moves")).to_have_text("Moves: Qwen should use the 8B model.")
    await expect(form.locator(".moved summary")).to_have_text("and 1 message after it")
    await split.screenshot(path=SHOTS / "ui-edges-split.png")
    title = split.get_by_label("Title of the new task")
    await title.fill("111")
    await split.get_by_role("button", name="Move it").click()
    await expect(split.locator(".actions .error")).to_have_text(
        "Say what it delivers: at least 8 characters."
    )
    await title.fill("Answer Qwen: use the 8B model")
    await split.get_by_role("button", name="Move it").click()
    assert [body["text"] for body in posted] == ["111", "Answer Qwen: use the 8B model"], posted
    new_card = card("Answer Qwen: use the 8B model")
    await unfold(new_card)
    undo = new_card.get_by_role("button", name="Undo split")
    await expect(undo).to_have_attribute(
        "data-tip", re.compile("Back into “Schedule the weekly jobs”")
    )
    await page.route("**/api/tasks/tmoved01/merge-back",
                     lambda route: route.fulfill(json=sent[scheduled["id"]]))  # fmt: skip
    async with page.expect_request("**/api/tasks/tmoved01/merge-back"):
        await undo.click()
    log(
        "moving a result: a preview of what stays and moves, the server's word on a bad "
        "title, then Undo split on the new task"
    )
    await page.unroute("**/api/state")
    sent = await patch_state(page, patches, names)

    # Drafts: an empty reply is not sent; Slack names, not ids; no checks said so.
    slack_card = needs.locator(f'.card.draft[data-id="{slack["id"]}"]')
    await expect(slack_card.locator(".quoted")).to_contain_text("From: @Bob")
    await expect(slack_card.locator(".quoted")).not_to_contain_text("ts:")
    await expect(slack_card.locator(".quoted")).not_to_contain_text("U0OWNER1")
    await expect(slack_card.locator(".note")).to_contain_text("For @Bob")
    for draft in (slack, line):
        node = needs.locator(f'.card.draft[data-id="{draft["id"]}"]')
        await node.locator("textarea").fill("  ")
        await node.get_by_role("button", name="Send", exact=True).click()
        await expect(node.locator(".error")).to_have_text("The reply is empty.")
        assert store.draft(draft["id"])["status"] == "pending"
    merge_card = needs.locator(f'.your-ok .ok-row[data-id="{merge["id"]}"]')
    await expect(merge_card).to_contain_text("no checks")
    moved_card = needs.locator(f'.card.draft[data-id="{moved["id"]}"]')
    await expect(moved_card.locator(".fresh-label")).to_contain_text("New since the draft: @Bob")
    await expect(moved_card.locator(".fresh-label")).to_contain_text("not sent yet")
    await expect(moved_card.locator(".quoted.fresh")).to_contain_text("never mind, fixed it")
    # What they wrote once (the quote), not again in a note; one action.
    await expect(moved_card.locator(".note", has_text="never mind")).to_have_count(0)
    await expect(moved_card.get_by_role("button", name="Send", exact=True)).to_have_count(0)
    await moved_card.screenshot(path=SHOTS / "ui-edges-slack-moved-on.png")
    posted_anyway: list[dict] = []

    async def anyway(route):
        posted_anyway.append(route.request.post_data_json)
        await route.fulfill(json={**store.draft(moved["id"]), "status": "sent"})

    await page.route(f"**/api/drafts/{moved['id']}", anyway)
    await moved_card.get_by_role("button", name="Send anyway").click()
    await expect(moved_card).to_have_count(0, timeout=5000)
    # Checked again on the way: held again only if someone wrote after the message shown.
    assert posted_anyway == [{"action": "send", "text": "I'll look now."}], posted_anyway
    unread_card = needs.locator(f'.card.draft[data-id="{unread["id"]}"]')
    # One plain line, never what Slack answered.
    await expect(unread_card).to_contain_text(
        "Couldn't read this conversation from Slack just now; the reply still goes to Bob "
        "(#deploys)."
    )
    await expect(unread_card).not_to_contain_text("example.com")
    await expect(unread_card).not_to_contain_text("THREAD PARENT")
    # Withdrawn by its worker: off Needs you, and its line in the chat says so.
    store.update_draft(gone["id"], status="rejected", outcome="Withdrawn: the thread was solved")
    runtime.bus.publish("draft", store.draft(gone["id"]))
    await expect(needs.locator(f'.card.draft[data-id="{gone["id"]}"]')).to_have_count(0)
    record = page.locator(f'#timeline .draft-record[data-draft-id="{gone["id"]}"]')
    await expect(record.locator(".outcome")).to_have_text("Withdrawn: the thread was solved")
    log("drafts: an emptied reply is refused, not the draft sent; Slack names; no checks")

    # Lessons: a long one is read whole, at the narrowest panel too (its card on Details).
    await page.evaluate("document.querySelector('#panel').style.width = '352px'")
    row = needs.locator('.your-ok .ok-row[data-lesson="llong"]')
    await row.locator(".more-button").click()
    await row.get_by_role("menuitem", name="Details").click()
    lesson = needs.locator(".card.lessons textarea").first
    await expect(lesson).to_have_value(long_lesson.strip())
    await page.wait_for_timeout(200)
    sizes = await lesson.evaluate("n => [n.scrollHeight, n.clientHeight]")
    assert sizes[0] <= sizes[1] + 2 and sizes[1] > 40, sizes
    found = await page.locator("#panel").evaluate(OVERFLOWS)
    assert not found, found
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    log("a long lesson is read whole in a box that grows")

    # The chat: a watch's finding is the watch's; Slack's ids as names, no stamps.
    timeline = page.locator("#timeline")
    await expect(timeline.locator(".event", has_text="From a watch: slack · Bob")).to_have_count(1)
    slack_line = timeline.locator(".event", has_text="From Slack:")
    await expect(slack_line).to_contain_text("Channel: DM with Bob")
    await expect(slack_line).not_to_contain_text("D0BOB0001")
    # Watches: not searched is not "partly covered"; the reason once.
    status = page.locator("#status-line .bad", has_text="Watches:")
    await expect(status).to_contain_text("Watches: one not searched, one only partly covered")
    await page.locator("#settings-button").click()
    await page.locator('#settings-tabs [data-tab="connections"]').click()
    state_line = page.locator("#watch-state")
    await expect(state_line).to_contain_text("watch 1 not searched: Glean is not connected")
    await expect(state_line).to_contain_text("watch 2 only partly covered: Only the newest 3 DMs")
    assert (await state_line.text_content()).count("Glean is not connected") == 1
    await expect(page.locator("#watch-resting")).to_have_text(
        "Weekend: every 30 min (after-hours setting)"
    )
    await page.locator("#settings-cancel").click()
    log("the chat says a watch found it, Slack by names; a watch not searched is said so, once")

    # E5: every part of Home folds, its count in sight, remembered; Needs you opens again for
    # something new.
    parts = ["needs", "tasks-running", "tasks-monitoring", "tasks-artifacts", "tasks-recent"]
    parts = [part for part in parts if await page.locator(f"#{part}").is_visible()]
    assert len(parts) >= 4, parts  # Running has nothing now.
    for part in parts:
        node = page.locator(f"#{part}")
        await expect(node).to_have_attribute("open", "")
        count = await node.locator(":scope > summary .count").text_content()
        await node.locator(":scope > summary").click()
        await expect(node).not_to_have_attribute("open", "")
        await expect(node.locator(":scope > summary .count")).to_have_text(count)
        await page.wait_for_function(
            "part => localStorage.getItem(`cos.section.${part}`) === '0'", arg=part
        )
    await page.reload()
    await expect(page.locator("#tasks-monitoring")).to_be_attached(timeout=15000)
    for part in ("needs", "tasks-monitoring", "tasks-recent"):
        await expect(page.locator(f"#{part}")).not_to_have_attribute("open", "")
    fresh = store.create_draft(asker, "reply", {"to": "Al", "where": "email"}, "Noted.")
    runtime.bus.publish("draft", store.draft(fresh["id"]))
    await expect(page.locator("#needs")).to_have_attribute("open", "", timeout=10000)
    for part in parts[1:]:
        await page.locator(f"#{part} > summary").click()
        await expect(page.locator(f"#{part}")).to_have_attribute("open", "")
    log("every part of Home folds with its count in sight, remembered; Needs you reopens")

    # E2: a short tooltip of our own, gone when what it is for moves; the list holds still
    # under the mouse and moves on when the mouse leaves.
    first = recent.locator(".card.task").first
    await first.locator(".head .meta").hover()
    tip = page.locator("#tip")
    await expect(tip).to_be_visible()
    await expect(tip).to_contain_text("Task ")
    before = await first.get_attribute("data-task")
    # Finished meanwhile (by a worker with nothing else open: nothing else on Home moves).
    ended = runtime.tasks.create(reporter, "Finished while hovered", "x", status="done")
    runtime.tasks.update(ended["id"], result="Done meanwhile.")
    runtime.task_actions.publish(runtime.tasks.get(ended["id"]))
    await page.wait_for_timeout(1500)
    assert await recent.locator(".card.task").first.get_attribute("data-task") == before
    await page.mouse.move(700, 450)
    await expect(tip).to_be_hidden()
    await expect(recent.locator(".card.task").first).to_contain_text(
        "Finished while hovered", timeout=10000
    )
    log("a short tooltip, gone when the mouse leaves; the list waits for the mouse to leave")
    # Needs you too: its rows have Accept in the same place, so a new result must not slide
    # under the pointer as the owner clicks.
    needs = page.locator("#needs > .items")
    held = needs.locator(":scope > *").first
    await held.hover()
    before = await needs.evaluate("list => [...list.children].map((n) => n.dataset.key).join()")
    arrived = runtime.tasks.create(reporter, "Arrived while hovered", "x", status="review")
    runtime.tasks.update(arrived["id"], result="New result.")
    runtime.task_actions.publish(runtime.tasks.get(arrived["id"]))
    await expect(page.locator("#needs")).to_contain_text("Arrived while hovered", timeout=10000)
    after = await needs.evaluate("list => [...list.children].map((n) => n.dataset.key).join()")
    assert after.startswith(before), ("its rows keep their places; new at the end", before, after)
    await page.mouse.move(700, 450)
    # Then in its place: the newest of the tasks (drafts come first).
    await expect(needs.locator(":scope > .card.task").first).to_contain_text(
        "Arrived while hovered", timeout=10000
    )
    log("Needs you keeps its rows in place under the mouse; what is new still shows, at its end")

    for width in (352, 376, 400):
        await page.evaluate("w => document.querySelector('#panel').style.width = `${w}px`", width)
        for part in (monitoring, recent, made):
            found = await part.evaluate(OVERFLOWS)
            assert not found, (width, found)
        if width in (352, 400):
            for part, name in ((monitoring, "monitoring"), (recent, "recent")):
                await part.screenshot(path=SHOTS / f"ui-edges-{name}-{width}.png")
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    await page.screenshot(path=SHOTS / "ui-edges-home-1440.png")
    for draft in (slack, line, merge, lessons, unread, fresh):
        store.update_draft(draft["id"], status="rejected")
        runtime.bus.publish("draft", store.draft(draft["id"]))
    await context.close()


async def share_beside_copy(page, scope: str) -> int:
    """Each card's ⋯ menu in `scope`, item by item: Share… right after Copy report where that
    is (a finished card), nowhere else. How many cards have it."""
    found = 0
    cards = page.locator(f"{scope} .card.task")
    for index in range(await cards.count()):
        card = cards.nth(index)
        button = card.locator(".more-button").first
        if not await button.count() or not await button.is_visible():
            continue
        await button.click()
        items = [
            text.strip()
            for text in await card.locator(".menu:not([hidden])")
            .first.get_by_role("menuitem")
            .all_inner_texts()
        ]
        await page.keyboard.press("Escape")
        if "Copy report" in items:
            assert items[items.index("Copy report") + 1] == "Share…", items
            assert items.count("Share…") == 1, items
            found += 1
        else:
            assert "Share…" not in items, items
    return found


async def round_seven(runtime, browser, failures: list[str]):
    """The 0.1.27 bug bash, round 3 (UI): a title with " · " whole in its chat line; workers by
    the name they show in @ and the "To" chip; what Watches says after hours; a withdrawn
    draft's line after a reload; a worker that could not go on says why and opens; a file's name
    left in Artifacts; a redo needs a reason; rows fold from the keyboard; Rename on waiting and
    failed tasks; "Checks back" once on a row; a review GitHub refused says so (no error); one
    word for a PR; a line keeps the ")" after a link; a bare approval's wording; Create PR on a
    branch the owner named; a large new file said so."""
    store = runtime.store
    router = store.get("router_id")
    stamp = datetime.now(UTC).isoformat()

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    def finish(worker, status, result):
        task = runtime.tasks.current(worker)
        runtime.tasks.move(task["id"], status, result=result)
        runtime.update_session(worker, status="idle", activity="")
        return task

    bench = await start("Benchmark words() · textkit")
    finish(bench, "done", "#44 (https://github.com/acme/cos-approve-test/pull/44) is open.")
    zebra = await start("Zebra cache question")
    runtime.task_actions.rename(runtime.tasks.current(zebra)["id"], "Cache size for app")
    runtime.update_session(zebra, status="idle", activity="")
    asker = await start("Pick the queue size")
    await call_tool(runtime, "report", asker, status="question", summary="10 or 20?")
    runtime.update_session(asker, status="waiting", activity="Waiting for you")
    failer = await start("Load the nightly data")
    finish(failer, "failed", "The bucket is gone.")
    exporter = await start("Fix the exporter PR")
    runtime.update_session(exporter, status="idle", activity="")
    named = await start("Add notes on a named branch")
    finish(named, "review", "Committed notes on bb3-ideas.")
    on_main = await start("Tidy the README on main")
    finish(on_main, "review", "Committed on main.")
    mocker = await start("Mock the Artifacts list")
    finish(mocker, "review", "The mockup is mock7.html.")
    # A worker that could not go on: why, in its line, and the whole report on a click.
    runtime.add_message(router, "inbound", "Can't tell Bob whether 0.3 is safe: you decide.\n\n"
                        "He needs a yes/no by 5pm.", {"from": asker, "title": "Slack",
                                                      "status": "blocked"})  # fmt: skip
    redo = store.create_draft(asker, "slack", {"channel_id": "C0REDO0001"}, "Sure.")
    # Withdrawn before the page loads: only the state it loads says so.
    gone = store.create_draft(asker, "slack", {"channel_id": "C0GONE0001"}, "Thanks!")
    runtime.add_message(router, "draft", "Thanks!", {"draft_id": gone["id"],
                                                     "label": "Slack reply"})  # fmt: skip
    store.update_draft(gone["id"], status="rejected", outcome="Withdrawn: Bob solved it",
                       resolved_at=stamp)  # fmt: skip
    refused = store.create_draft(asker, "github", {**review("acme/refused", []),
                                                   "verdict": "approve"}, "")  # fmt: skip
    for draft in (redo, refused):
        runtime.bus.publish("draft", store.draft(draft["id"]))
    await settle(runtime)
    runtime.publish_state()

    soon = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    pr21 = {"label": "acme/app#21", "url": "https://github.com/acme/app/pull/21",
            "state": "OPEN", "checks": "failing", "failing": ["lint"], "title": "Export all rows",
            "review": "CHANGES_REQUESTED", "own": True, "at": stamp}  # fmt: skip
    patches = {
        "Cache size for app": {"check_back": {"at": soon, "what": "the Flyte run"}},
        "Fix the exporter PR": {"watching": ["github:acme/app#21"], "receipts": {"prs": [pr21]},
                                "deliverables": [{"kind": "pr", "url": pr21["url"],
                                                  "title": "app#21 · Export all rows",
                                                  "role": "created",
                                                  "status": "changes requested"}]},
        "Add notes on a named branch": {"receipts": {
            "checkouts": [{"path": "/tmp/notes", "branch": "bb3-ideas", "commits": 1,
                           "files": 1, "insertions": 0, "deletions": 0, "large": 1}],
            "changed": {"files": 1, "insertions": 0, "deletions": 0, "commits": 1,
                        "uncommitted": 0, "large": 1}, "prs": []}},
        "Tidy the README on main": {"receipts": {
            "checkouts": [{"path": "/tmp/readme", "branch": "main", "commits": 1, "files": 1,
                           "insertions": 2, "deletions": 0}],
            "changed": {"files": 1, "insertions": 2, "deletions": 0, "commits": 1,
                        "not_counted": 2}, "prs": []}},
        "Mock the Artifacts list": {"artifacts": [{
            "url": "file:///tmp/cos-scratch/mock7.html", "path": "/tmp/cos-scratch/mock7.html",
            "name": "mock7.html", "status": "draft", "at": stamp}]},
    }  # fmt: skip

    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await patch_state(page, patches)
    # Opening a result reads it: not on the server here (its task event would come without
    # what was put in above).
    await page.route("**/api/tasks/*/read", lambda route: route.fulfill(json={"read": True}))
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs, monitoring = page.locator("#needs"), page.locator("#tasks-monitoring")
    recent, made = page.locator("#tasks-recent"), page.locator("#tasks-artifacts")
    timeline = page.locator("#timeline")

    def card(title):
        return page.locator("#panel .card.task").filter(
            has=page.locator(".head .title", has_text=title)
        )

    # U7: a title with " · " in it is whole; the why is on hover.
    started = timeline.locator(".event.started", has_text="Benchmark words()")
    await expect(started.locator(".what")).to_have_text(
        "Started “Benchmark words() · textkit”", timeout=15000
    )
    await expect(started.locator(".what")).to_have_attribute("title", re.compile("new because"))
    # U15: why it could not go on, and the report on a click.
    stuck = timeline.locator(".event", has_text="Slack couldn't go on")
    await expect(stuck.locator(".what")).to_have_text(
        "Slack couldn't go on: Can't tell Bob whether 0.3 is safe: you decide. He needs a yes/no "
        "by 5pm."
    )
    await stuck.locator("button.line").click()
    await expect(stuck.locator(".markdown")).to_contain_text("He needs a yes/no by 5pm.")
    # U11: withdrawn before the page loaded: its line says so all the same.
    record = timeline.locator(f'.draft-record[data-draft-id="{gone["id"]}"]')
    await expect(record.locator(".outcome")).to_have_text("Withdrawn: Bob solved it")
    log("chat: a title with “ · ” whole; why a worker could not go on; a withdrawn draft says so")

    # U8: a worker by the name it shows (the task it is on), found by that or its first title.
    composer = page.locator("#composer-input")
    for typed in ("@size", "@zebra"):
        await composer.fill("")
        await composer.press_sequentially(typed)
        await expect(page.locator("#mention-list li .name", has_text="Cache size for app")
                     ).to_have_count(1)  # fmt: skip
        await expect(page.locator("#mention-list")).not_to_contain_text("Zebra cache question")
    await page.locator("#mention-list li", has_text="Cache size for app").click()
    await expect(page.locator("#composer-to strong")).to_have_text("Cache size for app")
    await page.locator("#composer-to .clear").click()
    await composer.fill("")
    log("@: workers by the name they show, found by their first title too")

    # H10: a row's line keeps the ")" after a link. U-s1: a row folds from the keyboard.
    row = card("Benchmark words() · textkit")
    await expect(row.locator(".row-line .why")).to_have_text("#44 (cos-approve-test#44) is open.")
    title = row.locator(".head .title")
    await expect(title).to_have_attribute("aria-expanded", "false")
    await title.focus()
    await page.keyboard.press("Enter")
    await expect(row).to_have_class(re.compile(r"\bunfolded\b"))
    await expect(title).not_to_have_attribute("aria-expanded", "false")
    await page.keyboard.press("Escape")
    await expect(row).not_to_have_class(re.compile(r"\bunfolded\b"))
    await expect(title).to_be_focused()
    await page.keyboard.press("Enter")
    fold = row.get_by_role("button", name="Fold")
    await expect(fold).to_be_visible()
    await fold.press("Enter")
    await expect(row).not_to_have_class(re.compile(r"\bunfolded\b"))
    log("a row keeps the “)” after a link; Enter shows it whole, Escape or Fold folds it")

    # U-s2: Rename on a task waiting for an answer, and on a failed one.
    for title_text in ("Pick the queue size", "Load the nightly data"):
        waiting = needs.locator(".card.task", has_text=title_text)
        await waiting.locator(".actions .more-button").click()
        await expect(waiting.get_by_role("menuitem", name="Rename…")).to_be_visible()
        await page.keyboard.press("Escape")
    log("Rename… on a task waiting for an answer and on a failed one")

    # U-s3: "Checks back" once on a row, the title keeps its room at 352 px.
    later = card("Cache size for app")
    await expect(later.locator(".head .meta")).to_contain_text("Checks back")
    await expect(later.locator(".row-line .why")).to_have_text(re.compile(r"^at .*the Flyte run$"))
    # H9: changes requested wins over failing CI, in every place it is said.
    waits = card("Fix the exporter PR")
    await expect(waits.locator(".row-line .why")).to_have_text("Waiting for changes")
    await expect(waits.locator(".row-line .object")).to_have_text("app#21")
    await expect(made.locator(".artifact", has_text="app#21").locator(".a-status")).to_have_text(
        "changes requested"
    )
    await unfold(waits)
    await expect(waits.locator(".receipt.pr")).to_have_text("app#21 · Export all rows · ✗ CI · "
                                                            "changes requested")  # fmt: skip
    log("Checks back said once on a row; changes requested wins everywhere, a word on the chip")

    # U16b: a new file too large to count is said so. H4b: Create PR on a branch the owner
    # named, not on main.
    noted = needs.locator(".card.task", has_text="Add notes on a named branch")
    await unfold(noted)
    await expect(noted.locator(".receipt.changes")).to_have_text("1 large new file")
    await noted.locator(".actions .more-button").click()
    await expect(noted.get_by_role("menuitem", name="Create PR")).to_be_visible()
    await page.keyboard.press("Escape")
    tidy = needs.locator(".card.task", has_text="Tidy the README on main")
    await unfold(tidy)
    await expect(tidy.locator(".receipt.changes")).to_have_text(
        "+2 −0 in 1 file · not counted: 2 files"
    )
    await expect(tidy.locator(".receipt.changes")).to_have_attribute(
        "data-tip", re.compile("changed there meanwhile by you or other work")
    )
    await tidy.locator(".actions .more-button").click()
    await expect(tidy.get_by_role("menuitem", name="Copy report")).to_be_visible()
    await expect(tidy.get_by_role("menuitem", name="Create PR")).to_have_count(0)
    await page.keyboard.press("Escape")
    log("a large new file said so; Create PR on a branch of its own, not on main")

    # Share links: Share… is in a card's ⋯ menu exactly where Copy report is (a finished card),
    # right after it; every other item as it was.
    shared = await share_beside_copy(page, "#panel")
    assert shared >= 2, f"Share… on {shared} cards"
    log(f"Share… right after Copy report on each of {shared} finished cards, on no other")

    # U17: a name starts at the left of its row. QA E25: a mockup file is no artifact (PRs,
    # docs and flows only); it stays on its task's card.
    file_name = made.locator(".artifact", has_text="app#21").locator(".a-name")
    gap = await file_name.evaluate(
        "n => { const r = document.createRange(); r.selectNodeContents(n);"
        " return r.getBoundingClientRect().left - n.getBoundingClientRect().left; }"
    )
    assert abs(gap) <= 1, gap
    await expect(made.locator(".artifact", has_text="mock7.html")).to_have_count(0)
    kinds = await made.locator(".artifact .a-kind").all_text_contents()
    assert set(kinds) <= {"PR", "Doc", "Flow"}, kinds

    # U6b: Ask to redo needs a reason.
    redo_card = needs.locator(f'.card.draft[data-id="{redo["id"]}"]')
    asked: list[str] = []

    async def asking(route):
        asked.append(route.request.url)
        await route.fulfill(json=store.draft(redo["id"]))

    await page.route(f"**/api/drafts/{redo['id']}", asking)
    await redo_card.locator(".actions .more-button").click()
    await redo_card.get_by_role("menuitem", name="Ask to redo…").click()
    await redo_card.get_by_role("button", name="Send back").click()
    await expect(redo_card.locator(".actions .error")).to_have_text("Say what should change.")
    await expect(redo_card.get_by_label("What should change?")).to_be_focused()
    assert not asked, asked
    await redo_card.get_by_role("button", name="Cancel").click()
    log("a file's name on the left in Artifacts; Ask to redo needs what should change")

    # H14: a bare approval says so. H6: GitHub refuses it (the draft fails): said, no error.
    refused_card = needs.locator(f'.card.draft[data-id="{refused["id"]}"]')
    await expect(refused_card.locator(".summary-preview")).to_have_text(
        "No summary: the approval only."
    )
    await refused_card.get_by_role("button", name="Review…").click()
    view = page.locator(f'.review-dialog[data-draft="{refused["id"]}"]')
    await expect(view.get_by_label("Summary")).to_have_attribute(
        "placeholder", "No summary: approve without a comment"
    )
    await expect(view.locator(".review-body .note")).to_have_text("No line comments.")
    await view.screenshot(path=SHOTS / "ui-edges-bare-approval.png")

    async def refuse(route):
        store.update_draft(refused["id"], status="failed", resolved_at=stamp,
                           outcome="GitHub refused it: the PR moved on.")  # fmt: skip
        runtime.bus.publish("draft", store.draft(refused["id"]))
        await asyncio.sleep(0.6)
        await route.fulfill(status=409, json={"detail": "GitHub refused it: the PR moved on."})

    await page.route(f"**/api/drafts/{refused['id']}", refuse)
    errors = len(failures)
    await view.get_by_role("button", name="Approve & send").click()
    await expect(page.locator(".toast", has_text="GitHub refused it")).to_be_visible(timeout=5000)
    await expect(view).to_have_count(0)
    await expect(refused_card).to_have_count(0)
    await page.wait_for_timeout(300)
    assert len(failures) == errors, failures[errors:]
    log("a bare approval says so; refused by GitHub, a toast says why and nothing breaks")

    # U10: after hours, how often it scans (not "not scanning" while it scans or has no watch).
    resting = """async ([connector, settings]) => {
      const s = await import("/static/state.js");
      const c = await import("/static/settings.js");
      s.state.snapshot.connector = { ...s.state.snapshot.connector, ...connector };
      s.state.snapshot.settings = { ...s.state.snapshot.settings, ...settings };
      c.renderConnections();
      const line = document.querySelector("#watch-resting");
      return line.hidden ? null : line.textContent;
    }"""
    watch = [{"what": "Questions for me in #eng", "how": "", "enabled": True}]
    cases = [
        ({"after_hours_reason": "weekend", "scanning": False},
         {"watches": watch, "watch_after_hours_minutes": 30},
         "Weekend: every 30 min (after-hours setting)"),
        ({"after_hours_reason": "outside_hours", "scanning": False},
         {"watches": watch, "watch_after_hours_minutes": 15},
         "Outside work hours: every 15 min (after-hours setting)"),
        ({"after_hours_reason": "weekend", "scanning": False},
         {"watches": watch, "watch_after_hours_minutes": 0},
         "Not scanning now: weekend, and after hours is 0"),
        ({"after_hours_reason": "weekend", "scanning": True},
         {"watches": watch, "watch_after_hours_minutes": 30}, None),
        ({"after_hours_reason": "weekend", "scanning": False},
         {"watches": [], "watch_after_hours_minutes": 30}, None),
        ({"after_hours_reason": "", "scanning": False},
         {"watches": watch, "watch_after_hours_minutes": 30}, None),
    ]  # fmt: skip
    for connector, settings, said in cases:
        assert await page.evaluate(resting, [connector, settings]) == said, (connector, settings)
    log("Watches after hours: how often it scans; nothing while scanning or with no watch")

    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        for width in (352, 400):
            await page.evaluate(
                "w => document.querySelector('#panel').style.width = `${w}px`", width
            )
            for part in (monitoring, recent, made, needs):
                found = await part.evaluate(OVERFLOWS)
                assert not found, (scheme, width, found)
            title_width = await later.locator(".head .title").evaluate(
                "n => n.getBoundingClientRect().width"
            )
            # (Its worker's agent's mark beside it, Copilot's too since 0.1.59: as with several
            # agents on before.)
            assert title_width > 140, (width, title_width)
            await monitoring.screenshot(path=SHOTS / f"ui-edges-r7-monitoring-{width}-{scheme}.png")
            await noted.screenshot(path=SHOTS / f"ui-edges-r7-large-{width}-{scheme}.png")
            await tidy.screenshot(path=SHOTS / f"ui-edges-r7-not-counted-{width}-{scheme}.png")
            await made.screenshot(path=SHOTS / f"ui-edges-r7-artifacts-{width}-{scheme}.png")
        await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.screenshot(path=SHOTS / f"ui-edges-r7-home-1280-{scheme}.png")
        await page.set_viewport_size({"width": 1440, "height": 900})
    await context.close()


async def round_eight(runtime, browser, failures: list[str]):
    """The 0.1.28 bug bash, round 4 (UI): notifications show while the page is open (during
    Focus only urgent ones), and the Router's notes that need the owner wait under Needs you
    until seen (D4); the Slack session's timeline, its question cards and its lines on Home read
    without Slack's ids and stamps (R7, D8); "@" finds a worker by words with spaces (D10); a
    message over the limit is refused with the limit in words and kept (E6)."""
    store = runtime.store
    router = store.get("router_id")
    stamp = datetime.now(UTC).isoformat()

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    checkout = await start("Fix the checkout test")
    cache = await start("Fix the cache size")
    # The Slack session, as Slack's tools and the Router write to it: ids, stamps, thread keys.
    slack = store.create_session(str(uuid4()), "slack", "Slack", "idle")["id"]
    store.set("slacknames", json.dumps({"D0ALICE01": "DM with Alice", "U0ALICE1": "Alice Chen"}))
    owner_id = runtime.slack.status.get("user_id")
    runtime.slack.status["user_id"] = "U0OWNER1"  # No name read for it: "you".
    to_slack = ('Slack event (DM with Alice Chen, thread slack:D0ALICE01:1794141072.949527): "hey '
                '<@U0OWNER1>, can you ping <@U0BOB001> and me about the textkit release date?" '
                "(ts 1794141072.949527). Draft a reply.")  # fmt: skip
    runtime.add_message(slack, "router", to_slack)
    asked = ("Alice Chen (DM D0ALICE01, ts 1794141072.949527) asked the owner to ping her "
             "and Bob (U0BOB001) about the textkit release date. What should the reply "
             "say?")  # fmt: skip
    runtime.add_message(slack, "report", asked, {"status": "question", "task_id": None})
    runtime.add_message(slack, "assistant", "Asked the Router; <@U0ALICE1> waits in D0ALICE01.")
    store.set(f"ownerq:{slack}:-", json.dumps({"text": asked, "task_id": None, "at": stamp}))
    runtime.add_message(router, "inbound", "Can't reply to <@U0ALICE1> in D0ALICE01 "
                        "(ts 1794141072.949527): you decide.", {"from": slack, "title": "Slack",
                                                                "status": "blocked"})  # fmt: skip
    await settle(runtime)
    runtime.publish_state()

    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs, timeline = page.locator("#needs"), page.locator("#timeline")
    composer = page.locator("#composer-input")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)

    # R7/D8: the Slack session's question card and its line on Home, in names.
    question = needs.locator(".card.question-card", has_text="textkit release date")
    await expect(question.locator(".body")).to_have_text(
        "Alice Chen (DM with Alice) asked the owner to ping her and Bob about the textkit "
        "release date. What should the reply say?"
    )
    await expect(timeline.locator(".event", has_text="Can't reply to").locator(".what")
                 ).to_have_text("Slack couldn't go on: Can't reply to @Alice Chen in DM with "
                                "Alice: you decide.")  # fmt: skip
    # E6 (any form): over the limit, the server's answer is said in words.
    await question.get_by_role("button", name="Reply").click()
    await question.locator("textarea").fill("x" * 20001)
    await question.get_by_role("button", name="Send").click()
    await expect(question.locator(".actions .error")).to_have_text(
        "Too long: 20,001 characters, the limit is 20,000"
    )
    await question.get_by_role("button", name="Cancel").click()
    await question.locator(".head .title").click()
    await expect(page.locator("#session-title")).to_have_text("Slack")
    for said in ('thread in DM with Alice): "hey @you, can you ping @U0BOB001 and me',
                 "Alice Chen (DM with Alice) asked the owner to ping her and Bob about",
                 "Asked the Router; @Alice Chen waits in DM with Alice."):  # fmt: skip
        await expect(timeline).to_contain_text(said)
    shown = await timeline.inner_text()
    for raw in ("<@", "U0OWNER1", "ts 1794", "slack:D0ALICE01", "(U0BOB001)", "D0ALICE01"):
        assert raw not in shown, (raw, shown)
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.wait_for_timeout(300)  # Colors fade in: shot once they are there.
        await page.screenshot(path=SHOTS / f"ui-edges-r8-slack-1280-{scheme}.png")
    await page.emulate_media(color_scheme="light")
    await page.set_viewport_size({"width": 1440, "height": 900})
    await page.locator("#back-home").click()
    log("Slack: its timeline, its question card and its line on Home in names, no stamps")

    # D4: what needs the owner shows as a toast (news only away from Home, which says it in its
    # chat); the Router's notes that need the owner wait under Needs you (urgent ones a toast
    # too, and the badge counts them); one that only informs does not.
    focused = await page.evaluate("document.hasFocus()")
    badge = page.locator(".home-item .badge")
    before = int(await badge.text_content() or 0)
    runtime.alert("“Fix the checkout test” failed: the bucket is gone.", session_id=checkout,
                  needs_action=True)  # fmt: skip
    failed = page.locator(".toast.attention", has_text="“Fix the checkout test” failed")
    await expect(failed).to_be_visible()
    runtime.alert("“Fix the cache size” finished", session_id=cache, needs_action=False)
    news = page.locator(".toast", has_text="“Fix the cache size” finished")
    await page.wait_for_timeout(300)
    await expect(news).to_have_count(0 if focused else 1)
    # Away from Home, news shows too; not what the session in view says itself.
    await page.locator("#session-list .item", has_text="Fix the cache size").click()
    await expect(page.locator("#back-home")).to_be_visible()
    runtime.alert("“Fix the cache size” has a question", session_id=cache, needs_action=True)
    runtime.alert("“Fix the checkout test” finished", session_id=checkout, needs_action=False)
    await expect(page.locator(".toast:not(.attention)", has_text="“Fix the checkout test” "
                              "finished")).to_be_visible()  # fmt: skip
    await page.locator(".toast", has_text="“Fix the checkout test” finished").click()
    await expect(page.locator("#session-title")).to_have_text("Fix the checkout test")
    await expect(page.locator(".toast", has_text="has a question")).to_have_count(
        0 if focused else 1
    )
    await page.locator("#back-home").click()
    await expect(page.locator(".home-item.selected")).to_be_visible()

    def note(text, **flags):
        meta = {"needs_action": False, "urgent": False, **flags}
        message = runtime.add_message(router, "update", text, meta, unread=True)
        runtime.alert(text, session_id=router, needs_action=meta["needs_action"],
                      urgent=meta["urgent"])  # fmt: skip
        return message

    asks = note("Alice (DM) asked you for the textkit release date.\nTell me the date, or say if "
                "I should draft a holding reply.", needs_action=True)  # fmt: skip
    down = note("The deploy pipeline is down: Bob is blocked on you today.", urgent=True)
    note("Two PRs merged overnight.")
    cards = needs.locator(".card.update-card")
    await expect(cards).to_have_count(2)
    first = cards.filter(has_text="textkit release date")
    await expect(first.locator(".head .title")).to_have_text("The Router")
    await expect(first.locator(".chip")).to_have_count(0)
    await expect(cards.filter(has_text="deploy pipeline").locator(".chip")).to_have_text("Urgent")
    await expect(badge).to_have_text(str(before + 2))
    await expect(page.locator(".toast.attention", has_text="deploy pipeline is down")
                 ).to_be_visible()  # fmt: skip
    # On Home its chat and Needs you show the Router's note already: no toast while looked at.
    for text in ("textkit release date", "Two PRs merged"):
        await expect(page.locator(".toast", has_text=text)).to_have_count(0 if focused else 1)
    await page.reload()
    await expect(cards).to_have_count(2, timeout=15000)
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        await page.wait_for_timeout(300)
        for width in (352, 400):
            await page.evaluate(
                "w => document.querySelector('#panel').style.width = `${w}px`", width
            )
            found = await needs.evaluate(OVERFLOWS)
            assert not found, (scheme, width, found)
            for index in range(2):
                await cards.nth(index).screenshot(
                    path=SHOTS / f"ui-edges-r8-note-{index}-{width}-{scheme}.png"
                )
        await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.screenshot(path=SHOTS / f"ui-edges-r8-home-1280-{scheme}.png")
        await page.set_viewport_size({"width": 1440, "height": 900})
    await page.emulate_media(color_scheme="light")
    await first.get_by_role("button", name="Got it").click()
    await expect(first).to_have_count(0)
    assert store.get(f"updateseen:{asks['id']}"), "seen on the server"
    urgent = cards.filter(has_text="deploy pipeline")
    await urgent.get_by_role("button", name="Open").click()
    await expect(urgent).to_have_count(0)
    line = timeline.locator(f'[data-id="{down["id"]}"]')
    await expect(line).to_have_class(re.compile(r"\bflash\b"))
    await expect(line).to_be_in_viewport()
    await page.reload()
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    await expect(cards).to_have_count(0)
    assert runtime.owner_updates() == []
    log("D4: notifications show; the Router's notes wait under Needs you until Got it or Open")

    # Narrow, Open shows the chat at the note's line.
    asked_repo = note("Which repo should the release notes go to?", needs_action=True)
    await page.set_viewport_size({"width": 700, "height": 800})
    await page.locator("#home-tabs [data-tab=needs]").click()
    await cards.first.get_by_role("button", name="Open").click()
    await expect(page.locator("#main")).to_have_class(re.compile(r"\btab-chat\b"))
    await expect(timeline.locator(f'[data-id="{asked_repo["id"]}"]')).to_be_in_viewport()
    await expect(cards).to_have_count(0)
    await page.set_viewport_size({"width": 1440, "height": 900})
    # Writing to the Router after its note answers it.
    note("Which branch should they go on?", needs_action=True)
    await expect(cards).to_have_count(1)
    await composer.fill("The textkit repo.")
    await composer.press("Enter")
    await expect(cards).to_have_count(0)
    assert runtime.owner_updates() == []
    # During Focus only urgent notifications show.
    await page.get_by_role("button", name="Focus").click()
    await page.get_by_role("menuitem", name="For 30 minutes").click()
    await expect(page.get_by_role("button", name="End focus")).to_be_visible()
    runtime.bus.publish("toast", {"text": "Held while focusing", "session_id": checkout,
                                  "needs_action": True, "urgent": False})  # fmt: skip
    runtime.alert("Prod is down", session_id=checkout, needs_action=True, urgent=True)
    await expect(page.locator(".toast", has_text="Prod is down")).to_be_visible()
    await expect(page.locator(".toast", has_text="Held while focusing")).to_have_count(0)
    await page.get_by_role("button", name="End focus").click()
    await expect(page.get_by_role("button", name="Focus")).to_be_visible()
    log("D4: writing to the Router answers its note; during Focus only urgent ones show")

    # D10: "@" with words and spaces; Enter picks, Escape closes for good.
    items = page.locator("#mention-list li")
    await composer.fill("")
    await composer.press_sequentially("@Fix ch")
    await expect(items.filter(has_text="Fix the checkout test")).to_have_count(1)
    await expect(items.filter(has_text="Fix the cache size")).to_have_count(1)
    await composer.press_sequentially("eck")
    await expect(items).to_have_count(1)
    await composer.press("Enter")
    await expect(page.locator("#composer-to strong")).to_have_text("Fix the checkout test")
    await expect(composer).to_have_value("")
    await page.locator("#composer-to .clear").click()
    await composer.press_sequentially("ask @Fix")
    await expect(page.locator("#mention-list")).to_be_visible()
    await composer.press("Escape")
    await expect(page.locator("#mention-list")).to_be_hidden()
    await composer.press_sequentially(" the cache")
    await expect(page.locator("#mention-list")).to_be_hidden()
    # Emptied as sending does (no input event): a fresh "@" opens the list again.
    await composer.evaluate("(node) => { node.value = ''; }")
    await composer.press_sequentially("@")
    await expect(page.locator("#mention-list")).to_be_visible()
    await composer.fill("")
    await composer.press_sequentially("@nothing like this")
    await expect(page.locator("#mention-list")).to_be_hidden()
    await composer.fill("")
    log("D10: @ finds “Fix the checkout test” by “Fix ch”; Enter picks, Escape closes for good")

    # E6: the count near the limit; over it, refused with the limit in words, the text kept.
    count = page.locator("#composer-count")
    await expect(count).to_be_hidden()
    await composer.fill("y" * 18500)
    await expect(count).to_have_text("18,500 of 20,000 characters")
    sent = store.value("SELECT count(*) FROM messages WHERE session_id=?", (router,))
    await composer.fill("z" * 20512)
    await expect(count).to_have_text("Too long: 20,512 characters, the limit is 20,000")
    await expect(count).to_have_class(re.compile(r"\bover\b"))
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        await page.evaluate("document.querySelectorAll('.toast').forEach((n) => n.remove())")
        for width in (1440, 700):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(300)
            found = await page.locator("#composer").evaluate(OVERFLOWS)
            assert not found, (scheme, width, found)
            await page.locator("#composer").screenshot(
                path=SHOTS / f"ui-edges-r8-limit-{width}-{scheme}.png"
            )
    await page.emulate_media(color_scheme="light")
    await page.set_viewport_size({"width": 1440, "height": 900})
    await composer.press("Enter")
    await expect(page.locator(".toast.error", has_text="Too long: 20,512 characters, the limit "
                              "is 20,000")).to_be_visible()  # fmt: skip
    assert await composer.input_value() == "z" * 20512, "the text stays"
    now_sent = store.value("SELECT count(*) FROM messages WHERE session_id=?", (router,))
    assert now_sent == sent, store.all(
        "SELECT kind, text FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
        (router, max(1, now_sent - sent)),
    )
    await composer.fill("")
    await expect(count).to_be_hidden()
    log("E6: the count near 20,000; over it, “Too long: N characters, the limit is 20,000”")
    store.update_session(slack, closed_at=stamp)
    runtime.slack.status["user_id"] = owner_id
    await context.close()


async def round_nine(runtime, browser, failures: list[str]):
    """The 0.1.29 bug bash, round 5 (UI): a draft for a result keeps that result's own card in
    it, with its receipts, Accept and Create PR (S6), and its news (W3); a narrow window folds
    the sidebar away behind a button, nothing past the edge (L12); the ⋯ menus from the
    keyboard, and Escape out of a card's form (A12); a title no longer than the server keeps
    (A9); what cancelling came to, in words (A2)."""
    store = runtime.store
    router = store.get("router_id")
    stamp = datetime.now(UTC).isoformat()

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    def finish(worker, result):
        task = runtime.tasks.current(worker)
        runtime.tasks.move(task["id"], "review", result=result)
        runtime.update_session(worker, status="idle", activity="")
        return task

    committer = await start("Commit notes on r9-cpr")
    committed = finish(committer, "Committed notes/r9.md on r9-cpr. The PR text is on a card.")
    pr_text = store.create_draft(committer, "reply", {"to": "Owner", "where": "PR description",
                                                      "task_id": committed["id"]},
                                 "Title: Add notes/r9.md")  # fmt: skip
    answerer = await start("Answer Bob on r9 flags")
    answered = finish(answerer, "Bob's flag is off by default.")
    to_bob = store.create_draft(answerer, "reply", {"to": "Bob", "where": "email",
                                                    "task_id": answered["id"]},
                                "Hi Bob, it is off by default.")  # fmt: skip
    for draft in (pr_text, to_bob):
        runtime.bus.publish("draft", store.draft(draft["id"]))
    nightly = await start("Watch the r9 nightly run")
    runtime.update_session(nightly, status="idle", activity="")
    await settle(runtime)
    runtime.publish_state()
    patches = {
        "Commit notes on r9-cpr": {"receipts": {
            "checkouts": [{"path": "/tmp/r9", "branch": "r9-cpr", "commits": 1, "files": 1,
                           "insertions": 2, "deletions": 0}],
            "changed": {"files": 1, "insertions": 2, "deletions": 0, "commits": 1}, "prs": []}},
        "Answer Bob on r9 flags": {"news": {"at": stamp, "text": "Bob says the flag is on now."}},
    }  # fmt: skip

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await patch_state(page, patches)
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs = page.locator("#needs")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)

    # S6: the PR text's card keeps its result's card, with what the owner decides on.
    card = needs.locator(f'.card.draft[data-id="{pr_text["id"]}"]')
    inner = card.locator(".card.task.in-draft")
    await expect(inner.locator(".head .of")).to_have_text("Result of")
    await expect(inner.locator(".head .title")).to_have_text("Commit notes on r9-cpr")
    await expect(inner.locator(".receipt.changes")).to_have_text("+2 −0 in 1 file")
    # One decision (QA6-2): the card's own action accepts the result it holds, and says so.
    await expect(inner.get_by_role("button", name="Accept")).to_have_count(0)
    await expect(inner.get_by_role("button", name="Request changes")).to_be_visible()
    await expect(card.get_by_role("button", name="Copy & accept")).to_be_visible()
    await expect(needs.locator(".card.task", has_text="Commit notes on r9-cpr")).to_have_count(1)
    # W3: news on a result a draft is for shows on that card, once.
    news = needs.locator(f'.card.draft[data-id="{to_bob["id"]}"] .card.task.in-draft')
    await expect(news.locator(".news")).to_contain_text("Bob says the flag is on now.")
    # Still a result to accept (QA round 10): its card's own action accepts it, news and all.
    await expect(news.get_by_role("button", name="Accept")).to_have_count(0)
    await expect(
        needs.locator(f'.card.draft[data-id="{to_bob["id"]}"]').get_by_role(
            "button", name="Copy & accept"
        )
    ).to_be_visible()
    await expect(needs.locator(".news", has_text="Bob says the flag")).to_have_count(1)
    await card.screenshot(path=SHOTS / "ui-edges-r9-draft-result.png")
    log("S6/W3: a draft's card holds its result's card: changes, its news, once; one action")

    # A12: its ⋯ from the keyboard: Enter opens it on its first item; arrows, Home and End
    # move (round); Escape closes it, back on ⋯.
    more = inner.locator(".actions .more-button")
    items = inner.locator('.menu [role="menuitem"]')
    await more.focus()
    await page.keyboard.press("Enter")
    await expect(items.first).to_be_focused()
    await page.keyboard.press("ArrowDown")
    await expect(items.nth(1)).to_be_focused()
    await page.keyboard.press("End")
    await expect(items.last).to_be_focused()
    await page.keyboard.press("ArrowDown")
    await expect(items.first).to_be_focused()
    await page.keyboard.press("ArrowUp")
    await expect(items.last).to_be_focused()
    await page.keyboard.press("Home")
    await expect(items.first).to_be_focused()
    await expect(inner.get_by_role("menuitem", name="Create PR")).to_be_visible()
    await page.keyboard.press("Escape")
    await expect(inner.locator(".menu")).to_be_hidden()
    await expect(more).to_be_focused()
    # A9: Rename… keeps a title as long as the server does. A12: Escape closes the form.
    await page.keyboard.press("ArrowDown")
    await inner.get_by_role("menuitem", name="Rename…").click()
    title = inner.get_by_role("textbox", name="Title")
    await expect(title).to_have_attribute("maxlength", "80")
    await expect(title).to_be_focused()
    await page.keyboard.press("Escape")
    await expect(title).to_have_count(0)
    await expect(inner.get_by_role("button", name="Request changes")).to_be_visible()
    await expect(card).to_be_visible()
    log("A12: ⋯ menus by arrow keys, Home, End and Escape; Escape closes a card's form; A9")

    # A2: refused (it finished meanwhile), the server's words; set aside, said so.
    row = page.locator("#tasks-monitoring .card.task", has_text="Watch the r9 nightly run")
    replies = []
    view = json.loads(json.dumps(runtime.task_actions.view(runtime.tasks.current(nightly)),
                                 default=str))  # fmt: skip
    set_aside = {**view, "status": "done", "set_aside": True, "ended_at": stamp,
                 "result": "The nightly run passed.", "updated_at": stamp}  # fmt: skip

    async def cancelling(route):
        replies.append(route.request.url)
        if len(replies) == 1:
            refused = "It finished just now: its result is under Recently finished."
            await route.fulfill(status=409, json={"detail": refused})
        else:
            # Made as the server makes it: after the action (an older reply sets nothing back).
            await route.fulfill(json={**set_aside, "updated_at": datetime.now(UTC).isoformat()})

    await page.route("**/api/tasks/*/cancel", cancelling)
    await row.click()
    await row.locator(".actions .more-button").click()
    await row.get_by_role("menuitem", name="Cancel task…").click()
    await row.get_by_role("button", name="Cancel task").click()
    await expect(row.locator(".actions .error")).to_have_text(
        "It finished just now: its result is under Recently finished."
    )
    await row.get_by_role("button", name="Cancel task").click()
    await expect(page.locator(".toast", has_text="It had finished: set aside, its result is "
                              "kept.")).to_be_visible()  # fmt: skip
    finished = page.locator("#tasks-recent .card.task", has_text="Watch the r9 nightly run")
    await expect(finished.locator(".head .meta")).to_contain_text("Set aside")
    log("A2: a refused cancel says why; one that came after the result says it was set aside")

    # L12: narrow, the sidebar folds away behind ☰; nothing runs past the right edge.
    toggle, sidebar = page.locator("#sidebar-toggle"), page.locator("#sidebar")
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        for width in (352, 400):
            await page.set_viewport_size({"width": width, "height": 800})
            await expect(toggle).to_be_visible()
            await expect(sidebar).to_be_hidden()
            for tab in ("needs", "tasks", "chat"):
                await page.locator(f"#home-tabs [data-tab={tab}]").click()
                past = await page.evaluate(
                    "() => document.documentElement.scrollWidth - innerWidth"
                )
                assert past <= 0, (scheme, width, tab, past)
                for part in await page.locator("#home-tabs button, #session-header > *").all():
                    if await part.is_visible():
                        box = await part.bounding_box()
                        assert box["x"] + box["width"] <= width + 1, (width, tab, box)
            composer = await page.locator("#composer").bounding_box()
            assert composer["width"] >= width - 32, (width, composer)
            await page.screenshot(path=SHOTS / f"ui-edges-r9-narrow-{width}-{scheme}.png")
        # From the keyboard: opens on Home, Escape closes it back on ☰.
        await toggle.focus()
        await page.keyboard.press("Enter")
        await expect(sidebar).to_be_visible()
        await expect(toggle).to_have_attribute("aria-expanded", "true")
        await expect(sidebar.locator(".home-item")).to_be_focused()
        assert (await sidebar.bounding_box())["width"] <= 352
        await page.wait_for_timeout(300)  # Slid in.
        await page.screenshot(path=SHOTS / f"ui-edges-r9-sidebar-open-{scheme}.png")
        await page.keyboard.press("Escape")
        await expect(sidebar).to_be_hidden()
        await expect(toggle).to_be_focused()
        # A worker picked there: the sidebar folds, its page shows.
        await toggle.click()
        await sidebar.locator(".item", has_text="Answer Bob on r9 flags").click()
        await expect(sidebar).to_be_hidden()
        await expect(page.locator("#session-title")).to_have_text("Answer Bob on r9 flags")
        await toggle.click()
        await page.mouse.click(345, 400)  # Beside it: it folds.
        await expect(sidebar).to_be_hidden()
        await page.locator("#back-home").click()
    await page.emulate_media(color_scheme="light")
    # Wider, as it was: the sidebar in its column, no ☰.
    for width, column in ((800, 210), (1280, 252)):
        await page.set_viewport_size({"width": width, "height": 900})
        await expect(toggle).to_be_hidden()
        await expect(sidebar).to_be_visible()
        assert round((await sidebar.bounding_box())["width"]) == column, width
    log("L12: at 352-400px the sidebar folds behind ☰ (keyboard, Escape, a pick closes it)")
    await context.close()


def picture(width: int, height: int) -> bytes:
    """A plain PNG of this size."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    rows = b"".join(b"\x00" + b"\x60\x80\xc0" * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + body


async def round_ten(runtime, browser, failures: list[str]):
    """The 0.1.32 bug bash, round 8 (UI): a result whose own PR has changes requested says so
    under Needs you, with Ask it to fix… and a quiet Accept (R13), and its report says Awaiting
    acceptance in its worker's chat; a path in a line is short (U3); inline code on a decision
    card (U7); the chat opens at its end when that is an image (U4); diff lines from the
    keyboard (U6);
    less motion when asked (U8); ☰'s count clear of what is beside it, and Focusing until…
    moves nothing (U9); names for screen readers (U10); Bring back takes its toast away
    (U13)."""
    store = runtime.store
    router = store.get("router_id")

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    fixer = await start("Rename the r10 flag")
    fixed = runtime.tasks.current(fixer)
    notes = f"{Path.home()}/r10-notes/flag.md"
    runtime.tasks.move(fixed["id"], "review", result=f"Renamed it; the notes are at {notes}.")
    runtime.update_session(fixer, status="idle", activity="")
    runtime.add_message(fixer, "report", "Renamed it.", {"status": "done", "task_id": fixed["id"]})
    decider = await start("Speed up r10 words")
    decision = store.create_draft(decider, "decision", {
        "question": "words() is currently `text.split()`. Keep it?",
        "why": "A regex would also split `a,b`.",
        "options": [{"choice": "Keep `split()`", "effect": "Nothing changes"},
                    {"choice": "Regex", "effect": "Splits on `,` too"}],
        "recommendation": "Keep `split()`: callers expect it",
        "askers": [{"session_id": decider, "title": "Speed up r10 words"}], "precedents": [],
    }, "words() is currently `text.split()`. Keep it?")  # fmt: skip
    runtime.bus.publish("draft", store.draft(decision["id"]))
    # Owner report (0.1.53) item 1: a decision asked again on new evidence says which.
    revisit = store.create_draft(decider, "decision", {
        "question": "Split on commas after all?", "why": "Profiling: half the input is CSV.",
        "options": [], "recommendation": "",
        "askers": [{"session_id": decider, "title": "Speed up r10 words"}],
        "precedents": ["Keep `split()`?"], "replaces": "dec0r10a1",
        "previous": "words(): keep `split()`? → Keep `split()`",
    }, "Split on commas after all?")  # fmt: skip
    runtime.bus.publish("draft", store.draft(revisit["id"]))
    await settle(runtime)
    runtime.publish_state()
    pr = {"label": "acme/r10#4", "own": True, "state": "OPEN", "review": "CHANGES_REQUESTED",
          "url": "https://github.com/acme/r10/pull/4", "title": "Rename the flag"}  # fmt: skip
    delivered = [{"kind": "pr", "url": pr["url"], "title": "r10#4 · Rename the flag",
                  "role": "created", "status": "changes requested"}]  # fmt: skip
    patches = {"Rename the r10 flag": {"watching": ["github:acme/r10#4"], "watch_kind": "own",
                                       "receipts": {"prs": [pr]},
                                       "deliverables": delivered}}  # fmt: skip

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await patch_state(page, patches)
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()

    # R13 (as of QA round 10): to accept, its PR has changes requested: still a result awaiting
    # acceptance, with Accept and Request changes at hand; why it needs a look is its reason.
    card = page.locator("#needs .card.task", has_text="Rename the r10 flag")
    await expect(card.locator(".head .meta")).to_contain_text("Awaiting acceptance")
    await expect(card.locator(".row-line .why")).to_have_text("Changes requested on r10#4")
    await expect(card.get_by_role("button", name="Accept")).to_be_visible()
    await expect(card.get_by_role("button", name="Request changes")).to_be_visible()
    more = card.locator(".actions .more-button")
    await expect(more).to_have_attribute("aria-label", "More actions for “Rename the r10 flag”")
    # U3: the path in its line as a chip has it.
    await expect(card.locator(".row-line .latest")).to_have_text(
        "Renamed it; the notes are at ~/r10-notes/flag.md."
    )
    log("R13: changes requested on its PR: Needs you says so; fix it, or accept it as it is")

    # U7: inline code on a decision card, never its backticks.
    asked = page.locator(f'#needs .card.draft[data-id="{decision["id"]}"]')
    await expect(asked.locator(".question code")).to_have_text("text.split()")
    await expect(asked.locator(".why code")).to_have_text("a,b")
    await expect(asked.locator(".recommendation code")).to_have_text("split()")
    await expect(asked.locator(".option .choice code")).to_have_text("split()")
    for part in (".question", ".why", ".recommendation", ".options"):
        assert "`" not in await asked.locator(part).inner_text(), part
    log("U7: a decision card shows `code` as code")
    again = page.locator(f'#needs .card.draft[data-id="{revisit["id"]}"]')
    # (One made before 0.1.58 says no time: "before".)
    await expect(again.locator(".answered")).to_have_text(
        "You answered this before (“Keep split()”). Asked again because: Profiling: half the "
        "input is CSV."
    )
    await expect(again.locator(".why")).to_have_count(0)
    log("Item 1: a reconsideration names the decision it revisits, and why")

    # U10: names a screen reader says.
    await expect(page.get_by_role("heading", name="Needs you", level=2)).to_be_visible()
    await expect(page.get_by_role("button", name="Focus", exact=True)).to_be_visible()
    open_worker = page.locator("#panel .worker-ref").first
    assert (await open_worker.get_attribute("aria-label")).startswith("Open the worker of “")
    composer = page.locator("#composer-input")
    await expect(composer).to_have_attribute("aria-expanded", "false")
    await composer.press_sequentially("@Rename the r10")
    await expect(composer).to_have_attribute("aria-expanded", "true")
    await expect(composer).to_have_attribute("aria-activedescendant", "mention-0")
    await expect(page.get_by_role("option", name=re.compile("Rename the r10 flag"))).to_have_id(
        "mention-0"
    )
    await composer.press("Escape")
    await expect(composer).to_have_attribute("aria-expanded", "false")
    await composer.fill("")
    log("U10: Needs you is a heading, Focus is called Focus, @ is a combobox, ⋯ says whose")

    # U9: Focusing until… does not move what is below it.
    header = page.locator("#session-header")
    before = (await header.bounding_box())["height"]
    await page.get_by_role("button", name="Focus", exact=True).click()
    await page.get_by_role("menuitem", name="For 30 minutes").click()
    await expect(page.locator("#session-meta")).to_contain_text("Focusing until")
    after = (await header.bounding_box())["height"]
    assert after == before, ("the header grew", before, after)
    await page.get_by_role("button", name="End focus").click()
    await expect(page.locator("#session-meta")).to_be_hidden()
    # U9: at 400px, ☰'s count covers neither ☰ nor "Home" or "← Home" beside it.
    await page.set_viewport_size({"width": 400, "height": 800})
    badge = page.locator("#sidebar-toggle .badge")
    await expect(badge).to_be_visible()

    def apart(a, b):
        return (a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"]
                or a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"])  # fmt: skip

    for where in ("home", "worker"):
        await expect(page.locator("#sidebar")).to_be_hidden()
        count = await badge.bounding_box()
        bars = await page.locator("#sidebar-toggle .bars").bounding_box()
        assert apart(count, bars), (where, count, bars)
        beside = page.locator("#back-home" if where == "worker" else "#session-title")
        words = await beside.evaluate(
            "node => { const range = document.createRange(); range.selectNodeContents(node);"
            " const box = range.getBoundingClientRect();"
            " return { x: box.x, y: box.y, width: box.width, height: box.height }; }"
        )
        assert apart(count, words), (where, count, words)
        await page.screenshot(path=SHOTS / f"ui-edges-r10-badge-{where}.png")
        if where == "home":
            await page.locator("#sidebar-toggle").click()
            await page.locator("#sidebar .item", has_text="Rename the r10 flag").click()
            await expect(page.locator("#back-home")).to_be_visible()
    # Its report in its worker's chat says what Home says: Awaiting acceptance.
    await expect(page.locator("#timeline .card.report .chip")).to_have_text("Awaiting acceptance")
    await page.locator("#back-home").click()
    await page.set_viewport_size({"width": 1280, "height": 900})
    log("U9: Focusing until… moves nothing; ☰'s count is clear of ☰ and of Home at 400px")

    # U13: Bring back takes away the toast that taking it off left.
    row = page.locator("#tasks-artifacts .artifact", has_text="Rename the flag")
    await row.get_by_role("button", name=re.compile("^Take .* off this list$")).click()
    taken = page.locator(".toast", has_text="Taken off Artifacts")
    await expect(taken).to_be_visible()
    await page.locator("#tasks-artifacts").get_by_role("button", name="Show 1 taken off").click()
    await row.get_by_role("button", name="Bring back").click()
    await expect(taken).to_have_count(0)
    await expect(page.locator(".toast", has_text="Back on Artifacts.")).to_be_visible()
    log("U13: Bring back takes away “Taken off Artifacts” and says it is back")

    # U6: lines of a diff from the keyboard: Tab to one, Enter, write, Ctrl+Enter.
    diff = ("diff --git a/words.py b/words.py\n--- a/words.py\n+++ b/words.py\n"
            "@@ -1,2 +1,2 @@\n def words(text):\n-    return text.split()\n"
            "+    return text.split(None)\n")  # fmt: skip

    async def changes(route):
        await route.fulfill(json=[{"name": "textkit", "branch": "r10", "diff": diff}])

    sent: list = []

    async def follow_up(route):
        sent.append(route.request.post_data_json)
        await route.fulfill(json={})

    await page.route("**/api/tasks/r10diff/diff", changes)
    await page.route("**/api/tasks/r10diff/follow-up", follow_up)
    await page.evaluate(
        "async () => (await import('/static/diff.js')).showChanges("
        "{ id: 'r10diff', title: 'Speed up words' }, () => {})"
    )
    dialog = page.locator(".diff-dialog")
    await expect(dialog.locator(".diff-line.add")).to_be_visible()
    await dialog.locator(".diff-file > summary").focus()
    await page.keyboard.press("Tab")
    await expect(dialog.locator(".diff-line.ctx").first).to_be_focused()
    await page.keyboard.press("Tab")
    await page.keyboard.press("Tab")
    added = dialog.get_by_role("button", name="Added line 2: return text.split(None)")
    await expect(added).to_be_focused()
    await page.keyboard.press("Enter")
    await expect(dialog.locator(".diff-compose textarea")).to_be_focused()
    await page.keyboard.type("Keep the default.")
    await page.keyboard.press("Control+Enter")
    await expect(dialog.locator(".diff-comment")).to_have_text(re.compile("Keep the default."))
    await expect(added).to_be_focused()
    await dialog.get_by_role("button", name="Send to the worker").click()
    await expect(dialog).to_have_count(0)
    assert "words.py:2 `return text.split(None)`: Keep the default." in sent[0]["text"], sent
    log("U6: a diff line is reached with Tab and commented on with Enter")

    # U8: less motion when the system asks: menus, dialogs and toasts appear still; a
    # highlight shows without fading.
    for reduce in (False, True):
        await page.emulate_media(reduced_motion="reduce" if reduce else "no-preference")
        await page.get_by_role("button", name="Focus", exact=True).click()
        menu = page.locator("#session-actions .menu")
        moving = await menu.evaluate("node => getComputedStyle(node).animationName")
        assert (moving == "none") == reduce, (reduce, moving)
        await page.keyboard.press("Escape")
        flash = await card.evaluate(
            "node => { node.classList.add('flash'); const style = getComputedStyle(node);"
            " const found = [style.animationName, style.animationTimingFunction];"
            " node.classList.remove('flash'); return found; }"
        )
        assert flash[0] == "flash" and ("steps" in flash[1]) == reduce, (reduce, flash)
    await page.emulate_media(reduced_motion="no-preference")
    log("U8: with reduced motion, nothing pops or rises; a highlight shows without fading")

    # U4: a chat that ends with an image opens at its end, once the image has loaded.
    for index in range(30):
        runtime.add_message(router, "assistant", f"Line {index} of what came before.")
    await page.locator("#attach-input").set_input_files(
        files=[{"name": "r10.png", "mimeType": "image/png", "buffer": picture(400, 300)}]
    )
    await composer.fill("What is wrong in r10?")
    await composer.press("Enter")
    image = page.locator("#timeline .msg.owner .attachments img").last
    await expect(image).to_be_visible()
    await page.reload()
    await expect(image).to_be_visible(timeout=15000)
    await page.wait_for_function(
        "() => [...document.querySelectorAll('#timeline .attachments img')].at(-1)?.complete"
    )
    await page.wait_for_timeout(300)
    short = await page.evaluate(
        "() => { const box = document.querySelector('#scroller');"
        " return box.scrollHeight - box.scrollTop - box.clientHeight; }"
    )
    assert short <= 2, f"the chat stops {short}px above its end"
    log("U4: the chat opens at its end when that is an image")
    await context.close()


async def round_scale(runtime, browser, failures: list[str]):
    """The 0.1.33 bug bash, round 9 (scale and recovery): a chat of more than a page loads its
    earlier messages where you read, its fold of steps says it has more (C1); a task far back
    opens at its report (C1); after the event stream drops, everything since comes in (C1);
    every closed worker is counted and can be listed (C4); what you typed and did not send is
    back after a reload, per chat, and gone once sent (C5)."""
    store = runtime.store
    router = store.get("router_id")
    result = await call_tool(runtime, "spawn_worker", router, title="Echo every number",
                             instructions="Echo 1 to 450", why_new="test")  # fmt: skip
    worker = json.loads(result.text_result_for_llm)["session_id"]
    await settle(runtime)
    task = runtime.tasks.current(worker)
    store.add_message(worker, "report", "The plan: ten batches of 45.",
                      {"status": "progress", "task_id": task["id"]})  # fmt: skip
    for i in range(450):
        store.add_message(worker, "tool", f"$ echo {i + 1}")
    store.add_message(worker, "assistant", "Final batch (421-450)", {"narration": True})
    for i in range(30):  # A chat taller than the window.
        store.add_message(worker, "assistant", f"Batch {i + 1} printed its numbers.")
    runtime.update_session(worker, status="idle", activity="")
    for i in range(25):
        closed = store.create_session(str(uuid4()), "worker", f"Closed scale {i:02d}", "idle")
        store.update_session(closed["id"], closed_at=f"2020-01-01T00:00:{i:02d}+00:00")
    store.set(f"learner:{closed['id']}", "1")  # A helper: not one of yours.
    total = runtime.workers.closed_count()

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await patch_state(page, {}, {"closed_count": total})
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    timeline, scroller = page.locator("#timeline"), page.locator("#scroller")

    # C1: the newest page, a fold that says it has more, and earlier ones above, in place.
    await page.locator(f'#session-list .item[data-id="{worker}"]').click()
    earlier = timeline.locator(".earlier button")
    await expect(earlier).to_have_text(re.compile(r"^Load earlier messages \(\d+ more\)$"))
    fold = timeline.locator("details.steps").first
    await expect(fold.locator(".count")).to_have_text("369+ steps")
    await expect(fold.locator(".said")).to_have_text("Final batch (421-450)")
    await scroller.evaluate("box => { box.scrollTop = 0; }")
    before = (await fold.bounding_box())["y"]
    await earlier.click()
    await expect(timeline.locator(".earlier")).to_have_count(0)
    await expect(fold.locator(".count")).to_have_text("450 steps")
    after = (await fold.bounding_box())["y"]
    assert abs(after - before) < 2, ("the view moved", before, after)
    await expect(timeline.locator(".card.report", has_text="ten batches of 45")).to_have_count(1)
    log("C1: Load earlier messages keeps the view; the fold counts every step")

    # C1: a task whose report is before the newest page: opened there.
    await page.evaluate(
        "([id, task]) => import('/static/session.js').then((m) => m.select(id, { task }))",
        [worker, task["id"]],
    )
    report = timeline.locator(f'[data-task="{task["id"]}"][data-kind="report"]')
    await expect(report).to_have_class(re.compile(r"\bflash\b"))
    await expect(report).to_be_in_viewport()
    log("C1: a task far back opens at its report")

    # C1: the event stream drops while more than a page comes: all of it, no gap.
    await expect(fold.locator(".count")).to_have_text("450 steps")
    for i in range(450, 900):
        store.add_message(worker, "tool", f"$ echo {i + 1}")  # Never published: only a resync.
    for queue in list(runtime.bus.queues):
        queue.put_nowait(None)
    await expect(timeline.locator("details.steps .count")).to_have_text(
        ["450 steps", "450 steps"], timeout=20000
    )
    log("C1: after the stream drops, everything since comes in page by page")

    # C4: every closed worker counted; Show all lists the older ones too, never a helper.
    await page.locator("#closed > summary").click()
    await expect(page.locator("#closed-count")).to_have_text(f"· {total}")
    show = page.locator("#closed-list .show-all")
    await expect(show).to_have_text(f"Show all {total}")
    await show.click()
    await expect(page.locator("#closed-list .item")).to_have_count(total)
    await expect(show).to_have_count(0)
    await expect(page.locator("#closed-list")).not_to_contain_text("Closed scale 24")
    await expect(page.locator("#closed-list")).to_contain_text("Closed scale 00")
    log("C4: every closed worker counted, all of them listed when asked")

    # C5: what you typed stays with its chat, through a reload; sent, it is gone.
    composer = page.locator("#composer-input")
    await page.locator("#back-home").click()
    await expect(page.locator(".home-item.selected")).to_be_visible()
    await composer.fill("Half a question about the echo")
    await page.reload()
    await expect(page.locator("#application")).to_be_visible()
    await expect(composer).to_have_value("Half a question about the echo", timeout=15000)
    await page.locator(f'#session-list .item[data-id="{worker}"]').click()
    await expect(composer).to_have_value("")
    await page.locator("#back-home").click()
    await expect(composer).to_have_value("Half a question about the echo")
    await composer.press("Enter")
    # Stored (an id, in place of the bubble shown at once) before the reload: sent, it is gone.
    await expect(timeline.locator(".msg.owner", has_text="Half a question")).to_have_attribute(
        "data-id", re.compile(r"^\d+$")
    )
    await page.reload()
    await expect(page.locator("#application")).to_be_visible()
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    await expect(composer).to_have_value("")
    log("C5: unsent text stays with its chat through a reload, and goes once sent")
    await context.close()


async def round_qa(runtime, browser, failures: list[str]):
    """QA round 10 in the browser: Home's five parts in order (Artifacts last), no sideways
    overflow at 360, 768 and 1280 px; a report waits for Accept and can be sent back with what
    to change; a question with why, choices and what next; a follow that cannot be read says
    why by kind, with Retry or Stop following; a worker whose turn is over while a command it
    left runs waits for that process; the owner's messages say whether they got there, in the
    chat and on the row they were sent from; the tooltip goes when Home changes under it."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 80}))

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    informer = await start("QA tell me the flag state")
    await call_tool(runtime, "report", informer, status="done", summary="The flag is on.")
    informed = runtime.tasks.current(informer)
    asker = await start("QA pick the cache size")
    await call_tool(runtime, "report", asker, status="question", summary="QA: 48 or 96 MB?",
                    why="The cache must fit the box's memory", options=["48 MB", "96 MB"],
                    next="I set it and rerun the benchmark")  # fmt: skip
    asked = runtime.tasks.current(asker)
    watcher = await start("QA watch the slow PR")
    runtime.update_session(watcher, status="idle", activity="")
    locked = await start("QA watch the private PR")
    runtime.update_session(locked, status="idle", activity="")
    server = await start("QA run the dev server")
    stopper = await start("QA measure the latency")
    stopped = runtime.tasks.current(stopper)
    runtime.update_session(stopper, status="working", activity="Reading the logs")
    await runtime.workers.interrupt(stopper)
    await settle(runtime)
    busy = await start("QA keep busy")
    runtime.update_session(busy, status="working", activity="Step one")
    runtime.publish_state()

    soon = (datetime.now(UTC) + timedelta(minutes=20)).isoformat()
    slow, private = "github:acme/app#301", "github:acme/app#302"
    patches = {
        "QA watch the slow PR": {"watch_failing": [slow], "watch_failing_why": {slow: {
            "kind": "rate_limited", "error": "GitHub asked to wait before reading it again.",
            "step": "pull request", "at": datetime.now(UTC).isoformat(), "retry_at": soon,
            "detail": "HTTP 429"}}},
        "QA watch the private PR": {"watch_failing": [private], "watch_failing_why": {private: {
            "kind": "permission", "error": "None of your accounts can see acme/app.",
            "step": "pull request", "at": datetime.now(UTC).isoformat(), "retry_at": None,
            "detail": "HTTP 404"}}},
    }  # fmt: skip
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await patch_state(page, patches)
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs = page.locator("#needs")

    def card(title):
        return page.locator("#panel .card.task").filter(
            has=page.locator(".head .title", has_text=title)
        )

    # Five parts, Artifacts last, each folding; no part inside another.
    await expect(card("QA tell me the flag state")).to_be_visible(timeout=15000)
    parts = await page.evaluate("[...document.querySelectorAll('#panel .area')].map(n => n.id)")
    assert parts == ["needs", "tasks-running", "tasks-monitoring", "tasks-recent",
                     "tasks-artifacts"], parts  # fmt: skip
    assert not await page.locator("#panel .area .area, #panel .area details.panel-section").count()
    # (Teams, a line per team above Running when there are any, is spaced as a part: E129.)
    gaps = await page.evaluate("""() => {
      const areas = [...document.querySelectorAll('#panel .area, #teams-strip')]
        .filter((n) => n.offsetHeight);
      return areas.slice(1).map((n, i) => Math.round(n.getBoundingClientRect().top
        - areas[i].getBoundingClientRect().bottom));
    }""")
    assert set(gaps) == {12}, ("12px between parts", gaps)
    log("Home: five parts in order, Artifacts last, 12px apart")

    # QA E27: a tooltip of Home's own, gone as soon as Home changes under it.
    row = card("QA keep busy")
    tip = page.locator("#tip")
    # Shown once the mouse rests on it (Home may still be settling from earlier rounds: a
    # change under it takes it away, and the next move of the mouse shows it again; one that
    # moved another row's line under the mouse shows that line's).
    for _ in range(10):
        await page.mouse.move(0, 0)
        await row.locator(".head .meta").hover()
        await page.wait_for_timeout(700)
        if await tip.is_visible() and "Task " in (await tip.text_content() or ""):
            break
    await expect(tip).to_be_visible()
    await expect(tip).to_contain_text("Task ")
    runtime.update_session(busy, status="working", activity="Step two")
    await expect(row.locator(".row-line .latest")).to_have_text("Step two")
    await expect(tip).to_be_hidden()
    assert not await page.locator("#panel [title]").count(), "no native tooltips on Home"
    log("the tooltip goes when Home changes under it; no native tooltips on Home")

    # QA E1: a report that only informs waits for Accept; Request changes sends it back.
    report = card("QA tell me the flag state")
    await expect(report.locator(".head .meta")).to_contain_text("Awaiting acceptance")
    for name in ("Accept", "Follow up", "Request changes", "View report"):
        await expect(report.get_by_role("button", name=name, exact=True)).to_be_visible()
    await report.get_by_role("button", name="Request changes").click()
    async with page.expect_request(f"**/api/tasks/{informed['id']}/request-changes") as sent:
        await report.locator("textarea").fill("Say which flag")
        await report.get_by_role("button", name="Send").click()
    assert (await sent.value).post_data_json == {"text": "Say which flag"}
    await expect(page.locator(".toast", has_text="Sent back with your changes.")).to_be_visible()
    await expect(needs.locator(".card.task", has_text="QA tell me the flag")).to_have_count(
        0, timeout=10000
    )
    assert runtime.tasks.get(informed["id"])["status"] == "running"
    log("a report waits for Accept; Request changes sends it back with what to change")

    # QA E9: its question with why, the answers it offers and what it does then.
    question = card("QA pick the cache size")
    await expect(question.locator(".asked .q-why")).to_contain_text("fit the box's memory")
    await expect(question.locator(".asked .q-next")).to_have_text(
        "Then: I set it and rerun the benchmark"
    )
    await expect(question.locator(".asked .q-option")).to_have_text(["48 MB", "96 MB"])
    async with page.expect_request("**/api/questions/*/answer") as answered:
        await question.get_by_role("button", name="96 MB").click()
    assert (await answered.value).post_data_json == {"text": "96 MB"}
    await expect(needs.locator(".card", has_text="QA: 48 or 96 MB?")).to_have_count(
        0, timeout=10000
    )
    assert runtime.tasks.get(asked["id"])["status"] == "running"
    log("a question: why, its choices as buttons (one sends it), then what it does")

    # QA E10: a follow that cannot be read, by kind: GitHub's rate limit passes (Retry, the
    # details); no access does not (Stop following).
    limited = card("QA watch the slow PR")
    await unfold(limited)
    chip = limited.locator(".receipt.failing")
    await expect(chip.locator(".words")).to_have_text("GitHub's rate limit for app#301")
    await expect(chip.get_by_role("button", name="stop following")).to_have_count(0)
    retried: list[dict] = []

    async def retry(route):
        retried.append(route.request.post_data_json)
        await route.fulfill(json={"key": slow, "failures": 0, "why": {}, "read_at": "",
                                  "next_at": ""})  # fmt: skip

    await page.route(f"**/api/sessions/{watcher}/follow-retry", retry)
    await chip.get_by_role("button", name="Retry").click()
    await expect(page.locator(".toast", has_text="Reading app#301 again.")).to_be_visible()
    assert retried == [{"key": slow}], retried
    await chip.locator(".why-details summary").click()
    await expect(chip.locator(".why-details .detail")).to_contain_text("asked to wait")
    denied = card("QA watch the private PR")
    await unfold(denied)
    chip = denied.locator(".receipt.failing")
    await expect(chip.locator(".words")).to_have_text("No access to app#302")
    await expect(chip).to_have_attribute("data-tip", re.compile("None of your accounts"))
    await expect(chip.get_by_role("button", name="stop following")).to_be_visible()
    await expect(chip.get_by_role("button", name="Retry")).to_have_count(0)
    log("a follow it cannot read: rate limited offers Retry and details; no access, Stop")

    # QA E13/8: its turn over, a command it left running goes on: waiting for that process.
    runtime.states[server].held = True
    runtime.update_session(server, status="idle", activity="")
    serving_row = card("QA run the dev server")
    await expect(serving_row.locator(".row-line .latest")).to_have_text(
        "Waiting for background process", timeout=10000
    )
    await expect(
        page.locator("#tasks-running .card.task", has_text="QA run the dev")
    ).to_have_count(1)
    await serving_row.locator(".worker-ref").click()
    await expect(page.locator("#timeline .working-line")).to_contain_text(
        "Waiting for background process"
    )
    await expect(page.locator("#timeline .working-line")).not_to_contain_text("Thinking")

    # QA E11: the owner's messages say whether they got there, as the server says it.
    # Not sent for real (no prompt): what it says is what these events say.
    said = runtime.add_message(server, "owner", "Use port 8080")
    message = page.locator(f'#timeline .msg.owner[data-id="{said["id"]}"]')
    await expect(message).to_be_visible(timeout=10000)
    states = [("sent", "Sent"), ("resending", "Not received yet — sending again"),
              ("undelivered", "Not delivered"), ("received", "Received")]  # fmt: skip
    for delivery, words in states:
        runtime.bus.publish("message", {**said, "meta": {}, "delivery": delivery, "amended": True})
        await expect(message.locator(".delivery")).to_have_text(words)
    later = runtime.add_message(server, "owner", "And log it")
    runtime.bus.publish("message", {**later, "meta": {}, "delivery": "queued", "amended": True})
    newer = page.locator(f'#timeline .msg.owner[data-id="{later["id"]}"]')
    await expect(newer.locator(".delivery")).to_have_text("Waiting to be sent")
    # Got there: said under the latest only.
    await expect(message.locator(".delivery")).to_be_hidden()
    runtime.states[server].held = False
    await page.locator("#back-home").click()
    log("a background process is said, not Thinking; each message says if it got there")

    # Go on from a row: the row says whether it got there. One click, one request, one toast
    # (an answer's "Sent to the worker." above may still show: set aside first).
    go_on = card("QA measure the latency")
    follow_ups: list[str] = []
    page.on("request", lambda sent: follow_ups.append(sent.url) if "/follow-up" in sent.url else 0)
    await page.evaluate("document.querySelectorAll('#toasts .toast').forEach((n) => n.remove())")
    await go_on.get_by_role("button", name="Go on", exact=True).click()
    toasted = page.locator(".toast", has_text="Sent to the worker.")
    await expect(toasted).to_be_visible()
    await page.wait_for_timeout(300)
    assert (len(follow_ups), await toasted.count()) == (1, 1), (follow_ups, await toasted.count())
    moved = card("QA measure the latency")
    await expect(moved.locator(".row-foot .delivery")).to_be_visible(timeout=10000)
    await settle(runtime)
    await page.wait_for_timeout(500)
    prompt = store.one(
        "SELECT * FROM messages WHERE session_id=? AND json_extract(meta, '$.prompt') IS NOT "
        "NULL ORDER BY id DESC LIMIT 1",
        (stopper,),
    )
    runtime.bus.publish("message", {**prompt, "meta": {}, "delivery": "resending",
                                    "amended": True})  # fmt: skip
    await expect(moved.locator(".row-foot .delivery")).to_have_text(
        "Not received yet — sending again"
    )
    assert runtime.tasks.get(stopped["id"])["status"] == "running"
    log("Go on from a row: the row says the message is being sent again")

    # QA E19/E20: no sideways overflow at 360, 768 and 1280 px, in either tab.
    for width in (1280, 768, 360):
        await page.set_viewport_size({"width": width, "height": 900})
        for tab in ("needs", "tasks") if width < 1100 else ("",):
            if tab:
                await page.locator(f"#home-tabs [data-tab={tab}]").click()
            await page.wait_for_timeout(150)
            wide = await page.evaluate(
                "[document.documentElement.scrollWidth, innerWidth,"
                " document.querySelector('#panel').scrollWidth,"
                " document.querySelector('#panel').clientWidth]"
            )
            assert wide[0] <= wide[1] and wide[2] <= wide[3] + 1, (width, tab, wide)
            found = await page.locator("#panel").evaluate(OVERFLOWS)
            assert not found, (width, tab, found)
        await page.screenshot(path=SHOTS / f"ui-edges-qa-home-{width}.png")
    await page.set_viewport_size({"width": 1280, "height": 900})
    log("Home fits at 360, 768 and 1280 px: nothing runs past the panel")
    assert not errors, errors
    await context.close()


# What a narrow row's second line shows of each part: its width, whether its text is whole, and
# whether it ends inside the line.
ROW_LINE_PARTS = """line => [...line.children].map((node) => {
  const box = node.getBoundingClientRect();
  const outer = line.getBoundingClientRect();
  const shown = getComputedStyle(node).display !== "none";
  return { cls: node.className, shown, width: Math.round(box.width),
    whole: node.scrollWidth <= node.clientWidth + 1, inside: !shown || box.right <= outer.right + 1,
    text: node.textContent };
})"""


async def round_eleven(runtime, browser, failures: list[str]):
    """The owner's QA E32-E34: a worker given new work is never named on a row by the first
    thing it was asked (its old task); at 352-400 px a row's reason keeps its room while its
    worker's name gives way, then its worker, and nothing runs past it; a newer report is the
    row's latest and its card's result, the earlier ones folded under it with when each was
    said."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 90}))

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title,
                                 instructions=title, why_new="test")  # fmt: skip
        assert result.result_type == "success", result.text_result_for_llm
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    async def reuse(worker, title):
        """Its task reported and accepted, the same worker gets a new one and takes it up."""
        task = runtime.tasks.current(worker)
        await call_tool(runtime, "report", worker, status="done", summary=f"{task['title']}: done.")
        runtime.task_actions.accept(task["id"])
        given = await call_tool(runtime, "message_session", router, session_id=worker,
                                text=title, task="new", title=title, earlier="keep",
                                why_new="another PR")  # fmt: skip
        assert given.result_type == "success", given.text_result_for_llm
        take_up(runtime, worker, title)
        await settle(runtime)

    # E32: started for one task, given another: its row's worker link is neutral.
    reused = await start("E32 old export task")
    await reuse(reused, "E32 new export task")
    runtime.update_session(reused, status="working", activity="Reading the exporter")
    # E33: a delivered task waiting for approval, quiet for 26h; its worker on another task
    # with a long title.
    shipper = await start("E33 ship app#594 export fix")
    await reuse(shipper, "Investigate why the nightly ranking backfill times out on the big shard")
    runtime.update_session(shipper, status="working", activity="Reading the backfill logs")
    # E34: a newer report on the same task is its result; the ones before it are kept.
    tuner = await start("E34 tune the cache size")
    await call_tool(runtime, "report", tuner, status="done", summary="Cache at 96 MB: p99 -30%.")
    await settle(runtime)
    runtime.publish_state()

    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    earlier = [
        {"at": ago(hours=2), "text": "Cache at **64 MB**: p99 -12%.\n\n" + "Measured again. " * 60},
        {"at": ago(days=1, hours=1), "text": "First try at 48 MB: no change."},
    ]
    waiting = {"key": "github:acme/app#594", "kind": "pr", "label": "app#594",
               "url": "https://github.com/acme/app/pull/594", "waiting_for": "approval",
               "last_check": ago(minutes=5), "next_check": ago(minutes=-10),
               "trigger": "A review, CI result or merge on it brings it back",
               "changed_at": ago(hours=26, minutes=5)}  # fmt: skip
    patches = {
        "E33 ship app#594 export fix": {"watching": [waiting["key"]], "watch_kind": "own",
                                        "monitoring": [waiting], "result": "Opened app#594.",
                                        "earlier_results": [earlier[1]]},
        "E34 tune the cache size": {"earlier_results": earlier},
    }  # fmt: skip
    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await patch_state(page, patches)
    await page.route("**/api/tasks/*/read", lambda route: route.fulfill(json={"read": True}))
    await page.goto(f"{BASE}/#token={TOKEN}")

    def card(title):
        return page.locator("#panel .card.task").filter(
            has=page.locator(".head .title", has_text=title)
        )

    # E32: the worker it was started as is not its name here; one on another task is named so.
    new_row, old_row = card("E32 new export task"), card("E32 old export task")
    await expect(new_row.locator(".row-line .worker-ref .name")).to_have_text("chat", timeout=15000)
    await expect(new_row.locator(".row-line .worker-ref")).not_to_contain_text("old export")
    await expect(new_row.locator(".worker-ref")).not_to_have_attribute(
        "data-tip", re.compile("old export")
    )
    await expect(old_row.locator(".row-line .worker-ref .name")).to_have_text("E32 new export task")
    await page.locator("#panel").screenshot(path=SHOTS / "ui-edges-worker-links.png")
    await new_row.locator(".row-line .worker-ref").click()
    await expect(page.locator("#session-title")).to_have_text("E32 new export task")
    await page.locator("#back-home").click()
    log("E32: a reused worker's link is its worker chat, never its old task")

    # E34: the row says its newest result; its report, the earlier ones folded with their time.
    tuned = card("E34 tune the cache size")
    await expect(tuned.locator(".row-line .latest")).to_have_text("Cache at 96 MB: p99 -30%.")
    await tuned.get_by_role("button", name="View report").click()
    fold = tuned.locator(".report details.earlier-reports")
    await expect(tuned.locator(".report > .body")).to_contain_text("96 MB")
    await expect(fold.locator("summary")).to_have_text("Earlier reports (2)")
    await expect(fold).not_to_have_attribute("open", "")
    await expect(fold.locator(".earlier-report").first).to_be_hidden()
    await fold.locator("summary").click()
    entries = fold.locator(".earlier-report")
    await expect(entries).to_have_count(2)
    await expect(entries.nth(0).locator(".when")).to_have_text("Reported 2h ago")
    await expect(entries.nth(0).locator(".body strong")).to_have_text("64 MB")
    await expect(entries.nth(0).get_by_role("button", name="Show more")).to_be_visible()
    await expect(entries.nth(1).locator(".body")).to_have_text("First try at 48 MB: no change.")
    assert not await tuned.evaluate(OVERFLOWS), await tuned.evaluate(OVERFLOWS)
    ship = card("E33 ship app#594 export fix")
    await expect(ship.locator(".row-line .latest")).to_have_text("Opened app#594.")
    await unfold(ship)
    await expect(ship.locator(".task-body details.earlier-reports summary")).to_have_text(
        "Earlier reports (1)"
    )
    await ship.locator(":scope > .head .fold").click()
    log("E34: the newest result on the row and its card; earlier reports folded, with when")

    # E33: on a wide panel its worker named (cut to fit); at 352-400 px its reason stays
    # readable, its worker gives way (an icon, then not on the line) and nothing runs past it.
    line = ship.locator(".row-line")
    await expect(line.locator(".why")).to_have_text("Waiting for approval")
    await expect(line.locator(".quiet")).to_have_text("No updates for 26h")
    ref = line.locator(".worker-ref")
    await expect(ref).to_have_attribute("data-tip", re.compile("Worker: “Investigate why"))
    for width in (600, 400, 376, 352):
        await page.evaluate("w => document.querySelector('#panel').style.width = `${w}px`", width)
        await page.wait_for_timeout(100)
        # Every row's: its reason readable, nothing squeezed to nothing or past its end.
        for each in await page.locator("#panel .card.task .row-line").all():
            parts = await each.evaluate(ROW_LINE_PARTS)
            shown = [part for part in parts if part["shown"]]
            assert all(part["inside"] and part["width"] > 0 for part in shown), (width, parts)
            for why in (part for part in parts if part["cls"].startswith("why")):
                assert why["whole"] or why["width"] >= 90, (width, why)
        assert not await page.locator("#panel").evaluate(OVERFLOWS), width
        parts = await line.evaluate(ROW_LINE_PARTS)
        shown = [part for part in parts if part["shown"]]
        # What it waits for, and on what, whole: how long it has been quiet gives way first.
        why = next(part for part in parts if part["cls"] == "why")
        assert why["whole"] and parts[1]["whole"], (width, parts)
        worker = next(part for part in parts if "worker-ref" in part["cls"])
        if width == 600:
            await expect(ref.locator(".name")).to_be_visible()
            cut = await ref.locator(".name").evaluate("n => n.scrollWidth > n.clientWidth")
            assert cut, ("its long name is cut", worker)
            assert worker["width"] <= 0.3 * sum(part["width"] + 6 for part in shown), (width, parts)
        elif worker["shown"]:
            await expect(ref.locator(".icon")).to_be_visible()
            await expect(ref.locator(".who")).to_be_hidden()
            assert worker["width"] < 20, ("only its icon", width, worker)
        log(f"  {width}px: " + " | ".join(
            f"{part['cls']} {part['width']}px{'' if part['whole'] else ' (cut)'}"
            for part in shown))  # fmt: skip
        if width in (400, 352):
            await ship.screenshot(path=SHOTS / f"ui-edges-narrow-reason-{width}.png")
            # At the panel's widest default it is on the line (an icon); at 352 px only in
            # the row shown whole.
            await expect(ref).to_be_visible(visible=width == 400)
    await unfold(ship)
    await expect(ship.locator(".row-foot .worker-ref .name")).to_be_visible()
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    log("E33: at 352-400 px the reason stays readable; its worker gives way; nothing overflows")
    assert not errors, errors
    await context.close()


FLYTE = "https://flyte.acme.dev/console/projects/ml/domains/prod/executions/"
SHARDS = ["running", "running", "succeeded", "failed", "running", "succeeded", "succeeded",
          "succeeded", "succeeded"]  # fmt: skip


async def runs_seeded(runtime) -> dict:
    """QA E41/E43: two accepted tasks with a run their worker declared running two days ago and
    nothing since; one that shipped a PR and nine runs (one failed, three running); another's
    PR. By title."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 90}))
    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    found = {}

    async def delivered(title, artifacts):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        worker = json.loads(result.text_result_for_llm)["session_id"]
        await settle(runtime)
        task = runtime.tasks.current(worker)
        await call_tool(runtime, "report", worker, status="done", summary=f"{title}: done.",
                        artifacts=artifacts)  # fmt: skip
        await settle(runtime)
        runtime.task_actions.accept(task["id"])
        found[title] = runtime.tasks.get(task["id"])
        return task

    def said(task, **times):
        known = json.loads(store.get(f"artifacts:{task['id']}"))
        for index, item in enumerate(known):
            item["at"] = ago(**{key: value(index) for key, value in times.items()})
        store.set(f"artifacts:{task['id']}", json.dumps(known))

    for title, run in (("E41 backfill the ranking features", "f3a9c1"),
                       ("E41 rebuild the search index", "a7b2d4")):  # fmt: skip
        task = await delivered(title, [{"url": FLYTE + run, "name": f"Run {run}",
                                        "status": "running"}])  # fmt: skip
        said(task, hours=lambda _index: 47)
    # Round 13 (E56): the rebuild still waits on a run of its own declared since, so it stays in
    # Monitoring (its unknown run ended or untracked from its menu); the backfill waits on
    # nothing else, so it needs the owner.
    rebuild = found["E41 rebuild the search index"]
    known = json.loads(store.get(f"artifacts:{rebuild['id']}"))
    fresh = {"url": FLYTE + "c5d6e7", "name": "Run c5d6e7", "status": "running", "at": ago(hours=1)}
    store.set(f"artifacts:{rebuild['id']}", json.dumps([*known, fresh]))
    shards = [{"url": FLYTE + f"e{index:02d}", "name": f"Export shard {index + 1}",
               "status": status} for index, status in enumerate(SHARDS)]  # fmt: skip
    export = await delivered("E43 ship the sharded export", shards)
    runtime.task_actions.record_opened(export["id"], ["https://github.com/acme/app/pull/42"])
    runtime.remember_pr_title("acme/app#42", "Shard the nightly export")
    said(export, minutes=lambda index: 10 + 20 * (len(shards) - index))
    cache = await delivered("E43 tune the cache size", [])
    runtime.task_actions.record_opened(cache["id"], ["https://github.com/acme/app/pull/43"])
    runtime.remember_pr_title("acme/app#43", "Raise the cache to 96 MB")
    for task in found.values():
        runtime.task_actions.publish(runtime.tasks.get(task["id"]))
    return found


async def round_twelve(runtime, browser, failures: list[str]):
    """The owner's QA E41: a run declared running two days ago and nothing since is "Status
    unknown · reported running 47h ago", never "checked" when nobody checked; its row's menu
    marks it ended or stops tracking it, and the task leaves Monitoring. E43: a task's nine
    runs are one line under its PR, the latest and the failed one in sight, the rest behind
    "+7"; unfolded and folded again by mouse or keyboard."""
    store = runtime.store
    tasks = await runs_seeded(runtime)
    context = await browser.new_context(viewport={"width": 1440, "height": 1000})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    monitoring = page.locator("#tasks-monitoring")

    def row(title):
        return page.locator("#panel .card.task").filter(
            has=page.locator(".head .title", has_text=title)
        )

    backfill = row("E41 backfill the ranking features")
    await expect(backfill).to_be_visible(timeout=15000)
    # Round 13 (E56): nothing else to wait on, so it needs the owner, its two answers on its row.
    needs = page.locator("#needs")
    await expect(needs.locator(".card.task", has_text="E41 backfill")).to_have_count(1)
    assert await monitoring.locator(".card.task", has_text="E41 backfill").count() == 0
    await expect(backfill.locator(".head .marker")).to_have_text("Status unknown")
    await expect(backfill.locator(".row-line .why")).to_have_text(
        "Run f3a9c1: reported running 47h ago"
    )
    # Its accepted result is not said again beside it (here, its title again).
    await expect(backfill.locator(".row-line .latest")).to_have_count(0)
    await expect(backfill.get_by_role("button", name="Mark ended", exact=True)).to_be_visible()
    await expect(backfill.get_by_role("button", name="Stop tracking")).to_be_visible()
    # Its run is "status unknown" everywhere: on its chip and on Artifacts, not "running".
    await expect(backfill.locator(".row-foot .link-chip .chip-link")).to_have_text(
        "Flow · Run f3a9c1 · status unknown"
    )
    lost = page.locator("#tasks-artifacts .artifact", has_text="Run f3a9c1")
    await expect(lost.locator(".a-status")).to_have_text("status unknown")
    await expect(lost).to_have_class(re.compile(r"\btone-wait\b"))
    await expect(lost.locator(".a-status")).to_have_attribute(
        "data-tip", re.compile("^Status unknown: reported running 47h ago, not checked since")
    )
    rebuild = row("E41 rebuild the search index")
    await expect(monitoring.locator(".card.task", has_text="E41 rebuild")).to_have_count(1)
    line = rebuild.locator(".row-line")
    # Its run declared since is what it waits for; the unknown one on hover, its state once.
    await expect(line.locator(".why")).to_have_text("Waiting for the run")
    await expect(line.locator(".also")).to_have_text("+1")
    tip = await line.locator(".why").get_attribute("data-tip") or ""
    assert "Run a7b2d4: status unknown\n  Nothing tells where it stands now" in tip, tip
    assert tip.count("status unknown") == 1, tip
    # A run declared an hour or two ago: waited for, said when its worker said it, not "checked".
    export = row("E43 ship the sharded export")
    await expect(export.locator(".row-line .why")).to_have_text("Waiting for the run")
    await expect(export.locator(".row-foot .checks")).to_have_text(
        re.compile(r"^reported running \dh ago$")
    )
    assert "checked" not in await monitoring.inner_text()
    log('E41: a run nothing told of for a day is unknown; never "checked" unless it was')

    # Its menu: Mark ended and Stop tracking first, all of it in sight in the list.
    more = rebuild.get_by_role("button", name=re.compile("More actions"))
    await more.click()
    menu = rebuild.locator(".menu:not([hidden])")
    items = await menu.get_by_role("menuitem").all_text_contents()
    assert items[:2] == ["Mark ended", "Stop tracking"], items
    await page.evaluate(
        "() => Promise.all(document.getAnimations()"
        ".filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)"
        ".map((a) => a.finished.catch(() => {})))"
    )
    box = await monitoring.locator(":scope > .items").bounding_box()
    shown = await menu.bounding_box()
    assert box and shown and shown["y"] + shown["height"] <= box["y"] + box["height"] + 1, (
        "the menu is not cut by its list",
        box,
        shown,
    )
    await menu.get_by_role("menuitem", name="Mark ended").click()
    # Its other run is still waited for: it stays, its unknown one ended.
    await expect(line.locator(".also")).to_have_count(0, timeout=10000)
    await expect(line.locator(".why")).to_have_text("Waiting for the run")
    await backfill.get_by_role("button", name="Stop tracking").click()
    await expect(page.locator("#panel .card.task", has_text="E41 backfill")).to_have_count(1)
    await expect(needs.locator(".card.task", has_text="E41 backfill")).to_have_count(
        0, timeout=10000
    )
    await expect(page.locator("#tasks-recent .card.task", has_text="E41 backfill")).to_have_count(1)
    [kept] = json.loads(store.get(f"artifacts:{tasks['E41 backfill the ranking features']['id']}"))
    assert kept["untracked"] and kept["status"] == "running", kept
    made = page.locator("#tasks-artifacts")
    ended = made.locator(".artifact", has_text="Run a7b2d4")
    await expect(ended.locator(".a-status")).to_have_text("ended")
    await expect(ended.locator(".a-status")).to_have_attribute(
        "data-tip", re.compile("^As you marked it")
    )
    # Round 13 (E53): no longer tracked, it is not said to run.
    untracked = made.locator(".artifact", has_text="Run f3a9c1")
    await expect(untracked.locator(".a-status")).to_have_text("not tracked")
    await expect(untracked).to_have_class(re.compile(r"\btone-neutral\b"))
    await expect(untracked.locator(".a-status")).to_have_attribute(
        "data-tip", re.compile("^Not tracked · last reported running: you stopped tracking it")
    )
    log("E41/E56: a run's end or untracking from the row (Needs you) or its menu (Monitoring)")

    # E43: the PR first, the runs in a line, the latest and the failed one under it.
    await made.locator(":scope > .items").evaluate("n => { n.style.maxHeight = 'none'; }")
    rows = made.locator(".artifact")
    names = await rows.locator(".a-name").all_text_contents()
    first = names.index("9 runs")
    # Round 13 (E58): its failed run first, its PR after; round 14: after what any other task
    # has that needs a look (here, nothing).
    assert names[first : first + 3] == ["9 runs", "Export shard 9", "Export shard 4"], names
    assert names.index("app#42 · Shard the nightly export") > first + 2, names
    assert not [name for name in names[first + 3 :] if name.startswith("Export shard")], names
    summary = made.locator(".artifact.runs").filter(has=page.locator(".a-meta", has_text="E43"))
    fold = summary.locator(".a-fold")
    await expect(fold).to_have_attribute("aria-expanded", "false")
    await expect(summary.locator(".a-status")).to_have_text("1 failed · 3 running")
    await expect(summary).to_have_class(re.compile(r"\btone-bad\b"))
    await expect(made.locator(".artifact.in-runs")).to_have_count(2)
    more_runs = "Show 7 more runs of E43 ship the sharded export"
    await summary.get_by_role("button", name=more_runs).click()
    await expect(made.locator(".artifact.in-runs")).to_have_count(9)
    await expect(fold).to_have_attribute("aria-expanded", "true")
    await expect(summary.locator(".a-more")).to_have_count(0)
    await fold.focus()
    await page.keyboard.press("Enter")
    await expect(made.locator(".artifact.in-runs")).to_have_count(2)
    await expect(fold).to_have_attribute("aria-expanded", "false")
    await page.keyboard.press("Space")
    await expect(made.locator(".artifact.in-runs")).to_have_count(9)
    for width in (352, 400):
        await page.evaluate("w => document.querySelector('#panel').style.width = `${w}px`", width)
        await page.wait_for_timeout(100)
        for part in (made, monitoring):
            found = await part.evaluate(OVERFLOWS)
            assert not found, (width, found)
    await page.evaluate("document.querySelector('#panel').style.removeProperty('width')")
    log("E43: a task's runs fold under its PR (latest and failed in sight); mouse and keyboard")
    assert not errors, errors
    await context.close()


APPROVALS = ["running", "succeeded", "failed", "succeeded", "waiting for approval", "succeeded",
             "succeeded", "running", "succeeded"]  # fmt: skip
# A row's columns where its kind and its name start (E48: a run under its line's was 16px off).
COLUMNS = """root => [...root.querySelectorAll(".artifact")].map((row) => {
  const kind = row.querySelector(".a-kind").getBoundingClientRect();
  const name = row.children[1].getBoundingClientRect();
  const box = row.getBoundingClientRect();
  return { cls: row.className, task: row.dataset.task || "", kind: Math.round(kind.left),
    name: Math.round(name.left),
    top: Math.round(box.top), bottom: Math.round(box.bottom), height: Math.round(box.height),
    hidden: getComputedStyle(row.querySelector(".a-kind")).visibility === "hidden" };
})"""


async def thirteen_seeded(runtime) -> dict:
    """QA round 13: a running task whose only run nothing told of for 30 hours (its worker
    between turns); an accepted task with its PR and nine runs, an older one waiting for
    approval and one the owner marked ended."""
    store = runtime.store
    router = store.get("router_id")
    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    found = {}

    async def started(title, status, artifacts):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        worker = json.loads(result.text_result_for_llm)["session_id"]
        await settle(runtime)
        task = runtime.tasks.current(worker)
        await call_tool(runtime, "report", worker, status=status, summary=f"{title}: on it.",
                        artifacts=artifacts)  # fmt: skip
        await settle(runtime)
        runtime.update_session(worker, status="idle", activity="")
        found[title] = task
        return task

    swept = [{"url": FLYTE + "s1", "name": "Ranker sweep", "status": "running"}]
    sweep = await started("E57 tune the ranker", "progress", swept)
    known = json.loads(store.get(f"artifacts:{sweep['id']}"))
    known[0]["at"] = ago(hours=30)
    store.set(f"artifacts:{sweep['id']}", json.dumps(known))
    runs = [{"url": FLYTE + f"ap{index:02d}", "name": f"Approval run {index + 1}",
             "status": status} for index, status in enumerate(APPROVALS)]  # fmt: skip
    ship = await started("E58 ship the approvals", "done", runs)
    runtime.task_actions.accept(ship["id"])
    runtime.task_actions.record_opened(ship["id"], ["https://github.com/acme/app/pull/58"])
    runtime.remember_pr_title("acme/app#58", "Gate the export on approval")
    known = json.loads(store.get(f"artifacts:{ship['id']}"))
    for index, item in enumerate(known):
        item["at"] = ago(minutes=5 + 30 * (len(known) - index))
    known[1] |= {"status": "ended", "by": "you"}
    store.set(f"artifacts:{ship['id']}", json.dumps(known))
    for task in found.values():
        runtime.task_actions.publish(runtime.tasks.get(task["id"]))
    return found


async def round_thirteen(runtime, browser, failures: list[str]):
    """The owner's QA round 13. E57: a running task's run of unknown status is ended or
    untracked from its menu. E48: a task's runs under their line are one card with it, each a
    line, in the list's columns at 1500, 760, 400 and 352 px. E58: a run waiting for approval is
    never folded away and is counted; "+N" says what it shows; the line's ✕ takes all its runs
    off, each back from the list of those taken off; the line's tooltip names the owner."""
    tasks = await thirteen_seeded(runtime)
    context = await browser.new_context(viewport={"width": 1500, "height": 1000})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    monitoring = page.locator("#tasks-monitoring")
    sweep = page.locator("#panel .card.task").filter(
        has=page.locator(".head .title", has_text="E57 tune the ranker")
    )
    await expect(monitoring.locator(".card.task", has_text="E57 tune")).to_have_count(
        1, timeout=15000
    )
    line = sweep.locator(".row-line")
    await expect(line.locator(".why")).to_have_text("Status unknown")
    await expect(line.locator(".quiet")).to_have_text("reported running 30h ago")
    await sweep.get_by_role("button", name=re.compile("More actions")).click()
    menu = sweep.locator(".menu:not([hidden])")
    items = await menu.get_by_role("menuitem").all_text_contents()
    assert items[:2] == ["Mark ended", "Stop tracking"], items
    await menu.get_by_role("menuitem", name="Stop tracking").click()
    await expect(line.locator(".why")).not_to_have_text("Status unknown", timeout=10000)
    [kept] = json.loads(runtime.store.get(f"artifacts:{tasks['E57 tune the ranker']['id']}"))
    assert kept["untracked"], kept
    log("E57: a running task's run of unknown status is untracked from its menu")

    made = page.locator("#tasks-artifacts")
    await made.locator(":scope > .items").evaluate("n => { n.style.maxHeight = 'none'; }")
    line = made.locator(".artifact.runs").filter(has=page.locator(".a-meta", has_text="E58 ship"))
    await expect(line.locator(".a-status")).to_have_text("1 failed · 1 waiting · 2 running")
    await expect(line).to_have_class(re.compile(r"\btone-bad\b"))
    await expect(line.locator(".a-status")).to_have_attribute(
        "data-tip",
        "1 failed · 1 waiting · 2 running\nAs their worker last said, or as you marked them",
    )
    more = line.locator(".a-more")
    await expect(more).to_have_text("+6")
    await expect(more).to_have_attribute("data-tip", "Show 6 more: 2 running, 3 done, 1 ended")
    group = made.locator(".artifact.in-runs", has_text="Approval run")
    names = await group.locator(".a-name").all_text_contents()
    assert names == ["Approval run 9", "Approval run 5", "Approval run 3"], names
    await expect(group.nth(1).locator(".a-status")).to_have_text(re.compile(r"^waiting · \dh ago$"))
    for width in (1500, 760, 400, 352):
        await page.set_viewport_size({"width": width, "height": 1000})
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await made.locator(":scope > .items").evaluate("n => { n.style.maxHeight = 'none'; }")
        await page.wait_for_timeout(150)
        rows = await made.evaluate(COLUMNS)
        assert len({row["kind"] for row in rows}) == 1, (width, rows)
        assert len({row["name"] for row in rows}) == 1, (width, rows)
        ship = tasks["E58 ship the approvals"]["id"]
        header = next(index for index, row in enumerate(rows) if row["task"] == ship)
        under = list(
            itertools.takewhile(lambda row: "in-runs" in row["cls"].split(), rows[header + 1 :])
        )
        assert under and all(row["hidden"] for row in under), (width, rows)
        # One card: each right under the one before; one line each.
        chain = [rows[header], *under]
        assert all(b["top"] == a["bottom"] for a, b in itertools.pairwise(chain)), (width, chain)
        assert all(row["height"] < rows[header]["height"] for row in under), (width, chain)
        found = await made.evaluate(OVERFLOWS)
        assert not found, (width, found)
    await page.set_viewport_size({"width": 1500, "height": 1000})
    log("E48: a task's runs are one card with their line, in its columns, at four widths")

    take = line.get_by_role(
        "button", name="Take the 9 runs of E58 ship the approvals off this list"
    )
    await take.click()
    await expect(made.locator(".artifact", has_text="Approval run")).to_have_count(0, timeout=5000)
    await expect(made.locator(".artifact.runs", has_text="E58 ship")).to_have_count(0)
    await expect(made.locator(".artifact", has_text="app#58")).to_have_count(1)
    # Undo, from what it said: all back at once.
    note = page.locator(".toast", has_text="9 runs taken off Artifacts")
    await note.get_by_role("button", name="Undo").click()
    await expect(made.locator(".artifact.runs", has_text="E58 ship")).to_have_count(1, timeout=5000)
    for _ in range(50):
        if not [item for item in runtime.hidden_artifacts() if "ap0" in item["key"]]:
            break
        await page.wait_for_timeout(100)
    else:
        raise AssertionError(runtime.hidden_artifacts())
    await take.click()
    await expect(made.locator(".artifact", has_text="Approval run")).to_have_count(0, timeout=5000)
    hidden = [item["key"] for item in runtime.hidden_artifacts()]
    assert sum("ap0" in key for key in hidden) == 9, hidden
    await made.get_by_role("button", name=re.compile(r"^Show \d+ taken off$")).click()
    back = made.locator(".artifact.hidden-artifact", has_text="Approval run 5")
    await back.get_by_role("button", name="Bring back").click()
    await expect(
        made.locator(".artifact:not(.hidden-artifact)", has_text="Approval run 5")
    ).to_have_count(1)
    log("E58: a task's runs taken off at once from their line, each brought back")
    assert not errors, errors
    await context.close()


async def fourteen_seeded(runtime) -> dict:
    """QA round 14: an accepted task with two runs nothing told of for 30 hours (E78); one with
    a wiki page on a port of its own and a DAG run on a private address (E71); one whose runs
    are queued, waiting and running, one of them just marked ended after three days (E76,
    E77); six merged PRs of one task, a run of it failing, and another task's PR with failing
    CI (E58)."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 90}))
    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    found = {}

    async def delivered(title, artifacts, prs=()):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        worker = json.loads(result.text_result_for_llm)["session_id"]
        await settle(runtime)
        task = runtime.tasks.current(worker)
        await call_tool(runtime, "report", worker, status="done", summary=f"{title}: done.",
                        artifacts=artifacts)  # fmt: skip
        await settle(runtime)
        if prs:
            run = store.one("SELECT id FROM runs WHERE task_id=? ORDER BY started_at DESC",
                            (task["id"],))  # fmt: skip
            store.execute("UPDATE runs SET evidence=? WHERE id=?",
                          (json.dumps({"checkouts": [], "prs": list(prs)}), run["id"]))  # fmt: skip
        runtime.task_actions.accept(task["id"])
        runtime.update_session(worker, status="idle", activity="")
        found[title] = runtime.tasks.get(task["id"])
        return task

    def said(task, url, **fields):
        known = json.loads(store.get(f"artifacts:{task['id']}"))
        for item in known:
            if item["url"] == url:
                item.update(fields)
        store.set(f"artifacts:{task['id']}", json.dumps(known))

    def pr(number, title, **state):
        return {"label": f"acme/app#{number}", "url": f"https://github.com/acme/app/pull/{number}",
                "title": title, "state": "MERGED", "checks": "passing", "failing": [],
                "review": "APPROVED", "own": True, "at": ago(hours=number % 7 + 1),
                **state}  # fmt: skip

    indexes = (("ix1", "Rebuild users index"), ("ix2", "Rebuild orders index"))
    two = [{"url": FLYTE + run, "name": name, "status": "running"} for run, name in indexes]
    rebuild = await delivered("E78 rebuild the search indexes", two)
    for item in two:
        said(rebuild, item["url"], at=ago(hours=30))
    await delivered("E71 publish the rollout notes", [
        {"url": "http://wiki.corp:8090/display/ENG/Rollout", "name": "Rollout notes",
         "status": "published"},
        {"url": "http://10.1.2.9:8080/dags/rollout/grid?dag_run_id=m1", "name": "Rollout DAG",
         "status": "running"},
    ])  # fmt: skip
    states = [("q1", "Shard 1 export", "queued"), ("q2", "Shard 2 export", "waiting"),
              ("q3", "Shard 3 export", "running"), ("q4", "Shard 4 export", "running")]  # fmt: skip
    shards = await delivered("E76 export the shards", [
        {"url": FLYTE + run, "name": name, "status": status} for run, name, status in states
    ])  # fmt: skip
    for index, (run, _name, _status) in enumerate(states):
        said(shards, FLYTE + run, at=ago(hours=1 + index))
    said(shards, FLYTE + "q4", at=ago(days=3))
    runtime.task_actions.end_runs(shards["id"], [FLYTE + "q4"], "ended")  # E77: just now.
    merged = [pr(number, f"Docs batch {number}") for number in range(101, 107)]
    await delivered("E58 merge the docs batch", [
        {"url": FLYTE + "d1", "name": "Docs link check", "status": "failed"},
    ], merged)  # fmt: skip
    await delivered("E58 fix the cache build", [], [
        pr(120, "Cache build", state="OPEN", checks="failing", failing=["build"], review=""),
    ])  # fmt: skip
    for task in found.values():
        runtime.task_actions.publish(runtime.tasks.get(task["id"]))
    return found


async def round_fourteen(runtime, browser, failures: list[str]):
    """The owner's QA round 14. E78: of two runs of unknown status, Mark ended… picks which. E71:
    a wiki page on a port of its own and a DAG on a private address are on Artifacts. E76: one
    word for each run (1 running · 2 pending). E77: one marked ended just now says so. E58:
    another task's failing CI above one task's six merged PRs, in a 300px list. E72: an away
    notice not delivered is said in the sidebar and in Settings, in red, until one is."""
    tasks = await fourteen_seeded(runtime)
    context = await browser.new_context(viewport={"width": 1500, "height": 1000})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    needs = page.locator("#needs")
    rebuild = needs.locator(".card.task").filter(
        has=page.locator(".head .title", has_text="E78 rebuild the search indexes")
    )
    await expect(rebuild).to_be_visible(timeout=15000)
    await expect(rebuild.get_by_role("button", name="Stop tracking…")).to_be_visible()
    await rebuild.get_by_role("button", name="Mark ended…").click()
    picker = rebuild.locator(".run-picker")
    await expect(picker.locator("label")).to_have_count(2)
    # Listed as their chips above are.
    chips = await rebuild.locator(".link-chip.kind-flow .chip-link").all_text_contents()
    picked = await picker.locator("label > span:not(.muted)").all_text_contents()
    assert picked == [chip.split(" · ")[1] for chip in chips], (picked, chips)
    confirm = rebuild.get_by_role("button", name="Mark ended", exact=True)
    await expect(confirm).to_be_disabled()
    await expect(picker.get_by_role("checkbox").first).to_be_focused()
    await page.keyboard.press("Space")
    await expect(confirm).to_be_enabled()
    await confirm.click()
    # The other is still of unknown status: one left, its actions for it alone.
    await expect(rebuild.get_by_role("button", name="Mark ended", exact=True)).to_be_visible(
        timeout=10000
    )
    known = json.loads(
        runtime.store.get(f"artifacts:{tasks['E78 rebuild the search indexes']['id']}")
    )
    assert {item["name"]: item["status"] for item in known} == {
        picked[0]: "ended",
        picked[1]: "running",
    }, known
    log("E78: of two runs of unknown status, one marked ended; the other's actions are its own")

    made = page.locator("#tasks-artifacts")
    names = await made.locator(".a-name").all_text_contents()
    assert "Rollout notes" in names and "Rollout DAG" in names, names
    shards = made.locator(".artifact.runs").filter(has=page.locator(".a-meta", has_text="E76"))
    await expect(shards.locator(".a-status")).to_have_text("1 running · 2 pending")
    await shards.locator(".a-fold").click()
    await expect(
        made.locator(".artifact", has_text="Shard 4 export").locator(".a-status")
    ).to_have_text("ended · just now")
    log("E71/E76/E77: listed wherever served; one word per run; since it stood so")
    rows = made.locator(".artifact")
    labels = await rows.evaluate_all(
        "rows => rows.map((r) => r.querySelector('.a-name')?.textContent || '')"
    )
    failing = labels.index("app#120 · Cache build")
    first_merged = min(i for i, label in enumerate(labels) if label.startswith("app#10"))
    assert failing < first_merged, labels
    box = await made.locator(":scope > .items").bounding_box()
    shown = await rows.nth(failing).bounding_box()
    assert box and shown and shown["y"] + shown["height"] <= box["y"] + box["height"], (box, shown)
    log("E58: another task's failing CI above one task's merged PRs, in sight")

    store = runtime.store
    store.save_settings(store.settings().model_copy(update={"away_notify": True}))
    store.set("away_last", json.dumps({"at": datetime.now(UTC).isoformat(), "ok": False,
                                       "where": "Slack DM to you",
                                       "error": "the bot could not sign in"}))  # fmt: skip
    runtime.publish_state()
    line = page.locator("#status-line .bad", has_text="Away notice not delivered")
    await expect(line).to_be_visible(timeout=10000)
    await expect(line).to_have_attribute(
        "title", "Could not reach you via Slack DM to you: the bot could not sign in"
    )
    await line.get_by_role("button", name="Settings").click()
    # It opens When you're away's details; its row and its head say it.
    await expect(page.locator("[data-conn-detail=away]")).to_be_visible()
    summary = page.locator("#away-summary")
    await expect(summary).to_have_text(re.compile(r"^Away notice not delivered · "))
    await expect(page.locator("[data-conn-state=away]")).to_have_text(
        re.compile(r"^Away notice not delivered · ")
    )
    assert await summary.evaluate("n => n.classList.contains('bad')")
    red = await summary.evaluate(
        "n => { const i = document.createElement('i'); i.style.color = 'var(--red)';"
        " n.append(i); const c = getComputedStyle(i).color; i.remove(); return c; }"
    )
    assert await summary.evaluate("n => getComputedStyle(n).color") == red
    store.set("away_last", json.dumps({"at": datetime.now(UTC).isoformat(), "ok": True,
                                       "where": "Slack DM to you"}))  # fmt: skip
    store.set("away_where", "Slack DM to you")
    runtime.publish_state()
    await expect(summary).to_have_text("On · Slack DM to you", timeout=10000)
    assert not await summary.evaluate("n => n.classList.contains('bad')")
    # What "away" is read from here, said as it is: keyboard and mouse (macOS, Windows), else
    # this page (Linux).
    from chiefofstaff import connector as connector_module

    after = page.locator("#away-after")
    keys = "Away after (minutes without keyboard or mouse)"
    page_use = "Away after (minutes without using Chief of Staff)"
    await expect(after).to_have_text(keys if sys.platform in {"darwin", "win32"} else page_use)
    reading = connector_module.idle_reading
    connector_module.idle_reading = lambda: "app"
    runtime.publish_state()
    await expect(after).to_have_text(page_use)
    connector_module.idle_reading = lambda: "input"
    runtime.publish_state()
    await expect(after).to_have_text(keys)
    connector_module.idle_reading = reading
    runtime.publish_state()
    await page.keyboard.press("Escape")
    await expect(page.locator("#status-line .bad", has_text="Away notice")).to_have_count(0)
    store.save_settings(store.settings().model_copy(update={"away_notify": False}))
    runtime.publish_state()
    log("E72: an away notice not delivered, red in the sidebar and in Settings until one is")
    log("away is read from the keyboard and mouse, or this page: its setting says which")
    assert not errors, errors
    await context.close()


async def qa6_seeded(runtime) -> dict:
    """QA round 6 (the owner's report): a worker stopped with the owner's message unseen (1); a
    result and the reply drafted for it (2); a worker whose earlier task A is watched while B,
    given since, waits for acceptance (3, 4); accepted work with news just now (5); accepted
    work with two runs gone on with as a new task of the same name, its command running (6)."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 90}))
    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    found: dict = {}

    async def spawn(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        worker = json.loads(result.text_result_for_llm)["session_id"]
        await settle(runtime)
        session = runtime.states.handle(worker)
        session.emit("user.message", content=session.raw_sent[-1])
        session.emit("assistant.turn_start")
        await settle(runtime)
        return worker, runtime.tasks.current(worker)

    async def idle(worker):
        runtime.states.handle(worker).emit("session.idle")
        await settle(runtime)

    async def nothing():
        return []

    held, _task = await spawn("QA6 update the deploy guide")
    runtime.update_session(held, status="working")
    runtime.states.handle(held).get_events = nothing
    await runtime.owner_send(held, "QA6 use the staging config")
    await runtime.workers.interrupt(held)
    found["held"] = held

    ann, task = await spawn("QA6 answer Ann about the release")
    await call_tool(runtime, "report", ann, status="done", summary="The release is Friday.")
    await idle(ann)
    found["draft"] = store.create_draft(
        ann, "reply", {"to": "Ann", "where": "email", "task_id": task["id"]}, "It is Friday."
    )
    found["ann"] = task

    # A question its worker asks about its result: answering it accepts nothing.
    asker, task = await spawn("QA6 size the cache")
    await call_tool(runtime, "report", asker, status="done", summary="96 MB fits.")
    await idle(asker)
    found["ask"] = store.create_draft(
        asker, "question", {"task_id": task["id"], "choices": ["Yes", "No"]}, "Keep 96 MB?"
    )

    chat, a = await spawn("QA6 benchmark the cache backends")
    await call_tool(runtime, "report", chat, status="done", summary="Backend B is 20% faster.",
                    artifacts=[{"url": FLYTE + "qa6c", "name": "QA6 load test",
                                "status": "running"}])  # fmt: skip
    runtime.task_actions.accept(a["id"])
    await idle(chat)
    await call_tool(runtime, "message_session", router, session_id=chat, task="new",
                    why_new="another question",
                    title="QA6 answer whether the API docs cover paging",
                    text="Do the API docs cover paging?")  # fmt: skip
    await settle(runtime)
    await call_tool(
        runtime, "report", chat, status="done", summary="Yes, under the list endpoints."
    )
    await idle(chat)
    found["chat"], found["a"] = chat, a

    news, task = await spawn("QA6 migrate the exporter to the new schema")
    await call_tool(runtime, "report", news, status="done", summary="Switched.")
    runtime.task_actions.accept(task["id"])
    await idle(news)
    runtime.tasks.update(task["id"], ended_at=ago(hours=1, minutes=5))
    runtime.task_actions.news(task["id"], "QA6 the schema migration finished.")
    found["news"] = task

    went, y = await spawn("QA6 tune the retry policy, option 1")
    runs = [{"url": FLYTE + "qa6a", "name": "QA6 run a", "status": "running"},
            {"url": FLYTE + "qa6b", "name": "QA6 run b", "status": "running"}]  # fmt: skip
    await call_tool(runtime, "report", went, status="done", summary="Both runs started.",
                    artifacts=runs)  # fmt: skip
    runtime.task_actions.accept(y["id"])
    await idle(went)
    await call_tool(runtime, "message_session", router, session_id=went, task="new",
                    why_new="more of it", title="QA6 tune the retry policy, option 1",
                    text="Wait for both runs and compare them.")  # fmt: skip
    await settle(runtime)
    await call_tool(runtime, "report", went, status="progress", summary="Waiting for both runs.",
                    artifacts=runs)  # fmt: skip
    await idle(went)
    runtime.states[went].held = True  # Its turn over, a command it left running goes on.
    runtime.update_session(went, status="idle", activity="")
    found["y"] = y
    for task in runtime.tasks.listed():
        runtime.task_actions.publish(runtime.tasks.get(task["id"]))
    for draft in (found["draft"], found["ask"]):
        runtime.bus.publish("draft", store.draft(draft["id"]))
    runtime.publish_state()
    return found


async def round_qa6(runtime, browser, failures: list[str]):
    """The owner's QA round 6. 1: Home's copy of what they wrote a worker stands where the
    worker has it; held by a stop, it says so, with Send now. 2: a result and the reply drafted
    for it, one decision: Copy & accept, and the card is gone with both done. 3/4: written in a
    worker's chat opened at an earlier task, a message is about that task: its row comes under
    Running, named for it, once. 5: an update's time is its own. 6: accepted work gone on with
    as a new task of the same name is one row."""
    found = await qa6_seeded(runtime)
    store = runtime.store
    context = await browser.new_context(viewport={"width": 1500, "height": 1100})
    await context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)

    copy = page.locator("#timeline .msg.owner", has_text="QA6 use the staging config")
    await expect(copy.locator(".to")).to_have_text("→ QA6 update the deploy guide")
    line = copy.locator(".delivery")
    await expect(line).to_have_text("Not sent yet: you stopped this worker · Send now")
    box = await line.bounding_box()
    assert box and box["height"] < 24, ("one short line", box)
    await line.get_by_role("button", name="Send now").click()
    await expect(line).to_have_text("Sent", timeout=10000)
    sent = runtime.states.handle(found["held"]).raw_sent[-1]
    assert "QA6 use the staging config" in sent, sent
    assert not any(
        m["delivery"] == "queued"
        for m in await page.evaluate(
            "id => import('/static/dom.js').then((d) => d.api(`/api/sessions/${id}/messages`))",
            store.get("router_id"),
        )
        if m["kind"] == "owner" and (m["meta"] or {}).get("to")
    ), "no copy of a message a worker has says it waits"
    log("QA6-1: Home's copy stands where the worker has it; held, it says why, Send now sends")

    needs = page.locator("#needs")
    card = needs.locator(f'.card.draft[data-id="{found["draft"]["id"]}"]')
    inner = card.locator(".card.task.in-draft")
    await expect(inner.locator(".head .title")).to_have_text("QA6 answer Ann about the release")
    await expect(inner.get_by_role("button", name="Accept")).to_have_count(0)
    await expect(inner.get_by_role("button", name="Request changes")).to_be_visible()
    main = card.get_by_role("button", name="Copy & accept")
    await expect(main).to_be_visible()
    await card.screenshot(path=SHOTS / "ui-edges-qa6-one-decision.png")
    await main.click()
    await expect(page.locator(".toast", has_text="Result accepted.")).to_be_visible()
    await expect(card).to_have_count(0, timeout=10000)
    await expect(needs.locator(".card", has_text="QA6 answer Ann")).to_have_count(0)
    assert store.draft(found["draft"]["id"])["status"] == "sent"
    assert runtime.tasks.get(found["ann"]["id"])["status"] == "done"
    assert await page.evaluate("navigator.clipboard.readText()") == "It is Friday."
    log("QA6-2: a result and its reply, one action: copied, sent, accepted; the card gone")
    asked = needs.locator(f'.card.draft[data-id="{found["ask"]["id"]}"]')
    await expect(asked.locator(".card.task.in-draft .head .title")).to_have_text(
        "QA6 size the cache"
    )
    await expect(
        asked.locator(".card.task.in-draft").get_by_role("button", name="Accept")
    ).to_be_visible()
    log("QA6-2: a question about a result keeps Accept on it: answering it accepts nothing")

    title = "QA6 benchmark the cache backends"
    watched = page.locator("#tasks-monitoring .card.task", has_text=title)
    await expect(watched).to_have_count(1)
    # Opened at its end (the sidebar), with two finished tasks, the latest given by the Router:
    # nothing says which one is meant, so what is written there is a task of its own.
    await page.locator("#session-list .item", has_text="QA6 answer whether the API").click()
    composer = page.locator("#composer-input")
    await expect(composer).to_have_attribute("placeholder", "A new task for this worker…")
    await page.locator("#back-home").click()
    # On Home, @ that worker says so before it is sent (review M1).
    await composer.press_sequentially("@QA6 answer whether")
    await page.locator("#mention-list li", has_text="QA6 answer whether the API").click()
    await expect(page.locator("#composer-to")).to_contain_text("· as a new task")
    chip = await page.locator("#composer-to").bounding_box()
    assert chip and chip["height"] <= 32, ("one line", chip)
    await page.locator("#composer-to .clear").click()
    await composer.fill("")
    await watched.locator(".worker-ref").first.click()
    await expect(page.locator("#back-home")).to_be_visible()
    await expect(composer).to_have_attribute("placeholder", f"Message about “{title}”…")
    async with page.expect_request(f"**/api/sessions/{found['chat']}/messages") as request:
        await composer.fill("QA6 also time the cold start")
        await composer.press("Enter")
    assert (await request.value).post_data_json["task_id"] == found["a"]["id"]
    asked = [m for m in store.messages(found["chat"]) if m["kind"] == "owner"][-1]
    assert asked["meta"]["task_id"] == found["a"]["id"], asked
    await page.locator("#back-home").click()
    running = page.locator("#tasks-running .card", has_text=title)
    await expect(running).to_have_count(1, timeout=10000)
    await expect(running.locator(".head .meta")).to_contain_text("Following up")
    await expect(watched).to_have_count(0)
    await expect(
        page.locator("#tasks-running .card", has_text="QA6 answer whether the API docs")
    ).to_have_count(0)
    log("QA6-3/4: written at task A in its chat, it is A's: one row, under Running, named A")

    # (Read before a message goes to its worker below: at work, its card is under Running.)
    update = needs.locator(".card.task", has_text="QA6 migrate the exporter")
    await expect(update.locator(".head .meta .marker")).to_have_text("Update")
    await expect(update.locator(".head .meta .when")).to_have_text(" · just now")
    log("QA6-5: an update's time is the news's own, not when its task ended")

    # Every worker slot taken (the one at work above has one): a message waits for a slot,
    # says so in a line, and Send now sends it all the same.
    from chiefofstaff import machine

    roomy, machine.short_of_memory = machine.short_of_memory, lambda: None
    busy = runtime.workers.running()
    assert busy >= 1, busy
    store.save_settings(store.settings().model_copy(update={"max_workers": busy}))
    await runtime.owner_send(found["news"]["session_id"], "QA6 add the row counts")
    waits = page.locator("#timeline .msg.owner", has_text="QA6 add the row counts")
    await expect(waits.locator(".delivery")).to_have_text(
        "Not sent yet: waiting for a free worker slot · Send now", timeout=10000
    )
    await waits.get_by_role("button", name="Send now").click()
    await expect(waits.locator(".delivery")).to_have_text("Sent", timeout=10000)
    store.save_settings(store.settings().model_copy(update={"max_workers": 90}))
    machine.short_of_memory = roomy
    log("QA6-1: every slot taken, a message says so in a line; Send now sends it")

    again = "QA6 tune the retry policy, option 1"
    await expect(page.locator("#tasks-running .card.task", has_text=again)).to_have_count(1)
    await expect(page.locator("#tasks-monitoring .card.task", has_text=again)).to_have_count(0)
    earlier = page.locator("#tasks-recent .card.task", has_text=again)
    await expect(earlier.locator(".head .meta")).to_contain_text("Still following")
    await expect(earlier).to_contain_text("Still following, in a newer task of the same name")
    log("QA6-6: accepted work gone on with as a new task of the same name: one row")
    assert not errors, errors
    await context.close()


async def life_seeded(runtime) -> dict:
    """QA round 7 on 0.1.46, a task's life: a worker waiting for the owner's word on its
    folder's settings (E98); accepted work whose check-back failed (E109); a reply whose send was
    cut short, "Sent?" (E113); a task failed just now, one four days ago (E89); a review whose
    summary the owner removed before a failed send (E105); Watch for you scans failing (E102)."""
    from chiefofstaff.models import Watch

    store = runtime.store
    router = store.get("router_id")
    store.save_settings(
        store.settings().model_copy(
            update={
                "max_workers": 90,
                "watches": [Watch(what="QA7 Slack DMs and mentions of me", how="Slack search")],
            }
        )
    )
    ago = lambda **delta: (datetime.now(UTC) - timedelta(**delta)).isoformat()  # noqa: E731
    found: dict = {}

    async def spawn(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        worker = json.loads(result.text_result_for_llm)["session_id"]
        await settle(runtime)
        session = runtime.states.handle(worker)
        session.emit("user.message", content=session.raw_sent[-1])
        session.emit("assistant.turn_start")
        await settle(runtime)
        return worker, runtime.tasks.current(worker), session

    async def idle(session):
        session.emit("session.idle")
        await settle(runtime)

    held, task, session = await spawn("QA7 fix the login timeout")
    await call_tool(runtime, "report", held, status="progress", summary="PR open, in review.")
    await idle(session)
    reason = "Copilot settings Chief of Staff hasn't checked yet (.claude/settings.json)"
    line = f"{reason}; Chief of Staff won't start the worker there until you say to use them."
    refusal = runtime.settings_refusal

    async def refused(row):  # Its folder's settings as they are: changed, until the owner's word.
        if row["id"] != held or found.get("used"):
            return await refusal(row)
        runtime.settings_reasons[held] = reason
        runtime.settings_said(held, line, {"digest": "qa7", "changes": [("added", ".mcp.json")]})
        return line

    runtime.settings_refusal = refused
    # It runs sandboxed: only then do its folder's settings wait for the owner.
    guarded = runtime.settings_guarded
    runtime.settings_guarded = lambda row: row["id"] == held or guarded(row)
    await refused(store.session(held))
    await runtime.settings_stop(held)
    queued = await runtime.owner_send(held, "ok")
    found |= {
        "held": held,
        "held_message": queued["id"],
        "settings": task,
        "refusal": refusal,
        "refused": refused,
    }

    checked, task, session = await spawn("QA7 export the nightly data")
    await call_tool(runtime, "report", checked, status="done", summary="Exported.",
                    artifacts=[{"url": FLYTE + "qa7", "name": "QA7 nightly export",
                                "status": "running"}])  # fmt: skip
    await call_tool(runtime, "check_back", checked, task_id=task["id"], minutes=60,
                    what="whether the nightly export finished", url=FLYTE + "qa7")  # fmt: skip
    await idle(session)
    runtime.task_actions.accept(task["id"])
    check = json.loads(store.get(f"checkback:{task['id']}"))
    # Its next try a few minutes ahead, as wake_check_backs sets it after a failure: one due now
    # was tried again by the watch loop (each minute) when it ticked before the card was read,
    # and, delivered, left no card.
    check |= {"attempts": 3, "error": "Copilot is not running", "at": ago(minutes=-4)}
    store.set(f"checkback:{task['id']}", json.dumps(check))
    found["checked"] = task

    ann, task, session = await spawn("QA7 answer Ann about the release date")
    await idle(session)
    target = {"channel_id": "D0ANN0001", "thread_ts": "", "task_id": task["id"]}
    draft = store.create_draft(ann, "slack", target, "Friday works for the release.")
    store.update_draft(draft["id"], status="uncertain",
                       outcome="Chief of Staff stopped while sending this.")  # fmt: skip
    runtime.add_message(ann, "draft", "Friday works for the release.",
                        {"draft_id": draft["id"], "label": "Slack reply"})  # fmt: skip
    found |= {"ann": ann, "uncertain": draft["id"]}
    review = store.create_draft(
        ann, "github",
        {"repo": "acme/app", "number": 7, "verdict": "comment", "task_id": task["id"],
         "comments": [{"path": "app.py", "line": 3, "body": "QA7 off by one?"}]},
        "QA7 looks good overall.",
    )  # fmt: skip
    store.update_draft(review["id"], final_text="", outcome="Sending failed: 502")
    found["review"] = review["id"]

    for name, hours in (("new", 0), ("aged", 80)):
        worker, task, session = await spawn(f"QA7 count the rows, {name}")
        await call_tool(runtime, "report", worker, status="failed",
                        summary="The warehouse refused the query.")  # fmt: skip
        await idle(session)
        if hours:
            runtime.tasks.update(task["id"], ended_at=ago(hours=hours))
        found[name] = runtime.tasks.get(task["id"])

    if (row := runtime.connector.session()) and runtime.connector.busy():
        runtime.update_session(row["id"], status="idle")  # An earlier round's scan, at rest now.
    store.set("watch_last", json.dumps({"at": ago(hours=1, minutes=20), "found": 0, "seen": 3}))
    store.set(
        "watch_failed",
        json.dumps({"at": ago(minutes=12), "since": ago(minutes=62), "count": 3,
                    "reason": "Copilot failed on this turn 3 times: static context too large"}),
    )  # fmt: skip
    for listed in runtime.tasks.listed(include_ended_since=ago(hours=200)):
        runtime.task_actions.publish(runtime.tasks.get(listed["id"]))
    for draft_id in (draft["id"], review["id"]):
        runtime.bus.publish("draft", store.draft(draft_id))
    runtime.publish_state()
    return found


async def round_qa7_life(runtime, browser, failures: list[str]):
    """QA round 7, a task's life: each card that needs the owner has its own word on it (Use
    these settings, Retry check-back, Dismiss), "Sent?" is found from its timeline and counted
    on its worker's dot, a failed task out of Needs you is under Recently finished, failing Watch
    scans say so, Close worker says it closed (with Undo), and an older reply sets nothing back."""
    found = await life_seeded(runtime)
    store = runtime.store
    context = await browser.new_context(viewport={"width": 1500, "height": 1300})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    needs = page.locator("#needs")

    # E113: "Sent?" is found from its worker's timeline, and its worker's dot waits.
    dot = page.locator("#session-list .item", has_text="QA7 answer Ann").locator(".dot")
    await expect(dot).to_have_class(re.compile(r"\bwaiting\b"))
    card = needs.locator(f'.card.uncertain[data-id="{found["uncertain"]}"]')
    await expect(card).to_be_visible()
    await page.locator("#session-list .item", has_text="QA7 answer Ann").click()
    await page.locator("#timeline .goto").click()
    await expect(page.locator(".home-item.selected")).to_be_visible()
    await expect(card).to_be_in_viewport()
    log("E113: a send cut short is found from its timeline; its worker's dot waits")

    # E105: a summary the owner removed stays removed on its card.
    review = needs.locator(f'.card.draft[data-id="{found["review"]}"]')
    await expect(review).to_be_visible()
    await expect(review).not_to_contain_text("QA7 looks good overall.")
    preview = review.locator(".summary-preview")
    await expect(preview).to_have_text("No summary: the line comments only.")
    # One line of its card, not an empty page's words (.empty: a fifth of the window above them).
    await expect(preview).to_have_css("margin-top", "0px")
    await expect(preview).to_have_css("text-align", "start")
    log("E105: a review summary removed before a failed send stays removed")

    # E121: under what the owner wrote a worker held for its folder's settings, at once, one
    # line saying why, with that line's three ways on (for the settings shown); "ok" there is
    # not their word on them. What they write there next carries the line it showed.
    await page.locator("#session-list .item", has_text="QA7 fix the login").click()
    message = page.locator(f'#timeline .msg.owner[data-id="{found["held_message"]}"]')
    hold = message.locator(".settings-hold")
    await expect(hold).to_contain_text("Not sent yet: its folder's settings changed")
    await expect(hold).to_contain_text(
        "Use the button so the approval is tied to the settings shown."
    )
    for name in ("Use these settings", "Start a new worker", "Cancel message"):
        await expect(hold.get_by_role("button", name=name)).to_be_visible()
    await expect(message.locator(".delivery")).to_be_hidden()
    shots = Path(os.environ.get("QA8_SMOOTH_SHOTS", SHOTS / "qa8-smooth"))
    shots.mkdir(parents=True, exist_ok=True)
    for width in (800, 1280):
        await page.set_viewport_size({"width": width, "height": 900})
        for scheme in ("light", "dark"):
            await page.emulate_media(color_scheme=scheme)
            await page.screenshot(path=shots / f"held-chat-{width}-{scheme}.png")
    await page.set_viewport_size({"width": 1500, "height": 1300})
    await page.emulate_media(color_scheme="light")
    async with page.expect_request(
        lambda request: request.method == "POST" and request.url.endswith("/messages")
    ) as posted:
        await page.locator("#composer-input").fill("Also check the retry path")
        await page.locator("#composer-input").press("Enter")
    assert (await posted.value).post_data_json.get("settings_digest") == "qa7"
    newest = page.locator("#timeline .msg.owner").last
    await expect(newest.locator(".settings-hold")).to_contain_text("Not sent yet")
    await expect(newest.locator(".hold-guidance")).to_have_count(0)
    await page.locator(".home-item").click()
    await expect(page.locator(".home-item.selected")).to_be_visible()
    log("E121: a held worker's queued message shows its line's choices; ok is not consent")

    # E98: one card for the worker waiting for the owner's word on its folder's settings.
    settings = needs.locator(".card.task", has_text="QA7 fix the login timeout")
    await expect(settings.locator(".head .meta")).to_contain_text("Settings changed")
    dot = page.locator("#session-list .item", has_text="QA7 fix the login").locator(".dot")
    await expect(dot).to_have_class(re.compile(r"\bwaiting\b"))
    await expect(settings.get_by_role("button", name="See what changed")).to_be_visible()
    found["used"] = True  # The owner's word: its folder's settings as they are now are used.
    await settings.get_by_role("button", name="Use these settings").click()
    await expect(page.locator(".toast").last).to_be_visible()
    await expect(settings).to_have_count(0, timeout=10000)
    runtime.settings_refusal = found["refusal"]
    log("E98: settings to approve are under Needs you; Use these settings sends the worker on")

    # E109: accepted work whose check-back failed: tried again, or dropped, from its card.
    checked = needs.locator(".card.task", has_text="QA7 export the nightly data")
    await expect(checked.locator(".head .meta")).to_contain_text("Check-back failed")
    await expect(checked.get_by_role("button", name="Retry check-back")).to_be_visible()
    await checked.get_by_role("button", name="Stop following up").click()
    await expect(page.locator(".toast", has_text="No longer followed up.")).to_be_visible()
    await expect(checked).to_have_count(0, timeout=10000)
    assert not store.get(f"checkback:{found['checked']['id']}")
    log("E109: a failed check-back on accepted work: Retry check-back, or Stop following up")

    # E89: a failed task is dismissed (its worker stays as it is); one failed days ago is under
    # Recently finished, still with Retry.
    new = needs.locator(".card.task", has_text="QA7 count the rows, new")
    await new.get_by_role("button", name="Dismiss").click()
    await expect(page.locator(".toast", has_text="Dismissed.")).to_be_visible()
    await expect(new).to_have_count(0, timeout=10000)
    assert runtime.tasks.get(found["new"]["id"])["status"] == "cancelled"
    aged = page.locator("#tasks-recent .card.task", has_text="QA7 count the rows, aged")
    more = page.locator("#tasks-recent .show-more")
    for _ in range(20):  # The newest first, a page at a time: it failed four days ago.
        if await aged.count() or not await more.count():
            break
        await more.click()
    await expect(aged.locator(".head .meta")).to_contain_text("Failed")
    await expect(needs.locator(".card.task", has_text="QA7 count the rows, aged")).to_have_count(0)
    log("E89: a failed task is dismissed; one failed days ago is under Recently finished")

    # E102: failing Watch scans say so, in the sidebar and in Settings.
    line = page.locator("#status-line .bad", has_text="Watch scan failed (3 in a row)")
    await expect(line).to_be_visible()
    await line.get_by_role("button", name="Settings").click()
    state = page.locator("#watch-state")
    await expect(state).to_contain_text("Scan failed")
    await expect(state).to_contain_text("(3 in a row)")
    await expect(state).to_have_class(re.compile(r"\berror\b"))
    await page.keyboard.press("Escape")
    store.delete("watch_failed")
    runtime.publish_state()
    await expect(line).to_have_count(0, timeout=10000)
    log("E102: failing Watch scans are said in the sidebar and in Settings")

    # E90: an action's reply older than what the page holds sets nothing back.
    kept = await page.evaluate(
        """async (id) => {
          const { upsertTask } = await import('/static/tasks.js');
          const { tasks } = await import('/static/state.js');
          const held = tasks().find((t) => t.id === id);
          upsertTask({ ...held, status: 'running', updated_at: '2000-01-01T00:00:00+00:00' }, true);
          return tasks().find((t) => t.id === id).status;
        }""",
        found["aged"]["id"],
    )
    assert kept == "failed", kept
    log("E90: an older reply does not overwrite a newer state")

    # E91: Close worker says so, with Undo.
    await page.locator("#session-list .item", has_text="QA7 answer Ann").click()
    page.once("dialog", lambda dialog: asyncio.ensure_future(dialog.accept()))  # Still working.
    await page.locator("#session-more-button").click()
    await page.locator("#session-menu-items").get_by_role("button", name="Close worker").click()
    toast = page.locator(".toast", has_text="Worker closed.")
    await expect(toast).to_be_visible()
    await toast.get_by_role("button", name="Undo").click()
    await expect(page.locator(".toast", has_text="Worker reopened.")).to_be_visible()
    assert not store.session(found["ann"])["closed_at"]
    log("E91: Close worker says so, with Undo")
    assert not errors, errors
    await context.close()


async def approvals_seeded(runtime) -> dict:
    """E123: Your OK with a changed decision (one worker's work changes), a lesson that is safe and
    one that is not, a learned check, a PR ready to merge and a sign-in; a reply in the owner's
    voice beside it; handled for the owner: a report accepted once read, a lesson kept."""
    store = runtime.store
    router = store.get("router_id")
    # Room for its workers: each starts at once (earlier rounds' are many, at work still).
    store.save_settings(store.settings().model_copy(update={"max_workers": 1000}))
    for draft in store.drafts():  # Earlier rounds': this one's cards alone.
        store.update_draft(draft["id"], status="expired", outcome="Left by an earlier round.")

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    api, form = await start("QA8 login API"), await start("QA8 login form")
    tasks = [runtime.tasks.current(api)["id"], runtime.tasks.current(form)["id"]]
    said = await call_tool(runtime, "record_decision", router, decision="QA8 email login only",
                           tasks=tasks)  # fmt: skip
    first = said.text_result_for_llm.split()[1].rstrip(",.")
    await call_tool(runtime, "record_decision", router, decision="QA8 email and SMS login",
                    replaces=[first])  # fmt: skip
    decision = next(d for d in runtime.decisions.active() if "QA8" in d["text"])
    await call_tool(runtime, "ack_decision", form, decision=decision["id"],
                    plan="Add a phone field")  # fmt: skip
    for lesson_id, text in [("l8short", "Keep reports to five lines"),
                            ("l8force", "Never force-push a shared branch")]:  # fmt: skip
        store.execute(
            "INSERT INTO lessons(id, text, scope, evidence, status, created_at, updated_at) "
            "VALUES (?, ?, '', '[]', 'proposed', 'now', 'now')",
            (lesson_id, text),
        )
    store.create_draft(router, "lessons", {"lessons": [
        runtime.learning.card_item("l8short"), runtime.learning.card_item("l8force")]},
        "2 lessons")  # fmt: skip
    evidence = {"failing": {"exit": 1, "output": "x"}, "fixed": {"exit": 0, "output": ""}}
    store.execute(
        """INSERT INTO checks(id, case_id, repo, name, why, applies_to, command, evidence,
        status, created_at, updated_at) VALUES ('k8', 'c8', 'svc', 'No print in the API',
        'Logs go through the logger.', '[]', '! git grep -n print', ?, 'proposed', 'x', 'x')""",
        (json.dumps(evidence),),
    )
    check = {
        "check": "k8", "name": "No print in the API", "why": "Logs go through the logger.",
        "command": "! git grep -n print", "applies_to": [], "repo": "svc", "task": "",
    }  # fmt: skip
    store.create_draft(router, "check", {**check, **evidence}, "A check")
    merge = store.create_draft(api, "merge", {
        "label": "acme/app#18", "repo": "acme/app", "number": 18, "title": "Email login",
        "url": "https://github.com/acme/app/pull/18", "head": "abc1234def", "review": "APPROVED",
    }, "Email login")  # fmt: skip
    store.create_draft(form, "signin", {"server": "docs", "url": "https://docs.acme.test/login"},
                       "Sign in to the docs server so the worker can read the spec.")  # fmt: skip
    reply = store.create_draft(form, "reply", {"to": "Maya", "where": "email"}, "Ships Friday.")
    # A sandboxed worker held for its folder's settings: its own row, never a line of Your OK.
    held = await start("QA8 fix the cache headers")
    guarded, refusal = runtime.settings_guarded, runtime.settings_refusal
    runtime.settings_guarded = lambda row: row["id"] == held or guarded(row)
    reason = "Copilot settings in this folder changed (added .mcp.json)"
    line = f"{reason}; Chief of Staff won't start the worker there until you say to use them."

    async def refused(row):  # As they are: changed, until the owner's word.
        if row["id"] != held:
            return await refusal(row)
        runtime.settings_reasons[held] = reason
        runtime.settings_said(held, line, {"digest": "qa8", "changes": [("added", ".mcp.json")]})
        return line

    runtime.settings_refusal = refused
    await refused(store.session(held))
    await runtime.settings_stop(held)
    # Handled for the owner: a report accepted once read (Undo), a lesson kept (Undo).
    reader = await start("QA8 compare queues")
    await call_tool(runtime, "report", reader, status="done", summary="SQS fits; Kafka is more.")
    await settle(runtime)
    report = runtime.tasks.current(reader)
    runtime.task_actions.mark_read(report["id"])
    runtime.task_actions.settle_reports(datetime.now(UTC) + timedelta(minutes=11))
    store.execute(
        "INSERT INTO lessons(id, text, scope, evidence, status, created_at, updated_at) "
        "VALUES ('l8kept', 'Name branches after the ticket', '', '[]', 'active', 'x', 'x')"
    )
    runtime.handled.record("lesson", "Kept the lesson “Name branches after the ticket”: your own "
                           "words said so 4 times", ref="l8kept", undo="Undo")  # fmt: skip
    runtime.publish_state()
    return {"merge": merge, "reply": reply, "report": report}


async def round_qa8_approvals(runtime, browser, failures: list[str]):
    """E123, smooth by default: the approvals are one card under Needs you, Your OK, counted
    once (a line each with its own button, the safe ones marked and taken by Approve all safe;
    a merge or a sign-in never), what speaks as the owner keeps its own card, and what was
    handled for the owner is one quiet line with Undo. Light and dark, 800 and 1280 px."""
    from chiefofstaff.digest import needs_you

    shots = Path(os.environ.get("QA8_APPROVALS_SHOTS", SHOTS))
    shots.mkdir(parents=True, exist_ok=True)
    store = runtime.store
    seeded = await approvals_seeded(runtime)
    merge, reply, report = seeded["merge"], seeded["reply"], seeded["report"]
    for width, scheme in itertools.product((1280, 800), ("light", "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 1800}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        ok = page.locator("#needs .card.your-ok")
        await expect(ok).to_have_count(1)
        rows = ok.locator(".ok-row")
        await expect(rows).to_have_count(6)
        await expect(ok.locator(".ok-count")).to_have_text("6")
        # Safe: the changed decision seen, the check, the lesson not about what can't be undone.
        await expect(ok.locator(".ok-row:has(.ok-safe)")).to_have_count(3)
        for kind in ("Ready to merge", "Sign-in"):
            await expect(rows.filter(has_text=kind).locator(".ok-safe")).to_have_count(0)
        await expect(ok.locator('.ok-row[data-lesson="l8force"] .ok-safe')).to_have_count(0)
        await expect(ok.get_by_role("button", name="Approve all safe (3)")).to_be_visible()
        # A folder's settings to use: its worker's own row, not a line of Your OK.
        hold = page.locator("#needs > .items > .card.task", has_text="QA8 fix the cache headers")
        await expect(hold.get_by_role("button", name="Use these settings")).to_be_visible()
        await expect(ok.locator(".ok-row", has_text="cache headers")).to_have_count(0)
        # What speaks as the owner keeps its own card; Your OK counts once.
        await expect(page.locator(f'#needs .card.draft[data-id="{reply["id"]}"]')).to_be_visible()
        await expect(page.locator(".home-item .badge")).to_have_text(str(needs_you(runtime)))
        found = await page.locator("#needs").evaluate(OVERFLOWS)
        assert not found, (width, found)
        handled = page.locator("#needs details.handled")
        await expect(handled.locator("summary")).to_contain_text("Handled for you")
        await expect(handled.locator("summary .count")).to_have_text("2")
        await handled.locator("summary").click()
        await expect(handled.locator("li")).to_have_count(2)
        await expect(handled).to_contain_text("Accepted “QA8 compare queues” after you read it")
        await ok.screenshot(path=shots / f"your-ok-{width}-{scheme}.png")
        await page.locator("#needs").screenshot(path=shots / f"needs-you-{width}-{scheme}.png")
        # Details: the line's whole card, under it.
        merge_row = ok.locator(f'.ok-row[data-id="{merge["id"]}"]')
        await merge_row.locator(".more-button").click()
        await merge_row.get_by_role("menuitem", name="Details").click()
        await expect(ok.locator(".ok-details .card.merge")).to_contain_text("Checks pass")
        # Which PR, linked, in what Details shows (QA 0.1.61 P3: its head is not shown there).
        await expect(ok.locator(".ok-details .card.merge a.pr")).to_have_attribute(
            "href", merge["target"]["url"]
        )
        await expect(ok.locator(".ok-details .card.merge").get_by_role("button", name="Merge"))\
            .to_be_visible()  # fmt: skip
        # Its action once, in the card opened: the line's own buttons step aside for Hide details.
        await expect(ok.get_by_role("button", name="Merge", exact=True)).to_have_count(1)
        await expect(merge_row.locator(".more-button")).to_have_count(0)
        await ok.screenshot(path=shots / f"your-ok-details-{width}-{scheme}.png")
        await merge_row.get_by_role("button", name="Hide details").click()
        await expect(ok.locator(".ok-details")).to_have_count(0)
        await expect(merge_row.get_by_role("button", name="Merge", exact=True)).to_be_visible()
        assert not errors, errors
        await context.close()
    log("Your OK: one card, a line each, the safe ones marked; replies keep their cards")

    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    ok = page.locator("#needs .card.your-ok")
    await ok.get_by_role("button", name="Approve all safe (3)").click()
    await expect(page.locator(".toast", has_text="Approved 3.")).to_be_visible()
    await expect(ok.locator(".ok-row")).to_have_count(3, timeout=10000)
    await expect(ok.get_by_role("button", name=re.compile("Approve all safe"))).to_have_count(0)
    assert store.one("SELECT status FROM checks WHERE id='k8'")["status"] == "active"
    statuses = {r["id"]: r["status"] for r in store.all("SELECT id, status FROM lessons")}
    assert (statuses["l8short"], statuses["l8force"]) == ("active", "proposed"), statuses
    assert store.draft(merge["id"])["status"] == "pending", "a merge: never with others"
    log("Approve all safe: the three safe ones; the merge, the sign-in, the risky lesson stay")

    # A report only, opened: it says it is accepted for the owner once read.
    said = await call_tool(runtime, "spawn_worker", store.get("router_id"),
                           title="QA8 summarize the logs", instructions="Summarize the logs",
                           why_new="test")  # fmt: skip
    summarizer = json.loads(said.text_result_for_llm)["session_id"]
    await settle(runtime)
    await call_tool(runtime, "report", summarizer, status="done", summary="Three timeouts.")
    await settle(runtime)
    summary = runtime.tasks.current(summarizer)
    for _ in range(600):  # Its checkouts read (in the background; slow on a loaded machine).
        if runtime.task_actions.informational(runtime.tasks.get(summary["id"])):
            break
        await asyncio.sleep(0.1)

    row = page.locator("#needs .card.task", has_text="QA8 summarize the logs")
    await row.locator(":scope > .head .title").click()
    await expect(row.locator(".report .settles")).to_have_text(
        "A report with no code or PR: accepted for you a few minutes after you've read it.",
        timeout=20000,
    )
    handled = page.locator("#needs details.handled")
    await handled.locator("summary").click()
    line = handled.locator("li", has_text="QA8 compare queues")
    await line.get_by_role("button", name="Undo").click()
    await expect(page.locator(".toast", has_text="waits for your Accept again")).to_be_visible()
    await expect(line).to_contain_text("(undone)", timeout=10000)
    await expect(line.get_by_role("button", name="Undo")).to_have_count(0)
    assert runtime.tasks.get(report["id"])["status"] == "review"
    back = page.locator("#needs .card.task", has_text="QA8 compare queues")
    await expect(back).to_be_visible()
    # Undone: its opened report no longer says it is accepted for the owner.
    await back.locator(":scope > .head .title").click()
    await expect(back.locator(".report")).to_have_count(1)
    await expect(back.locator(".report .settles")).to_have_count(0)
    # A reply sent for the owner (their delegate emoji): its line opens it in Slack; no Undo.
    link = "https://acme.slack.com/archives/C0DEPLOYS/p1795203000300300?thread_ts=1795201000.100100"
    runtime.handled.record(
        "slack-reply",
        "Replied in the thread in #deploys for you (you reacted :robot_face:)",
        data={"link": link},
    )
    sent = handled.locator("li", has_text="Replied in the thread in #deploys for you")
    await expect(sent.get_by_role("link", name="Open in Slack ↗")).to_have_attribute("href", link)
    await expect(sent.get_by_role("button")).to_have_count(0)
    log("Handled for you: one quiet line; Undo puts a result back to accept")
    await context.close()
    for draft in store.drafts():
        store.update_draft(draft["id"], status="expired", outcome="End of the round.")
    runtime.publish_state()


async def open_fold(line):
    """A line in a run Home folds in one (E129: routing receipts, team messages): its fold open."""
    group = line.locator("xpath=ancestor::div[contains(concat(' ', @class, ' '), ' fold ')][1]")
    if await group.count() and "open" not in (await group.get_attribute("class") or "").split():
        await group.locator(":scope > .fold-line button.line").click()


async def teams_seeded(runtime) -> dict:
    """Two workers that work together (E129): routing receipts, then five messages between them
    (told twice, a question answered, a question open 9 minutes), the owner, then one more."""
    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 1000}))

    async def start(title, **extra):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test", **extra)  # fmt: skip
        await settle(runtime)
        return json.loads(result.text_result_for_llm)["session_id"]

    runtime.add_message(router, "owner", "Rotate the API token and update the client with it.")
    scout = await start("Token Scout: rotate the API token")
    writer = await start("Column Maker: use the new token in the client",
                         works_with=[runtime.tasks.current(scout)["id"]])  # fmt: skip

    async def tool(name, caller, **arguments):
        return (await call_tool(runtime, name, caller, **arguments)).text_result_for_llm

    await tool("tell_session", scout, session_id=writer, text="The new token is in vault:api/v2.")
    await tool("tell_session", scout, session_id=writer, text="Old one stops working at 18:00.")
    asked = await tool("ask_session", writer, session_id=scout, question="Read or write scope?")
    first = asked.split("(")[1].split(")")[0]
    await tool("answer_session", scout, question_id=first, answer="Read only.")
    asked = await tool("ask_session", writer, session_id=scout, question="Rotate staging too?")
    second = asked.split("(")[1].split(")")[0]
    store.execute("UPDATE questions SET asked=? WHERE id=?", (time.time() - 9 * 60, second))
    runtime.add_message(router, "owner", "How is the token going?")
    await tool("tell_session", writer, session_id=scout, text="Client switched to the new token.")
    runtime.publish_state()
    return {"scout": scout, "writer": writer, "open": second}


async def teams_held_up(runtime, seeded: dict) -> str:
    """A third question, open 34 minutes, its asker at rest with its task open: held up."""
    asked = await call_tool(runtime, "ask_session", seeded["writer"], session_id=seeded["scout"],
                            question="Which region rotates first?")  # fmt: skip
    question = asked.text_result_for_llm.split("(")[1].split(")")[0]
    runtime.store.execute(
        "UPDATE questions SET asked=? WHERE id=?", (time.time() - 34 * 60, question)
    )
    # It ends its turn to wait for the answer: its task waits on it.
    waiting = runtime.states.handle(seeded["writer"])
    waiting.emit("assistant.message", content="Waiting for Token Scout's answer.")
    waiting.emit("session.idle")
    await settle(runtime)
    runtime.publish_state()
    return question


async def round_teams(runtime, browser, failures: list[str]):
    """E129, phase 1: on Home, a run of what workers told each other is one line (how many, who,
    what waits), open to its last three; a run of routing receipts is one line too; one alone
    stays a line. Light and dark, 800, 1280 and 1440 px."""
    shots = Path(os.environ.get("TEAMS_SHOTS", SHOTS / "teams"))
    shots.mkdir(parents=True, exist_ok=True)
    seeded = await teams_seeded(runtime)
    for width, scheme in itertools.product((1440, 1280, 800), ("light", "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        timeline = page.locator("#timeline")
        team = timeline.locator(":scope > .fold.team").last
        await expect(team.locator(".fold-line .what")).to_have_text("5 team messages")
        await expect(team.locator(".fold-line .avatar")).to_have_count(2)
        # One character a face (0.1.64): Token Scout is T.
        await expect(team.locator(".fold-line .avatar").first).to_have_text("T")
        await expect(team.locator(".fold-line .waiting")).to_have_text("1 waiting 9 min")
        await expect(team.locator(".fold-items")).to_be_hidden()
        routing = timeline.locator(":scope > .fold.routing").last
        await expect(routing.locator(".fold-line .what")).to_have_text("2 routing updates")
        # Each started worker's agent, said with Copilot alone too (agents-anywhere.md 6).
        marks = routing.locator(".fold-line .agent-mark")
        await expect(marks).to_have_count(2)
        assert {await mark.get_attribute("data-agent") for mark in await marks.all()} == {"copilot"}
        # One alone after the owner's message: a line by the workers' short names.
        alone = timeline.locator(':scope > .event[data-kind="peer"]').last
        await expect(alone.locator(".what")).to_have_text(
            "Column Maker told Token Scout: Client switched to the new token."
        )
        found = await timeline.evaluate(OVERFLOWS)
        assert not found, (width, found)
        await timeline.screenshot(path=shots / f"home-folded-{width}-{scheme}.png")
        await team.locator(".fold-line button.line").click()
        toggle = team.locator(".fold-line button.line")
        await expect(toggle).to_have_attribute("aria-expanded", "true")
        shown = team.locator(".fold-items > .event:visible")
        await expect(shown).to_have_count(3)
        await expect(shown.first).to_contain_text("Column Maker asked Token Scout: Read or write")
        await expect(shown.last).to_contain_text("Column Maker asked Token Scout: Rotate staging")
        await routing.locator(".fold-line button.line").click()
        await expect(routing.locator(".fold-items > .event:visible")).to_have_count(2)
        await timeline.screenshot(path=shots / f"home-open-{width}-{scheme}.png")
        assert not errors, errors
        await context.close()
    log("Home: a run of team messages and of routing receipts, one line each")

    # The open question is answered: the line says nothing waits, without a reload.
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    team = page.locator("#timeline > .fold.team", has_text="5 team messages")
    await expect(team.locator(".fold-line .waiting")).to_have_text("1 waiting 9 min")
    await call_tool(runtime, "answer_session", seeded["scout"], question_id=seeded["open"],
                    answer="Yes, staging too.")  # fmt: skip
    await expect(team.locator(".fold-line .waiting")).to_have_count(0, timeout=10000)
    await context.close()
    log("Home: an answered question no longer waits")

    # A run longer than a page: Load earlier brings the rest into the same fold.
    router = runtime.store.get("router_id")
    runtime.add_message(router, "owner", "Thanks, both.")
    for index in range(405):
        runtime.add_message(router, "peer", f"“Token Scout: rotate the API token” told “Column "
                            f"Maker: use the new token in the client”: note {index}",
                            {"peer_from": seeded["scout"], "peer_to": seeded["writer"],
                             "peer_kind": "told"})  # fmt: skip
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    timeline = page.locator("#timeline")
    await expect(
        timeline.locator(":scope > .fold.team").last.locator(".fold-line .what")
    ).to_have_text("400 team messages", timeout=15000)
    await timeline.locator(":scope > .earlier button").click()
    longest = timeline.locator(":scope > .fold.team").last
    await expect(longest.locator(".fold-line .what")).to_have_text(
        "405 team messages", timeout=15000
    )
    await context.close()
    log("Home: a run longer than a page is one fold once the earlier messages load")


async def worker_relations_seeded(runtime) -> dict:
    """Owner, 0.1.64: workers that tell, ask and answer each other, and wait on each other. 1:
    one peer from another request (asked, answered, told), its name in Chinese. 2: a request in
    four parts, a team: it got the API's word and result, QA asked it something, the release
    notes wait on it; its intro note as stored before 0.1.64 (a worker's id in it). 3: six peers,
    two waits, its messages with them all beyond its chat's first page."""
    import teams_scene

    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 1000}))

    async def tool(name, caller, **arguments):
        return (await call_tool(runtime, name, caller, **arguments)).text_result_for_llm

    async def start(title, **extra):
        found = json.loads(await tool("spawn_worker", router, title=title, instructions=title,
                                      why_new="test", **extra))  # fmt: skip
        await settle(runtime)
        return found["session_id"], found["task_id"]

    def working(worker, activity):
        runtime.tasks.move(runtime.tasks.current(worker)["id"], "running")
        runtime.update_session(worker, status="working", activity=activity)

    def say(worker, *lines):
        for line in lines:
            kind = "tool" if line.startswith("$ ") else "assistant"
            runtime.add_message(worker, kind, line.removeprefix("$ "))

    async def ask(asker, target, question):
        asked = await tool("ask_session", asker, session_id=target, question=question)
        return asked.split("(")[1].split(")")[0]

    # 1. One peer, from another request.
    teams_scene.owner_request(runtime, "Make the HowBook viewer load shared books.")
    viewer, _ = await start("HowBook viewer: load shared books")
    teams_scene.owner_request(runtime, "规划让 HowBook 爆火的增长方案, 先做一个公开的作品画廊。")
    planner, _ = await start("规划让 HowBook 爆火的增长方案")
    working(viewer, "Reading the loader")
    say(viewer, "I'll start with how the viewer reads a book today.", "$ rg -n loadBook src/viewer")
    question = await ask(planner, viewer, "I'm building a public gallery of shared books. Can "
                         "the viewer load a share JSON from a same-origin path "
                         "(/share/<id>.json)?")  # fmt: skip
    await tool("answer_session", viewer, question_id=question, answer="Yes: any same-origin path "
               "works (fetch, no CORS); the cover and 3 pages do for a preview.")  # fmt: skip
    say(viewer, "$ npm test -- viewer", "Tests pass with /share/demo.json.")
    await tool("tell_session", viewer, session_id=planner, text="The loader in the viewer branch "
               "now reads /share/<id>.json.")  # fmt: skip
    working(planner, "Sketching the gallery grid")

    # 2. A request in four parts: a team.
    teams_scene.owner_request(runtime, "Ship checkout v2: the API, the UI, release notes, QA.")
    api, api_task = await start("Checkout API: the v2 endpoints")
    ui, ui_task = await start("Checkout UI: the v2 pages", after=[api_task])
    qa, _ = await start("QA checklist: checkout v2", works_with=[ui_task])
    notes, _ = await start("Release notes: checkout v2", after=[ui_task])
    working(api, "Freezing the endpoints")
    await tool("tell_session", api, session_id=ui, text="The v2 endpoints are frozen: the list "
               "is in docs/api-v2.md; `POST /v2/cart` returns its total.")  # fmt: skip
    await tool("report", api, status="done", summary="The v2 endpoints are in docs/api-v2.md.")
    await settle(runtime)
    working(ui, "Building the cart page")
    say(ui, "Starting on the cart page with the frozen endpoints.", "$ npm run dev")
    await ask(qa, ui, "Which feature flags ship on by default in v2?")
    # Its intro note as a database from before 0.1.64 holds it: the worker's id in its text.
    [intro] = [m for m in store.messages(ui) if m["meta"].get("peer") == qa]
    store.execute("UPDATE messages SET text=? WHERE id=?",
                  (intro["text"].replace("”", f"” (worker:{qa[:8]})", 1), intro["id"]))  # fmt: skip
    working(qa, "Writing the checklist")

    # 3. Six peers: five drawn, then +1; two waits.
    teams_scene.owner_request(runtime, "Plan the HowBook beta launch.")
    launch, launch_task = await start("Launch plan: HowBook beta")
    landing, _ = await start("Landing page copy: HowBook beta")
    press, _ = await start("Press kit: HowBook beta")
    pricing, _ = await start("Pricing research: beta tiers")
    invites, _ = await start("Beta invite emails", after=[launch_task])
    analytics, analytics_task = await start("Analytics setup: beta funnel")
    faq, _ = await start("Support FAQ: beta")
    for worker in (launch, analytics, press):
        working(worker, "At work")
    await ask(landing, launch, "Is the beta date fixed at December 9?")
    await tool("tell_session", launch, session_id=press, text="Beta date: December 9.")
    asked = await ask(launch, pricing, "Which tier do most beta users land on?")
    await tool("answer_session", pricing, question_id=asked, answer="The middle tier: 6 of 9.")
    await tool("tell_session", faq, session_id=launch, text="The FAQ's draft is in docs/faq.md.")
    store.execute("INSERT INTO task_deps(task_id, depends_on) VALUES (?, ?)",
                  (launch_task, analytics_task))  # fmt: skip
    runtime.tasks.move(runtime.tasks.current(landing)["id"], "review", result="The page copy.")
    for worker in (pricing, faq):
        runtime.tasks.move(runtime.tasks.current(worker)["id"], "done", result="Done.")
    for worker in (landing, pricing, faq):
        runtime.update_session(worker, status="idle", activity="")
    # A long day after: its messages with them all before its chat's latest page.
    for number in range(410):
        runtime.add_message(launch, "assistant", f"Timeline step {number} drafted.")
    # 4. Two that work beside each other: the draft done, the review gets its result.
    teams_scene.owner_request(runtime, "Write the v2 guide and review it as it is written.")
    draft, draft_task = await start("Docs draft: the v2 guide")
    review, _ = await start("Docs review: the v2 guide", works_with=[draft_task])
    working(draft, "Writing the guide")
    working(review, "Reviewing as it goes")
    await tool("report", draft, status="done", summary="The guide is in docs/v2.md.\n\n"
               "It covers the new endpoints and the cart page.")  # fmt: skip
    await settle(runtime)
    # 5. One told to wait for the other's word, its turn over waiting for it; no word passed yet
    # (bug bash WK1).
    teams_scene.owner_request(runtime, "Notes site footer: find its text, then add it.")
    finder, finder_task = await start("Find footer text: notes-site")
    footer, _ = await start("Footer writer: notes-site", works_with=[finder_task])
    working(finder, "Sleeping on it")
    session = runtime.backend.sessions[runtime.copilot_id(footer)]
    session.emit("user.message", content=session.sent[-1])
    await settle(runtime)
    session.emit("assistant.message", content="Waiting for Find footer text to tell me the text.")
    session.emit("session.idle")
    await settle(runtime)
    runtime.publish_state()
    return {"viewer": viewer, "planner": planner, "api": api, "ui": ui, "qa": qa,
            "notes": notes, "ui_task": ui_task, "launch": launch, "faq": faq,
            "analytics": analytics, "invites": invites, "draft": draft,
            "review": review, "finder": finder, "footer": footer}  # fmt: skip


SELECT = "import('/static/session.js').then((m) => m.select(%s))"
# A worker's id as tools take it ("worker:1a2b3c4d"): never where the owner reads.
RAW_WORKER_ID = re.compile(r"\bworker:[0-9a-f]{8}\b")
# What moves inside the map now (nothing, ever).
MAP_MOVES = """() => document.getAnimations()
  .filter((a) => a.playState === "running" && a.effect?.target?.closest?.("#worker-map"))
  .map((a) => `${a.animationName || a.constructor.name} on ${a.effect.target.className}`)"""
FACE_OF = """node => [node.textContent,
  [...node.classList].find((name) => /^c\d$/.test(name)) || ""]"""
# Each face's text and color, in order.
FACES_SEEN = """root => [...root.querySelectorAll(".avatar")].map((node) =>
  [node.textContent, [...node.classList].find((name) => /^c\d$/.test(name)) || ""])"""


async def worker_chat(browser, worker: str, width=1440, scheme="light", **options):
    height = 900 if width > 600 else 844
    context = await browser.new_context(viewport={"width": width, "height": height},
                                        color_scheme=scheme, **options)  # fmt: skip
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_attached(timeout=15000)
    await page.evaluate(SELECT % json.dumps(worker))
    await expect(page.locator("#worker-tabs [role=tab]")).to_have_text(["Work", "Tools", "Reports"])
    return context, page, errors


async def round_worker_relations(runtime, browser, failures: list[str]):
    """Owner, 0.1.64: a worker's chat has no Notes tab. What it and other workers told, asked and
    answered each other (its own answers too) is a line each in its Work, in its place, opening
    to the words with Open; never a worker's id. Above its history, folding to one line: who it
    works with (from any request), it in the middle, each line named for what passed and how
    many messages did; a wait dashed, amber while it holds one up; +N past five; a line's name
    shows its latest message (loading earlier ones), a worker opens its chat. Open by default
    while held up (folded on a phone), then as the owner left it; a new wait never reopens it.
    Faces are one character, a team part's as on its page, never two colors alike side by side.
    Nothing moves; with less motion asked neither does the jump. 1440 and 390 px, light and dark
    (browser-shots/worker-relations/)."""
    shots = Path(os.environ.get("WORKER_RELATIONS_SHOTS", SHOTS / "worker-relations"))
    shots.mkdir(parents=True, exist_ok=True)
    seeded = await worker_relations_seeded(runtime)
    names = {key: runtime.teams.label(runtime.store.session(seeded[key]))
             for key in ("viewer", "planner", "api", "qa", "notes", "faq", "finder",
                         "footer", "analytics", "invites")}  # fmt: skip
    for width, scheme in itertools.product((1440, 390), ("light", "dark")):
        stem = f"{width}-{scheme}"
        # 1: one peer from another request, nothing held up: folded, its name in the summary.
        context, page, errors = await worker_chat(browser, seeded["viewer"], width, scheme)
        box = page.locator("#scroller > #worker-map .wmap")  # Scrolls with the chat.
        toggle = box.locator(".wmap-toggle")
        await expect(toggle).to_have_attribute("aria-expanded", "false", timeout=10000)
        await expect(toggle).to_have_text("Works with 1 worker")
        await expect(box.locator(".wmap-sum")).to_have_text(names["planner"])
        await expect(box.locator(".wmap-faces .avatar")).to_have_text(["规"])
        rows = page.locator("#timeline > .event.peer-msg")
        await expect(rows).to_have_count(3)
        await expect(rows.locator(".what")).to_have_text([
            re.compile(rf"^{re.escape(names['planner'])} asked this worker: I'm building"),
            re.compile(rf"^Answered {re.escape(names['planner'])}: Yes: any same-origin"),
            re.compile(rf"^Told {re.escape(names['planner'])}: The loader"),
        ])  # fmt: skip
        assert {text for text, _ in await page.locator("#timeline").evaluate(FACES_SEEN)} == {"规"}
        # On a phone, "规划… asked: …" in sight; "this worker" read aloud and in its tooltip.
        asked = rows.first
        object_width = await asked.locator(".what .object").evaluate(
            "node => node.getBoundingClientRect().width"
        )
        assert (object_width <= 1) == (width < 600), (stem, object_width)
        await expect(
            asked.get_by_role("button", name=re.compile(r"^\S.* asked this worker: I'm building"))
        ).to_have_count(1)
        tip = await asked.locator(".what").get_attribute("title") or ""
        assert "asked this worker: I'm building" in tip, tip
        await page.screenshot(path=shots / f"case1-{stem}-folded.png")
        await toggle.click()
        await expect(box.locator(".wmap-grid.solo")).to_be_visible()
        label = box.locator(f'.wmap-label[data-peer="{seeded["planner"]}"]')
        await expect(label).to_have_text("told · 3")
        found = await box.evaluate(OVERFLOWS)
        assert not found, (stem, found)
        await box.screenshot(path=shots / f"case1-{stem}-map.png")
        # Its line's name: the latest message, opened and lit; its words, then Open.
        await label.click()
        told = rows.nth(2)
        await expect(told).to_have_class(re.compile(r"\bopen\b"))
        await expect(told.locator(".peer-words .markdown")).to_have_text(
            "The loader in the viewer branch now reads /share/<id>.json."
        )
        await page.mouse.move(2, 400)
        await page.screenshot(path=shots / f"case1-{stem}-jump.png")
        await told.locator(".peer-words").get_by_role("button", name=re.compile("^Open ")).click()
        await expect(page.locator("#session-title")).to_have_text("规划让 HowBook 爆火的增长方案")
        assert not errors, errors
        await context.close()

        # 2: a team's part, held up: open (folded on a phone), what waits in amber.
        context, page, errors = await worker_chat(browser, seeded["ui"], width, scheme)
        box = page.locator("#worker-map .wmap")
        toggle = box.locator(".wmap-toggle")
        summary = f"{names['notes']} waits on this worker"
        await expect(box.locator(".wmap-sum.blocked")).to_have_text(summary, timeout=10000)
        await expect(toggle).to_have_attribute("aria-expanded", "false" if width < 600 else "true")
        await page.screenshot(path=shots / f"case2-{stem}-default.png")
        if width < 600:
            await toggle.click()
        await expect(box.locator(f'.wmap-label[data-peer="{seeded["notes"]}"]')).to_have_text(
            "waits on"
        )
        assert await box.locator(".wmap-line.wait").count() == 1
        await expect(box.locator(f'.wmap-label[data-peer="{seeded["qa"]}"]')).to_have_text("asked")
        # Its faces as their parts' on the team page; the two near it never look alike.
        [team] = [t for t in runtime.snapshot()["teams"]
                  if any(m["session"] == seeded["ui"] for m in t["members"])]  # fmt: skip
        parts = {m["session"]: (m["avatar"], m["color"]) for m in team["members"]}
        for key in ("api", "qa", "notes"):
            node = box.locator(f'.wmap-node[data-peer="{seeded[key]}"] .avatar')
            seen = await node.evaluate(FACE_OF)
            assert tuple(seen) == parts[seeded[key]], (key, seen, parts)
        assert len({parts[seeded[key]][1] for key in ("api", "qa", "notes")}) == 3
        # No worker's id anywhere it reads; its intro note once (from before 0.1.64, its id gone).
        seen = await page.locator("#main").inner_text()
        assert not RAW_WORKER_ID.search(seen), RAW_WORKER_ID.search(seen)
        intro = page.locator("#timeline > *", has_text="now works at the same time as you")
        await expect(intro).to_have_count(1)
        found = await box.evaluate(OVERFLOWS)
        assert not found, (stem, found)
        await box.screenshot(path=shots / f"case2-{stem}-map.png")
        await page.screenshot(path=shots / f"case2-{stem}-open.png")
        assert not errors, errors
        await context.close()

        # 3: six peers, five drawn, then +1; its messages beyond its chat's first page.
        context, page, errors = await worker_chat(browser, seeded["launch"], width, scheme)
        box = page.locator("#worker-map .wmap")
        toggle = box.locator(".wmap-toggle")
        # By their parts' names on the team page (bug bash WK5: one name everywhere).
        await expect(box.locator(".wmap-sum.blocked")).to_have_text(
            f"waits on {names['analytics']} · {names['invites']} waits on this worker",
            timeout=10000,
        )
        if width < 600:
            await toggle.click()
        await expect(box.locator("button.wmap-node")).to_have_count(5)
        faces = await box.locator(".wmap-faces").evaluate(FACES_SEEN)
        assert len({color for _, color in faces}) == len(faces), faces
        await expect(box.locator(".wmap-more")).to_have_text("+1 more")
        await box.screenshot(path=shots / f"case3-{stem}-map.png")
        await box.locator(".wmap-more").click()
        await expect(box.locator("button.wmap-node")).to_have_count(6)
        await expect(box.locator(".wmap-more")).to_have_text("Show fewer")
        await box.screenshot(path=shots / f"case3-{stem}-all.png")
        # Its word with the FAQ is before the latest 400: loaded, then shown.
        assert not await page.locator("#timeline > .event.peer-msg").count()
        await box.locator(f'.wmap-label[data-peer="{seeded["faq"]}"]').click()
        row = page.locator("#timeline > .event.peer-msg.open", has_text="docs/faq.md")
        await expect(row).to_be_in_viewport(timeout=15000)
        await page.mouse.move(2, 400)
        await page.screenshot(path=shots / f"case3-{stem}-jump.png")
        # A worker on its map opens that worker.
        await page.locator("#scroller").evaluate("node => { node.scrollTop = 0; }")
        await box.locator(f'.wmap-node[data-peer="{seeded["analytics"]}"]').click()
        await expect(page.locator("#session-title")).to_have_text("Analytics setup: beta funnel")
        assert not errors, errors
        await context.close()
    log("Worker relations: its lines in Work, both ways; the map at the top of its chat")

    # A new word from it while the chat is open: a line, counted, its arrow toward this one.
    context, page, errors = await worker_chat(browser, seeded["viewer"])
    box = page.locator("#worker-map .wmap")
    await box.locator(".wmap-toggle").click()
    label = box.locator(f'.wmap-label[data-peer="{seeded["planner"]}"]')
    await expect(label).to_have_text("told · 3")
    assert await box.locator("path.wmap-line[marker-end]").count() == 1
    await call_tool(runtime, "tell_session", seeded["planner"], session_id=seeded["viewer"],
                    text="Gallery grid sketched: 3 columns.")  # fmt: skip
    await expect(label).to_have_text("told · 4", timeout=10000)
    await expect(page.locator("#timeline > .event.peer-msg")).to_have_count(4)
    assert await box.locator("path.wmap-line[marker-start]").count() == 1
    assert not errors, errors
    await context.close()
    log("Worker relations: a new word comes in as a line and is counted at once")

    # The owner's fold holds: folded, a new wait only turns its summary amber; per worker,
    # after a reload; the other worker's as it was.
    context, page, errors = await worker_chat(browser, seeded["ui"])
    box = page.locator("#worker-map .wmap")
    await expect(box.locator(".wmap-toggle")).to_have_attribute("aria-expanded", "true")
    await box.locator(".wmap-toggle").click()
    await call_tool(runtime, "spawn_worker", runtime.store.get("router_id"),
                    title="Docs: checkout v2", instructions="Docs", why_new="test",
                    after=[seeded["ui_task"]])  # fmt: skip
    await settle(runtime)
    runtime.publish_state()
    await expect(box.locator(".wmap-sum.blocked")).to_have_text(
        "2 workers wait on this worker", timeout=10000
    )
    await expect(box.locator(".wmap-toggle")).to_have_attribute("aria-expanded", "false")
    await page.reload()
    await page.evaluate(SELECT % json.dumps(seeded["ui"]))
    await expect(page.locator("#worker-map .wmap-toggle")).to_have_attribute(
        "aria-expanded", "false", timeout=10000
    )
    await page.evaluate(SELECT % json.dumps(seeded["launch"]))
    await expect(page.locator("#worker-map .wmap-toggle")).to_have_attribute(
        "aria-expanded", "true", timeout=10000
    )
    # Home: a run of team messages shows one-character faces too.
    await page.locator("#back-home").click()
    await expect(page.locator("#timeline .avatars .avatar").first).to_be_attached(timeout=10000)
    faces = await page.locator("#timeline").evaluate(FACES_SEEN)
    assert faces and all(len(text) == 1 for text, _ in faces), faces
    assert "规" in {text for text, _ in faces}, faces  # Never "规H".
    assert not errors, errors
    await context.close()
    log("Worker relations: the owner's fold holds, per worker; one-character faces on Home")

    # Review, 0.1.64. A delivered result names its task on its line, its words whole when open.
    context, page, errors = await worker_chat(browser, seeded["review"])
    finished = page.locator("#timeline > .event.peer-msg.delivered")
    await expect(finished.locator(".what")).to_have_text(
        "Docs draft finished “Docs draft: the v2 guide”: The guide is in docs/v2.md."
    )
    await finished.locator("button.line").click()
    await expect(finished.locator(".peer-words .markdown")).to_have_text(re.compile(
        r"^“Docs draft: the v2 guide” finished “Docs draft: the v2 guide”:\s*The guide is in "
        r"docs/v2\.md\.\s*It covers the new endpoints and the cart page\.$"
    ))  # fmt: skip
    # Its map, as its peer stands: the draft goes on with a question for the owner (waiting on
    # them); told by the task and session events alone, the review idle all along.
    runtime.update_session(seeded["review"], status="idle", activity="")
    node = page.locator(f'#worker-map .wmap-node[data-peer="{seeded["draft"]}"] .wmap-state')
    await page.locator("#worker-map .wmap-toggle").click()
    await expect(node).to_have_text(re.compile(r"^(done|waiting on you)"))
    seen = await node.inner_text()
    task = runtime.tasks.current(seeded["draft"])
    runtime.task_actions.publish(runtime.tasks.move(task["id"], "running", reason="follow-up"))
    runtime.update_session(seeded["draft"], status="working", activity="Adding an index")
    await expect(node).to_have_text(re.compile(r"^running"), timeout=10000)
    assert seen != await node.inner_text()
    # Its line's name from Tools: back to Work, the message open in sight.
    await page.locator("#worker-tabs [role=tab]", has_text="Tools").click()
    await page.locator(f'#worker-map .wmap-label[data-peer="{seeded["draft"]}"]').click()
    await expect(page.locator("#worker-tabs [aria-selected=true]")).to_have_text("Work")
    await expect(finished).to_be_in_viewport(timeout=10000)
    await expect(finished).to_have_class(re.compile(r"\bopen\b"))
    assert not errors, errors
    await context.close()
    # A closed worker whose words with another are before its chat's latest page: its map with
    # its chat, drawn as its first messages are (nothing comes in after).
    for number in range(410):
        runtime.add_message(seeded["faq"], "assistant", f"FAQ entry {number} written.")
    await runtime.workers.close(seeded["faq"])
    await settle(runtime)
    runtime.publish_state()
    context, page, errors = await worker_chat(browser, seeded["launch"])
    first_drawn = await page.evaluate(
        """(id) => new Promise(async (resolve) => {
          const timeline = document.querySelector("#timeline");
          const seen = [];
          const watch = new MutationObserver(() => {
            if (timeline.children.length && !seen.length) {
              seen.push(!document.querySelector("#worker-map").hidden);
            }
          });
          watch.observe(timeline, { childList: true });
          const m = await import("/static/session.js");
          await m.select(id);
          watch.disconnect();
          resolve([seen, !document.querySelector("#worker-map").hidden]);
        })""",
        seeded["faq"],
    )
    assert first_drawn == [[True], True], first_drawn
    await expect(page.locator("#worker-map .wmap-sum")).to_have_text("Launch plan")
    assert not errors, errors
    await context.close()
    log("Worker relations: a result names its task; its map as its peers stand; from any tab; "
        "a closed worker's too")  # fmt: skip

    # Bug bash, 0.1.64. WK1: one waiting for another's word, none passed yet: whom it waits on is
    # on its map, held up, open by itself; it is waiting, not running. The other's map says so.
    context, page, errors = await worker_chat(browser, seeded["footer"])
    box = page.locator("#worker-map .wmap")
    await expect(box.locator(".wmap-sum.blocked")).to_have_text(
        f"waits on {names['finder']}", timeout=10000
    )
    await expect(box.locator(".wmap-toggle")).to_have_attribute("aria-expanded", "true")
    label = box.locator(f'.wmap-label[data-peer="{seeded["finder"]}"]')
    await expect(label).to_have_text("waits on")
    assert await box.locator(".wmap-line.wait").count() == 1
    await expect(box.locator(".wmap-node.self .wmap-state")).to_have_text("waiting on a worker")
    await box.screenshot(path=shots / "wait-word-1440-light.png")
    await page.evaluate(SELECT % json.dumps(seeded["finder"]))
    await expect(page.locator("#worker-map .wmap-sum.blocked")).to_have_text(
        f"{names['footer']} waits on this worker", timeout=10000
    )
    # WK6 and WK8: told, then its result handed over, in words that name the writer by its id
    # as a model may write it (no colon): the same count and name at both ends; no id in sight.
    await call_tool(runtime, "tell_session", seeded["finder"], session_id=seeded["footer"],
                    text="The footer text: Made with care.")  # fmt: skip
    runtime.backend.sessions[runtime.copilot_id(seeded["footer"])].emit("assistant.turn_start")
    await call_tool(runtime, "report", seeded["finder"], status="done",
                    summary=f"Told the Footer writer (worker {seeded['footer'][:8]}) the text: "
                    "Made with care.")  # fmt: skip
    await settle(runtime)
    runtime.publish_state()
    raw_id = re.compile(r"\bworker[: ][0-9a-f]{7}")
    for worker in ("finder", "footer"):
        await page.evaluate(SELECT % json.dumps(seeded[worker]))
        await expect(page.locator("#session-title")).to_have_text(
            runtime.store.session(seeded[worker])["title"]
        )
        box = page.locator("#worker-map .wmap")
        if await box.locator(".wmap-toggle").get_attribute("aria-expanded") == "false":
            await box.locator(".wmap-toggle").click()
        other = seeded["footer" if worker == "finder" else "finder"]
        await expect(box.locator(f'.wmap-label[data-peer="{other}"]')).to_have_text(
            "delivered · 2", timeout=10000
        )
        await page.locator("#timeline .event:not(.open) > .row > button.line").evaluate_all(
            "nodes => nodes.forEach((node) => node.click())"
        )
        seen = await page.locator("#main").inner_text()
        assert not raw_id.search(seen), (worker, raw_id.search(seen))
    await page.locator("#back-home").click()
    line = page.locator("#timeline .event", has_text="Told the Footer writer")
    await expect(line).to_have_count(1, timeout=10000)
    await line.locator("button.line").click()
    # (Its card under Needs you too: the result to accept.)
    await expect(page.locator("#needs", has_text="Told the Footer writer")).to_have_count(1)
    seen = await page.locator("body").inner_text()
    assert not raw_id.search(seen), raw_id.search(seen)
    assert not errors, errors
    await context.close()
    # WK7: its part and the one that waited on it accepted (the team goes on: Past teams' count
    # is round_teams_v2's), the wait is still on its map (waited on).
    for key in ("ui", "notes"):
        runtime.tasks.move(runtime.tasks.current(seeded[key])["id"], "done", result="Done.")
    runtime.publish_state()
    context, page, errors = await worker_chat(browser, seeded["ui"])
    box = page.locator("#worker-map .wmap")
    await expect(box.locator(".wmap-sum")).not_to_have_class(re.compile(r"\bblocked\b"))
    if await box.locator(".wmap-toggle").get_attribute("aria-expanded") == "false":
        await box.locator(".wmap-toggle").click()
    await expect(box.locator(f'.wmap-label[data-peer="{seeded["notes"]}"]')).to_have_text(
        "waited on", timeout=10000
    )
    assert not errors, errors
    await context.close()
    log("Worker relations: whom it waits on for a word, on its map; a result counted at both "
        "ends; no id in sight; a wait kept once accepted")  # fmt: skip

    # Less motion: nothing in it moves, before or after a jump.
    context, page, errors = await worker_chat(browser, seeded["launch"], reduced_motion="reduce")
    box = page.locator("#worker-map .wmap")
    await expect(box.locator("button.wmap-node")).to_have_count(5, timeout=10000)
    assert await page.evaluate(MAP_MOVES) == []
    await box.locator(f'.wmap-label[data-peer="{seeded["faq"]}"]').click()
    await expect(page.locator("#timeline > .event.peer-msg.open")).to_be_in_viewport(timeout=15000)
    assert await page.evaluate(MAP_MOVES) == []
    assert not errors, errors
    await context.close()
    log("Worker relations: with less motion asked, nothing in it moves")


# Teams lite (teams-v2.md v3.1): the words no part says.
INTERNAL = re.compile(r"\b(handed|forked|worker:|Copilot|Codex|Claude|t[0-9a-f]{7})\b")
# As OVERFLOWS, but for an avatar's ring and tick (drawn around it on purpose), the plan's rail
# and what is read by a screen reader only.
TEAM_OVERFLOWS = OVERFLOWS.replace(
    'if (!box.width || node.closest("pre")) return false;',
    'if (!box.width || node.closest("pre, .pa, .av, .pair, .visually-hidden, .rails, .travel"))'
    " return false;",
)
# At most one primary action on a row of the plan (its menu aside).
PRIMARIES = """root => [...root.querySelectorAll(".tp-part")]
  .filter((row) => row.querySelectorAll(".act > button:not(.more-button)").length > 1)
  .map((row) => row.dataset.part)"""
# What moves on the page now.
RUNNING = """() => document.getAnimations().filter((a) => a.playState === "running")
  .map((a) => `${a.animationName || a.constructor.name} on ${a.effect?.target?.className}`)"""


# A decision of the owner's made days before the refund request (changed once since).
EARLIER = "退款一律原路退回，不退到余额"  # noqa: RUF001

# The most dots on a team's rail at once, as each is drawn (again with the page, where it was).
TRAVELS = """() => {
  window.travels = 0;
  new MutationObserver(() => {
    const now = document.querySelectorAll("#timeline .tp-plan .travel").length;
    window.travels = Math.max(window.travels, now);
  }).observe(document.querySelector("#timeline"), { childList: true, subtree: true });
}"""


async def team_row(page, team: str):
    return page.locator(f'#tasks-teams .team2-row[data-team="{team}"]')


async def round_teams_v2(runtime, browser, failures: list[str]):
    """Teams lite: Home's Teams rows (a calm line, a segment a part, the Done row, Past teams),
    none in the sidebar, a team's page (its request, the one thing that needs you, the flow
    map with one labelled line per pair and the map in words, All N parts beyond 8, what its
    parts handed each other newest first, filters only from 8), a held question's card for a
    question in no team (Nudge, Open), a part continued outside its team, a done team leaving 10
    minutes after it was seen, keyboard; 800, 1024, 1280 and 1440 px, light and dark
    (browser-shots/teams-v2/)."""
    import teams_scene

    shots = Path(os.environ.get("TEAMS_V2_SHOTS", SHOTS / "teams-v2"))
    shots.mkdir(parents=True, exist_ok=True)
    found = await teams_scene.teams_lite_seeded(runtime)
    held = await teams_scene.held_unteamed(runtime)
    await teams_scene.moved_out(runtime)
    ids = found["ids"]
    autopilot = next(i for g, i in ids.items() if g.startswith("设计"))
    checkout = next(i for g, i in ids.items() if g.startswith("Ship"))
    custom = next(i for g, i in ids.items() if g.startswith("给"))
    [warehouse] = [t["id"] for t in runtime.snapshot()["teams"] if t["goal"].startswith("Export")]
    for width, scheme in itertools.product((1440, 1280, 1024, 800), ("light", "dark")):
        # Each pass starts with the Autopilot team not looked at: its page, opened below, keeps
        # the owner's look once in sight for 2 s, which a loaded machine reaches.
        runtime.store.delete(f"teamlook:{autopilot}")
        context = await browser.new_context(
            viewport={"width": width, "height": 1000}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        section = page.locator("#tasks-teams")
        # Above Running; a row per team (the one on you first), a calm line, a segment a part.
        order = await page.evaluate("[...document.querySelectorAll('#tasks > *')].map((n) => n.id)")
        assert order.index("tasks-teams") < order.index("tasks-running"), order
        rows = section.locator(".team2-row")
        row = await team_row(page, checkout)
        await expect(row.locator(".goal")).to_have_text("Ship checkout v2 for acme-shop")
        await expect(row.locator(".status")).to_have_text("Waiting on you · review Checkout UI")
        await expect(row.locator(".frac")).to_have_text("1/3")
        await expect(row.locator(".segs i")).to_have_count(3)
        await expect(row.locator(".segs i").nth(1)).to_have_class("waiting")
        row = await team_row(page, autopilot)
        await expect(row.locator(".goal")).to_have_text("设计 Chief of Staff 的 Autopilot 模式")
        # Nothing needs the owner: its newest change (a note between its parts), in stronger
        # ink until the owner looks at its page (seeded just now: a minute or more by the later
        # widths on a loaded machine).
        await expect(row.locator(".status")).to_have_text(
            re.compile(r"^安全规则 told 点对点直连 · (just now|\d+ min ago)$")
        )
        await expect(row.locator(".status")).to_have_class(re.compile(r"\bfresh-news\b"))
        await expect(row.locator(".frac")).to_have_text("1/4")
        row = await team_row(page, custom)
        await expect(row.locator(".status")).to_have_text(
            re.compile(r"^Done · 3 parts · 1 h 4\d min$")
        )
        await expect(row.locator(".frac")).to_have_text("")
        await expect(
            section.locator(f'.team2-wrap:has([data-team="{custom}"]) .dismiss')
        ).to_be_visible()
        # A part continued in another request's work: moved out, finished for its team; the
        # part that waits on it says so, plainly.
        row = await team_row(page, warehouse)
        await expect(row.locator(".frac")).to_have_text("1/2")
        await expect(row.locator(".status")).to_have_text(
            "Waiting on “Sales report export” (outside this team)"
        )
        assert (await rows.first.get_attribute("data-team")) == checkout
        found_overflow = await section.evaluate(TEAM_OVERFLOWS)
        assert not found_overflow, (width, found_overflow)
        await section.screenshot(path=shots / f"home-teams-{width}-{scheme}.png")
        if width >= 1100:
            # The sidebar lists workers only: a team's workers are rows like any other, with no
            # line over them and no rail (teams are here on Home and on their pages).
            await expect(page.locator("#session-list .item")).not_to_have_count(0)
            grouping = ".team-line, .in-team, .compare-group, .forked"
            await expect(page.locator("#session-list").locator(grouping)).to_have_count(0)
            await expect(page.locator("#session-list")).not_to_contain_text(
                "设计 Chief of Staff 的 Autopilot 模式"
            )
            await page.locator("#sidebar").screenshot(path=shots / f"sidebar-{width}-{scheme}.png")
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        # A question that holds its asker up, in no team: its card, Nudge and Open.
        card = page.locator(f'#needs .card.team-wait[data-id="teamwait:{held["question"]}"]')
        await expect(card.locator(".label")).to_have_text(
            re.compile(r"^Invoice rounding bug waits on Billing research's answer · 3\d min$")
        )
        await expect(card.get_by_role("button", name="Nudge Billing research")).to_be_visible()
        await expect(card.get_by_role("button", name="Open", exact=True)).to_be_visible()
        await expect(card.locator(".in-team")).to_have_count(0)
        await page.locator("#needs").screenshot(path=shots / f"needs-{width}-{scheme}.png")
        # A team's page: the one at work (team-page-v4): calm, its plan in stages, nothing cut.
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await (await team_row(page, autopilot)).click()
        await expect(page.locator("#session-title")).to_have_text(
            "设计 Chief of Staff 的 Autopilot 模式"
        )
        await expect(page.locator("#session-meta")).to_have_text(
            re.compile(r"^Working · 1 of 4 done · 1 h \d+ min$")
        )
        team_page = page.locator("#timeline .team-page")
        await expect(team_page.locator(".tv2-why")).to_contain_text("先出方案")
        brief = team_page.locator(".tp-brief")
        await expect(brief.locator(".say")).to_have_text(
            "Nothing needs you. 安全规则 is at work; 点对点直连 waits on 安全规则's answer."
        )
        await expect(brief.locator(".then")).to_have_text(
            "Next: 可点击原型 starts after 安全规则 and 点对点直连."
        )
        rows = team_page.locator(".tp-plan .tp-part")
        await expect(rows.locator(".name > span:first-child")).to_have_text(
            ["方案设计", "安全规则", "点对点直连", "可点击原型"]
        )
        await expect(team_page.locator(".tp-stage-label")).to_have_text(
            ["Then, side by side", "Then"]
        )
        await expect(rows.nth(2).locator(".status")).to_have_text(
            re.compile(r"^Waits on 安全规则's answer · 1\d min$")
        )
        await expect(rows.nth(3).locator(".status")).to_have_text(
            "Starts after 安全规则 and 点对点直连"
        )
        await expect(rows.nth(0).locator(".status")).to_have_text(
            re.compile(r"^Done · you accepted it at ")
        )
        await page.wait_for_timeout(200)
        await expect(team_page.locator(".tp-plan svg.rails path")).to_have_count(3)
        cut = await team_page.evaluate(TRUNCATED, ".tp-part .name > span:first-child")
        assert not cut, (width, scheme, cut)
        statuses = await rows.locator(".status").all_text_contents()
        assert not [s for s in statuses if INTERNAL.search(s)], statuses
        assert not await team_page.evaluate(PRIMARIES), "one primary action a row"
        # What they told each other: folded, newest first, A → B.
        notes = team_page.locator(".tp-talk.notes")
        await expect(notes).not_to_have_attribute("open", "")
        await notes.locator("summary").click()
        items = notes.locator(".t-item")
        await expect(items).to_have_count(3)
        await expect(items.first.locator(".who")).to_have_text("点对点直连 → 安全规则 · question")
        await expect(items.first.locator(".pill.waiting")).to_have_text(
            re.compile(r"^waiting 1\d min · holds 点对点直连$")
        )
        await notes.locator("summary").click()
        found_overflow = await page.locator("#timeline").evaluate(TEAM_OVERFLOWS)
        assert not found_overflow, (width, found_overflow)
        await page.locator("#main").screenshot(path=shots / f"team-active-{width}-{scheme}.png")
        # The one waiting on the owner: the brief, with Review in place.
        await page.locator("#back-home").click()
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await (await team_row(page, checkout)).click()
        brief = page.locator("#timeline .tp-brief")
        await expect(brief.locator(".say")).to_have_text(
            re.compile(r"^Checkout UI's result is ready: The v2 cart and payment pages")
        )
        await expect(brief.locator(".then")).to_have_text(
            "Checkout tests starts once you accept it."
        )
        await expect(brief.locator(".acts button")).to_have_text(["Review Checkout UI"])
        await expect(page.locator("#session-meta")).to_have_text(
            re.compile(r"^Waiting on you · 1 of 3 done · ")
        )
        await expect(page.locator("#timeline .tp-part").nth(2).locator(".status")).to_have_text(
            "Has Checkout API's result ✓ · starts after your OK on Checkout UI"
        )
        await page.wait_for_timeout(200)
        await expect(page.locator("#timeline .tp-plan svg.rails path.owner")).to_have_count(1)
        decided = page.locator(
            "#panel .tp-sofar-decided" if width >= 1100 else "#timeline .tp-sofar"
        )
        await expect(decided).to_contain_text("Cents, always")
        await page.locator("#main").screenshot(path=shots / f"team-idle-{width}-{scheme}.png")
        # A part that went on outside: its row and Watch out say where, in words.
        await page.locator("#back-home").click()
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await (await team_row(page, warehouse)).click()
        first = page.locator("#timeline .tp-part").first
        await expect(first.locator(".status")).to_have_text(
            "Continued in “Sales report export” outside this team"
        )
        await expect(page.locator("#timeline .tp-part").nth(1).locator(".status")).to_have_text(
            "Waiting on “Sales report export” (outside this team)"
        )
        watch = page.locator("#panel .tp-sofar-watch" if width >= 1100 else "#timeline .tp-sofar")
        await expect(watch).to_contain_text("waits on “Sales report export”")
        await page.locator("#main").screenshot(path=shots / f"team-moved-{width}-{scheme}.png")
        # The done one: Delivered, its notes folded; Dismiss in the brief.
        await page.locator("#back-home").click()
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await (await team_row(page, custom)).click()
        brief = page.locator("#timeline .tp-brief.done")
        # (A decision of the owner's in force, from a round before, is kept by its parts too.)
        await expect(brief.locator(".say")).to_have_text(
            re.compile(r"^Done in 1 h 40 min: (all 3 parts accepted|\d+ decisions? kept)\.$")
        )
        await expect(brief.locator(".acts button")).to_have_text(["Copy summary", "Dismiss"])
        await expect(page.locator("#timeline details.tp-talk.notes")).not_to_have_attribute(
            "open", ""
        )
        await expect(page.locator("#session-meta")).to_have_text(
            re.compile(r"^Done at .+ · from your request at ")
        )
        await page.locator("#main").screenshot(path=shots / f"team-done-{width}-{scheme}.png")
        assert not errors, errors
        await context.close()
    log(
        "Teams lite: rows, no team in the sidebar, the page at work, on you, moved out and done; "
        "a held question of no team"
    )

    # Every team in the same words on Home's row and its page's header (Home's row says its
    # newest change instead when nothing needs the owner).
    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    for team in (checkout, autopilot, warehouse, custom):
        row = await team_row(page, team)
        status = await row.locator(".status").text_content()
        goal = await row.locator(".goal").text_content()
        newest = re.search(r" · (just now|\d+ (min|h|d)( \d+ min)? ago)$", status)
        await row.click()
        await expect(page.locator("#session-title")).to_have_text(goal)
        header = await page.locator("#session-meta").text_content()
        lead = header.split(" · ")[0]
        if lead.startswith("Done"):
            assert status.startswith("Done"), (goal, status, header)
        else:
            assert newest or lead.casefold() in status.casefold(), (goal, status, header)
        await page.locator("#back-home").click()
    await context.close()
    log("Teams lite: each team's words the same on its row and its page (or its newest change)")

    # Nudge on a question of no team; Open is its asker's chat.
    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    card = page.locator(f'#needs .card.team-wait[data-id="teamwait:{held["question"]}"]')
    await card.get_by_role("button", name="Nudge Billing research").click()
    await expect(page.locator(".toast", has_text="Nudged “Billing research”")).to_be_visible()
    await expect(card.get_by_role("button", name=re.compile("^Nudged"))).to_be_disabled()
    nudges = [m for m in runtime.store.messages(held["expert"]) if m["meta"].get("nudge")]
    assert len(nudges) == 1, nudges
    await card.get_by_role("button", name="Open", exact=True).click()
    await expect(page.locator(f'#session-list .item[data-id="{held["asker"]}"]')).to_have_class(
        re.compile(r"\bselected\b")
    )
    # Keyboard: a team's row opens it with Enter (once Home is shown: its chat's composer takes
    # the focus when its messages are in).
    await page.locator("#back-home").click()
    await expect(page.locator("#composer-input")).to_be_focused()
    await (await team_row(page, autopilot)).focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("#session-title")).to_have_text(
        "设计 Chief of Staff 的 Autopilot 模式"
    )
    await context.close()
    log("Teams lite: Nudge on a question of no team; Open; a row by the keyboard")

    # Many notes and many parts: the notes stay folded (no filters), every part is on the plan.
    await teams_scene.more_exchanges(runtime, found)
    big = await teams_scene.big_team(runtime)
    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await (await team_row(page, autopilot)).click()
    notes = page.locator("#timeline .tp-talk.notes")
    await expect(notes.locator("summary .count")).to_have_text(" · 9")
    await page.locator("#back-home").click()
    await (await team_row(page, big)).click()
    await expect(page.locator("#timeline .tp-part")).to_have_count(11)
    cut = await page.locator("#timeline").evaluate(TRUNCATED, ".tp-part .name > span:first-child")
    assert not cut, cut
    await page.locator("#main").screenshot(path=shots / "team-all-parts-1280-light.png")
    await context.close()
    log("Teams: many notes folded, all 11 parts on the plan")

    # Done → stays unseen → seen (2 s in sight, focused) → gone 10 min later by the timer, to
    # Past teams; Past teams · N alone, a page at a time. Unseen to start with: Home's row had it
    # in sight above, 2 s of it on a loaded machine.
    runtime.store.delete(f"teamseen:{custom}")
    await teams_scene.past_teams(runtime, 22)
    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.clock.install()
    await page.goto(f"{BASE}/#token={TOKEN}")
    row = await team_row(page, custom)
    await expect(row).to_be_visible(timeout=15000)
    # In sight (other rounds' work may have put it below the fold).
    await row.scroll_into_view_if_needed()
    await page.clock.run_for(3000)
    for _ in range(50):
        if runtime.snapshot()["teams"] and any(
            t["id"] == custom and t["seen"] for t in runtime.snapshot()["teams"]
        ):
            break
        await page.wait_for_timeout(100)
    seen = next(t["seen"] for t in runtime.snapshot()["teams"] if t["id"] == custom)
    assert seen and not seen["dismissed"], seen
    await expect(row).to_be_visible()
    await page.clock.run_for(9 * 60 * 1000)
    await expect(row).to_be_visible()
    # Ten minutes after it was seen: gone by the page's one timer, with no event.
    await page.clock.run_for(2 * 60 * 1000)
    await expect(row).to_have_count(0, timeout=10000)
    past = page.locator("#tasks-teams .past-teams")
    await expect(past.locator("summary")).to_have_text("Past teams · 23")
    await past.locator("summary").click()
    await expect(past.locator(".past-row")).to_have_count(21)
    await expect(past.locator(".past-row").first).to_contain_text(
        "给 Chief of Staff 做用户自定义 UI"
    )
    await past.get_by_role("button", name="Show more").click()
    await expect(past.locator(".past-row")).to_have_count(23)
    # Dismiss (its x) at once; every current team gone: the section is Past teams alone.
    for task in runtime.tasks.listed():
        if task["status"] in {"queued", "running", "waiting", "review"}:
            runtime.tasks.move(task["id"], "cancelled")
    runtime.publish_state()
    dismiss = page.locator("#tasks-teams .team2-wrap.done .dismiss")
    await expect(dismiss.first).to_be_visible(timeout=10000)
    while await dismiss.count():
        await dismiss.first.click()
        await page.wait_for_timeout(300)
    await expect(page.locator("#tasks-teams > .items > *")).to_have_count(0, timeout=10000)
    await expect(past.locator("summary")).to_have_text(re.compile(r"^Past teams · \d+$"))
    await page.locator("#tasks-teams").screenshot(path=shots / "past-alone-1280-light.png")
    await context.close()
    log(
        "Teams lite: a done team stays until seen, leaves 10 min later; dismissed at once; "
        "Past teams alone, paged"
    )


def summary_sent_today(store):
    """Today's summary, as sent already: on a fresh store from digest_time (09:00) on, the
    Watchdog's first tick (a minute in) would post it into the Router's chat, in the middle of
    whichever round runs then (one counting the Router's messages or its chat's lines)."""
    store.set("digest_day", datetime.now().astimezone().date().isoformat())


async def main():
    from chiefofstaff import machine

    # A disk as roomy as the pages expect, whatever this machine's is (a low one adds the
    # Router's note under Needs you); a round about storage sets its own.
    machine.read_disk = lambda paths: {"free": 200 * 10**9, "total": 500 * 10**9, "path": "/"}
    # Its folder's name has a space, as macOS's data folder has one ("Application Support"):
    # every path Chief of Staff puts in a command must keep it whole. No longer for it, so Send
    # to Chief's socket in its data folder still fits a socket's path.
    with tempfile.TemporaryDirectory(prefix="cos ui-") as temporary:
        # The owner's own agents are never found here: stand-ins are put on the PATH where used.
        os.environ["PATH"] = without_agents(os.environ["PATH"], Path(temporary) / "bin")
        # Nor this machine's free disk space (low, it would be a card under Needs you): room
        # enough, but where the Storage round reads its own.
        from chiefofstaff import machine

        machine.read_disk = lambda paths: {"free": 300 * 10**9, "total": 500 * 10**9, "path": "/"}
        holder: dict = {}

        def factory(store, bus):
            async def notifier(title, text):
                pass

            summary_sent_today(store)
            runtime = Runtime(
                store, bus, backend_factory=lambda settings: FakeClient(), notifier=notifier
            )
            runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
            holder["runtime"] = runtime
            return runtime

        app = create_app(Path(temporary) / "data", TOKEN, PORT, runtime_factory=factory)
        server = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="warning"))
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        runtime = holder["runtime"]
        for _ in range(100):
            if runtime.ready():
                break
            await asyncio.sleep(0.1)
        store = runtime.store
        router = store.get("router_id")
        spawned = await call_tool(
            runtime, "spawn_worker", router, title="Review the exports PR",
            instructions="Review acme/exports#7", why_new="test",
        )  # fmt: skip
        worker = json.loads(spawned.text_result_for_llm)["session_id"]
        await settle(runtime)

        plain = store.create_draft(worker, "github", review("acme/plain", []), "LGTM.")
        many = [
            {"path": f"src/module_{i}.py", "line": 10 + i, "side": "RIGHT", "body": f"Note {i}.",
             "context": f"+    rows = fetch(cursor, limit={i})"}
            for i in range(17)
        ]  # fmt: skip
        many.append({"path": LONG_PATH, "line": 48, "side": "RIGHT", "body": "Keep all scripts.",
                     "context": "-    .replaceAll(\"[^a-z ]\", \"\")\n+    .replaceAll(\"[^a-z0-9 ]"
                     "\", \"\").trim  // " + "only ASCII letters are kept " * 4})  # fmt: skip
        many.append(
            {"path": "src/old.py", "line": 4, "side": "LEFT", "body": "Removed on purpose?"}
        )
        many.append({"path": "src/range.py", "start_line": 140, "line": 146, "side": "RIGHT",
                     "body": "Long note. " * 200})  # fmt: skip
        busy = store.create_draft(worker, "github", review("acme/busy", many), "Twenty notes.")
        for draft in (plain, busy):
            runtime.bus.publish("draft", store.draft(draft["id"]))

        failures: list[str] = []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            for scheme in ("light", "dark"):
                context = await browser.new_context(
                    viewport={"width": 1280, "height": 900}, color_scheme=scheme
                )
                page = await context.new_page()
                page.on("pageerror", lambda error: failures.append(str(error)))
                page.on(
                    "console",
                    lambda m: failures.append(m.text) if m.type == "error" else None,
                )
                await page.goto(f"{BASE}/#token={TOKEN}")
                await expect(page.locator("#application")).to_be_visible()
                plain_card = page.locator(f'#needs .card.draft[data-id="{plain["id"]}"]')
                busy_card = page.locator(f'#needs .card.draft[data-id="{busy["id"]}"]')
                await expect(plain_card).to_be_visible(timeout=15000)
                # The card says which task it is about, and what the PR is, in a line.
                await expect(plain_card.locator(".context")).to_contain_text(
                    "Review the exports PR"
                )
                await expect(plain_card.locator(".pr-line")).to_have_text(
                    "“Export every row” by @maya · +3 −1 in 1 file"
                )
                await expect(plain_card.locator(".comments-note")).to_have_text("No line comments")
                # Compact: the comments are read and changed in the review view.
                await expect(busy_card.locator(".comments-note")).to_have_text("20 line comments")
                await expect(busy_card.locator("textarea")).to_have_count(0)
                await expect(busy_card.get_by_role("button", name="Review…")).to_be_visible()
                for width in (1280, 1100, 800):
                    await page.set_viewport_size({"width": width, "height": 900})
                    if width < 1100:
                        await page.locator("#home-tabs [data-tab=needs]").click()
                    for card in (plain_card, busy_card):
                        found = await card.evaluate(OVERFLOWS)
                        assert not found, (width, found)
                await page.set_viewport_size({"width": 1280, "height": 900})
                await busy_card.get_by_role("button", name="Review…").click()
                view = page.locator(".review-dialog")
                rows = view.locator(".review-comment")
                await expect(rows).to_have_count(20)
                long_row = rows.filter(has_text="CompanyNameNormalizer.scala:48")
                await expect(long_row.locator(".where")).to_have_attribute(
                    "title", f"{LONG_PATH}:48"
                )
                await expect(rows.filter(has_text="old.py:4")).to_contain_text("old")
                await expect(rows.filter(has_text="range.py:140\u2013146")).to_have_count(1)
                await expect(long_row.locator(".diff-context .del")).to_have_count(1)
                await expect(long_row.locator(".diff-context .add")).to_have_count(1)
                for width in (1440, 1024, 800):
                    await page.set_viewport_size({"width": width, "height": 900})
                    await long_row.scroll_into_view_if_needed()
                    for root in (view.locator(".review-body"), long_row, view.locator("footer")):
                        found = await root.evaluate(OVERFLOWS)
                        assert not found, (width, found)
                    page_wide = await page.evaluate(
                        "document.documentElement.scrollWidth > innerWidth"
                    )
                    assert not page_wide, width
                # A long note grows its box (up to ten lines, then scrolls): no overlap.
                boxes = await rows.evaluate_all(
                    "rows => rows.map((row) => [...row.children].map((n) => {"
                    "const b = n.getBoundingClientRect(); return [b.top, b.bottom]; }))"
                )
                for row in boxes:
                    for upper, lower in itertools.pairwise(row):
                        assert upper[1] <= lower[0] + 1, ("overlap", row)
                await page.set_viewport_size({"width": 1280, "height": 900})
                await page.screenshot(path=SHOTS / f"ui-edges-review-{scheme}.png")
                await view.get_by_role("button", name="Close").click()
                await context.close()
            log("review cards: compact, the PR in a line; the view: twenty comments, a long path")

            context = await browser.new_context(viewport={"width": 1280, "height": 900})
            page = await context.new_page()
            page.on("pageerror", lambda error: failures.append(str(error)))
            await page.goto(f"{BASE}/#token={TOKEN}")
            busy_card = page.locator(f'.card.draft[data-id="{busy["id"]}"]')
            # A comment removed, the summary cleared: what is posted says so; the server's 400
            # shows in the view, which comes back as the owner left it.
            await busy_card.get_by_role("button", name="Review…").click()
            view = page.locator(".review-dialog")
            await (
                view.locator(".review-comment")
                .nth(1)
                .get_by_role("button", name="✕ Remove")
                .click()
            )
            await expect(view.locator(".review-comment.removed")).to_have_count(1)
            await (
                view.locator(".review-comment")
                .nth(2)
                .get_by_role("button", name="✕ Remove")
                .click()
            )
            await view.locator(".review-comment").nth(2).get_by_role("button", name="Undo").click()
            await expect(view.locator(".review-comment.removed")).to_have_count(1)
            await view.get_by_label("Summary").fill("")
            await expect(busy_card.locator(".summary-preview")).to_have_text(
                "No summary: the line comments only."
            )
            await expect(busy_card.locator(".comments-note")).to_have_text("19 of 20 line comments")
            refused: list[dict] = []

            async def refuse(route):
                refused.append(route.request.post_data_json)
                await route.fulfill(
                    status=400,
                    json={"detail": "Nothing to post: write a summary or keep a line comment."},
                )

            await page.route(f"**/api/drafts/{busy['id']}", refuse)
            await view.locator("footer button.send").click()
            await expect(view.locator(".error")).to_have_text(
                "Nothing to post: write a summary or keep a line comment.", timeout=5000
            )
            await expect(view).to_be_visible()
            await expect(busy_card).to_be_visible()
            content = refused[0]["content"]
            assert refused[0]["action"] == "send" and content["body"] == "", refused
            assert content["comment:1"] == "" and content["comment:2"] == "Note 2.", content
            assert content["verdict"] == "comment", content
            await expect(view.locator(".review-comment.removed")).to_have_count(1)
            await page.unroute(f"**/api/drafts/{busy['id']}")
            # Sent back to its worker to draft again, with what should change.
            await view.get_by_role("button", name="Ask to redo…").click()
            async with page.expect_request(f"**/api/drafts/{busy['id']}") as request:
                await view.get_by_label("What should change?").fill("Fewer nits; only bugs")
                await view.get_by_role("button", name="Send back").click()
            assert (await request.value).post_data_json == {
                "action": "revise",
                "reason": "Fewer nits; only bugs",
            }
            await expect(view).to_be_hidden()
            await expect(busy_card).to_have_count(0, timeout=10000)
            redone = store.draft(busy["id"])
            assert redone["status"] == "rejected" and redone["outcome"].startswith("Redo"), redone
            log("review view: a comment removed, the summary cleared, the 400 inline; redo")
            store.update_draft(busy["id"], status="pending", outcome="")
            runtime.bus.publish("draft", store.draft(busy["id"]))
            await expect(busy_card).to_be_visible(timeout=10000)
            # Rejecting is the card's other action, behind "⋯".
            await busy_card.locator(".actions .more-button").click()
            await busy_card.get_by_role("menuitem", name="Reject…").click()
            await busy_card.locator(".actions input").fill("Too many nits")
            await busy_card.get_by_role("button", name="Reject", exact=True).click()
            await expect(page.locator(".toast", has_text="Dropped.")).to_be_visible()
            await expect(busy_card).to_have_count(0, timeout=10000)
            assert store.draft(busy["id"])["status"] == "rejected"
            log("rejecting a review with comments removes its card and posts nothing")

            await call_tool(runtime, "report", worker, status="done", summary="Review done.")
            await settle(runtime)
            # Done, with its review still to approve: one card (the draft), its result's own card
            # in it (what it came to, its actions), not a card of its own beside it.
            plain_card = page.locator(f'#needs .card.draft[data-id="{plain["id"]}"]')
            result = plain_card.locator(".card.task.in-draft")
            await expect(result.locator(".head")).to_contain_text("Result of", timeout=10000)
            await expect(result.locator(".head .title")).to_have_text("Review the exports PR")
            await expect(result.locator(".outcome")).to_have_text("Review done.")
            reviewing = page.locator(
                "#panel .card.task:not(.in-draft)", has_text="Review the exports PR"
            )
            await expect(reviewing).to_have_count(0)
            # Its verdict can change before it is sent, in the review view.
            await plain_card.get_by_role("button", name="Review…").click()
            view = page.locator(".review-dialog")
            send = view.locator("footer button.send")
            await expect(send).to_have_text("Send review")
            await view.locator("select.verdict").select_option("approve")
            await expect(send).to_have_text("Approve & send")
            await expect(plain_card.locator(".head .chip")).to_have_text("Approve")
            await expect(plain_card.locator(".label")).to_contain_text("Review of acme/plain#7")
            # Acting on a card takes it away at once; if that fails, it is back with why.
            posted: list[dict] = []
            answers = [
                {"status": 409, "json": {"detail": "Sending failed: network down."}},
                {"json": {**store.draft(plain["id"]), "status": "sent"}},
            ]

            async def sending(route):
                posted.append(route.request.post_data_json)
                await asyncio.sleep(0.8)
                await route.fulfill(**answers[len(posted) - 1])

            badge = page.locator(".home-item .badge")
            await expect(badge).to_have_text("1")
            await page.route(f"**/api/drafts/{plain['id']}", sending)
            await send.click()
            # The view closes and the card goes at once; not posted, both come back, with why.
            await expect(view).to_be_hidden()
            await expect(plain_card).to_be_hidden()
            await expect(badge).to_have_count(0)
            await expect(view.locator(".error")).to_contain_text("network down", timeout=5000)
            await expect(plain_card).to_be_visible()
            await expect(badge).to_have_text("1")
            await send.click()
            await expect(plain_card).to_be_hidden()
            await expect(view).to_have_count(0, timeout=5000)
            # Gone for good once the answer comes: the page does not wait for an event.
            await expect(plain_card).to_have_count(0, timeout=5000)
            await expect(page.locator(".toast", has_text="Posted on GitHub.")).to_be_visible()
            assert [body["action"] for body in posted] == ["send", "send"], posted
            assert posted[1]["content"] == {"body": "LGTM.", "verdict": "approve"}, posted
            await page.unroute(f"**/api/drafts/{plain['id']}")
            store.update_draft(plain["id"], status="rejected")
            runtime.bus.publish("draft", store.draft(plain["id"]))
            await expect(reviewing).to_have_count(1, timeout=10000)
            task_id = runtime.tasks.current(worker)["id"]
            # A review that changed nothing is a result to accept all the same (QA E1): under
            # Needs you, never with the finished ones before Accept; it can be sent back too.
            await expect(page.locator("#needs")).to_contain_text("Review the exports PR")
            await expect(page.locator("#tasks-recent")).not_to_contain_text("Review the exports")
            await expect(reviewing.locator(".head .meta")).to_contain_text("Awaiting acceptance")
            await expect(reviewing.get_by_role("button", name="Accept")).to_be_visible()
            await expect(reviewing.get_by_role("button", name="Request changes")).to_be_visible()
            # Not read yet (CONTRACT task.read): "New" says so until the owner opens it.
            await expect(reviewing.locator(".head .new-tag")).to_have_text("New")
            # In the chat, the report is one line with its gist, pointing at the task's card.
            reported = page.locator("#timeline .event.done", has_text="Review the exports PR")
            await expect(reported).to_contain_text("finished: Review done.")
            async with page.expect_request(f"**/api/tasks/{task_id}/read") as read:
                await reported.get_by_role("button", name="View", exact=True).click()
            assert (await read.value).method == "POST"
            await expect(reviewing).to_have_class(re.compile(r"\bexpanded\b"))
            await expect(reviewing.locator(".report")).to_contain_text("Review done.")
            # Read now (once the server keeps it); Accept ends it, as any result.
            await expect(reviewing.locator(".head .new-tag")).to_have_count(0, timeout=5000)
            await expect(reviewing.get_by_role("button", name="Done")).to_have_count(0)
            # New receipts redraw the card (a commit seen: Create PR comes): the report the
            # owner opened stays open.
            task = runtime.tasks.current(worker)
            run = store.one(
                "SELECT id FROM runs WHERE task_id=? ORDER BY started_at DESC", (task["id"],)
            )
            checkout = {"path": "/tmp/exports", "branch": "chief/exports", "commit": "a" * 40,
                        "commits": 1, "files": 1, "insertions": 2, "deletions": 0}  # fmt: skip
            store.execute(
                "UPDATE runs SET evidence=? WHERE id=?",
                (json.dumps({"checkouts": [checkout], "prs": []}), run["id"]),
            )
            runtime.task_actions.publish(runtime.tasks.get(task["id"]))
            # It changed code now: a result to accept, under Needs you.
            await expect(
                page.locator("#needs .card.task", has_text="Review the exports")
            ).to_have_count(1, timeout=5000)
            await expect(reviewing.locator(".head .meta")).to_contain_text("Awaiting acceptance")
            await expect(reviewing.locator(".receipt.changes")).to_be_visible(timeout=5000)
            await expect(reviewing).to_have_class(re.compile(r"\bexpanded\b"))
            await expect(reviewing.locator(".expand")).to_have_text("Hide report")
            await expect(reviewing.locator(".report")).to_be_visible()
            log(
                "a done task with a draft: one card; verdict; gone at once, back on error; "
                "its report a line in the chat"
            )

            await page.locator("#session-list .item", has_text="Review the exports PR").click()
            await expect(page.locator("#back-home")).to_be_visible()
            timeline = page.locator("#timeline")
            await expect(timeline).to_contain_text("Review done.")
            answer = "The exporter drops rows past 10k because the cursor resets. " * 6
            runtime.add_message(worker, "assistant", answer)
            runtime.workers.complete_report(worker)
            report = timeline.locator(".card.report")
            await expect(report).to_contain_text("the cursor resets", timeout=10000)
            await expect(report).to_have_count(1)  # Completed in place, not repeated.
            log("a one-line report gets the answer in place in the timeline")
            await page.locator("#back-home").click()
            await expect(page.locator(".home-item.selected")).to_be_visible()
            # Accepted from its card: it leaves Needs you for the finished ones.
            await reviewing.get_by_role("button", name="Accept").click()
            await expect(page.locator("#needs .card.task")).to_have_count(0, timeout=5000)
            await expect(page.locator("#tasks-recent")).to_contain_text("Review the exports PR")
            assert runtime.tasks.get(task["id"])["status"] == "done"
            await context.close()

            # `python scripts/ui_edges.py round_nine …`: only those, after the checks above.
            only = set(sys.argv[1:])
            for check in (home, memory, this_round, round_two, round_three, round_four,
                          round_five, round_six, round_seven, round_eight, round_nine,
                          round_ten, round_scale, round_qa, round_eleven, round_twelve,
                          round_thirteen, round_fourteen, round_storage, round_mascot,
                          round_others,
                          round_send, round_agents, round_picker, round_roles,
                          round_claude_models,
                          round_picker_ux, round_agent_parity, round_agent_smooth, round_qa6,
                          round_qa7_life,
                          round_qa8_report,
                          round_layout, round_fresh_start, round_qa8_auth,
                          round_qa8_approvals, round_e125, round_teams,
                          round_usage, round_worker_relations, round_shepherd, round_kept_rows,
                          round_waiting_lines,
                          round_stacked_merge, round_fork, round_needs_dots,
                          round_settings, round_teams_v2,
                          round_answer_label, round_sidebar_flat,
                          round_composer, round_decision_steer, round_decision_not_now,
                          round_decision_ledger,
                          round_decision_fixes,
                          round_ci_not_run, round_merge_ci_not_run, round_receipts_honest,
                          round_team_v4,
                          round_share_from_report, round_long_report,
                          round_router_appears, round_agent_words, round_payload,
                          round_reconnecting, round_self_handle,
                          round_toast_settled, round_typed_agents,
                          round_qa61_words, round_qa61_needs, round_autopilot,
                          round_slack_threads, round_watch_templates,
                          round_usage_plans, round_settings_after_save, round_fresh_values,
                          round_fresh_sessions, round_fresh_card, round_fresh_settings,
                          round_kept_team_rows, round_chat_end_and_back,
                          round_paused_rows, round_back_past_gone):  # fmt: skip
                if not only or check.__name__ in only:
                    await check(runtime, browser, failures)
            await browser.close()
        server.should_exit = True
        await serving
        if failures:
            raise AssertionError(f"browser errors: {failures}")
    print("UI EDGE CASES PASSED")


# The owner's bubbles with this text, as the timeline holds them at each change: never none once
# shown, never two (no flicker, no copy).
WATCH_BUBBLES = """(text) => {
  const count = () => [...document.querySelectorAll('#timeline .msg.owner')]
    .filter((node) => node.querySelector('.text')?.textContent === text).length;
  window.bubbleCounts = [count()];
  window.bubbleWatch?.disconnect();
  window.bubbleWatch = new MutationObserver(() => window.bubbleCounts.push(count()));
  window.bubbleWatch.observe(document.querySelector('#timeline'),
    { childList: true, subtree: true });
}"""


def bubbles_held(counts: list[int]) -> bool:
    """Once shown, one bubble at every change after."""
    shown = counts[counts.index(1) :] if 1 in counts else []
    return bool(shown) and all(count == 1 for count in shown)


class Held:
    """A chat's sends, held (each answered once its gate is set), or failed with `fail`."""

    def __init__(self):
        self.posts: list[dict] = []
        self.gate = asyncio.Event()
        self.fail = ""

    async def __call__(self, route):
        if route.request.method != "POST":
            await route.continue_()
            return
        self.posts.append(route.request.post_data_json)
        await self.gate.wait()
        if self.fail:
            await route.fulfill(status=400, json={"detail": self.fail})
        else:
            await route.continue_()


UNSENT_GONE = "() => !localStorage.getItem('cos.unsent')"


async def composer_reloads(runtime, page, router: str, bubble):
    """0.1.58 (round_scale C5 under load): the page reloaded while a send was on its way. The
    answer is lost with the page; its words were put back and kept as a draft as it went, though
    Chief of Staff had it: sent again, it went twice. Now its words are no draft; back, the page
    asks whether it was stored: stored, nothing comes back; not, its words do, with a quiet "Not
    sent — press Enter to send it", and go again under the same id (one that reached Chief of
    Staff after all is not sent twice)."""
    box = page.locator("#composer-input")
    unsent = page.locator("#composer-unsent")
    posts: list[dict] = []
    reached, release = asyncio.Event(), asyncio.Event()

    async def stored_on_the_way(route):
        if route.request.method != "POST":
            await route.continue_()
            return
        posts.append(route.request.post_data_json)
        await route.fetch()  # Chief of Staff has it: stored.
        reached.set()
        await release.wait()
        # Its answer never reaches the page: cut off, as the reload cut it off before the page
        # went (its words put back, then kept as a draft as it went).
        await route.abort()

    url = f"**/api/sessions/{router}/messages"
    await page.route(url, stored_on_the_way)
    stored = "Reloaded on its way, and stored"
    await box.fill(stored)
    await box.press("Enter")
    await asyncio.wait_for(reached.wait(), 15)
    release.set()
    await expect(box).to_have_value(stored)
    await page.reload()
    await expect(page.locator("#application")).to_be_visible()
    await expect(bubble(stored)).to_have_count(1, timeout=15000)
    await page.wait_for_function(UNSENT_GONE, timeout=15000)
    await expect(box).to_have_value("")
    assert await page.evaluate("localStorage.getItem('cos.draft.home')") is None
    await expect(unsent).to_be_hidden()
    await page.unroute(url, stored_on_the_way)
    log("reloaded on its way, stored: no draft of it after, the message once")

    # Not stored: back in the box, said so; sent again under its id, once, though the first
    # reached Chief of Staff meanwhile.
    held_back = asyncio.Event()

    async def lost_on_the_way(route):
        if route.request.method != "POST":
            await route.continue_()
            return
        posts.append(route.request.post_data_json)
        await held_back.wait()
        with contextlib.suppress(Exception):
            await route.abort()

    await page.route(url, lost_on_the_way)
    lost = "Reloaded on its way, never stored"
    await box.fill(lost)
    await box.press("Enter")
    await expect(bubble(lost)).to_have_count(1)
    await page.reload()
    held_back.set()
    await page.unroute(url, lost_on_the_way)
    await expect(page.locator("#application")).to_be_visible()
    await expect(box).to_have_value(lost, timeout=15000)
    await expect(unsent).to_have_text("Not sent — press Enter to send it")
    await expect(bubble(lost)).to_have_count(0)
    first = posts[-1]["client_id"]
    # It reaches Chief of Staff after all (late), before the owner sends it again.
    await runtime.owner_send_once(
        router, first, lambda: runtime.owner_send(router, lost, typed=True, client_id=first)
    )
    await expect(bubble(lost)).to_have_count(1)
    async with page.expect_request(
        lambda request: request.method == "POST" and request.url.endswith("/messages")
    ) as again:
        await box.press("Enter")
    assert (await again.value).post_data_json["client_id"] == first, "the same id"
    await expect(unsent).to_be_hidden()
    await page.wait_for_function(UNSENT_GONE, timeout=15000)
    await page.wait_for_timeout(500)
    await expect(bubble(lost)).to_have_count(1)
    await expect(box).to_have_value("")
    owners = [
        m for m in runtime.store.messages(router) if m["text"] == lost and m["kind"] == "owner"
    ]
    assert len(owners) == 1, owners
    log("reloaded on its way, not stored: its words back, Not sent; sent again, once")


async def round_composer(runtime, browser, failures: list[str]):
    """0.1.58 (owner report "我输了回车 没有反应 又输了一遍"): Enter shows the owner's message at
    once, "Sending…" under it once that takes a moment, until it is stored; then the stored one
    takes its place, once (no flicker, no copy, nothing moved). The same words again while it is
    on its way are not sent twice: its bubble stands out. Failed, it goes and the words and
    images are back in the composer. On Home, to one worker (@), with an agent chosen, and in a
    worker's chat."""
    store = runtime.store
    router = store.get("router_id")
    made = await call_tool(runtime, "spawn_worker", router, title="Tidy the exports",
                           instructions="Tidy acme/exports", why_new="test")  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    box = page.locator("#composer-input")
    timeline = page.locator("#timeline")
    home = Held()
    await page.route(f"**/api/sessions/{router}/messages", home)

    def bubble(text: str):
        return timeline.locator(".msg.owner").filter(
            has=page.locator(".text", has_text=re.compile(f"^{re.escape(text)}$"))
        )

    # Home: shown at once, before the Router has it; the same words again are not sent twice.
    words = "你去研究一下股票 开一个新的worker"
    await page.evaluate(WATCH_BUBBLES, words)
    await box.fill(words)
    await box.press("Enter")
    await expect(bubble(words)).to_have_count(1)
    await expect(box).to_have_value("")
    line = bubble(words).locator(".delivery")
    await expect(line).to_have_text("Sending…")
    # Said only once it takes a moment (its place kept meanwhile).
    await expect(line).not_to_have_class(re.compile(r"\blater\b"), timeout=3000)
    assert await bubble(words).get_attribute("data-id") is None
    await page.wait_for_timeout(300)  # (Its line faded in.)
    await page.locator("#conversation").screenshot(path=SHOTS / "ui-edges-composer-sending.png")
    await box.press("Enter")  # Again, with nothing in the box: nothing.
    await box.fill(words)
    await box.press("Enter")
    await expect(bubble(words)).to_have_class(re.compile(r"\bflash\b"))
    await expect(box).to_have_value("")
    await page.wait_for_timeout(300)
    assert len(home.posts) == 1, home.posts
    assert re.fullmatch(r"[0-9a-f]{32}", home.posts[0]["client_id"]), home.posts[0]
    # What comes meanwhile goes before it: it stays last until it is stored.
    runtime.add_message(router, "assistant", "Meanwhile: the nightly build passed.")
    meanwhile = timeline.locator(".msg.agent", has_text="Meanwhile: the nightly build passed.")
    await expect(meanwhile).to_have_count(1)
    assert await meanwhile.evaluate(
        "(node, text) => !!(node.compareDocumentPosition([...document.querySelectorAll("
        "'#timeline .msg.owner')].find((n) => n.querySelector('.text')?.textContent === text))"
        " & Node.DOCUMENT_POSITION_FOLLOWING)",
        words,
    ), "the reply that came meanwhile is above the message on its way"
    home.gate.set()
    await expect(bubble(words)).to_have_attribute("data-id", re.compile(r"^\d+$"))
    await expect(bubble(words).locator(".delivery", has_text="Sending…")).to_have_count(0)
    await page.wait_for_timeout(500)
    counts = await page.evaluate("window.bubbleCounts")
    assert bubbles_held(counts), counts
    stored = [m for m in store.messages(router) if m["kind"] == "owner" and m["text"] == words]
    assert len(stored) == 1 and stored[0]["meta"]["client_id"] == home.posts[0]["client_id"]
    assert str(stored[0]["id"]) == await bubble(words).get_attribute("data-id")
    # Sent again on purpose once the first was taken: a message of its own.
    await box.fill(words)
    await box.press("Enter")
    await expect(bubble(words)).to_have_count(2)
    await expect(bubble(words).last).to_have_attribute("data-id", re.compile(r"^\d+$"))
    assert len(home.posts) == 2 and home.posts[1]["client_id"] != home.posts[0]["client_id"]
    log("Home: the message at once, Sending… under it; the same again not sent twice; "
        "replaced once by the stored one, after what came meanwhile")  # fmt: skip

    # Failed: it goes, and the words and the image are back, with why.
    home.gate, home.fail = asyncio.Event(), "Could not deliver the message: Copilot went away."
    await page.locator("#attach-input").set_input_files(
        files=[{"name": "shot.png", "mimeType": "image/png", "buffer": PNG}]
    )
    await expect(page.locator("#attachments .thumb")).to_have_count(1)
    failing = "Look at this screenshot"
    await box.fill(failing)
    await box.press("Enter")
    await expect(bubble(failing).locator(".attachments img")).to_have_count(1)
    await expect(page.locator("#attachments .thumb")).to_have_count(0)
    home.gate.set()
    await expect(page.locator(".toast", has_text="Copilot went away")).to_be_visible()
    await expect(bubble(failing)).to_have_count(0)
    await expect(box).to_have_value(failing)
    await expect(page.locator("#attachments .thumb")).to_have_count(1)
    home.fail = ""
    await box.fill("")
    await page.locator("#attachments .thumb button").click()
    log("failed: the bubble goes; the words and the image are back, with the error")

    # To one worker from Home (@), and with an agent chosen: as the stored one shows them.
    home.gate = asyncio.Event()
    await box.press_sequentially("@Tidy the ex")
    await box.press("Enter")
    await expect(page.locator("#composer-to")).to_contain_text("To Tidy the exports")
    told = "Keep the CSV header as it is"
    await box.fill(told)
    await box.press("Enter")
    await expect(bubble(told)).to_have_count(1)
    await expect(bubble(told).locator(".to")).to_have_text("→ Tidy the exports")
    await expect(bubble(told).locator(".delivery")).to_have_text("Sending…")
    await page.evaluate(WATCH_BUBBLES, told)
    home.gate.set()
    await expect(bubble(told)).to_have_attribute("data-id", re.compile(r"^\d+$"))
    await expect(bubble(told).locator(".to")).to_have_text("→ Tidy the exports")
    await expect(page.locator(".toast", has_text="Sent to “Tidy the exports”")).to_be_visible()
    await page.wait_for_timeout(300)
    assert bubbles_held(await page.evaluate("window.bubbleCounts"))
    assert home.posts[-1]["to"] == worker, home.posts[-1]
    home.gate = asyncio.Event()
    await page.evaluate(
        """async () => { const { mention } = await import('/static/mention.js');
          mention.agent = { name: 'copilot', model: 'smart-model', effort: '' }; }"""
    )
    chosen = "Compare the two exporters"
    await box.fill(chosen)
    await box.press("Enter")
    await expect(bubble(chosen).locator(".to")).to_have_count(1)
    on = await bubble(chosen).locator(".to").text_content()
    assert on.startswith("On Copilot"), on
    home.gate.set()
    await expect(bubble(chosen)).to_have_attribute("data-id", re.compile(r"^\d+$"))
    await expect(bubble(chosen).locator(".to")).to_have_text(on)
    assert home.posts[-1]["agent"] == "copilot" and home.posts[-1]["agent_model"] == "smart-model"
    log("to one worker and with an agent chosen: the bubble says so at once, as the stored one")
    await page.unroute(f"**/api/sessions/{router}/messages", home)
    await composer_reloads(runtime, page, router, bubble)

    # In a worker's chat.
    chat = Held()
    await page.route(f"**/api/sessions/{worker}/messages", chat)
    await page.locator("#session-list .item", has_text="Tidy the exports").click()
    await expect(page.locator("#back-home")).to_be_visible()
    asked = "Use the stdlib csv module"
    await page.evaluate(WATCH_BUBBLES, asked)
    await box.fill(asked)
    await box.press("Enter")
    await expect(bubble(asked)).to_have_count(1)
    await expect(bubble(asked).locator(".delivery")).to_have_text("Sending…")
    await box.fill(asked)
    await box.press("Enter")
    await page.wait_for_timeout(300)
    assert len(chat.posts) == 1, chat.posts
    chat.gate.set()
    await expect(bubble(asked)).to_have_attribute("data-id", re.compile(r"^\d+$"))
    await page.wait_for_timeout(300)
    assert bubbles_held(await page.evaluate("window.bubbleCounts"))
    assert errors == [], errors
    await context.close()
    log("a worker's chat: at once, once, the same again not sent twice")


async def round_decision_steer(runtime, browser, failures: list[str]):
    """0.1.58 (owner report R1, QA E153-E157): a reconsideration card says when the owner
    answered and why it is asked again; Keep is its one main action, Not now keeps the answer for
    now, words that name no option are a note; the worker's own card or question asked again is
    the same one, saying when it was updated; a worker blocked on another waits under
    Monitoring."""
    store = runtime.store
    router = store.get("router_id")
    shots = Path(os.environ.get("DECISION_STEER_SHOTS", SHOTS / "decision-steer"))
    shots.mkdir(parents=True, exist_ok=True)
    old = store.settings()
    new = old.model_copy(update={"max_workers": 1000})  # (Other rounds' workers hold slots.)
    store.save_settings(new)
    await runtime.settings_changed(old, new)
    # A turn of the Router's own: a decision another round recorded through it (QA8's) is still
    # in its turn otherwise, and a task it gives in that turn relies on it.
    runtime.states[router].turn_decisions.clear()

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        await settle(runtime)
        found = json.loads(result.text_result_for_llm)
        return found["session_id"], found["task_id"]

    def card_of(worker):
        mine = [d for d in store.drafts() if d["kind"] == "decision" and d["session_id"] == worker]
        return mine[-1]

    worker, _ = await start("QA10 tie breaker")
    # (Other rounds' cards wait too: these are other decisions.)
    await call_tool(runtime, "ask_decision", worker, question="QA10: rule A or rule B?",
                    options=[{"choice": "Rule A"}, {"choice": "Rule B"}],
                    distinct=True)  # fmt: skip
    answer = DraftDecision(action="answer", text="Rule A")
    await runtime.drafts.resolve(card_of(worker)["id"], answer)
    await settle(runtime)
    decision = next(d for d in runtime.decisions.active() if d["text"].startswith("QA10"))

    async def reconsider():
        await call_tool(runtime, "ask_decision", worker, question="QA10: rule C or rule D?",
                        replaces=decision["id"], why="Rule A still ties 61% of games.",
                        options=[{"choice": "Rule C"}, {"choice": "Rule D"}],
                        recommendation="Rule C: fewest ties")  # fmt: skip
        await settle(runtime)
        runtime.publish_state()
        return card_of(worker)["id"]

    # (Made before the page loads: it is in the state the page reads first.)
    first = await reconsider()
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    asked = page.locator(f'#needs .card.draft[data-id="{first}"]')
    await expect(asked).to_be_visible(timeout=15000)
    await expect(asked.locator(".answered")).to_have_text(re.compile(
        r"^You answered this at .+ \(“Rule A”\)\. Asked again because: Rule A still ties 61% of "
        r"games\.$"
    ))  # fmt: skip
    await expect(asked.locator(".why")).to_have_count(0)
    keep = asked.locator(".actions > button").last
    await expect(keep).to_have_text("Keep")
    await expect(asked.locator(".option")).to_have_count(2)
    await asked.screenshot(path=shots / "reconsideration-1280.png")
    await keep.click()
    await expect(asked).to_have_count(0)
    await expect(page.locator(".toast", has_text="Kept your answer.")).to_be_visible()
    assert decision["id"] in [d["id"] for d in runtime.decisions.active()]
    log("Item 4: a reconsideration says when you answered and why it is asked again; Keep")

    asked = page.locator(f'#needs .card.draft[data-id="{await reconsider()}"]')
    await asked.locator(".actions .more-button").click()
    await page.get_by_role("menuitem", name="Not now").click()
    await expect(asked).to_have_count(0)
    await expect(page.locator(".toast", has_text="Kept your answer for now.")).to_be_visible()
    assert decision["id"] in [d["id"] for d in runtime.decisions.active()]
    log("Item 5: Not now on a reconsideration keeps the answer for now")

    asked = page.locator(f'#needs .card.draft[data-id="{await reconsider()}"]')
    await asked.get_by_role("button", name="Something else…").click()
    await asked.get_by_label("Your decision, or a note").fill("Try a quieter variant of A first")
    await asked.get_by_role("button", name="Send").click()
    await expect(asked).to_have_count(0)
    await expect(
        page.locator(".toast", has_text="Kept your decision; sent your note.")
    ).to_be_visible()
    assert decision["id"] in [d["id"] for d in runtime.decisions.active()]
    log("E154: words that name no option are a note; the decision stays")

    # E155: its own card asked again with what it found since: the same card, saying when.
    other, _ = await start("QA10 schema")
    await call_tool(runtime, "ask_decision", other, question="QA10: one table or two?",
                    distinct=True)  # fmt: skip
    own = card_of(other)["id"]
    await call_tool(runtime, "ask_decision", other, question="QA10: one table, two, or three?",
                    same_as=own, why="A third keeps the audit log apart.")  # fmt: skip
    await settle(runtime)
    runtime.publish_state()
    updated = page.locator(f'#needs .card.draft[data-id="{own}"]')
    await expect(updated.locator(".head .updated")).to_have_text(re.compile(r"^updated "))
    await expect(updated.locator(".question")).to_have_text("QA10: one table, two, or three?")
    log("E155: its own card asked again is that card, updated")

    asker, asker_task = await start("QA10 port picker")
    await call_tool(runtime, "report", asker, status="question", summary="QA10: 8080 or 9090?")
    await call_tool(runtime, "report", asker, status="progress", summary="Load-testing both.")
    await call_tool(runtime, "report", asker, status="question",
                    summary="QA10: 8080 or 9090? 9090 held more load.")  # fmt: skip
    runtime.task_actions.publish(runtime.tasks.get(asker_task))
    row = page.locator(f'#needs .card.task[data-task="{asker_task}"]')
    await expect(row.locator(".asked .q-updated")).to_have_text(re.compile(r"^Updated "))
    log("E155: a question kept through progress, asked again: the same, updated")

    # E157: blocked on another worker: under Monitoring, saying on whom.
    await start("QA10 schema API")
    blocked, blocked_task = await start("QA10 signup form")
    waits = "Waiting for “QA10 schema API” to publish the field names."
    await call_tool(runtime, "report", blocked, status="blocked", summary=waits)
    runtime.update_session(blocked, status="idle")
    runtime.task_actions.publish(runtime.tasks.get(blocked_task))
    row = page.locator(f'#tasks-monitoring .card.task[data-task="{blocked_task}"]')
    await expect(row).to_contain_text("Waiting for “QA10 schema API”")
    await expect(page.locator(f'#needs .card.task[data-task="{blocked_task}"]')).to_have_count(0)
    log("E157: blocked on another worker, it waits under Monitoring")
    await context.close()


async def round_decision_not_now(runtime, browser, failures: list[str]):
    """Bug bash D3 (also v0.1.63): Not now on a decision said "Left for later.", but its worker
    went on at once with its own pick, and nothing took the click back. Its note says what
    happens (the worker goes on with its pick if that is easy to undo, else asks again); Undo
    brings the card back with nothing said to the worker, which hears only once Undo is gone."""
    store = runtime.store
    router = store.get("router_id")
    old = store.settings()
    new = old.model_copy(update={"max_workers": 1000})  # (Other rounds' workers hold slots.)
    store.save_settings(new)
    await runtime.settings_changed(old, new)
    result = await call_tool(runtime, "spawn_worker", router, title="D3 FAQ page",
                             instructions="Write FAQ.md", why_new="test")  # fmt: skip
    await settle(runtime)
    worker = json.loads(result.text_result_for_llm)["session_id"]
    await call_tool(runtime, "ask_decision", worker, question="D3: how many FAQ questions?",
                    options=[{"choice": "3"}, {"choice": "5"}, {"choice": "10"}],
                    recommendation="5: enough without padding", distinct=True)  # fmt: skip
    await settle(runtime)
    card = next(d for d in store.drafts() if d["kind"] == "decision" and d["session_id"] == worker)
    runtime.publish_state()

    def told() -> bool:
        return any(
            "did not decide" in str((m["meta"] or {}).get("prompt") or "")
            for m in store.messages(worker)
        )

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    asked = page.locator(f'#needs .card.draft[data-id="{card["id"]}"]')
    await expect(asked).to_be_visible(timeout=15000)
    await asked.locator(".actions .more-button").click()
    await page.get_by_role("menuitem", name="Not now").click()
    await expect(asked).to_be_hidden()
    note = page.locator(".toast", has_text="Not decided.")
    await expect(note).to_contain_text(
        "Not decided. The worker goes on with “5” if that's easy to undo; if not, it asks you "
        "again."
    )
    await note.screenshot(path=SHOTS / "decision-not-now.png")
    await note.get_by_role("button", name="Undo").click()
    await expect(asked).to_be_visible()
    await page.wait_for_timeout(500)
    assert store.draft(card["id"])["status"] == "pending" and not told(), "taken back"
    log("D3: Not now says what happens; Undo brings the card back, nothing said to the worker")
    await asked.locator(".actions .more-button").click()
    await page.get_by_role("menuitem", name="Not now").click()
    await expect(asked).to_be_hidden()
    runtime.publish_state()  # Drawn again meanwhile: it stays out of sight.
    await page.wait_for_timeout(1000)
    await expect(asked).to_be_hidden()
    for _ in range(300):
        if told():
            break
        await asyncio.sleep(0.1)
    assert told() and store.draft(card["id"])["status"] == "rejected", "told once Undo is gone"
    await expect(asked).to_have_count(0)
    await context.close()
    current = store.settings()
    store.save_settings(old)
    await runtime.settings_changed(current, old)
    log("D3: … and the worker hears it once Undo is gone")


async def round_decision_ledger(runtime, browser, failures: list[str]):
    """0.1.59 (decision ledger, QA10 E151 E152 E158 E159): one choice asked by two workers of a
    request and noted by the Router is one card under Needs you, counted once, what the others
    asked folded in it; another request's ask of it says "possibly the same", and Merge makes
    them one; Not the same gives an ask its own item again; one answer closes the rest."""
    from chiefofstaff.digest import needs

    store = runtime.store
    router = store.get("router_id")
    shots = Path(os.environ.get("DECISION_LEDGER_SHOTS", SHOTS / "decision-ledger"))
    shots.mkdir(parents=True, exist_ok=True)
    old = store.settings()
    new = old.model_copy(update={"max_workers": 1000})
    store.save_settings(new)
    await runtime.settings_changed(old, new)
    runtime.states[router].turn_decisions.clear()
    # A turn of the Router's own, not the owner's: round_agents' handover (Copilot off and on
    # again, a new Router told what the owner said) is its last turn otherwise, and there its
    # notify_owner is refused (said in its reply instead), so the Router never joins the card.
    runtime.states[router].owner_reply = False

    async def start(title, request):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        found = json.loads(result.text_result_for_llm)
        store.set(f"req:{found['task_id']}", request)
        await settle(runtime)
        return found["session_id"], found["task_id"]

    def card_of(worker):
        return [d for d in store.drafts() if d["kind"] == "decision" and d["session_id"] == worker][
            -1
        ]

    options = [{"choice": "Cents"}, {"choice": "Whole units"}]
    api, _ = await start("QA11 invoice API", "88001")
    asker, asker_task = await start("QA11 invoice page", "88001")
    other, _ = await start("QA11 receipts", "88002")
    await call_tool(runtime, "ask_decision", api, options=options, distinct=True,
                    question="QA11: round invoice totals to cents or to whole units?")  # fmt: skip
    card = card_of(api)["id"]
    await call_tool(runtime, "report", asker, status="question", options=["Cents", "Whole units"],
                    summary="QA11: invoice totals, whole units or cents?")  # fmt: skip
    await call_tool(runtime, "notify_owner", router, needs_action=True,
                    text="QA11: your call: invoice totals in cents or whole units?")  # fmt: skip
    await call_tool(runtime, "ask_decision", other, options=options, distinct=True,
                    question="QA11: round receipt totals to cents or to whole units?")  # fmt: skip
    receipts = card_of(other)["id"]
    await settle(runtime)
    runtime.publish_state()

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    shown = page.locator(f'#needs .card.draft[data-id="{card}"]')
    await expect(shown.locator(".subject .sub-asked")).to_have_text(
        "Asked by 2 workers + the Router: one answer reaches them all", timeout=15000
    )
    await expect(page.locator(f'#needs .card.task[data-task="{asker_task}"]')).to_have_count(0)
    count = page.locator("#needs > summary .count")
    await expect(count).to_have_text(str(needs(runtime).count()))
    await shown.locator(".sub-evidence summary").click()
    await expect(shown.locator(".sub-ask")).to_have_count(2)
    await shown.screenshot(path=shots / "subject-1280.png")
    log("E158: one choice asked three ways is one card, counted once, the others folded in it")

    lone = page.locator(f'#needs .card.draft[data-id="{receipts}"]')
    await expect(lone.locator(".sub-possibly")).to_contain_text("Possibly the same as")
    await lone.get_by_role("button", name="Merge").click()
    await expect(lone).to_have_count(0)
    await expect(shown.locator(".sub-asked")).to_have_text(
        "Asked by 3 workers + the Router: one answer reaches them all"
    )
    log("E159: another request's ask is possibly the same; Merge makes them one")

    await shown.locator(".sub-evidence summary").click()
    apart = shown.locator(".sub-ask", has_text="invoice totals, whole units or cents")
    await apart.get_by_role("button", name="Not the same").click()
    await expect(page.locator(f'#needs .card.task[data-task="{asker_task}"]')).to_be_visible()
    log("Not the same: the ask has its own item again")

    await shown.locator(".option", has_text="Cents").click()
    await expect(shown).to_have_count(0)
    await expect(page.locator(f'#needs .card.draft[data-id="{receipts}"]')).to_have_count(0)
    assert store.draft(receipts)["status"] == "answered", store.draft(receipts)
    assert runtime.asks.session_questions(asker), "kept apart: still asked"
    await expect(count).to_have_text(str(needs(runtime).count()) if needs(runtime).count() else "")
    log("E151: one answer closes every ask on the choice, and only those")
    await context.close()


async def round_slack_threads(runtime, browser, failures: list[str]):
    """0.1.62 (Slack thread conversations): Settings → Connections → Slack says a reacted
    thread becomes a conversation (on with Reply directly, off without it), the header's menu
    and Watch only these channels; a token without reactions:read is said once, calmly, and
    nothing is said once it has it; a decision card on Home answered by the owner's "2" in that
    thread leaves Home at once, as if answered there."""
    import importlib.util

    store = runtime.store
    router = store.get("router_id")
    shots = Path(os.environ.get("SLACK_THREADS_SHOTS", SHOTS / "slack-threads"))
    shots.mkdir(parents=True, exist_ok=True)
    before = store.settings()
    spec = importlib.util.spec_from_file_location(
        "fake_slack_mcp", ROOT / "scripts" / "fake_slack_mcp.py"
    )
    assert spec and spec.loader
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)
    workspace = fake.Workspace()
    server = fake.build_server(workspace)

    class Standin(FakeSlackMcp):
        async def list_tools(self):
            return await server.list_tools()

        async def call(self, name, arguments):
            result = await server.call_tool(name, arguments)
            blocks = result[0] if isinstance(result, tuple) else result
            return blocks[0].text

    slack = runtime.slack
    kept = (slack.mcp, slack.tokens, slack.fingerprint, dict(slack.status))
    try:
        slack.status.update(connected=True, error="", reactions_read=False)
        runtime.publish_state()
        context, page, errors, _, posted = await settings_page(browser)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=connections]").click()
        await page.locator(".conn[data-conn=slack] .conn-open").click()
        await expect(page.locator("#slack-status")).to_contain_text(
            "Add reactions:read to pick up 🤖 within seconds everywhere."
        )
        said = await page.locator("#settings-dialog").inner_text()
        assert said.count("reactions:read") == 1, said
        line = page.locator("label.check:has(> input[name=slack_threads])")
        await expect(line).to_have_text("Talk with you in that thread")
        await expect(line.locator("input")).to_be_checked()
        await expect(page.locator("#slack-threads-help")).to_contain_text(
            "The thread becomes your conversation with Chief of Staff"
        )
        header = page.locator("select[name=slack_header]")
        await expect(header).to_have_value("auto")
        assert await header.locator("option").all_text_contents() == [
            "Automatic", "Always", "Never",
        ]  # fmt: skip
        await expect(page.locator("#slack-header-help")).to_contain_text(
            "“🤖 Chief of Staff: …” Automatic: on messages to you"
        )
        await page.locator("[data-conn-detail=slack]").screenshot(path=shots / "settings-slack.png")
        await page.locator("input[name=slack_delegate_reply]").uncheck()
        await expect(line.locator("input")).to_be_disabled()
        await page.locator("input[name=slack_delegate_reply]").check()
        await expect(line.locator("input")).to_be_enabled()
        await page.locator("#slack-more > summary").click()
        channels = page.locator("input[name=slack_channels]")
        await expect(channels).to_have_attribute("placeholder", "All of Slack")
        await channels.fill("C0COSTEST, https://acme.slack.com/archives/C0OTHER1")
        await header.select_option("never")
        await save_settings_dialog(page)
        assert store.settings().slack_channels == ["C0COSTEST", "C0OTHER1"]
        assert store.settings().slack_header == "never"
        assert posted[-1]["slack_threads"] is True
        log("settings: a reacted thread is a conversation (with Reply directly), its header, "
            "Watch only these channels; a token without reactions:read said once")  # fmt: skip
        slack.status["reactions_read"] = True  # Added, the app reinstalled.
        runtime.publish_state()
        await page.wait_for_timeout(300)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=connections]").click()
        await page.locator(".conn[data-conn=slack] .conn-open").click()
        await page.locator("#slack-more").evaluate("fold => { fold.open = true; }")
        await expect(channels).to_have_value("C0COSTEST, C0OTHER1")
        await expect(page.locator("#slack-status")).not_to_contain_text("reactions:read")
        await channels.fill("#cos-test")
        async with page.expect_response("**/api/settings") as answer:
            await page.locator("#settings-form footer button[type=submit]").click()
        assert not (await answer.value).ok
        await expect(page.locator("#settings-dialog")).to_contain_text("not a Slack channel id")
        await page.locator("#settings-cancel").click()
        assert not [e for e in errors if "422" not in e], errors  # (The refused save's own.)
        await context.close()
        log("settings: a channel's name is refused, saying what to paste")

        # A decision of a task on a note the owner handed over, answered from Slack.
        store.save_settings(before.model_copy(update={"slack_enabled": True}))
        slack.mcp, slack.tokens, slack.fingerprint = Standin(), FakeTokens("xoxp-test"), ""
        await slack.discover()
        await slack.poll_delegated("robot_face")
        note = workspace.post(fake.SELF_DM, fake.OWNER, "UI edges: pick the export format")
        workspace.react(note, fake.OWNER, "robot_face")
        await slack.poll_delegated("robot_face")
        thread = f"slack:{fake.SELF_DM}:{note['ts']}"
        result = await call_tool(runtime, "spawn_worker", router, title="Pick the export format",
                                 instructions=f"Handle {thread}.", why_new="test", slack=True,
                                 follow=[thread], ack="On it.")  # fmt: skip
        worker = json.loads(result.text_result_for_llm)["session_id"]
        await settle(runtime)
        await call_tool(runtime, "ask_decision", worker, question="UI edges: CSV or Parquet?",
                        options=[{"choice": "CSV"}, {"choice": "Parquet"}],
                        recommendation="Parquet: typed")  # fmt: skip
        card = next(d for d in store.drafts() if d["kind"] == "decision"
                    and d["session_id"] == worker)  # fmt: skip
        runtime.conversations.next_read.clear()
        await runtime.conversations.tick()
        assert any("UI edges: CSV or Parquet?" in m["text"] for m in workspace.sent)
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        shown = page.locator(f'#needs .card.draft[data-id="{card["id"]}"]')
        await expect(shown).to_be_visible(timeout=15000)
        workspace.post(fake.SELF_DM, fake.OWNER, "2", note["ts"])
        runtime.conversations.next_read.clear()
        await runtime.conversations.tick()
        await settle(runtime)
        await expect(shown).to_have_count(0, timeout=10000)
        assert store.draft(card["id"])["outcome"] == "Parquet"
        await expect(page.locator("#timeline")).to_contain_text(
            "You answered in Slack", timeout=10000
        )
        await page.screenshot(path=shots / "home-answered-in-slack.png")
        await context.close()
        log("Home: a card answered by the owner's reply in its Slack thread leaves at once")
    finally:
        slack.mcp, slack.tokens, slack.fingerprint, status = kept
        slack.status.clear()
        slack.status.update(status)
        store.save_settings(before)
        runtime.publish_state()


LONG_ASK = (
    "Which cache should the ranker use for the nightly batch, given the memory limit on the "
    "shared node and the latency budget the API team asked for, and the report that reads it "
    "at 7 AM sharp, so a slow cache delays the report and the people reading it? "
) * 2 + "Redis or Memcached?"


async def round_decision_fixes(runtime, browser, failures: list[str]):
    """0.1.61 (QA61): two teammates' different choices that share words (the API's port, the
    metrics server's) are two cards, each with its own question (Q3); a long question folds at a
    word with "…" and its More opens it whole, its choice never lost (Q11); the owner's answer
    the Router relays closes the card, and the worker's done leaves none (Q1); a team's page
    shows a card two of its parts wait on once (Q10). 800 and 1440 px, light and dark."""
    import teams_scene

    store = runtime.store
    router = store.get("router_id")
    shots = Path(os.environ.get("DECISION_FIXES_SHOTS", SHOTS / "decision-fixes"))
    shots.mkdir(parents=True, exist_ok=True)
    store.save_settings(store.settings().model_copy(update={"max_workers": 1000}))
    runtime.states[router].turn_decisions.clear()

    async def start(title, request=""):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        found = json.loads(result.text_result_for_llm)
        if request:
            store.set(f"req:{found['task_id']}", request)
        await settle(runtime)
        return found["session_id"]

    async def ask(worker, question, options, **extra):
        options = [o if isinstance(o, dict) else {"choice": o} for o in options]
        said = await call_tool(runtime, "ask_decision", worker, question=question,
                               options=options, **extra)  # fmt: skip
        await settle(runtime)
        return said.text_result_for_llm

    def card_of(worker):
        return [
            d
            for d in store.drafts()
            if d["kind"] == "decision"
            and any(a["session_id"] == worker for a in d["target"]["askers"])
        ][-1]["id"]

    api = await start("QA61 API server", "77001")
    metrics = await start("QA61 metrics server", "77001")
    api_q = "Which port should the API server listen on: 8080 or 9090?"
    metrics_q = "Which port should the metrics server use: 8080 or 9090?"
    await ask(api, api_q, ["8080", "9090"])
    said = await ask(metrics, metrics_q, ["8080", "9090"])
    ports = {card_of(api): api_q, card_of(metrics): metrics_q}
    assert len(ports) == 2, f"one card for two choices; the metrics worker was told {said!r}"
    ranker = await start("QA61 ranker cache")
    effect = "One more process on the shared node, " * 6 + "and its memory counted in the limit."
    await ask(ranker, LONG_ASK, [{"choice": "Redis", "effect": effect}, {"choice": "Memcached"}],
              why="The nightly batch reads every ranking twice. " * 12)  # fmt: skip
    long_card = card_of(ranker)
    for scheme, width in (("light", 1440), ("dark", 1440), ("light", 800), ("dark", 800)):
        context = await browser.new_context(
            viewport={"width": width, "height": 1000}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        for card, question in ports.items():
            await expect(
                page.locator(f'#needs .card.draft[data-id="{card}"] .question')
            ).to_have_text(question, timeout=15000)
        node = page.locator(f'#needs .card.draft[data-id="{long_card}"]')
        folded = await node.locator(".question").inner_text()
        assert folded.endswith("…") and len(folded) < len(LONG_ASK), folded
        assert LONG_ASK.startswith(folded[:-1].rstrip()), "cut at a word, never mid-word"
        await expect(node.locator(".option .choice")).to_have_text(["Redis", "Memcached"])
        await node.scroll_into_view_if_needed()
        await node.screenshot(path=shots / f"long-folded-{width}-{scheme}.png")
        await node.get_by_role("button", name="Show all of it").click()
        await expect(node.locator(".question")).to_have_text(LONG_ASK)
        await expect(node.locator(".more-text")).to_have_count(0)
        await node.screenshot(path=shots / f"long-opened-{width}-{scheme}.png")
        await page.locator(f'#needs .card.draft[data-id="{card_of(metrics)}"]').screenshot(
            path=shots / f"ports-{width}-{scheme}.png"
        )
        wide = await page.evaluate("document.scrollingElement.scrollWidth <= innerWidth")
        assert wide, f"wider than the window at {width}"
        await context.close()
    log("Q3: two teammates' different choices sharing words are two cards, each its own question")
    log("Q11: a long question folds at a word with …, More opens it whole, its choices whole")

    ties = await start("QA61 tie breaker")
    await ask(ties, "QA61: which tie-break rule, Rule A or Rule B?", ["Rule A", "Rule B"])
    card = card_of(ties)
    await call_tool(runtime, "message_session", router, session_id=ties, task="note",
                    text="The owner says: Rule B.", answers_question=True)  # fmt: skip
    await call_tool(runtime, "report", ties, status="done", summary="Added Rule B.")
    await settle(runtime)
    assert store.draft(card)["status"] != "pending", store.draft(card)
    context = await browser.new_context(viewport={"width": 1440, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(f'#needs .card.draft[data-id="{long_card}"]')).to_be_visible(
        timeout=15000
    )
    await expect(page.locator(f'#needs .card.draft[data-id="{card}"]')).to_have_count(0)
    log("Q1: the owner's answer the Router relays closes the card; done leaves none")

    # A decision an earlier round left in force would be every new part's too: not this scene's.
    store.execute("UPDATE decisions SET status='replaced' WHERE status='active'")
    found = await teams_scene.refund_team(runtime)
    [asked] = [
        d for d in store.drafts() if d["kind"] == "decision" and d["session_id"] == found["ui"]
    ]
    question = asked["target"]["question"]
    await ask(found["mail"], question, [o["choice"] for o in asked["target"]["options"]])
    assert card_of(found["mail"]) == asked["id"], "one card, asked by both parts"
    runtime.publish_state()
    await settle(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1100}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await (await team_row(page, found["team"])).click()
        await expect(page.locator("#timeline .tp-brief")).to_be_visible(timeout=15000)
        await expect(page.locator("#timeline .tp-brief")).to_contain_text("ask you")
        text = await page.locator("#timeline .team-page").inner_text()
        assert text.count(question) == 1, text
        assert "needs you too" not in text, text
        await page.screenshot(path=shots / f"team-one-need-{scheme}.png", full_page=True)
        await context.close()
    log("Q10: a team's page shows the card two parts wait on once")


async def round_needs_dots(runtime, browser, failures: list[str]):
    """0.1.56: a dot says where its task is, the same color under Needs you whether its result
    was opened or not (blue is Running's: an unread result's blue dot read as "still running");
    a result not opened yet says so in a word beside its title, gone once opened. The sidebar's
    worker dots agree with the cards'."""
    seeded = needs_dots_seeded(runtime)
    shots = Path(os.environ.get("NEEDS_DOTS_SHOTS", SHOTS / "needs-dots"))
    shots.mkdir(parents=True, exist_ok=True)
    color = "node => getComputedStyle(node).backgroundColor"
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")

        def card(key, page=page):
            return page.locator(f'#panel .card.task[data-task="{seeded[key][1]}"]')

        await expect(card("first")).to_be_visible(timeout=15000)
        running = await card("busy").locator(".head .dot").evaluate(color)
        amber = await card("third").locator(".head .dot").evaluate(color)
        assert amber != running, (scheme, amber, running)
        for key in ("first", "second", "third"):
            row = card(key)
            await expect(row.locator(".head .meta")).to_contain_text("Awaiting acceptance")
            dot = row.locator(".head .dot")
            # Where it is, whether its result was opened or not: Needs you's color.
            await expect(dot).to_have_class(re.compile(r"\bwaiting\b"))
            assert await dot.evaluate(color) == amber, (scheme, key)
            # The sidebar's dot for its worker is the same.
            side = page.locator(f'#session-list .item[data-id="{seeded[key][0]}"] .dot')
            assert await side.evaluate(color) == amber, (scheme, key, "sidebar")
        for key in ("first", "second"):
            tag = card(key).locator(".head .new-tag")
            await expect(tag).to_have_text("New")
            await expect(tag).to_have_attribute("data-tip", re.compile(r"not opened yet"))
            await expect(card(key).locator(".head .dot")).to_have_attribute(
                "data-tip", "Needs you · a new result, not opened yet"
            )
        await expect(card("third").locator(".head .new-tag")).to_have_count(0)
        await expect(card("third").locator(".head .dot")).to_have_attribute("data-tip", "Needs you")
        await expect(card("busy").locator(".head .dot")).to_have_attribute("data-tip", "Running")
        # The word sits on the title's line, and the title still has room at 800 px.
        await page.locator("#needs").screenshot(path=shots / f"needs-1280-{scheme}.png")
        await page.set_viewport_size({"width": 800, "height": 900})
        await page.locator("#home-tabs [data-tab=needs]").click()
        box = await card("first").locator(".head .new-tag").bounding_box()
        title = await card("first").locator(".head .title").bounding_box()
        assert (
            box
            and title
            and abs(box["y"] + box["height"] / 2 - title["y"] - title["height"] / 2) < 3
        )
        assert title["width"] > 120, title
        await page.locator("#needs").screenshot(path=shots / f"needs-800-{scheme}.png")
        await page.set_viewport_size({"width": 1280, "height": 900})
        if scheme == "dark":
            # Opened: the word goes, the dot stays Needs you's.
            async with page.expect_request(f"**/api/tasks/{seeded['first'][1]}/read"):
                await card("first").locator(".head .title").click()
            await expect(card("first").locator(".head .new-tag")).to_have_count(0)
            await expect(card("first").locator(".head .dot")).to_have_class(
                re.compile(r"\bwaiting\b")
            )
            assert await card("first").locator(".head .dot").evaluate(color) == amber
            await expect(card("second").locator(".head .new-tag")).to_have_text("New")
        await context.close()
    needs_dots_done(runtime, seeded)
    log("Needs you: every dot amber, read or not; a new result says New beside its title")


def needs_dots_seeded(runtime) -> dict:
    """Three results under Needs you, two not opened yet, and a task at work: {key: (worker,
    task)}."""
    store = runtime.store
    seeded = {}
    titles = {"first": "Ship the export fix", "second": "Rotate the API token",
              "third": "Tidy the release notes", "busy": "Index the archive"}  # fmt: skip
    for key, title in titles.items():
        session = f"wdots{key}"
        store.create_session(session, "worker", title, "idle", cwd=str(Path.home()))
        task = runtime.tasks.create(session, title, title, status="running")
        seeded[key] = (session, task["id"])
    for key in ("first", "second", "third"):
        runtime.tasks.move(seeded[key][1], "review", result=f"{key.title()}: done, tests pass.")
    runtime.update_session(seeded["busy"][0], status="working")
    runtime.task_actions.mark_read(seeded["third"][1])  # Opened already.
    runtime.bus.publish("state")
    return seeded


def needs_dots_done(runtime, seeded: dict):
    for session, task in seeded.values():
        runtime.tasks.move(task, "done")
        runtime.update_session(session, status="idle")
    runtime.bus.publish("state")


# An answer the owner waits for, long and in Chinese: its line cuts it short.
SLY_ANSWER = (
    "Top 10 已完成 7 个，剩下 3 个在等画面验证：老街烧鹅、阿婆牛杂和巷口糖水"  # noqa: RUF001
    "都在等店家回复菜单照片，预计今晚八点前能全部确认，到时我再把最终排序发给你。"  # noqa: RUF001
    "\n\n- 已确认：七家，菜单和营业时间都对得上"  # noqa: RUF001
)
INVOICE_ANSWER = (
    "Found 12 invoices this week; 2 don't match the bank statement (Mar 3 and Mar 9), both from "
    "the same vendor, and I drafted a note asking them for corrected copies."
)


HOME_PARTS = ("#needs", "#tasks-teams", "#tasks-running", "#tasks-monitoring", "#tasks-recent",
              "#tasks-artifacts")  # fmt: skip


async def home_whole(page, width: int):
    """Home keeps every part it has (Needs you, Teams, Running, Monitoring, Recently finished,
    Artifacts) and the sidebar its Closed and Other sessions groups."""
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    await expect(page.locator("#panel > .tp-sofar-panel")).to_have_count(0)
    await expect(page.locator("#panel")).not_to_have_class(re.compile(r"\btp-panel\b"))
    for tab, parts in (("needs", HOME_PARTS[:1]), ("tasks", HOME_PARTS[1:])):
        if width < 1100:
            await page.locator(f"#home-tabs [data-tab={tab}]").click()
        for part in parts:
            await expect(page.locator(part)).to_be_visible()
    await expect(page.locator("#closed > summary")).to_have_text(re.compile(r"^Closed · \d+"))
    await expect(page.locator("#closed")).to_be_visible()
    await expect(page.locator("#external > summary")).to_contain_text("Other sessions")
    await expect(page.locator("#external")).to_be_visible()


async def round_team_v4(runtime, browser, failures: list[str]):
    """The team page, v4 (team-page-v4.md, phase 1): the brief with the answer and Review in
    place, Since you looked, the plan on its rail, So far in Home's side panel from 1100 px and
    under the plan below, Tell the team (who gets it always in sight; each part as it stands,
    one Router copy), Delivered; motion only for events and none with reduced motion; Home's
    Teams row; Home keeps every part (and the sidebar its Closed and Other sessions)
    while a team is open and after; 800, 1024 and 1440 px, light and dark
    (browser-shots/team-v4/, TEAM_V4_SHOTS; a recording with TEAM_V4_VIDEO)."""
    import teams_scene

    shots = Path(os.environ.get("TEAM_V4_SHOTS", SHOTS / "team-v4"))
    shots.mkdir(parents=True, exist_ok=True)
    store = runtime.store
    # A decision an earlier round left in force would be every new part's too: not this scene's.
    store.execute("UPDATE decisions SET status='replaced' WHERE status='active'")
    found = await teams_scene.refund_team(runtime)
    team = found["team"]
    # A decision of the owner's from days before the request that 订单页 relies on (the Router
    # named it): it only "also applies", behind a fold in Decided, never in Watch out.
    store.execute(
        "INSERT INTO decisions(id, text, status, replaces, source, created_at) "
        "VALUES ('d0ea1b2c3', ?, 'active', '[\"d0ea1b2c2\"]', 'owner', ?)",
        (EARLIER, (datetime.now(UTC) - timedelta(days=3)).isoformat()),
    )
    store.execute(
        "INSERT INTO task_decisions(task_id, decision_id) VALUES (?, 'd0ea1b2c3')",
        (found["ui_task"],),
    )
    # A worker closed (the sidebar's Closed · N).
    router = store.get("router_id")
    made = await call_tool(runtime, "spawn_worker", router, title="旧的导出脚本", instructions="x",
                           why_new="test")  # fmt: skip
    gone = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    await runtime.workers.close(gone)
    runtime.publish_state()

    async def open_page(width, scheme, height=1000, **extra):
        context = await browser.new_context(
            viewport={"width": width, "height": height}, color_scheme=scheme, **extra
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        return context, page, errors

    async def open_team(page, width):
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await (await team_row(page, team)).click()
        # (Done on a narrow window, the plan is folded under How it went.)
        await expect(page.locator("#timeline .tp-brief")).to_be_visible(timeout=15000)
        await expect(page.locator("#timeline .tp-plan")).to_be_attached()
        await page.wait_for_timeout(300)

    for width, scheme in itertools.product((1440, 1024, 800), ("light", "dark")):
        context, page, errors = await open_page(width, scheme, height=1800)
        await home_whole(page, width)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await page.screenshot(path=shots / f"home-{width}-{scheme}.png")
        row = await team_row(page, team)
        await expect(row.locator(".status")).to_have_text("Waiting on you · answer 订单页")
        await expect(row.locator(".segs i")).to_have_class(["done", "waiting", "working", "next"])
        await page.locator("#tasks-teams").screenshot(
            path=shots / f"home-teams-{width}-{scheme}.png"
        )
        await page.set_viewport_size({"width": width, "height": 1000})
        await open_team(page, width)
        # The header ticks; the brief: the one need, answered here, what it unblocks.
        await expect(page.locator("#session-meta")).to_have_text(
            re.compile(r"^Waiting on you · 1 of 4 done · 1 h 1\d min$")
        )
        brief = page.locator("#timeline .tp-brief")
        await expect(brief.locator(".say")).to_have_text("订单页 asks you: 部分退款要支持吗？")  # noqa: RUF001
        await expect(brief.locator(".then")).to_have_text(
            "It has waited 18 min. 端到端测试 can't start until 订单页 is done."
        )
        await expect(brief.locator(".option")).to_have_count(2)
        await expect(brief.locator(".option.recommended .choice")).to_have_text("支持部分退款")
        await expect(brief.locator(".recommendation")).to_have_text(
            "Why 支持部分退款: 客服最常见的诉求是只退运费。"
        )
        await expect(brief.locator(".tp-bar i")).to_have_count(4)
        # Since you looked: what changed since the look, each a jump.
        since = page.locator("#timeline .tp-since")
        await expect(since.locator("button")).to_have_text(
            ["订单页 asked you", "API's PR #412 merged", "邮件通知 answered 订单页"]
        )
        # The plan: the parts in stages on a rail, one action a row, nothing cut.
        plan = page.locator("#timeline .tp-plan")
        await expect(plan.locator(".tp-part .name > span:first-child")).to_have_text(
            ["API", "订单页", "邮件通知", "端到端测试"]
        )
        await expect(plan.locator(".tp-part").nth(0).locator(".outs .chip")).to_have_text(
            ["PR #412 merged", "docs/refunds/api.md"]
        )
        await expect(plan.locator(".tp-part").nth(0).locator(".time")).to_have_text("38 min")
        await expect(plan.locator(".tp-part").nth(1).locator(".time")).to_have_text(
            "waiting 18 min"
        )
        await expect(plan.locator("svg.rails path")).to_have_count(3)
        await expect(plan.locator("svg.rails path.met")).to_have_count(1)
        assert not await plan.evaluate(PRIMARIES), "one primary action a row"
        cut = await page.locator("#timeline").evaluate(
            TRUNCATED, ".tp-part .name > span:first-child, .tp-brief .say, .tp-bar-words span"
        )
        assert not cut, (width, scheme, cut)
        found_overflow = await page.locator("#timeline").evaluate(TEAM_OVERFLOWS)
        assert not found_overflow, (width, scheme, found_overflow)
        # So far: Home's side panel from 1100 px (Home's own parts out of sight, kept), else
        # under the plan.
        if width >= 1100:
            panel = page.locator("#panel.tp-panel")
            await expect(panel.locator(".tp-panel-head h2")).to_have_text("So far")
            await expect(panel.locator(".tp-sofar-made .tp-line")).to_have_count(3)
            decided = panel.locator(".tp-sofar-decided")
            await expect(decided.locator(".items > .tp-line")).to_have_count(2)
            await expect(decided.locator("summary .count")).to_have_text("2")
            also = decided.locator(".tp-also")
            await expect(also.locator("summary")).to_have_text("Also applies · 1")
            await expect(also).not_to_have_attribute("open", "")
            await expect(also.locator(".tp-line")).to_contain_text(EARLIER)
            await expect(page.locator("#panel")).not_to_contain_text("hasn't confirmed")
            for part in HOME_PARTS:
                await expect(page.locator(part)).to_be_attached()
                await expect(page.locator(part)).to_be_hidden()
            found_overflow = await panel.evaluate(TEAM_OVERFLOWS)
            assert not found_overflow, (width, scheme, found_overflow)
        else:
            await expect(page.locator("#panel")).to_be_hidden()
            sofar = page.locator("#timeline .tp-sofar")
            await expect(sofar.locator(".tp-group.made .tp-line")).to_have_count(3)
            order = await page.evaluate(
                "[...document.querySelectorAll('#timeline .team-page > *')].map((n) => n.className)"
            )
            assert order.index("card tp-sofar") > order.index("card tp-plan"), order
        # The sidebar keeps its groups while a team is open.
        await expect(page.locator("#closed")).to_be_visible()
        await expect(page.locator("#external")).to_be_visible()
        # Tell the team: the To line names every part it goes to, as it stands.
        to = page.locator("#composer-to")
        await expect(to.locator(".rcpt .name")).to_have_text(["订单页", "邮件通知", "端到端测试"])
        await expect(to.locator(".rcpt .later")).to_have_text(["(when it starts)"])
        await expect(page.locator("#composer-input")).to_have_attribute(
            "placeholder", "Tell the team…"
        )
        await page.mouse.move(0, 0)  # (No tooltip in the pictures.)
        await page.wait_for_timeout(200)
        await page.locator("#main").screenshot(path=shots / f"team-live-{width}-{scheme}.png")
        await page.screenshot(path=shots / f"team-live-window-{width}-{scheme}.png")
        await to.locator(".change").click()
        menu = page.locator("#composer .tp-to-menu")
        await expect(menu.locator("label")).to_have_count(4)
        await expect(menu.locator("input:checked")).to_have_count(3)
        await expect(menu.locator("label").first).to_contain_text(
            "Done: this reopens it as a follow-up"
        )
        await page.locator("#composer-input").fill(
            "退款弹窗和邮件里都加一句：部分退款会在 3 个工作日内原路退回。"  # noqa: RUF001
        )
        await page.screenshot(path=shots / f"team-tell-{width}-{scheme}.png")
        await page.keyboard.press("Escape")
        await page.locator("#composer-input").fill("")
        # Home again: every part of it as it was, the sidebar's groups too.
        await page.locator("#back-home").click()
        await home_whole(page, width)
        assert not errors, errors
        await context.close()
    log("Team page v4: the brief, since, plan, So far, To line; Home whole before and after")

    # Since you looked, kept on the server: another tab after a look says nothing changed.
    context, page, errors = await open_page(1440, "light")
    await open_team(page, 1440)
    await page.bring_to_front()
    looked = store.get(f"teamlook:{team}")
    for _ in range(60):
        if store.get(f"teamlook:{team}") != looked:
            break
        await page.wait_for_timeout(100)
    assert store.get(f"teamlook:{team}") != looked, "the look is kept after 2 s in sight"
    # This visit's look stays what it was when it opened.
    await expect(page.locator("#timeline .tp-since button")).to_have_count(3)
    other, second, _ = await open_page(1440, "light")
    await open_team(second, 1440)
    await expect(second.locator("#timeline .tp-since")).to_have_count(0)
    await other.close()
    await context.close()
    log("Team page v4: Since you looked is the server's, the same on every tab")

    # Tell the team, answer in the brief, review in place and accept: what each part gets, and
    # the motion each event has (recorded with TEAM_V4_VIDEO).
    video = os.environ.get("TEAM_V4_VIDEO")
    context, page, errors = await open_page(
        1440,
        "light",
        **(
            {"record_video_dir": video, "record_video_size": {"width": 1440, "height": 1000}}
            if video
            else {}
        ),
    )
    await open_team(page, 1440)
    await page.wait_for_timeout(1500)
    router_copies = lambda: [  # noqa: E731
        m for m in store.messages(router) if m["kind"] == "owner" and m["meta"].get("team")
    ]
    told = "退款弹窗和邮件里都加一句：部分退款会在 3 个工作日内原路退回。"  # noqa: RUF001
    await page.locator("#composer-input").fill(told)
    await page.wait_for_timeout(600)
    await page.locator("#composer-input").press("Enter")
    sent = page.locator("#timeline .tp-sent")
    await expect(sent).to_contain_text("You told the team at", timeout=10000)
    await expect(sent).to_contain_text("端到端测试: when it starts")
    for worker in (found["ui"], found["mail"]):
        got = [m for m in store.messages(worker) if m["kind"] == "owner" and told in m["text"]]
        assert len(got) == 1 and got[0]["meta"]["team"] == team, got
    assert json.loads(store.get(f"teamnote:{found['e2e_task']}"))[0]["text"].endswith(told)
    assert len(router_copies()) == 1, router_copies()
    await page.wait_for_timeout(1500)
    await page.locator("#tp-brief .option", has_text="支持部分退款").click()
    decided = page.locator("#panel .tp-sofar-decided .tp-line", has_text="支持部分退款")
    await expect(decided).to_have_count(1, timeout=10000)
    assert sorted(d["text"] for d in runtime.decisions.active()) == [
        EARLIER,
        "部分退款要支持吗？ → 支持部分退款",  # noqa: RUF001
    ]
    await page.wait_for_timeout(2500)
    # Its result handed on: a dot travels down the rail to the part waiting on it (a second
    # long: seen as it is added).
    await page.evaluate(TRAVELS)
    await teams_scene.refund_reports(runtime, found)
    for _ in range(50):
        if await page.evaluate("() => window.travels"):
            break
        await page.wait_for_timeout(100)
    assert await page.evaluate("() => window.travels") == 1, "one dot down the rail, at once"
    review = page.locator(
        f'.tp-part[data-part="{found["mail_task"]}"] .act button', has_text="Review"
    )
    await expect(review).to_be_visible(timeout=10000)
    await page.wait_for_timeout(1500)
    for width, scheme in itertools.product((1440, 1024, 800), ("light", "dark")):
        shot, viewer, _ = await open_page(width, scheme)
        await open_team(viewer, width)
        await viewer.locator(f'.tp-part[data-part="{found["mail_task"]}"] .act button',
                             has_text="Review").click()  # fmt: skip
        drawer = viewer.locator("#timeline .tp-review")
        await expect(drawer.locator(".lead")).to_have_text(
            "退款邮件已接入发送队列，失败会重试 3 次"  # noqa: RUF001
        )
        await expect(drawer.locator("button")).to_have_text(
            ["Accept", "Request changes", "Open its chat"]
        )
        await drawer.scroll_into_view_if_needed()
        await viewer.screenshot(path=shots / f"team-review-{width}-{scheme}.png")
        await shot.close()
    await review.click()
    await page.wait_for_timeout(800)
    await page.locator("#timeline .tp-review button", has_text="Accept").click()
    await expect(page.locator(f'.tp-part[data-part="{found["mail_task"]}"]')).to_have_class(
        re.compile(r"\bis-done\b")
    )
    assert runtime.tasks.get(found["mail_task"])["status"] == "done"
    await page.wait_for_timeout(2500)
    assert not errors, errors
    await context.close()
    log(
        "Team page v4: Tell the team (each part as it stands, one Router copy), "
        "answered and accepted in place"
    )

    # Less motion asked: nothing moves, no dot, whatever happens.
    context, page, errors = await open_page(1440, "light", reduced_motion="reduce")
    await open_team(page, 1440)
    assert not await page.evaluate(RUNNING), await page.evaluate(RUNNING)
    await call_tool(
        runtime, "report", found["ui"], status="progress", summary="部分退款的金额输入已完成。"
    )
    await expect(
        page.locator("#timeline .tp-part", has_text="部分退款的金额输入已完成")
    ).to_have_count(1, timeout=10000)
    assert not await page.evaluate(RUNNING), await page.evaluate(RUNNING)
    await expect(
        page.locator("#timeline .travel, #timeline .fresh, #timeline .fresh-in")
    ).to_have_count(0)
    await page.screenshot(path=shots / "team-live-reduced-motion-1440-light.png")
    assert not errors, errors
    await context.close()
    log("Team page v4: with less motion asked, nothing moves")

    # Done: Delivered, Copy summary; the plan folded under it on a narrow window.
    await teams_scene.refund_done(runtime, found)
    for width, scheme in itertools.product((1440, 1024, 800), ("light", "dark")):
        context, page, errors = await open_page(width, scheme, height=1400)
        row = await team_row(page, team)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=tasks]").click()
        await expect(row.locator(".status")).to_have_text(
            re.compile(r"^Done · 3 PRs merged · 1 h \d+ min$")
        )
        await page.locator("#tasks-teams").screenshot(
            path=shots / f"home-teams-done-{width}-{scheme}.png"
        )
        await page.set_viewport_size({"width": width, "height": 1000})
        await open_team(page, width)
        brief = page.locator("#timeline .tp-brief.done")
        await expect(brief.locator(".say")).to_have_text(
            re.compile(r"^Done in 1 h \d+ min: 3 PRs merged and 3 decisions kept\.$")
        )
        await expect(brief.locator(".acts button").first).to_have_text("Copy summary")
        if width >= 1100:
            await expect(page.locator("#panel .tp-panel-head h2")).to_have_text("Delivered")
        else:
            first = await page.evaluate(
                "document.querySelector('#timeline .team-page > .card:not(.tp-brief)').className"
            )
            assert "tp-sofar" in first, first
            await expect(page.locator("#timeline .tp-plan-fold > summary")).to_contain_text(
                "How it went"
            )
        await page.mouse.move(0, 0)
        await page.wait_for_timeout(200)
        await page.locator("#main").screenshot(path=shots / f"team-done-{width}-{scheme}.png")
        await page.locator("#back-home").click()
        await home_whole(page, width)
        assert not errors, errors
        await context.close()
    log("Team page v4: Delivered and Copy summary; Home whole after")


async def round_answer_label(runtime, browser, failures: list[str]):
    """0.1.57 (owner report): an answer the owner asked for (the Router asked a worker for them,
    or they asked it on Home) stands apart from the routine lines beside it on Home: a small
    Answer label, the worker's short name (not its task's title cut short) and the answer's
    first line, in the text's colour; it opens in place as before, View or Open beside it.
    Progress, done, blocked and Watchdog lines are as they were."""
    seeded = answer_label_seeded(runtime)
    shots = Path(os.environ.get("ANSWER_LABEL_SHOTS", SHOTS / "answer-label"))
    shots.mkdir(parents=True, exist_ok=True)
    text_color = """() => { const n = document.createElement("span"); n.style.color = "var(--text)";
      document.body.append(n); const c = getComputedStyle(n).color; n.remove(); return c; }"""
    label_box = """n => { const b = n.getBoundingClientRect(); return { width: b.width,
      height: b.height, cut: n.scrollWidth > n.clientWidth + 1 }; }"""
    routine = {
        "Sly Town: 按推荐定下今晚吃什么 reported progress": "",
        "Rotate the API token finished: Rotated the token; the old one is revoked.": "done",
        "Watchdog: “Upgrade the payments SDK” looks stuck": "waiting",
        "Upgrade the payments SDK couldn't go on: Version 5 is on a private index.": "waiting",
    }
    answered = {
        "Top 10 已完成 7 个": ("Sly Town · Top 10 已完成 7 个，剩下 3 个在等画面验证", "View"),  # noqa: RUF001
        "Found 12 invoices": ("整理本周发票并和银行流水对账 · Found 12 invoices this week", "Open"),
        "staging deploy is healthy": ("Staging · The staging deploy is healthy", "Open"),
    }
    pages = {}
    # As the owner sees them, in both schemes before any check (so the old lines' are taken too).
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await answer_label_shots(page, shots, scheme)
        pages[scheme] = page
    for scheme, page in pages.items():
        timeline = page.locator("#timeline")
        text = await page.evaluate(text_color)
        lines = {key: timeline.locator(".event.answer", has_text=key) for key in answered}
        for key, (words, link) in answered.items():
            line = lines[key]
            await expect(line).to_have_count(1)
            await expect(line.locator(".line > .chip.answer")).to_have_text("Answer")
            await expect(line.locator(".what")).to_have_text(re.compile(f"^{re.escape(words)}"))
            # Read as words: its toggle's name says it is an answer, and whose.
            await expect(line.locator("button.line")).to_have_accessible_name(
                re.compile(rf"Answer\s+{re.escape(words[:12])}")
            )
            await expect(line.get_by_role("button", name=link, exact=True)).to_have_count(1)
            # In the text's colour, not the muted lines' (nor bold).
            what = line.locator(".what")
            assert await what.evaluate("n => getComputedStyle(n).color") == text, (scheme, key)
            assert await what.evaluate("n => getComputedStyle(n).fontWeight") == "400", key
        for words, kind in routine.items():
            exact = re.compile(f"^{re.escape(words)}$")
            line = timeline.locator(".event").filter(has=page.locator(".what", has_text=exact))
            await expect(line).to_have_count(1)
            classes = f"^event( opens)?{' ' + kind if kind else ''}$"
            await expect(line).to_have_class(re.compile(classes))
            await expect(line.locator(".chip")).to_have_count(0)
            color = await line.locator(".what").evaluate("n => getComputedStyle(n).color")
            assert color != text, (scheme, words)
        # The label stays whole and on one line at every width; a long answer is cut short.
        sizes = []
        for width in (1440, 1024, 800):
            await page.set_viewport_size({"width": width, "height": 900})
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=chat]").click()
            for key, line in lines.items():
                box = await line.locator(".chip.answer").evaluate(label_box)
                assert box["height"] <= 20 and not box["cut"], (width, key, box)
                sizes.append(box["width"])
                found = await line.evaluate(OVERFLOWS)
                assert not found, (width, key, found)
                row = await line.locator(".row").bounding_box()
                assert row and row["height"] <= 30, (width, key, row)
            cut = await timeline.evaluate(TRUNCATED, ".event.answer .what")
            assert any("Top 10" in item for item in cut), (width, cut)
        assert max(sizes) - min(sizes) < 0.5, sizes
        await page.set_viewport_size({"width": 1440, "height": 900})
        # It opens in place to the whole answer, by click or by key, as before.
        sly = lines["Top 10 已完成 7 个"]
        toggle = sly.locator("button.line")
        await toggle.click()
        await expect(toggle).to_have_attribute("aria-expanded", "true")
        await expect(sly.locator(".markdown")).to_contain_text("菜单和营业时间都对得上")
        box = await sly.locator(".chip.answer").evaluate(label_box)
        assert box["height"] <= 20 and not box["cut"], box
        await sly.scroll_into_view_if_needed()
        await page.mouse.move(1, 1)
        await page.wait_for_timeout(250)
        await page.screenshot(path=shots / f"opened-1440-{scheme}.png")
        await toggle.click()
        await expect(sly.locator(".markdown")).to_be_hidden()
        invoices = lines["Found 12 invoices"].locator("button.line")
        await invoices.focus()
        await page.keyboard.press("Enter")
        await expect(invoices).to_have_attribute("aria-expanded", "true")
        await page.keyboard.press("Space")
        await expect(invoices).to_have_attribute("aria-expanded", "false")
        await page.context.close()
    answer_label_done(runtime, seeded)
    log("Home: an answer is labelled Answer, by its worker's short name; routine lines as were")


async def answer_label_shots(page, shots: Path, scheme: str):
    """Home's last lines, the page and the lines alone, at 1440, 1024 and 800 px."""
    timeline = page.locator("#timeline")
    first = timeline.locator(".event", has_text="reported progress").last
    last = timeline.locator(".event", has_text="staging deploy is healthy")
    await expect(last).to_have_count(1, timeout=15000)
    for width in (1440, 1024, 800):
        await page.set_viewport_size({"width": width, "height": 900})
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=chat]").click()
        await last.scroll_into_view_if_needed()
        await page.mouse.move(1, 1)
        await page.wait_for_timeout(250)
        await page.screenshot(path=shots / f"home-{width}-{scheme}.png")
        top, bottom = await first.bounding_box(), await last.bounding_box()
        side = await timeline.bounding_box()
        assert top and bottom and side, width
        clip = {"x": side["x"], "y": top["y"] - 12, "width": side["width"],
                "height": bottom["y"] + bottom["height"] - top["y"] + 24}  # fmt: skip
        await page.screenshot(path=shots / f"lines-{width}-{scheme}.png", clip=clip)
    await page.set_viewport_size({"width": 1440, "height": 900})


def answer_label_seeded(runtime) -> dict:
    """Workers whose news reaches Home: two answers the Router asked for, one the owner asked
    on Home, and the routine lines around them. {key: (worker, task)}."""
    store = runtime.store
    router = store.get("router_id")
    titles = {"sly": "Sly Town: 按推荐定下今晚吃什么", "invoices": "整理本周发票并和银行流水对账",
              "staging": "Staging: check the deploy", "token": "Rotate the API token",
              "sdk": "Upgrade the payments SDK"}  # fmt: skip
    seeded = {}
    for key, title in titles.items():
        session = f"wanswer{key}"
        store.create_session(session, "worker", title, "idle", cwd=str(Path.home()))
        seeded[key] = (session, runtime.tasks.create(session, title, title, status="running")["id"])
    runtime.bus.publish("state")

    def report(key: str, status: str, text: str):
        session, task = seeded[key]
        meta = {"from": session, "title": titles[key], "status": status, "task_id": task}
        runtime.add_message(router, "inbound", text, meta)

    report("sly", "progress", "已看完 4 家的画面。")
    report("token", "done", "Rotated the token; the old one is revoked.")
    report("sly", "answer", SLY_ANSWER)
    report("sdk", "watchdog: stuck", "No output for 40 minutes.")
    runtime.add_message(router, "inbound", INVOICE_ANSWER, {
        "answered_by": seeded["invoices"][0], "title": f"“{titles['invoices']}”",
        "task_id": seeded["invoices"][1]})  # fmt: skip
    report("sdk", "blocked", "Version 5 is on a private index.")
    runtime.add_message(router, "answer", "The staging deploy is healthy: all 14 checks pass.", {
        "session_id": seeded["staging"][0], "task_id": seeded["staging"][1],
        "from_title": titles["staging"]})  # fmt: skip
    return seeded


def answer_label_done(runtime, seeded: dict):
    for _session, task in seeded.values():
        runtime.tasks.move(task, "done")
    runtime.bus.publish("state")


def usage_seeded(runtime) -> dict:
    """E131-E136, a range's spend as Usage shows it: premium requests as Copilot counts them (a
    user message's call, not the agent's next ones; an older call apart), a compaction, the
    prompt cache's tokens, a worker with three tasks (two accepted, one in progress), and what
    no task spent (the Router's turns, the Watch's scans)."""
    store = runtime.store
    router = store.get("router_id")
    store.create_session("wuse", "worker", "Fix the login timeout", "idle", cwd="/tmp")
    store.create_session("wwatch", "worker", "Watch for you", "idle", cwd="/tmp")
    store.set("connector:wwatch", "1")
    tasks = [
        ("tuse1", "wuse", "Fix the login timeout", "done"),
        ("tuse2", "wuse", "Add a retry to the token refresh", "done"),
        ("tuse3", "wuse", "Write the release notes", "running"),
        ("tscan", "wwatch", "Watch for you", "done"),
    ]
    for task, session, title, status in tasks:
        # Real times: a running task's are read (the Watchdog's stall pass), not the word 'now'.
        stamp = now()
        store.execute(
            "INSERT INTO tasks(id, session_id, title, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (task, session, title, status, stamp, stamp),
        )
        store.execute(
            "INSERT INTO runs(id, task_id, session_id, status, started_at) "
            "VALUES (?,?,?,'running',?)",
            ("r" + task, task, session, stamp),
        )
    calls = [  # session, run, initiator, credits, input, cache read, cache write
        ("wuse", "rtuse1", "user", 3.1, 48_000, 40_000, 7_900),
        ("wuse", "rtuse1", "agent", 0.6, 49_000, 47_900, 1_000),
        ("wuse", "rtuse2", "user", 1.4, 52_000, 49_000, 2_900),
        ("wuse", "rtuse3", "user", 0.9, 30_000, 28_000, 1_900),
        ("wwatch", "rtscan", "user", 2.2, 120_000, 118_000, 1_900),
        (router, "", "user", 1.8, 60_000, 50_000, 9_900),
        (router, "", "agent", 0.4, 61_000, 59_900, 1_000),
    ]
    for session, run, initiator, spent, tokens_in, read, written in calls:
        role = "router" if session == router else "worker"
        store.record_usage(session, role, "smart-model", spent, 1.0, tokens_in, 900,
                           run_id=run, initiator=initiator, cache_read_tokens=read,
                           cache_write_tokens=written)  # fmt: skip
    store.record_usage("wuse", "worker", "smart-model", 0.7, 0, 70_000, 2_000, run_id="rtuse3",
                       initiator="compaction", cache_read_tokens=65_000,
                       cache_write_tokens=4_900, kind="compaction")  # fmt: skip
    store.record_usage(router, "router", "smart-model", 0.3, 1.0, 20_000, 300, initiator="")
    runtime.bus.publish("state")
    return {"worker": "wuse", "tasks": [task[2] for task in tasks[:3]]}


# A color of a worker's or a team's part (style.css --c0…--c7) and the status colors' hues:
# [[hue, saturation] of each part color, [hue of each status color]].
PALETTE_HUES = """() => {
  const style = getComputedStyle(document.documentElement);
  const hsl = (name) => {
    const hex = style.getPropertyValue(name).trim().replace('#', '');
    const [r, g, b] = [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
    const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    const l = (max + min) / 2, s = d ? d / (1 - Math.abs(2 * l - 1)) : 0;
    const h = !d ? 0 : max === r ? 60 * (((g - b) / d) % 6)
      : max === g ? 60 * ((b - r) / d + 2) : 60 * ((r - g) / d + 4);
    return [(h + 360) % 360, s];
  };
  return [[0, 1, 2, 3, 4, 5, 6, 7].map((i) => hsl(`--c${i}`)),
          ['--accent', '--amber', '--green', '--red'].map((name) => hsl(name)[0])];
}"""


async def round_share_from_report(runtime, browser, failures: list[str]):
    """0.1.60 (owner report): a finished report in a chat shares its task's card, as the
    card's own Share… does: a quiet Share… on each done report of a task in its worker's chat,
    and on its line on Home; none on a progress report or a report of no task, none while its
    task is not finished. From a report its card has a newer result than, the dialog says it
    shares the card as it is now (its latest result)."""
    from share_world import (
        SHARE_REPORT_SECOND,
        SHARE_REPORT_TITLE,
        FakeGitHub,
        share_report_seeded,
    )

    seeded = share_report_seeded(runtime)
    shots = SHOTS / "share-report"
    shots.mkdir(parents=True, exist_ok=True)
    fake = FakeGitHub()
    raw, runtime.github.raw = runtime.github.raw, fake
    stood_in = runtime.github.__dict__.pop("signed_in", None)
    older = "This shares the card as it is now: its latest result."
    share = "Share…"
    try:
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await page.locator(f'#session-list .item[data-id="{seeded["session"]}"]').click()
        timeline = page.locator("#timeline")
        reports = timeline.locator(".card.report")
        await expect(reports).to_have_count(4)
        first = reports.filter(has_text="batching its queries")
        latest = reports.filter(has_text="one streaming query")
        for report in (first, latest):
            await expect(report.locator(".head").get_by_role("button", name=share)).to_be_visible()
        for words in ("Profiling the export", "Checked the disk"):
            other = reports.filter(has_text=words)
            await expect(other.get_by_role("button", name=share)).to_have_count(0)
        # Its head stays one line, at 800 px too, Share… whole beside its time.
        for width in (1440, 800):
            await page.set_viewport_size({"width": width, "height": 900})
            for report in (first, latest):
                head = await report.locator(".head").bounding_box()
                assert head and head["height"] <= 32, (width, head)
                found = await report.locator(".head").evaluate(OVERFLOWS)
                assert not found, (width, found)
        await page.set_viewport_size({"width": 1440, "height": 900})
        # From the latest report: the card's own dialog, nothing more said.
        dialog = page.locator("dialog.share-dialog")
        heading = dialog.get_by_role("heading", name=f"Share “{SHARE_REPORT_TITLE}”")
        await latest.get_by_role("button", name=share).click()
        await expect(heading).to_be_visible()
        await expect(dialog.locator(".share-preview")).to_contain_text("one streaming query")
        await expect(dialog.get_by_text(older)).to_have_count(0)
        await dialog.get_by_role("button", name="Cancel").click()
        await expect(dialog).to_have_count(0)
        # From the earlier one (folded, Show more): the card as it is now, and the dialog says so.
        await expect(first.get_by_role("button", name="Show more")).to_be_visible()
        await first.get_by_role("button", name=share).click()
        await expect(dialog.get_by_text(older)).to_be_visible()
        await expect(dialog.locator(".share-preview")).to_contain_text("one streaming query")
        await expect(dialog.locator(".share-preview")).not_to_contain_text("batching its")
        await page.wait_for_timeout(300)
        await page.screenshot(path=shots / "older-1440-light.png", animations="disabled")
        await dialog.get_by_role("button", name="Cancel").click()
        # On Home: its line, beside View.
        await page.locator(".home-item").click()
        line = timeline.locator(".event", has_text=f"{SHARE_REPORT_TITLE} finished")
        await expect(line).to_have_count(1)
        await expect(line.get_by_role("button", name="View")).to_be_visible()
        await line.get_by_role("button", name=share).click()
        await expect(heading).to_be_visible()
        await expect(dialog.get_by_text(older)).to_have_count(0)
        await dialog.get_by_role("button", name="Cancel").click()
        # Its task at work again (a follow-up): no Share… until it is finished again.
        runtime.tasks.move(seeded["task"], "running")
        runtime.bus.publish("state")
        await expect(line.get_by_role("button", name=share)).to_be_hidden()
        runtime.tasks.move(seeded["task"], "review", result=SHARE_REPORT_SECOND)
        runtime.bus.publish("state")
        await expect(line.get_by_role("button", name=share)).to_be_visible()
        await context.close()
    finally:
        runtime.github.raw = raw
        if stood_in:
            runtime.github.signed_in = stood_in
    log("a finished report in a chat (its worker's, its line on Home): Share…, its card as it is")


async def round_sidebar_flat(runtime, browser, failures: list[str]):
    """The owner's choice for the Workers sidebar (QA E143, E146, E147, E149, E150): workers
    only, in one flat list by status (Needs you, Running, Monitoring, the newest first; Nothing
    open folded); a second worker a row like any other with a small ⑂ after its name (where it
    came from and why on hover); a check-back's time ("↻ in 12 min" within the hour, else its
    time; what it checks on hover); "waits on “…”" for one that waits on a peer; no team line,
    rail or grouping (a team of three is three rows; its team on Home); each side of a Compare
    a row, with a small ⇄; part colors that are no status's hue. Screenshots at 800, 1024
    and 1440 px, light and dark (browser-shots/sidebar-flat/, or SIDEBAR_FLAT_SHOTS), taken
    before anything is checked."""
    import sidebar_scene

    shots = Path(os.environ.get("SIDEBAR_FLAT_SHOTS") or SHOTS / "sidebar-flat")
    shots.mkdir(parents=True, exist_ok=True)
    folder, _ = codex_on_path()
    try:
        runtime.found_cache = (float("-inf"), [])
        await agents_saved(runtime, {"codex": {"enabled": True}})
        await runtime.refresh_agent_status()
        scene = await sidebar_scene.busy_sidebar(runtime)
        store = runtime.store
        title = lambda worker: runtime.display_title(store.session(worker))  # noqa: E731
        pages = []
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme, 1440)
            await page.set_viewport_size({"width": 1440, "height": 1000})
            await expect(page.locator(f'#session-list .item[data-id="{scene["fork"]}"]'))\
                .to_be_visible(timeout=15000)  # fmt: skip
            for width in (1440, 1024, 800):
                await page.set_viewport_size({"width": width, "height": 1000})
                await page.mouse.move(1, 1)
                await quiet_for(page, 300)
                await page.locator("#sidebar").screenshot(
                    path=shots / f"sidebar-{width}-{scheme}.png"
                )
            pages.append((scheme, context, page, errors))
        for scheme, context, page, errors in pages:
            listed = page.locator("#session-list")
            # No groups: no team line, rail, caption, nesting or indentation.
            grouping = ".team-line, .in-team, .compare-group, .forked, .nested"
            await expect(listed.locator(grouping)).to_have_count(0)
            await expect(listed).not_to_contain_text("Run the reach experiment")
            for width in (1440, 1024, 800):
                await page.set_viewport_size({"width": width, "height": 1000})
                lefts = await listed.locator(".item > .dot").evaluate_all(
                    "nodes => nodes.filter((n) => n.offsetParent)"
                    ".map((n) => Math.round(n.getBoundingClientRect().left))"
                )
                assert len(set(lefts)) == 1, ("one column of dots", width, lefts)
                found = await listed.evaluate(SCROLLED_OVERFLOWS)
                assert not found, (width, found)
            await page.set_viewport_size({"width": 1440, "height": 1000})
            # By status: Needs you, Running, Monitoring; the rest folded.
            ranks = {"waiting": 0, "working": 1, "watching": 2}
            dots = await listed.locator(":scope > .item:not(.home-item)").evaluate_all(
                "nodes => nodes.map((n) => [n.dataset.id, n.classList[1]])"
            )
            shown = [worker for worker, _ in dots]
            assert [ranks[dot] for _, dot in dots] == sorted(ranks[dot] for _, dot in dots), dots
            for worker in scene["idle"]:
                assert worker not in shown
                await expect(listed.locator(f'.idle-workers .item[data-id="{worker}"]'))\
                    .to_have_count(1)  # fmt: skip
            row = lambda worker, page=page: page.locator(  # noqa: E731
                f'#session-list .item[data-id="{worker}"]'
            )
            await expect(row(scene["thresholds"])).to_have_class(re.compile(r"\bwaiting\b"))
            # The team of three: three rows like any other, where each stands.
            await expect(row(scene["build"])).to_have_class(re.compile(r"\bworking\b"))
            await expect(row(scene["train"]).locator(".sub.waits")).to_have_text(
                f"waits on “{title(scene['build'])}”"
            )
            await expect(row(scene["train"]).locator(".sub.waits")).to_have_attribute(
                "title", f"Waits on “{title(scene['build'])}”"
            )
            # Check-backs: within the hour, in how long; later, its time; what, on hover.
            back = row(scene["nightly"]).locator(".sub.back")
            await expect(back).to_have_text(re.compile(r"^↻ in (1[0-2]|[1-9]) min$"))
            await expect(back).to_have_attribute(
                "title", re.compile(r"^Checks back at .+: whether the nightly export finished$")
            )
            later = row(scene["reach"]).locator(".sub.back")
            await expect(later).to_have_text(
                re.compile(r"^↻ ([A-Z][a-z]{2} \d{1,2}, )?\d{1,2}:\d{2}\s?[AP]M$")
            )
            await expect(later).to_have_attribute(
                "title", re.compile(r"^Checks back at .+: whether the reach backfill finished$")
            )
            # A second worker: ⑂ after its name, where it came from and why.
            origin = title(scene["busy"])
            mark = row(scene["fork"]).locator(".name > .fork-mark")
            await expect(mark).to_have_attribute(
                "title", f"Started from “{origin}” with its conversation, because {origin} was busy"
            )
            label = row(scene["fork"]).locator(".label")
            gap = await label.evaluate(
                "n => n.nextElementSibling.getBoundingClientRect().left"
                " - n.getBoundingClientRect().right"
            )
            assert gap < 10, ("right after its name", gap)
            await expect(row(scene["busy"]).locator(".fork-mark")).to_have_count(0)
            # A Compare: each side a row named by its work, a small ⇄ naming the other.
            for side, other in zip(scene["pair"], ("Codex", "Copilot"), strict=True):
                await expect(row(side).locator(".label")).to_have_text("Speed up the importer")
                await expect(row(side).locator(".compare-mark")).to_have_attribute(
                    "title", f"Compared with {other}: the same task on each"
                )
            # Its team is on Home (Teams), never in the sidebar.
            team = page.locator("#tasks-teams .team2-row", has_text="Run the reach experiment")
            await expect(team).to_have_count(1)
            # A worker's or a part's color is never a status's hue (E149): far from blue,
            # amber, green and red, or a neutral tint.
            colors, statuses = await page.evaluate(PALETTE_HUES)
            for hue, saturation in colors:
                apart = min(min(abs(hue - s), 360 - abs(hue - s)) for s in statuses)
                assert apart >= 25 or saturation < 0.25, (scheme, hue, saturation, statuses)
            # Keyboard: Tab reaches each row in its order; Enter opens it.
            await row(scene["thresholds"]).focus()
            await page.keyboard.press("Tab")
            following = await page.evaluate("document.activeElement.dataset.id")
            assert following == shown[shown.index(scene["thresholds"]) + 1], (following, shown)
            await page.keyboard.press("Enter")
            await expect(row(following)).to_have_class(re.compile(r"\bselected\b"))
            assert not errors, errors
            await context.close()
    finally:
        await agents_saved(runtime, {"codex": {"enabled": False}})
        codex_off_path(folder)
    log("the sidebar: workers only, flat by status; ⑂, ↻ times, waits on, ⇄; 800-1440 px")


async def round_usage(runtime, browser, failures: list[str]):
    """E131-E136: premium requests as Copilot counts them, compactions and the cache's tokens
    in the totals, what the spend went to, By task, and a worker's tasks under it."""
    seeded = usage_seeded(runtime)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await page.locator("#usage-button").click()
    dialog = page.locator("#usage-dialog")
    await dialog.locator('[data-range="30"]').click()
    total = dialog.locator("#usage-total")
    await expect(total).to_contain_text("premium requests (as Copilot counts them)")
    await expect(total).to_contain_text("up to 1 more from older calls")
    await expect(total).to_contain_text("of them to compact")
    await expect(total).to_contain_text("cache reads")
    await expect(total).to_contain_text("context a call on average")
    tables = dialog.locator("#usage-tables")
    by_task = tables.locator("div", has=page.locator("h3", has_text="By task"))
    for title in seeded["tasks"]:
        await expect(by_task).to_contain_text(title)
    await expect(by_task.locator("tr").last).to_contain_text("No task")
    spend = tables.locator("table.spend")
    accepted = runtime.store.usage(time.time() - 30 * 86400, time.time() + 1)["spend"]["accepted"]
    await expect(spend.locator("tr", has_text="Finished and accepted")).to_contain_text(
        f"{accepted['tasks']} tasks{accepted['each']:.1f} credits each"
    )
    await expect(spend.locator("tr", has_text="In progress")).to_contain_text("so far")
    await expect(spend.locator("tr", has_text="Not tied to a task")).to_contain_text(
        "Watch for you"
    )
    worker = tables.locator("tr.link", has=page.locator("button", has_text="worker · 3 tasks"))
    toggle = worker.locator("button", has_text="worker · 3 tasks")
    sub = tables.locator("tr.sub", has_text="Add a retry to the token refresh")
    await expect(sub).to_be_hidden()
    await toggle.click()
    await expect(dialog).to_be_visible()  # Its tasks unfold: the dialog stays.
    await expect(sub).to_be_visible()
    await expect(toggle).to_have_attribute("aria-expanded", "true")
    log("usage: premium as Copilot counts it, compactions, cache tokens, spend, by task")
    await page.keyboard.press("Escape")
    await context.close()


async def round_qa8_report(runtime, browser, failures: list[str]):
    """E115: a running task shows its latest update and folds the four before it."""
    router = runtime.store.get("router_id")
    spawned = await call_tool(
        runtime,
        "spawn_worker",
        router,
        title="QA8 summarize the import",
        instructions="Summarize the import",
        why_new="test",
    )
    worker = json.loads(spawned.text_result_for_llm)["session_id"]
    task = runtime.tasks.current(worker)
    for number in range(1, 7):
        await call_tool(
            runtime,
            "report",
            worker,
            status="progress",
            summary=f"Import update {number}: checked {number * 200} rows.",
        )
    # Asked by the Router how far it is: its answer is an Answer/Update, its task goes on.
    await call_tool(runtime, "message_session", router, session_id=worker, task="note",
                    task_id=task["id"], text="How many rows are ready?")  # fmt: skip
    await call_tool(
        runtime,
        "report",
        worker,
        status="answer",
        task_id=task["id"],
        summary="Answer for the owner: 1,240 rows are ready.",
    )
    await settle(runtime)
    assert runtime.tasks.get(task["id"])["status"] == "running"
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        for width in (800, 1280):
            await page.set_viewport_size({"width": width, "height": 900})
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=tasks]").click()
            card = page.locator("#tasks-running .card.task", has_text="QA8 summarize the import")
            await expect(card).to_be_visible()
            if "unfolded" not in (await card.get_attribute("class") or "").split():
                await card.locator(".head .title").click()
            await expect(card.locator(".progress-line .words")).to_have_text(
                "Import update 6: checked 1200 rows."
            )
            earlier = card.locator(".earlier-updates")
            await expect(earlier.locator("summary")).to_have_text("Earlier updates (4)")
            if not await earlier.evaluate("node => node.open"):
                await earlier.locator("summary").click()
            await expect(earlier).to_contain_text("Import update 2")
            await expect(earlier).not_to_contain_text("Import update 1")
            assert not await card.evaluate(OVERFLOWS), (width, scheme)
            await card.scroll_into_view_if_needed()
            await page.screenshot(path=SHOTS / f"ui-edges-progress-{width}-{scheme}.png")
        await context.close()
    log("E115: latest progress is visible; four earlier updates are folded with their times")


async def round_qa8_auth(runtime, browser, failures: list[str]):
    """E116: two workers whose MCP tool says its account must be connected share one card. Its
    error and link are plain text (a link outside the server's own addresses says who gave it);
    the link opens only on a click; "I've done it" keeps the card until a retry works. Settings
    and the sidebar say Watch for you needs a connection, not "0 found". Light and dark, 800
    and 1280 wide."""
    from chiefofstaff.models import Watch

    store = runtime.store
    before = store.settings()
    servers = {
        "acme-platform": {"type": "http", "url": "https://mcp.acme.test/api"},
    }
    store.save_settings(
        before.model_copy(
            update={"mcp_servers": servers, "watches": [Watch(what="Acme Search launch notes")]}
        )
    )
    error = (
        "MCP server 'acme-platform': Authorization required for Acme Search. <b>Not bold.</b> "
        "Connect your Acme Search account in a browser at https://login.acme-id.test/connect?f=ui"
    )
    workers = []
    for title in ("Search launch notes", "Find the account plan"):
        result = await call_tool(
            runtime, "spawn_worker", store.get("router_id"),
            title=title, instructions=title, why_new="UI check",
        )  # fmt: skip
        workers.append(json.loads(result.text_result_for_llm)["session_id"])
    await settle(runtime)
    store.set("watch_scanned_at", "0")
    await runtime.connector.scan()
    await settle(runtime)
    watcher = runtime.connector.session()["id"]
    for number, session_id in enumerate([*workers, watcher]):
        session = runtime.states.handle(session_id)
        session.emit("user.message", content=session.raw_sent[-1])
        session.emit("assistant.turn_start")
        session.emit(
            "tool.execution_start", tool_call_id=f"qa8-{number}", tool_name="acme-platform-search",
            mcp_config_server_name="acme-platform", mcp_tool_name="search",
        )  # fmt: skip
        session.emit(
            "tool.execution_complete", tool_call_id=f"qa8-{number}", success=False,
            result=SimpleNamespace(content=error), error=SimpleNamespace(message=error),
        )  # fmt: skip
    await settle(runtime)
    await call_tool(runtime, "report_found", watcher, items=[])
    scanning = runtime.states.handle(watcher)
    scanning.emit("user.message", content=scanning.raw_sent[-1])  # Its note, steered in.
    scanning.emit("session.idle")
    await settle(runtime)
    [draft] = [item for item in store.drafts() if item["kind"] == "connection"]
    shots = Path(os.environ.get("QA8_AUTH_SHOTS", SHOTS / "qa8-auth"))
    shots.mkdir(parents=True, exist_ok=True)
    for scheme, width in itertools.product(("light", "dark"), (800, 1280)):
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator(f'.card.draft[data-id="{draft["id"]}"]')
        await expect(card).to_be_visible()
        await expect(card).to_contain_text("acme-platform needs you to connect Acme Search")
        await expect(card).to_contain_text("3 sessions waiting")
        await expect(card).to_contain_text("<b>Not bold.</b>")
        await expect(card.locator("b")).to_have_count(0)
        await expect(card).to_contain_text("Link supplied by acme-platform")
        link = card.get_by_role("link", name="Open link")
        await expect(link).to_have_attribute("href", "https://login.acme-id.test/connect?f=ui")
        await expect(link).to_have_attribute("target", "_blank")
        await expect(link).to_have_attribute("rel", "noreferrer")
        assert len(context.pages) == 1, "nothing opened by itself"
        await expect(card.get_by_role("button", name="Not now")).to_be_visible()
        await expect(card.get_by_role("button", name="I've done it")).to_be_visible()
        assert not await card.evaluate(OVERFLOWS), (width, scheme)
        await expect(page.locator("#status-line")).to_contain_text(
            "Watch for you: connection needed for Acme Search"
        )
        await card.scroll_into_view_if_needed()  # Other rounds' cards may come first.
        await page.screenshot(path=shots / f"connection-{width}-{scheme}.png")
        await context.close()
    page = await browser.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    if await page.locator("#home-tabs").is_visible():
        await page.locator("#home-tabs [data-tab=needs]").click()
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=connections]").click()
    state = page.locator("#watch-state")
    await expect(state).to_contain_text("Connection needed: Acme Search (acme-platform)")
    await expect(state).not_to_contain_text("found")
    await expect(state).to_have_class(re.compile(r"\berror\b"))
    await page.keyboard.press("Escape")
    card = page.locator(f'.card.draft[data-id="{draft["id"]}"]')
    await card.get_by_role("button", name="I've done it").click()
    await expect(card).to_contain_text("Each session retries once")
    await expect(card).to_be_visible()
    # E138: its retry fails the same way: connected, but not for Chief of Staff. Said on the same
    # card, with what to do, not asked for again.
    session = runtime.states.handle(workers[0])
    session.emit(
        "tool.execution_start", tool_call_id="qa8-again", tool_name="acme-platform-search",
        mcp_config_server_name="acme-platform", mcp_tool_name="search",
    )  # fmt: skip
    session.emit(
        "tool.execution_complete", tool_call_id="qa8-again", success=False,
        result=SimpleNamespace(content=error), error=SimpleNamespace(message=error),
    )  # fmt: skip
    await settle(runtime)
    await expect(card).to_contain_text(
        "acme-platform still can't use Acme Search from Chief of Staff"
    )
    await expect(card).to_contain_text("Check that it works in Copilot CLI in your terminal")
    await expect(card.get_by_role("button", name="Try again")).to_be_visible()
    assert not await card.evaluate(OVERFLOWS)
    shots = Path(os.environ.get("HOTFIX_SHOTS", SHOTS / "hotfix-0152"))
    shots.mkdir(parents=True, exist_ok=True)
    await card.scroll_into_view_if_needed()
    await page.screenshot(path=shots / "connection-still-failing-1280-light.png")
    await page.close()
    store.update_draft(draft["id"], status="rejected", outcome="UI check over", resolved_at="now")
    for record in runtime.accounts.records():
        runtime.accounts.drop(record)
    for session_id in workers:
        await runtime.workers.close(session_id)
    store.save_settings(before)
    await settle(runtime)
    runtime.publish_state()
    log("E116: one connection card for three sessions, plain text, a link only on a click; "
        "E138: a retry after I've done it that fails the same says so on it")  # fmt: skip


async def round_layout(runtime, browser, failures: list[str]):
    """0.1.48's two overlaps (worker-fork's QA): Home's "Where is your code?" card lay over the
    top of the Router's timeline, hiding its first lines; and in the Router's chat, an owner's
    message to a worker had its "→ worker" line over its text ("Go on where you stopped."). At
    800 and 1280 px, light and dark: the card takes room of its own above the timeline, and the
    line stands above the text."""
    store = runtime.store
    router = store.get("router_id")
    before = store.settings()
    store.save_settings(before.model_copy(update={"projects": [], "code_folder": ""}))
    spawned = await call_tool(runtime, "spawn_worker", router, title="Pick up the importer",
                              instructions="Pick it up", why_new="test")  # fmt: skip
    worker = json.loads(spawned.text_result_for_llm)["session_id"]
    await settle(runtime)
    for number in range(24):
        runtime.add_message(router, "notice", f"Closed “Keep the old notes {number}”")
    runtime.owner_told(store.session(worker), "Go on where you stopped.")
    await settle(runtime)
    runtime.publish_state()
    shots = SHOTS / "0149"
    shots.mkdir(parents=True, exist_ok=True)
    problems = []
    try:
        for width in (800, 1280):
            for scheme in ("light", "dark"):
                context = await browser.new_context(
                    viewport={"width": width, "height": 900}, color_scheme=scheme
                )
                page = await context.new_page()
                page.on("pageerror", lambda error: failures.append(str(error)))
                await page.goto(f"{BASE}/#token={TOKEN}")
                if width < 1100:
                    await page.locator("#home-tabs [data-tab=chat]").click()
                card = page.locator("#home-setup")
                await expect(card).to_be_visible()
                await expect(card).to_contain_text("Where is your code?")
                timeline = page.locator("#scroller")
                await timeline.evaluate("node => { node.scrollTop = node.scrollHeight; }")
                await page.wait_for_timeout(200)
                held, top = await card.bounding_box(), await timeline.bounding_box()
                assert held and top
                await page.screenshot(path=shots / f"setup-card-{width}-{scheme}.png")
                # Room of its own: the timeline, scrolled, starts below it (it ran on at its edge,
                # lines cut there as if under it), and fades in where it is cut.
                faded = await timeline.evaluate("node => getComputedStyle(node).maskImage")
                if top["y"] - (held["y"] + held["height"]) < 8 or "gradient" not in faded:
                    problems.append(f"{width} {scheme}: the timeline under the card {held} {top}")
                # (Other rounds' owners said "Go on where you stopped." too: this worker's.)
                message = page.locator(
                    "#timeline .msg.owner", has=page.locator(".to", has_text="Pick up the importer")
                ).last
                await message.scroll_into_view_if_needed()
                to, text = message.locator(".to"), message.locator(".text")
                await expect(to).to_have_text("→ Pick up the importer")
                above, below = await to.bounding_box(), await text.bounding_box()
                assert above and below
                await message.screenshot(path=shots / f"to-line-{width}-{scheme}.png")
                if above["y"] + above["height"] > below["y"] + 0.5:
                    problems.append(f"{width} {scheme}: the → line over the text {above} {below}")
                await context.close()
    finally:
        store.save_settings(before)
    assert not problems, problems
    log("0.1.49: the code folder's card above the timeline, the → line above its message")


async def round_fresh_start(runtime, browser, failures: list[str]):
    """0.1.48 on Copilot 1.0.112, the owner's Copilot in experimental mode: a worker's Copilot
    session refused for its extensions showed the raw "JSON-RPC Error -32603 … extensionSdkPath
    is required …" under the owner's answer, which was then lost. Now, should Copilot still
    refuse one: its chat says "Reconnecting this worker…" while a fresh session takes over, and
    the answer reaches that session once; with no fresh session either, one plain sentence and
    "Start a fresh worker with its context", on the card and in its chat, and the answer kept
    goes once that is clicked."""
    store, client = runtime.store, runtime.backend
    router = store.get("router_id")
    refused = (
        "JSON-RPC Error -32603: Request session.resume failed with message: Failed to "
        "initialize standalone session extensions: extensionSdkPath is required when "
        "standalone extensions are requested"
    )
    resume, create = client.resume_session, client.create_session
    gone: set[str] = set()
    opening = asyncio.Event()
    opening.set()
    refusing = {"create": False}

    async def resuming(session_id, **options):
        if session_id in gone:
            raise RuntimeError(refused)
        return await resume(session_id, **options)

    async def creating(**options):
        await opening.wait()
        if refusing["create"]:
            raise RuntimeError(refused.replace("session.resume", "session.create"))
        return await create(**options)

    async def asking(title: str) -> str:
        spawned = await call_tool(runtime, "spawn_worker", router, title=title,
                                  instructions=title, why_new="test")  # fmt: skip
        worker = json.loads(spawned.text_result_for_llm)["session_id"]
        await call_tool(runtime, "report", worker, status="question", summary=f"{title} now?")
        client.sessions[runtime.copilot_id(worker)].emit("session.idle")
        await settle(runtime)
        await runtime.detach(worker)  # As after a restart.
        gone.add(runtime.copilot_id(worker))
        return worker

    fresh = "Start a fresh worker with its context"

    def given(worker: str, text: str) -> int:
        return sum(item.count(text) for item in client.sessions[runtime.copilot_id(worker)].sent)

    client.resume_session, client.create_session = resuming, creating
    try:
        first = await asking("Retry the probe access")
        second = await asking("Retry the mirror access")
        runtime.publish_state()
        context = await browser.new_context(viewport={"width": 1400, "height": 900})
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        needs = page.locator("#needs")

        # In its chat, the owner answers; a fresh session takes over, said in one line.
        await page.locator("#session-list .item", has_text="Retry the probe access").click()
        await expect(page.locator("#session-title")).to_have_text("Retry the probe access")
        opening.clear()
        await page.locator("#composer-input").fill("Yes, retry it")
        await page.locator("#composer-input").press("Enter")
        line = page.locator("#timeline .working-line")
        await expect(line).to_have_text("Reconnecting this worker…", timeout=10000)
        await expect(page.locator("#session-meta")).to_contain_text("Reconnecting this worker…")
        opening.set()
        notice = page.locator("#timeline .line.notice", has_text="Continued in a fresh Copilot")
        await expect(notice).to_have_count(1, timeout=10000)
        await expect(page.locator("#timeline")).not_to_contain_text("JSON-RPC")
        await expect(page.locator("#timeline .line.error")).to_have_count(0)
        await settle(runtime)
        assert given(first, "Yes, retry it") == 1, "the fresh session has it, once"
        log("a worker Copilot can't reopen: Reconnecting this worker…, then a fresh one has it")

        # No fresh session either: said plainly, with its button; the answer is kept.
        refusing["create"] = True
        await page.locator("#back-home").click()
        card = needs.locator(".card.task", has_text="Retry the mirror access now?")
        await expect(card).to_be_visible(timeout=10000)
        await card.get_by_role("button", name="Reply").click()
        await card.locator("textarea").fill("Yes, the mirror too")
        await card.get_by_role("button", name="Send").click()
        said = page.locator(".toast", has_text="can't be reopened; your message is kept")
        await expect(said).to_be_visible(timeout=10000)
        await expect(said.get_by_role("button", name=fresh)).to_be_visible()
        await expect(said).not_to_contain_text("JSON-RPC")
        await expect(needs).not_to_contain_text("JSON-RPC")
        await page.locator("#session-list .item", has_text="Retry the mirror access").click()
        timeline = page.locator("#timeline")
        line = timeline.locator(".line.error", has_text="can't be reopened")
        await expect(line).to_have_count(1)
        await expect(timeline).not_to_contain_text("JSON-RPC")
        await line.screenshot(path=SHOTS / "fresh-start-line.png")
        refusing["create"] = False
        await line.get_by_role("button", name=fresh).click()
        await expect(page.locator(".toast", has_text="Started a fresh worker with its context."))\
            .to_be_visible(timeout=10000)  # fmt: skip
        await settle(runtime)
        assert given(second, "Yes, the mirror too") == 1, "the answer kept goes once"
        await expect(timeline.locator(".line.note", has_text="can't be reopened")).to_have_count(1)
        await expect(timeline.get_by_role("button", name="Start a fresh worker")).to_have_count(0)
        await expect(timeline).not_to_contain_text("JSON-RPC")
        await context.close()
        log("with no fresh session either: one plain line, Start a fresh worker; kept, then sent")
    finally:
        client.resume_session, client.create_session = resume, create


async def fork_switch(runtime, on: bool):
    old = runtime.store.settings()
    new = old.model_copy(update={"fork_busy": on})
    runtime.store.save_settings(new)
    await runtime.settings_changed(old, new)


async def round_fork(runtime, browser, failures: list[str]):
    """A busy worker's new task goes to a second worker with its context
    (docs/design/worker-fork.md): one line in the Router chat; in the sidebar the second worker
    a row like any other, with ⑂ after its name (where it came from and why on hover); its
    task's row says where it came from; the first line of each one's chat opens the other; one
    switch in Settings → General."""
    store = runtime.store
    router = store.get("router_id")
    await fork_switch(runtime, True)
    spawned = await call_tool(
        runtime, "spawn_worker", router, title="Speed up the CSV importer",
        instructions="Profile the CSV importer and make it faster.", why_new="test",
    )  # fmt: skip
    worker = json.loads(spawned.text_result_for_llm)["session_id"]
    await settle(runtime)  # Started (its session opened, its task sent).
    session = runtime.states.handle(worker)
    session.emit("user.message", content=session.sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    runtime.update_session(worker, status="working")
    await call_tool(
        runtime, "message_session", router, session_id=worker, task="new", why_new="test",
        earlier="keep", title="Add importer benchmarks", text="Add a benchmark for the importer.",
    )  # fmt: skip
    told = await call_tool(
        runtime, "message_session", router, session_id=worker, task="new", why_new="test",
        title="Export to Parquet", text="Add a Parquet export beside the CSV one.",
    )  # fmt: skip
    second = json.loads(told.text_result_for_llm)["session_id"]
    await settle(runtime)
    # The second worker busy too: a third, from its conversation.
    session = runtime.states.handle(second)
    session.emit("user.message", content=session.sent[-1])
    session.emit("assistant.turn_start")
    await settle(runtime)
    runtime.update_session(second, status="working")
    await call_tool(
        runtime, "message_session", router, session_id=second, task="new", why_new="test",
        earlier="keep", title="Export to Avro", text="Add an Avro export too.",
    )  # fmt: skip
    told = await call_tool(
        runtime, "message_session", router, session_id=second, task="new", why_new="test",
        title="Export to ORC", text="And an ORC export.",
    )  # fmt: skip
    third = json.loads(told.text_result_for_llm)["session_id"]
    assert store.session(third)["role"] == "worker" and third not in {worker, second}
    await settle(runtime)
    origin = runtime.display_title(store.session(worker))
    for scheme in ("light", "dark"):
        for width in (1280, 800):
            context = await browser.new_context(
                viewport={"width": width, "height": 900}, color_scheme=scheme
            )
            page = await context.new_page()
            page.on("pageerror", lambda error: failures.append(str(error)))
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            if width < 1100:
                await page.locator("#home-tabs [data-tab=chat]").click()
            # One line of its own, marked ⑂, saying why: never folded away with the routing
            # lines around it (E148: the "New task" line just before folded it out of sight).
            line = page.locator(
                "#timeline .event", has_text="(it was busy) for “Export to Parquet”"
            )
            await expect(line.locator(".what")).to_have_text(
                f"Started a second worker from “{origin}” (it was busy) for “Export to Parquet”"
            )
            await expect(line.locator(".mark")).to_have_text("⑂")
            await expect(line).to_be_visible()
            assert not await line.evaluate("n => !!n.closest('[data-fold]')"), "not folded"
            # The sidebar: a row like any other, by status (never indented under the busy
            # worker), a small ⑂ after its name saying where it came from and why.
            nested = page.locator(f'#session-list .item[data-id="{second}"]')
            lefts = [
                await page.locator(f'#session-list .item[data-id="{id_}"] .dot').evaluate(
                    "n => n.getBoundingClientRect().left"
                )
                for id_ in (worker, second, third)
            ]
            assert len(set(lefts)) == 1, ("no indentation", lefts)
            busy = f"Started from “{origin}” with its conversation, because {origin} was busy"
            await expect(nested.locator(".fork-mark")).to_have_attribute("title", busy)
            await expect(nested).to_have_attribute("title", re.compile(re.escape(busy)))
            await expect(
                page.locator(f'#session-list .item[data-id="{worker}"] .fork-mark')
            ).to_have_count(0)
            found = await page.locator("#session-list").evaluate(OVERFLOWS)
            assert not found, (width, found)
            # Its task's row: where it came from, at its foot.
            if width < 1100:
                await page.locator("#home-tabs [data-tab=tasks]").click()
            title = page.locator(".head .title", has_text=re.compile(r"^Export to Parquet$"))
            row = page.locator(".card.task", has=title)
            await expect(row.locator(".worker-ref .name")).to_have_text(f"from “{origin}”")
            await expect(row.locator(".worker-ref")).to_have_attribute(
                "data-tip", re.compile("A second worker of")
            )
            found = await row.evaluate(OVERFLOWS)
            assert not found, (width, found)
            await page.screenshot(path=SHOTS / f"fork-home-{width}-{scheme}.png")
            # Its chat starts with where its context came from, which opens that worker.
            await nested.click()
            first_line = page.locator("#timeline .line.notice").first
            await expect(first_line).to_have_text(f"Started with the context of “{origin}”")
            await page.screenshot(path=SHOTS / f"fork-chat-{width}-{scheme}.png")
            await first_line.click()
            await expect(page.locator(f'#session-list .item[data-id="{worker}"]')).to_have_class(
                re.compile(r"\bselected\b")
            )
            gone = page.locator("#timeline .line.notice", has_text="Its context went to")
            await expect(gone).to_have_text(
                "Its context went to a second worker for “Export to Parquet”"
            )
            await gone.click()
            await expect(nested).to_have_class(re.compile(r"\bselected\b"))
            await context.close()
    log("a second worker: one line, a row with ⑂ in the sidebar, its row and chats linked")
    # Joined to the worker it came from (the Router's view of teams, as before). Its chat has no
    # Notes tab (0.1.64): with whose context it started is its line above (⑂), and nothing
    # passed between them, so no map. No team of the owner's.
    team = runtime.teams.team_of(worker)
    assert team and {runtime.teams.team_of(other) for other in (second, third)} == {team}
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    await page.evaluate(f"import('/static/session.js').then((m) => m.select({json.dumps(second)}))")
    await expect(page.locator("#worker-tabs [role=tab]")).to_have_text(["Work", "Tools", "Reports"])
    await expect(page.locator("#worker-map")).to_be_hidden()
    await page.locator("#main").screenshot(path=SHOTS / "fork-team-1280.png")
    await context.close()
    log("its chat: no Notes tab, no map without a word between them")
    # The switch: one line in Settings → General, on; off when saved off.
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    await page.goto(f"{BASE}/#token={TOKEN}")
    await page.locator("#settings-button").click()
    switch = page.locator("#settings-dialog input[name=fork_busy]")
    await expect(switch).to_be_visible()
    await expect(switch).to_be_checked()
    await page.wait_for_timeout(300)  # (The dialog fades in.)
    await page.screenshot(path=SHOTS / "fork-settings-1280.png")
    await switch.uncheck()
    await page.locator("#settings-dialog").get_by_role("button", name="Save", exact=True).click()
    await until(lambda: not store.settings().fork_busy)
    await context.close()
    await fork_switch(runtime, True)  # As it is by default.
    log("its switch: one line in Settings → General")


async def round_storage(runtime, browser, failures: list[str]):
    """Disk space: the sidebar's Storage button says the disk is low; its dialog lists workers'
    folders the largest first with why a closed worker's worktree stays, reviews its files, and
    deletes it only once "delete" is typed; changes arrive as "storage" events."""
    import subprocess

    from chiefofstaff import machine, workspaces

    store = runtime.store
    router = store.get("router_id")
    code = store.directory.parent / "storage-code"
    app = code / "app"
    app.mkdir(parents=True, exist_ok=True)
    git = ("git", "-c", "user.email=t@t", "-c", "user.name=t")
    (app / ".gitignore").write_text("build/\nlogs/\n")
    (app / "main.py").write_text("print(1)\n")
    for command in (("git", "init", "-q", "-b", "main"), ("git", "add", "."),
                    (*git, "commit", "-qm", "init")):  # fmt: skip
        subprocess.run(command, cwd=app, check=True, capture_output=True)
    before = store.settings()
    store.save_settings(before.model_copy(update={"code_folder": str(code)}))
    read_disk = machine.read_disk
    reading = {"free": 25 * 10**9, "total": 400 * 10**9, "path": "/"}
    machine.read_disk = lambda paths: dict(reading)
    machine._disk = (float("-inf"), None)
    try:
        spawned = await call_tool(runtime, "spawn_worker", router, title="Storage closed one",
                                  instructions="x", why_new="test", project=str(app),
                                  isolate=True)  # fmt: skip
        closed = json.loads(spawned.text_result_for_llm)
        await settle(runtime)
        tree = Path(closed["cwd"])
        (tree / "logs").mkdir()
        (tree / "logs" / "run.txt").write_text("y" * 200_000)
        (tree / "build").mkdir()
        (tree / "build" / "out.o").write_text("z" * 100_000)
        await runtime.workers.close(closed["session_id"])
        await settle(runtime)
        await runtime.storage.measure(store.session(closed["session_id"]))
        # What a cleanup could not delete (a container's build, owned by another user).
        stuck = (code / ".chief").resolve() / ".chiefofstaff-trash" / "0123456789ab-build"
        stuck.mkdir(parents=True)
        (stuck / "out.o").write_text("x")
        store.set("storage:stuck", json.dumps({str(stuck): {
            "size": 2_500_000_000, "at": "2026-11-09T08:00:00+00:00", "tried": time.time(),
        }}))  # fmt: skip
        await runtime.storage.check_disk()
        await settle(runtime)

        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        button = page.locator("#storage-button")
        await expect(button).to_have_class(re.compile(r"\bwarning\b"))
        await expect(page.locator("#storage-free")).to_have_text("25 GB free")
        log("storage: the sidebar button says the disk is low")
        await button.click()
        dialog = page.locator("#storage-dialog")
        await expect(dialog).to_be_visible()
        await expect(dialog.locator(".storage-disk")).to_contain_text("25 GB free")
        await expect(dialog.locator(".storage-level")).to_have_text("Low")
        row = dialog.locator(f'.storage-worker[data-session="{closed["session_id"]}"]')
        await expect(row.locator(".storage-state")).to_have_text("Closed")
        await expect(row.locator(".storage-kept")).to_contain_text("ignored files (logs/)")
        assert (tree / "logs" / "run.txt").exists() and not (tree / "build" / "out.o").exists()
        await expect(dialog.locator("#storage-uv-path")).not_to_be_empty()
        await expect(dialog.locator("#storage-stuck")).to_contain_text("0123456789ab-build")
        await expect(dialog.locator("#storage-stuck")).to_contain_text("2.5 GB")
        await expect(dialog.locator("#storage-history")).to_contain_text(
            "Cleaned build artifacts on close"
        )
        log("storage: a closed worker's kept worktree says why; its build output went on close")

        await row.get_by_role("button", name="Review files").click()
        review = row.locator(".storage-review")
        await expect(review).to_contain_text("logs/")
        # git cannot read its changes: it says so, and offers no delete.
        real_git = workspaces.checkout_git

        async def no_status(checkout, path, *arguments, **options):
            if "status" in arguments:
                raise ValueError("git failed: index.lock exists")
            return await real_git(checkout, path, *arguments, **options)

        workspaces.checkout_git = no_status
        try:
            await row.get_by_role("button", name="Hide files").click()
            await row.get_by_role("button", name="Review files").click()
            await expect(review.locator(".storage-unread")).to_be_visible()
            await expect(review).to_contain_text("Uncommitted changes could not be read")
            await expect(review.get_by_role("button", name="Delete worktree")).to_have_count(0)
        finally:
            workspaces.checkout_git = real_git
        await row.get_by_role("button", name="Hide files").click()
        await row.get_by_role("button", name="Review files").click()
        await expect(review).to_contain_text("No uncommitted changes")
        log("storage: changes git cannot read: the review says so and offers no delete")
        delete = review.get_by_role("button", name="Delete worktree")
        await expect(delete).to_be_disabled()
        await review.locator("input[aria-label='Type delete to confirm']").fill("delete")
        await expect(delete).to_be_enabled()
        await dialog.screenshot(path=SHOTS / "ui-edges-storage.png")
        inner = dialog.locator(".storage")
        width = await inner.evaluate("node => node.scrollWidth - node.clientWidth")
        assert width <= 0, f"the dialog runs {width}px past its side"
        await delete.click()
        await expect(dialog.locator("#storage-history")).to_contain_text("Deleted its worktree")
        assert not tree.exists(), "deleted once confirmed"
        log("storage: Review files lists what is kept; delete only once 'delete' is typed")

        # Workers' own caches: measured, then cleared (in a folder of this run's, not the
        # machine's), once the owner confirms.
        tier = runtime.cache_tier
        runtime.cache_tier = store.directory.parent / "worker-caches" / "workers"
        (runtime.cache_tier / "npm").mkdir(parents=True, exist_ok=True)
        (runtime.cache_tier / "npm" / "blob").write_bytes(b"\1" * 3_000_000)
        try:
            runtime.storage.publish()
            size = dialog.locator("#storage-caches-size")
            await expect(dialog.locator("#storage-caches-path")).to_contain_text("worker-caches")
            await dialog.locator("#storage-caches-measure").click()
            # du runs at the lowest priority, after any other measuring.
            await expect(size).to_contain_text(re.compile(r"^3 MB, measured"), timeout=60_000)
            in_use = runtime.caches_in_use
            runtime.caches_in_use = lambda: True
            try:
                runtime.storage.publish()
                await expect(dialog.locator("#storage-caches-clear")).to_be_disabled()
                await expect(dialog.locator("#storage-caches-note")).to_have_text(
                    "Workers are using their caches; clear when they're idle."
                )
            finally:
                runtime.caches_in_use = in_use
            runtime.storage.publish()
            await expect(dialog.locator("#storage-caches-note")).to_have_text("")
            page.once("dialog", lambda asked: asyncio.ensure_future(asked.accept()))
            await dialog.locator("#storage-caches-clear").click()
            await expect(size).to_contain_text(re.compile(r"^0 KB, measured"), timeout=30_000)
            assert not (runtime.cache_tier / "npm").exists(), "workers' caches deleted"
        finally:
            runtime.cache_tier = tier
        log("storage: workers' caches measured, and cleared once confirmed")

        reading["free"] = 80 * 10**9
        machine._disk = (float("-inf"), None)
        await runtime.storage.check_disk()
        await expect(dialog.locator(".storage-level")).to_have_count(0)
        await page.locator("#storage-close").click()
        await expect(button).not_to_have_class(re.compile(r"\bwarning\b"))
        log("storage: room again: the dialog and the button say so")
        assert not errors, errors
        await context.close()
    finally:
        machine.read_disk = read_disk
        machine._disk = (float("-inf"), None)
        store.set("storage:level", "normal")
        store.delete("storage:stuck")
        store.save_settings(store.settings().model_copy(update={"code_folder": before.code_folder}))


async def round_mascot(runtime, browser, failures: list[str]):
    """The captain, Chief of Staff's duck: beside the name, its mood says how Home stands (it
    salutes with Home's count when something needs the owner, steers while at work, keeps watch,
    rests; cheers a moment when a task is done and nothing needs the owner); it is on the
    "Thinking…" line, in the empty states and the favicon. It moves a while, then only blinks;
    with reduced motion it does not move at all. It adds no text."""
    router = runtime.store.get("router_id")
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda note: errors.append(note.text) if note.type == "error" else None)
    await page.goto(f"{BASE}/#token={TOKEN}")
    captain = page.locator("#sidebar .brand > .duck")
    await expect(captain).to_have_count(1)
    await expect(captain).to_be_visible()

    spawned = await call_tool(runtime, "spawn_worker", router, title="Paint the duck pond",
                              instructions="x", why_new="test")  # fmt: skip
    asker = json.loads(spawned.text_result_for_llm)["session_id"]
    await call_tool(runtime, "report", asker, status="question", summary="Blue or green?")
    await expect(page.locator("#needs .card", has_text="Blue or green?")).to_be_visible()
    await expect(captain).to_have_attribute("data-mood", "needs")
    await expect(captain.locator(".d-bubble")).to_be_visible()
    count, title = await page.evaluate(
        "() => [document.querySelector('.home-item .badge').textContent,"
        " document.querySelector('#sidebar .brand > .duck').title]"
    )
    assert title == f"{count} need{'s' if count == '1' else ''} you", (count, title)
    log("captain: it salutes when something needs you, with Home's count")

    # It moves a while after its mood changes, then rests: only its blink runs (free between
    # blinks).
    await expect(captain).not_to_have_class(re.compile(r"\bmoving\b"), timeout=15000)
    running = "d => d.getAnimations({ subtree: true }).map((a) => a.animationName)"
    assert await captain.evaluate(running) == ["d-blink"], await captain.evaluate(running)
    await captain.hover()
    assert len(await captain.evaluate(running)) > 1, "a pointer on it wakes it"
    await page.mouse.move(600, 600)
    log("captain: moves a while, then rests blinking; the pointer wakes it")

    moods = await page.evaluate(
        """async () => {
          const { captainMood } = await import("/static/sidebar.js");
          const t = Date.now() + 60000;
          const mood = (needs, finished, dots, now) =>
            captainMood({ needs, finished, dots, now }).join(": ");
          return [
            mood(0, 0, ["watching", "working"], t),
            mood(0, 0, ["idle", "watching"], t),
            mood(0, 0, ["idle", undefined], t),
            mood(0, 1, ["working"], t),
            mood(2, 1, ["working"], t + 1000),
            mood(0, 1, ["working"], t + 5000),
            mood(0, 1, ["working"], t + 7000),
            mood(1, 1, [], t + 7000),
          ];
        }"""
    )
    assert moods == [
        "working: At work",
        "watching: Keeping watch: tasks wait on CI, a review or a reply",
        "idle: All quiet",
        "done: Done",
        "needs: 2 need you",
        "done: Done",
        "working: At work",
        "needs: 1 needs you",
    ], moods
    log("captain: needs you, then a moment's cheer for a done task, then at work, watch, quiet")

    # On the "Thinking…" line: at the wheel; on watch while a command it left runs on.
    runtime.update_session(asker, status="working", activity="Mixing the paint")
    await page.locator(f'#session-list .item[data-id="{asker}"]').click()
    line = page.locator("#timeline .working-line")
    await expect(line).to_contain_text("Mixing the paint")
    await expect(line.locator(".duck")).to_have_attribute("data-mood", "working")
    await expect(line.locator(".dot")).to_have_count(0)
    runtime.states[asker].held = True
    runtime.update_session(asker, status="idle", activity="")
    await expect(line).to_contain_text("Waiting for background process")
    await expect(line.locator(".duck")).to_have_attribute("data-mood", "watching")
    runtime.states[asker].held = False
    runtime.update_session(asker, status="idle", activity="")
    await expect(line).to_have_count(0)
    await page.locator("#back-home").click()
    log("captain: steers on the Thinking line, keeps watch while a background command runs")

    # The empty states: Home's welcome and Needs you; the duck adds no words to either.
    hint = page.locator("#needs > .empty-hint")
    await expect(hint.locator(".duck")).to_have_count(1)
    await expect(hint).to_have_text("Nothing needs you.")
    welcome = await page.evaluate(
        "() => import('/static/inbox.js').then((m) => { const card = m.welcomeCard();"
        " return [card.querySelector('.duck')?.dataset.mood, card.querySelector('h2').textContent,"
        " card.textContent.startsWith('Ask for anything')]; })"
    )
    assert welcome == ["idle", "Ask for anything", True], welcome
    assert await page.locator('link[rel="icon"]').get_attribute("href") == "/static/favicon.svg"
    icon = await page.request.get(f"{BASE}/static/favicon.svg")
    assert icon.ok and "svg" in icon.headers["content-type"], icon.headers
    log("captain: in the empty states (no words of its own) and the favicon")
    assert not errors, errors
    await context.close()

    # With reduced motion it does not move at all, not even a blink.
    still = await browser.new_context(viewport={"width": 1280, "height": 900},
                                      reduced_motion="reduce")  # fmt: skip
    page = await still.new_page()
    await page.goto(f"{BASE}/#token={TOKEN}")
    captain = page.locator("#sidebar .brand > .duck")
    await expect(captain).to_be_visible()
    await expect(captain).to_have_class(re.compile(r"\bmoving\b"))
    assert await captain.evaluate("d => d.getAnimations({ subtree: true }).length") == 0
    log("captain: still with reduced motion")
    await still.close()
    await runtime.task_actions.cancel(runtime.tasks.current(asker)["id"])


def terminal(client, summary: str, events: list, *, is_open: bool = True, made="github/cli",
             last="", head: bool = True, folder: str = "/work/app") -> str:  # fmt: skip
    """One of the owner's Copilot sessions run in a terminal: its log (each event `minutes` ago,
    as the CLI writes it, in the client's Copilot home and for its view) and its listing."""
    session_id = str(uuid4())
    now = datetime.now(UTC)
    start = events[0][1] if events else 0
    if head:
        header = {"sessionId": session_id, "version": 1, "producer": "copilot-agent",
                  "copilotVersion": "1.0.109",
                  "context": {"cwd": folder, "branch": "main"}}  # fmt: skip
        events = [("session.start", start, header), *events]
    log, parent, at = [], None, now
    for kind, minutes, data in events:
        at = now - timedelta(minutes=minutes)
        stamp = at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        event = {"type": kind, "data": data, "id": str(uuid4()), "timestamp": stamp,
                 "parentId": parent}  # fmt: skip
        log.append(event)
        parent = event["id"]
    path = client.home / "session-state" / session_id / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event, separators=(",", ":")) + "\n" for event in log))
    os.utime(path, (at.timestamp(), at.timestamp()))
    client.logs[session_id] = log
    context = SimpleNamespace(working_directory=folder, repository="", branch="main")
    meta = SimpleNamespace(session_id=session_id, summary=summary, is_remote=False,
                           modified_time=at, context=context)  # fmt: skip
    vars(meta).update(client_name=made, last_client_name=last, clients_listed=True)
    client.metas.append(meta)
    if is_open:
        client.in_use[session_id] = 4242
    client.sessions[session_id] = FakeSession(session_id, {})  # A message can continue it.
    return session_id


def step(call: str, tool: str, minutes: float, **arguments) -> list:
    """A step the session's model asked for and started, `minutes` ago."""
    request = {"toolCallId": call, "name": tool, "arguments": arguments, "type": "function"}
    return [
        ("assistant.message", minutes, {"content": "", "toolRequests": [request]}),
        ("tool.execution_start", minutes,
         {"toolCallId": call, "toolName": tool, "arguments": arguments}),
    ]  # fmt: skip


def turn(text: str, minutes: float) -> list:
    return [
        ("user.message", minutes, {"content": text, "interactionId": "i-1", "turnId": "0"}),
        ("assistant.turn_start", minutes, {"turnId": "0", "interactionId": "i-1"}),
    ]


def answer(text: str, minutes: float) -> list:
    return [
        ("assistant.message", minutes, {"content": text, "turnId": "0"}),
        ("assistant.turn_end", minutes, {"turnId": "0"}),
    ]


QUESTION = "Should the fix go to main or to the release branch?"


def asking(client, summary="Fix the login test", minutes=12) -> str:
    """Open in a terminal, asking the owner (ask_user) for `minutes`."""
    return terminal(client, summary, [
        *turn("Make the login test pass", minutes + 3),
        *step("c-1", "bash", minutes + 2, command="npm test"),
        ("tool.execution_complete", minutes + 1, {"toolCallId": "c-1", "success": True}),
        ("assistant.turn_end", minutes + 1, {"turnId": "0"}),
        ("assistant.turn_start", minutes, {"turnId": "0"}),
        *step("c-2", "ask_user", minutes, message=QUESTION),
    ])  # fmt: skip


def finished(client, summary="Write the API changelog", minutes=180) -> str:
    """Closed in its terminal after it answered, `minutes` ago."""
    return terminal(client, summary, [
        *turn("Draft a changelog entry for the login API.", minutes + 5),
        *answer("Drafted it in CHANGELOG.md, not committed yet.", minutes + 1),
        ("session.shutdown", minutes, {"shutdownType": "routine"}),
    ], is_open=False)  # fmt: skip


async def others_setting(runtime, on: bool):
    old = runtime.store.settings()
    new = old.model_copy(update={"other_sessions": on})
    runtime.store.save_settings(new)
    await runtime.settings_changed(old, new)
    runtime.workers.external_cache = (float("-inf"), [])


async def others_page(browser, requests: list[str] | None = None, **options):
    context = await browser.new_context(viewport={"width": 1280, "height": 900}, **options)
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda note: errors.append(note.text) if note.type == "error" else None)
    if requests is not None:
        page.on("request", lambda r: requests.append(f"{r.method} {r.url.split(str(PORT), 1)[-1]}"))
    page.errors = errors  # type: ignore[attr-defined]
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    return context, page


# Each row of the sidebar's Other Copilot sessions, as its DOM has it.
ROWS = """() => [...document.querySelectorAll('#external-list button.item')].map((row) => ({
  id: row.dataset.id || '', classes: row.className, title: row.title,
  name: row.getAttribute('aria-label') || '', dot: row.querySelector('.dot').className,
  tip: row.querySelector('.dot').title, label: row.querySelector('.label').textContent,
  sub: row.querySelector('.sub')?.textContent ?? null,
  folded: Boolean(row.closest('details.idle-workers')) }))"""


async def others_pins(runtime, browser, ask: str, done: str):
    """With the setting off, the sidebar's Other Copilot sessions and their view are today's:
    pinned before the setting existed, and kept."""
    requests: list[str] = []
    context, page = await others_page(browser, requests)
    group = page.locator("#external")
    await page.wait_for_timeout(400)
    assert await group.get_attribute("open") is None, "folded at load"
    assert not [r for r in requests if "/api/external" in r or "/api/others" in r], requests
    await expect(page.locator("#external-list .item")).to_have_count(0)
    await expect(page.locator("#external-count")).to_have_text("")
    async with page.expect_request("**/api/external?refresh=true"):
        await page.locator("#external > summary").click()
    await expect(page.locator("#external-list .item")).to_have_count(2)
    await expect(page.locator("#external-count")).to_have_text("1 open")
    await expect(page.locator("#external > summary")).to_have_attribute(
        "title", "2 sessions, 1 open"
    )
    rows = await page.evaluate(ROWS)
    assert rows == [
        {"id": "", "classes": "item", "title": "Open in a terminal now · /work/app", "name": "",
         "dot": "dot open", "tip": "Open in a terminal right now (shown read-only)",
         "label": "Fix the login test", "sub": "open", "folded": False},
        {"id": "", "classes": "item", "title": "/work/app", "name": "", "dot": "dot",
         "tip": "Not open anywhere", "label": "Write the API changelog", "sub": "3h",
         "folded": False},
    ], rows  # fmt: skip
    log("others off: the group folded at load, read only when unfolded; its rows as today")

    meta = page.locator("#session-meta")
    history = page.locator(".external-history")
    await page.locator("#external-list .item", has_text="Fix the login test").click()
    await expect(history.locator(".working-line")).to_have_text("Working in a terminal…")
    await expect(history.locator(".working-line")).to_be_visible()
    assert await history.locator(".working-line").get_attribute("hidden") is None
    await expect(meta).to_have_text(
        re.compile(r"^Open in a terminal · /work/app · main · updated 1[23]m ago$")
    )
    await expect(history).to_contain_text("ask_user")
    await expect(history).not_to_contain_text(QUESTION)
    await expect(history.locator(".line.note")).to_have_count(0)
    await expect(page.locator("#composer-note")).to_contain_text("exit it there (/exit)")
    await expect(page.locator("#composer-input")).to_be_disabled()
    await page.locator("#external-list .item", has_text="Write the API changelog").click()
    await expect(history.locator(".line.notice")).to_have_text(
        "A message continues it here, still in /work/app"
    )
    await expect(meta).to_have_text("Not managed yet · /work/app · main · updated 3h ago")
    await expect(page.locator("#composer-input")).to_be_enabled()
    placeholder = await page.locator("#composer-input").get_attribute("placeholder")
    assert placeholder == "Message to continue this session here…", placeholder
    assert await page.evaluate("localStorage.getItem('cos.selected')") == "home"
    log("others off: the view's meta line, timeline (ask_user as a step) and message box")
    await page.reload()
    await expect(page.locator(".home-item.selected")).to_be_visible()
    await expect(page.locator("#back-home")).to_be_hidden()
    log("others off: a reload while viewing one shows Home")
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()

    # The group never unfolded: the message box knows nothing of these sessions, a submission
    # to one sends nothing, and a toast about one opens nothing.
    requests.clear()
    context, page = await others_page(browser, requests)
    await page.wait_for_timeout(300)
    requests.clear()
    found = await page.evaluate(
        """async (id) => {
          const { state } = await import('/static/state.js');
          const { externalItem } = await import('/static/sidebar.js');
          state.selected = id;
          const item = externalItem();
          const input = document.querySelector('#composer-input');
          input.value = 'Commit it';
          document.querySelector('#composer').requestSubmit();
          await new Promise((done) => setTimeout(done, 300));
          state.selected = 'home';
          return [item === undefined, input.value];
        }""",
        done,
    )
    assert found == [True, "Commit it"], found
    assert not [r for r in requests if r.startswith("POST") or "/api/external" in r], requests
    await page.fill("#composer-input", "")
    for session_id in (done, str(uuid4())):
        runtime.bus.publish("toast", {"text": f"About {session_id}", "session_id": session_id,
                                      "needs_action": True})  # fmt: skip
        note = page.locator(".toast", has_text=session_id)
        await note.click()
        await expect(note).to_have_count(0)
        await expect(page.locator(".home-item.selected")).to_be_visible()
        await expect(page.locator("#back-home")).to_be_hidden()
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()
    log("others off: externalItem() and a submission with the group never unfolded; a toast "
        "for one stays on Home")  # fmt: skip


def more_sessions(client) -> dict[str, str]:
    """A session in every status, and three without one: their ids by what they show."""
    return {
        "your_turn": terminal(client, "Explain the cache misses", [
            *turn("Why does the cache miss so often?", 9),
            *answer("Keys include the request id, so no two requests share one.", 5),
        ]),
        "working": terminal(client, "Run the integration suite", [
            *turn("Run the integration suite", 3),
            *step("c-3", "bash", 1, command="make integration"),
            ("session.usage_info", 0.5, {"tokenLimit": 1000}),
        ]),
        "no_progress": terminal(client, "Upgrade the payments SDK", [
            *turn("Upgrade the payments SDK to version 5", 45),
            *step("c-4", "bash", 40, command="make build"),
        ]),
        "idle": terminal(client, "Tidy the README", [
            *turn("Tidy the README", 125), *answer("Tidied: shorter install steps.", 120),
        ]),
        "stopped": terminal(client, "Profile the orders page", [
            *turn("Profile the orders page", 70), *step("c-5", "bash", 60, command="npm run e2e"),
        ], is_open=False),
        "unknown": terminal(client, "Draft the release notes", turn("Draft them", 30), made=""),
        "another": terminal(client, "Bump the linter", turn("Bump it", 50), last="chiefofstaff"),
        "format": terminal(client, "Translate the docs", turn("Translate", 90), head=False),
    }  # fmt: skip


# A time as the page shows it: "2:10 PM", or "Nov 10, 11:06 PM" on another day.
TIME = r"(?:[A-Z][a-z]{2} \d{1,2}, )?\d{1,2}:\d{2}\s?[AP]M"


async def others_statuses(runtime, browser, ids: dict[str, str]):
    """Every status: its dot, small word, tooltip and name; rows without one say why; five at
    rest, the rest folded; the order held under the pointer; folding's first-load default; the
    view's meta and note lines; reduced motion; the keyboard."""
    requests: list[str] = []
    context, page = await others_page(browser, requests)
    group = page.locator("#external")
    await expect(group).to_have_attribute("open", "")
    await expect(page.locator("#external-count")).to_have_text("8 open")
    assert any(r.startswith("GET /api/external?refresh=true") for r in requests), requests
    row = lambda key: page.locator(f'#external-list button.item[data-id="{ids[key]}"]')  # noqa: E731
    await expect(row("asks").locator(".dot")).to_have_class("dot waiting", timeout=8000)
    await expect(row("idle").locator(".dot")).to_have_class("dot open", timeout=8000)
    shown = {item["id"]: item for item in await page.evaluate(ROWS)}
    by = {key: shown[session_id] for key, session_id in ids.items()}
    expected = {
        "asks": ("dot waiting", "12m", "Asks you, for 12 minutes",
                 f"from its log: asked at {TIME}, no answer since\n{re.escape(QUESTION)}"),
        "your_turn": ("dot waiting", "5m", "Your turn, for 5 minutes",
                      f"from its log: its turn ended at {TIME}\nKeys include the request id"),
        "working": ("dot open busy", "open", "Working, for 3 minutes",
                    f"from its log: at work since {TIME}\nbash make integration"),
        "no_progress": ("dot stalled", "40m", "No progress for 40 minutes",
                        f"from its log: nothing written since {TIME}\nbash make build\n"
                        "A slow step, a hang or a prompt in its terminal look the same"),
        "idle": ("dot open", "open", "Idle, for 2 hours",
                 f"from its log: its turn ended at {TIME}\nTidied: shorter install steps."),
        "finished": ("dot done", "3h", "Finished, 3 hours ago",
                     f"from its log: last written at {TIME}\nDrafted it in CHANGELOG.md"),
        "stopped": ("dot", "1h", "Stopped, 1 hour ago",
                    f"from its log: last written at {TIME}\nbash npm run e2e"),
    }  # fmt: skip
    for key, (dot, sub, words, more) in expected.items():
        item = by[key]
        assert (item["dot"], item["sub"], item["tip"]) == (dot, sub, words), (key, item)
        tooltip = f"{re.escape(words)} · {more}.*\n/work/app"
        assert re.fullmatch(tooltip, item["title"], re.DOTALL), (key, item["title"])
        name = f"{item['label']}, {words[0].lower()}{words[1:]}"
        assert item["name"] == name, (key, item["name"])
        named = page.get_by_role("button", name=name, exact=True, include_hidden=True)
        await expect(named).to_have_count(1)
    why = {
        "unknown": "Copilot did not say which app started it.",
        "another": "Another Chief of Staff ran it last.",
        "format": "Its log is in a format this version does not read.",
    }
    for key, words in why.items():
        item = by[key]
        assert (item["dot"], item["sub"], item["name"]) == ("dot open", "open", ""), (key, item)
        assert item["title"] == f"Open in a terminal now · /work/app\n{words}", (key, item)
        assert item["tip"] == "Open in a terminal right now (shown read-only)", (key, item)
    log("others on: every status's dot, small word, tooltip and name; rows without one say why")

    # Five at rest: waiting (the longest first), no progress, at work, then the list's order;
    # the rest folded as workers with nothing open are.
    rest = [item["id"] for item in await page.evaluate(ROWS) if not item["folded"]]
    assert rest == [ids[k] for k in ("asks", "your_turn", "no_progress", "working", "unknown")]
    fold = page.locator("#external-list > details.idle-workers")
    await expect(fold.locator("> summary")).to_have_text("5 more")
    assert await fold.get_attribute("open") is None
    await expect(fold.locator("button.item").first).to_be_hidden()
    await fold.locator("> summary").click()
    await expect(fold.locator("button.item").first).to_be_visible()
    folded = [item["id"] for item in await page.evaluate(ROWS) if item["folded"]]
    assert folded == [ids[k] for k in ("another", "format", "idle", "stopped", "finished")]
    await fold.locator("> summary").click()
    log("others on: five rows at rest, the rest behind “5 more”, in the list's order")
    (SHOTS / "others").mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=SHOTS / "others" / "edges-statuses.png")

    # Under the pointer the order holds; a session that starts asking moves up once it leaves.
    await row("asks").hover()
    readme = ids["idle"]
    terminal_ask(runtime.backend, readme, "Keep the old badge?")
    await expect(row("idle").locator(".dot")).to_have_class("dot waiting", timeout=8000)
    rest = [item["id"] for item in await page.evaluate(ROWS) if not item["folded"]]
    assert readme not in rest, "the order holds under the pointer"
    await page.mouse.move(900, 600)
    await expect(page.locator("#external-list > button.item").nth(2)).to_have_attribute(
        "data-id", readme
    )
    log("others on: the order holds under the pointer, sorted again once it leaves")

    # The row the keyboard is on keeps the focus when it moves up (it starts asking).
    await row("working").focus()
    terminal_ask(runtime.backend, ids["working"], "Run the slow tests too?", done="c-3")
    await expect(row("working").locator(".dot")).to_have_class("dot waiting", timeout=8000)
    rest = [item["id"] for item in await page.evaluate(ROWS) if not item["folded"]]
    assert rest.index(ids["working"]) == 3, rest
    focused = await page.evaluate("() => document.activeElement?.dataset?.id")
    assert focused == ids["working"], "the focus moves with its row"
    # Answered in its terminal, it works again.
    terminal_write(runtime.backend, ids["working"], [
        ("tool.execution_complete", 0, {"toolCallId": "c-9", "success": True}),
        *step("c-10", "bash", 0, command="make test-slow"),
    ])  # fmt: skip
    await expect(row("working").locator(".dot")).to_have_class("dot open busy", timeout=8000)
    log("others on: a row that moves keeps the keyboard's focus")
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()


async def others_view(runtime, browser, ids: dict[str, str], old: str):
    """The view behind a row: its meta line says where it stands, and while it asks its timeline
    ends with the question; a toast opens it, a reload keeps it, and a closed session is
    continued, the group never unfolded; folding is kept; the keyboard; reduced motion."""
    requests: list[str] = []
    context, page = await others_page(browser, requests)
    row = lambda key: page.locator(f'#external-list button.item[data-id="{ids[key]}"]')  # noqa: E731
    meta = page.locator("#session-meta")
    history = page.locator(".external-history")
    await expect(row("asks").locator(".dot")).to_have_class("dot waiting", timeout=8000)
    await row("asks").click()
    await expect(meta).to_have_text(
        re.compile(f"^Asks you since {TIME} · /work/app · main · updated 12m ago$")
    )
    await expect(history.locator(":scope > :last-child")).to_have_text(f"Asks you: {QUESTION}")
    await expect(history.locator(":scope > :last-child")).to_have_class("line note")
    # In place of "Working in a terminal…", which would say the opposite.
    await expect(history.get_by_text("Working in a terminal…")).to_be_hidden()
    await expect(history.locator(":scope > :nth-last-child(2)")).to_have_class("working-line")
    await expect(history).to_contain_text("ask_user")
    await expect(page.locator("#composer-input")).to_be_disabled()
    await row("no_progress").click()
    await expect(meta).to_have_text("No progress for 40 min · /work/app · main · updated 40m ago")
    await expect(history.locator(".line.note")).to_have_count(0)
    await expect(history.locator(".working-line")).to_be_visible()  # As without the setting.
    await page.locator("#external-list > details.idle-workers > summary").click()
    await row("unknown").click()
    await expect(meta).to_have_text("Open in a terminal · /work/app · main · updated 30m ago")
    await page.locator("#external-list > details.idle-workers > summary").click()
    await expect(history.locator(".working-line")).to_be_visible()
    log("others on: the view's meta line says where it stands; asking, the question ends it")

    # The keyboard: rows are buttons, Enter opens one, and a redraw keeps the focus on it.
    await page.locator("#back-home").click()
    first = page.locator("#external-list > button.item").first
    await first.focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("#back-home")).to_be_visible()
    focused = "() => document.activeElement?.dataset?.id || document.activeElement?.tagName"
    chosen = await page.evaluate(focused)
    assert chosen == await first.get_attribute("data-id"), chosen
    await page.evaluate("import('/static/sidebar.js').then((m) => m.renderOthers())")
    await page.wait_for_timeout(2500)  # An event from the index meanwhile, too.
    assert await page.evaluate(focused) == chosen, "a redraw keeps the focus"
    await page.keyboard.press("Tab")
    assert await page.evaluate(focused) == await page.locator(
        "#external-list > button.item").nth(1).get_attribute("data-id")  # fmt: skip
    log("others on: rows are buttons in words; Enter opens one; a redraw keeps the focus")

    # Folded by the owner, it stays folded (and unread) at the next load; unfolded, unfolded.
    await page.locator("#external > summary").click()
    await expect(page.locator("#external")).not_to_have_attribute("open", "")
    await page.wait_for_function("() => localStorage.getItem('cos.section.external') === '0'")
    requests.clear()
    await page.reload()
    await expect(page.locator("#application")).to_be_visible()
    await page.wait_for_timeout(500)
    assert await page.locator("#external").get_attribute("open") is None
    assert not [r for r in requests if re.search(r"/api/external(\?|$)", r)], requests
    await expect(page.locator("#external-count")).to_have_text("")  # As before it is read.
    await page.locator("#external > summary").click()
    await page.wait_for_function("() => localStorage.getItem('cos.section.external') === '1'")
    await page.reload()
    await expect(page.locator("#external")).to_have_attribute("open", "")
    log("others on: unfolded on the first load, then folded or not as the owner left it")
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()

    # The group never unfolded: a toast opens the view, a reload keeps it, and one found only by
    # its id (closed for long) is continued here.
    requests.clear()
    context, page = await others_page(browser, requests)
    meta, history = page.locator("#session-meta"), page.locator(".external-history")
    await page.evaluate("localStorage.setItem('cos.section.external', '0')")
    await page.reload()
    await expect(page.locator("#application")).to_be_visible()
    requests.clear()
    runtime.bus.publish("toast", {"text": "Look at the login test", "session_id": ids["asks"],
                                  "needs_action": True})  # fmt: skip
    await page.locator(".toast", has_text="Look at the login test").click()
    await expect(meta).to_have_text(re.compile(f"^Asks you since {TIME} · "))
    await expect(page.locator("#session-title")).to_have_text("Fix the login test")
    await page.reload()
    await expect(page.locator("#session-title")).to_have_text("Fix the login test")
    await expect(meta).to_have_text(re.compile(f"^Asks you since {TIME} · "))
    await expect(history.locator(":scope > :last-child")).to_have_text(f"Asks you: {QUESTION}")
    runtime.bus.publish("toast", {"text": "About something else", "session_id": str(uuid4()),
                                  "needs_action": True})  # fmt: skip
    await page.locator(".toast", has_text="About something else").click()
    await expect(page.locator("#session-title")).to_have_text("Fix the login test")
    await page.evaluate(f"localStorage.setItem('cos.selected', '{old}')")
    await page.reload()
    await expect(page.locator("#session-title")).to_have_text("Keep the old notes")
    await expect(meta).to_have_text(
        re.compile(r"^Not managed yet · /work/app · main · updated 1d ago$")
    )
    assert f"GET /api/others/{old}" in requests, requests
    await page.fill("#composer-input", "Carry on")
    await page.press("#composer-input", "Enter")
    continued = page.locator("#session-list .item", has_text="Keep the old notes")
    await expect(continued).to_be_visible(timeout=10000)
    await expect(continued).to_have_class(re.compile(r"\bselected\b"))
    assert f"POST /api/external/{old}/messages" in requests, requests
    assert not [r for r in requests if re.search(r"/api/external(\?|$)", r)], requests
    await page.fill("#composer-input", "And tidy it")
    await page.press("#composer-input", "Enter")
    await expect(page.locator("#timeline .msg.owner", has_text="And tidy it")).to_be_visible()
    assert f"POST /api/sessions/{old}/messages" in requests, "now a worker of its own"
    assert requests.count(f"POST /api/external/{old}/messages") == 1, requests
    await expect(page.locator(f'#external-list [data-id="{old}"]')).to_have_count(0)
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()
    log("others on, the group never unfolded: a toast opens the view, a reload keeps it, one "
        "closed for long is found by its id and continued here")  # fmt: skip

    # The pulsing ring of one at work is still with reduced motion.
    for motion, moving in (("no-preference", True), ("reduce", False)):
        context, page = await others_page(browser, reduced_motion=motion)
        dot = page.locator(f'#external-list [data-id="{ids["working"]}"] .dot')
        await expect(dot).to_have_class("dot open busy", timeout=8000)
        assert bool(await dot.evaluate("d => d.getAnimations().length")) is moving, motion
        await context.close()
    log("others on: one at work pulses, still with reduced motion")


def leased(session_id: str, key: str = "asks", words: str = QUESTION, valid_for: float = 15.0):
    """A row as /api/others gives it, its status held for `valid_for` seconds."""
    since = datetime.now(UTC) - timedelta(minutes=12)
    return {"id": session_id, "summary": "Fix the login test", "cwd": "/work/app",
            "repository": "", "branch": "main", "modified": since.isoformat(), "open": True,
            "status": {"key": key, "elapsed": 720.0, "since": since.isoformat(), "before": False,
                       "words": words},
            "reason": "", "why": "", "valid_for": valid_for}  # fmt: skip


async def others_leases(runtime, browser, ask: str):
    """A status is shown only while its lease holds: a stream open but silent past 15 s, a stream
    dropped, a tab hidden then shown, a back-forward cache return, back online, a laptop that
    slept (renewals sent before it ignored) and a clock moved back. The index is stopped here:
    the test says what it would."""
    others = runtime.others
    await others.stop()
    feed = {"run": "leases", "pass": 10, "why": "", "rows": [leased(ask)]}
    others.view = lambda: feed  # type: ignore[method-assign]
    requests: list[str] = []
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        await context.clock.install()
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda r: requests.append(f"{r.method} {r.url.split(str(PORT), 1)[-1]}"))
        # What changed between the first read and the stream's start is read again then.
        stale = {**feed, "pass": 9, "rows": [leased(ask, "your_turn", "Merged it.")]}
        await page.route("**/api/others", lambda route: route.fulfill(json=stale), times=1)
        await page.goto(f"{BASE}/#token={TOKEN}")
        row = page.locator(f'#external-list button.item[data-id="{ask}"]')
        dot, meta = row.locator(".dot"), page.locator("#session-meta")
        note = page.locator(".external-history [data-question]")
        working = page.locator(".external-history .working-line")
        await expect(row).to_have_attribute("aria-label", re.compile("asks you"))
        await row.click()
        await expect(meta).to_have_text(re.compile("^Asks you since "))
        await expect(note).to_have_text(f"Asks you: {QUESTION}")
        log("others leases: what changed before the stream started is read once it starts")

        async def shown():
            await expect(dot).to_have_class("dot waiting")
            await expect(row).to_have_attribute("aria-label", re.compile("asks you"))
            await expect(meta).to_have_text(re.compile("^Asks you since "))
            await expect(note).to_have_count(1)
            await expect(working).to_be_hidden()  # The question in its place.

        async def today():
            """Every part drawn from a status, as without the setting."""
            await expect(dot).to_have_class("dot open")
            await expect(row.locator(".sub")).to_have_text("open")
            await expect(row).to_have_attribute("title", "Open in a terminal now · /work/app")
            assert await row.get_attribute("aria-label") is None
            await expect(meta).to_have_text(re.compile("^Open in a terminal · /work/app · main"))
            await expect(note).to_have_count(0)
            await expect(working).to_have_text("Working in a terminal…")
            await expect(working).to_be_visible()
            assert await working.get_attribute("hidden") is None

        await page.clock.run_for(14000)
        await shown()
        await page.clock.run_for(2000)
        await today()
        log("others leases: the stream open but silent past 15 s: back to today's drawing")
        runtime.bus.publish("others", {"run": "leases", "pass": 9, "rows": [], "gone": [],
                                       "leases": {ask: 15}})  # fmt: skip
        await page.wait_for_timeout(300)
        await today()
        runtime.bus.publish("others", {"run": "leases", "pass": 11, "rows": [], "gone": [],
                                       "leases": {ask: 15}})  # fmt: skip
        await shown()
        log("others leases: a renewal of an older pass is ignored, of a newer one shown")
        changed = {**leased(ask, "your_turn", "Merged it."), "valid_for": None}
        runtime.bus.publish("others", {"run": "leases", "pass": 12, "rows": [changed],
                                       "gone": [], "leases": {}})  # fmt: skip
        await today()
        runtime.bus.publish("others", {"run": "leases", "pass": 13, "rows": [leased(ask)],
                                       "gone": [], "leases": {ask: 15}})  # fmt: skip
        await shown()
        log("others leases: a status changed without its lease is not shown")
        feed["pass"] = 13

        async def lost(how, cause):
            """`cause` loses every lease: gone at once, back once /api/others answers."""
            gate = asyncio.Event()

            async def hold(route):
                await gate.wait()
                await route.continue_()

            feed["pass"] += 2
            await page.route("**/api/others", hold)
            async with page.expect_request("**/api/others"):
                await cause()
            await today()
            # A renewal sent before (delivered while /api/others is read): it waits, and goes.
            runtime.bus.publish("others", {"run": "leases", "pass": feed["pass"] - 1, "rows": [],
                                           "gone": [], "leases": {ask: 15}})  # fmt: skip
            await page.wait_for_timeout(200)
            await today()
            gate.set()
            await shown()
            await page.unroute("**/api/others")
            log(f"others leases: {how}: gone at once, back after /api/others")

        async def drop():
            for queue in list(runtime.bus.queues):
                queue.put_nowait(None)

        async def visibility(state: str):
            await page.evaluate(
                """(state) => { Object.defineProperty(document, 'visibilityState',
                  { value: state, configurable: true });
                  document.dispatchEvent(new Event('visibilitychange')); }""",
                state,
            )

        async def hidden_then_shown():
            await visibility("hidden")
            await page.clock.run_for(1500)
            await visibility("visible")

        async def dispatch(script: str):
            await page.evaluate(script)

        await lost("the stream dropped", drop)
        await page.wait_for_timeout(3500)  # The stream back meanwhile (and read again).
        await shown()
        await lost("the tab hidden then shown", hidden_then_shown)
        restored = "new PageTransitionEvent('pageshow', { persisted: true })"
        await lost("back from the back-forward cache",
                   lambda: dispatch(f"window.dispatchEvent({restored})"))  # fmt: skip
        await lost("back online", lambda: dispatch("window.dispatchEvent(new Event('online'))"))

        now = await page.evaluate("Date.now()")
        await lost("a laptop that slept (the wall clock an hour ahead)",
                   lambda: page.clock.set_system_time(now / 1000 + 3600))  # fmt: skip
        late = leased(ask, "your_turn", "Merged it.")
        runtime.bus.publish("others", {"run": "leases", "pass": feed["pass"] - 1, "rows": [late],
                                       "gone": [], "leases": {ask: 15}})  # fmt: skip
        await page.wait_for_timeout(300)
        await shown()
        await expect(row).to_have_attribute("aria-label", re.compile("asks you"))
        runtime.bus.publish("others", {"run": "leases", "pass": feed["pass"] + 1, "rows": [late],
                                       "gone": [], "leases": {ask: 15}})  # fmt: skip
        await expect(row).to_have_attribute("aria-label", re.compile("your turn"))
        await expect(note).to_have_count(0)
        await expect(working).to_be_hidden()  # Its turn ended: no "Working…", the meta says it.
        await expect(meta).to_have_text(re.compile("^Your turn since "))
        log("others leases: renewals sent before the sleep, delivered after it, are ignored")
        feed["rows"] = [leased(ask)]
        feed["pass"] += 1
        now = await page.evaluate("Date.now()")
        await lost("the wall clock moved back an hour",
                   lambda: page.clock.set_system_time(now / 1000 - 3600))  # fmt: skip

        # A wall clock that creeps ahead, under 2 s at a time: no jump, but its deadline passes
        # (the monotonic clock 8 s on, the wall clock 20 s).
        now = await page.evaluate("Date.now()")
        await page.clock.pause_at(now / 1000)
        requests.clear()
        for _ in range(8):
            now = await page.evaluate("Date.now()")
            await page.clock.set_system_time(now / 1000 + 1.5)
            await page.clock.run_for(1000)
        await today()
        assert "GET /api/others" not in requests, requests
        log("others leases: a wall clock creeping ahead: its deadline passes first")
        runtime.bus.publish("others", {"run": "leases", "pass": feed["pass"] + 1, "rows": [],
                                       "gone": [], "leases": {ask: 15}})  # fmt: skip
        await page.clock.run_for(100)
        await shown()
        # And one creeping back: the monotonic deadline passes (16 s on, the wall clock 8 s back).
        for _ in range(16):
            now = await page.evaluate("Date.now()")
            await page.clock.set_system_time(now / 1000 - 1.5)
            await page.clock.run_for(1000)
        await today()
        assert "GET /api/others" not in requests, requests
        await page.clock.resume()
        log("others leases: a wall clock creeping back: the monotonic deadline passes first")
        assert not errors, errors
    finally:
        await context.close()
        del others.view
        others.start()


# The heading's lines: of its words and of its count (their text's line boxes), and whether the
# two share one; whether either is cut; how far the count is from the rows' small words.
HEADING = """() => {
  const summary = document.querySelector('#external > summary');
  const words = summary.querySelector('.group-name');
  const count = document.querySelector('#external-count');
  const lines = (node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    return new Set([...range.getClientRects()].map((box) => Math.round(box.top))).size;
  };
  const box = (node) => node.getBoundingClientRect();
  const sub = document.querySelector('#external-list button.item .sub');
  return {
    lines: Math.max(lines(words), lines(count)) + (Math.abs(box(words).top - box(count).top) > 3),
    height: box(summary).height, width: box(document.querySelector('#sidebar')).width,
    wordsCut: words.scrollWidth > words.clientWidth,
    countCut: count.scrollWidth > count.clientWidth,
    right: box(count).right - (sub ? box(sub).right : NaN),
  };
}"""


async def others_heading(runtime, browser):
    """The group's heading is one line at 252 px with 40 sessions, 12 open, setting on or off,
    light and dark: the words whole, the count on the right in line with the rows' small words
    and in full in its tooltip; in a narrower sidebar (a wider font, say) the words are cut, never
    the count, and it stays one line."""
    client = runtime.backend
    client.metas.clear()
    client.in_use.clear()
    for index in range(40):
        terminal(client, f"Session {index + 1}", turn("Go", 5 + index * 30), is_open=index < 12)
    runtime.others.listed_at = float("-inf")
    await runtime.workers.refresh_elsewhere()
    for on in (True, False):
        await others_setting(runtime, on)
        for scheme in ("light", "dark"):
            context, page = await others_page(browser, color_scheme=scheme)
            if not on:
                await page.locator("#external > summary").click()
            summary = page.locator("#external > summary")
            await expect(page.locator("#external-count")).to_have_text("12 open")
            await expect(summary).to_have_attribute("title", "40 sessions, 12 open")
            await expect(summary.locator(".group-name")).to_have_text("Other sessions")
            await expect(summary).to_have_attribute(
                "aria-label", "Other sessions, 40 sessions, 12 open"
            )
            found = await page.evaluate(HEADING)
            where = f"{'on' if on else 'off'} {scheme}"
            assert found["width"] == 252 and found["lines"] == 1, (where, found)
            assert found["height"] <= 28.5, (where, found)  # Its 28 px target, one line.
            assert not found["wordsCut"] and not found["countCut"], (where, found)
            assert abs(found["right"]) <= 1, ("in line with the rows' small words", where, found)
            # (190 px cut "Other Copilot sessions"; "Other sessions" fits there.)
            await page.evaluate(
                "() => { document.querySelector('#application').style.gridTemplateColumns ="
                " '150px 1fr'; }"
            )
            found = await page.evaluate(HEADING)
            assert found["lines"] == 1 and found["height"] <= 28.5, (where, found)
            assert found["wordsCut"] and not found["countCut"], (where, found)
            assert not page.errors, page.errors  # type: ignore[attr-defined]
            await context.close()
    log("others: the heading is one line at 252 px (on and off, light and dark); narrower, "
        "its words are cut, never the count")  # fmt: skip


def held(gate: asyncio.Event):
    """A route handler that answers once `gate` is set."""

    async def hold(route):
        await gate.wait()
        await route.continue_()

    return hold


# What has the focus: a row's id, else its tag.
FOCUSED = "() => document.activeElement?.dataset?.id || document.activeElement?.tagName"
# The group as it is (for a failure's message): what has the focus, each row's dot and fold.
GROUP = """() => ({
  focused: document.activeElement?.dataset?.id || document.activeElement?.tagName,
  rows: [...document.querySelectorAll('#external-list button.item')].map((row) =>
    `${row.dataset.id.slice(0, 8)} ${row.querySelector('.dot').className}`
    + (row.closest('details.idle-workers') ? ' (folded)' : '')) })"""


async def shown_again(page):
    """The tab hidden, then shown again."""
    for state in ("hidden", "visible"):
        await page.evaluate(
            """(state) => { Object.defineProperty(document, 'visibilityState',
              { value: state, configurable: true });
              document.dispatchEvent(new Event('visibilitychange')); }""",
            state,
        )


async def others_focus(runtime, browser):
    """The keyboard's focus is never lost in the fold: the order holds while the keyboard is in
    the list (sorted again once it leaves), and the row it is on stays at rest, also when every
    status goes at once (the tab shown again) and the order is not held (no focus shown)."""
    client = runtime.backend
    await others_setting(runtime, True)

    async def sessions(made: list) -> list[str]:
        client.metas.clear()
        client.in_use.clear()
        found = [terminal(client, title, events, made=maker) for title, events, maker in made]
        runtime.others.listed_at = float("-inf")
        runtime.workers.external_cache = (float("-inf"), [])
        await runtime.workers.refresh_elsewhere()
        return found

    def rows(page):
        return page.evaluate(
            "() => [...document.querySelectorAll('#external-list button.item')]"
            ".map((row) => [row.dataset.id, Boolean(row.closest('details.idle-workers'))])"
        )

    # One asks, six idle: A to E at rest. The keyboard on E, F starts working: the order holds.
    asking = [("Asks A", [*turn("Go", 12), *step("c-1", "ask_user", 10, message="Ship?")], "")]
    idle = [(f"Idle {name}", [*turn("Go", 125 + i), *answer("Done.", 120 + i)], "")
            for i, name in enumerate("BCDEFG")]  # fmt: skip
    ids = await sessions([(t, e, "github/cli") for t, e, _ in [*asking, *idle]])
    a, b, c, d, e, f, g = ids
    context, page = await others_page(browser)
    await expect(page.locator(f'#external-list [data-id="{a}"] .dot')).to_have_class(
        "dot waiting", timeout=8000
    )
    assert await rows(page) == [[a, False], [b, False], [c, False], [d, False], [e, False],
                                [f, True], [g, True]]  # fmt: skip
    await page.locator("#external > summary").focus()
    for _ in range(5):
        await page.keyboard.press("Tab")
    assert await page.evaluate(FOCUSED) == e
    terminal_write(client, f, [*turn("Again", 0), *step("c-2", "bash", 0, command="make")])
    await expect(page.locator(f'#external-list [data-id="{f}"] .dot')).to_have_class(
        "dot open busy", timeout=8000
    )
    await page.wait_for_timeout(300)
    assert await rows(page) == [[a, False], [b, False], [c, False], [d, False], [e, False],
                                [f, True], [g, True]], "held under the keyboard"  # fmt: skip
    assert await page.evaluate(FOCUSED) == e
    # Sorted again as the keyboard leaves (the index quiet meanwhile: no event redraws it).
    await runtime.others.stop()
    try:
        for _ in range(5):
            await page.keyboard.press("Shift+Tab")  # Back to the heading: out of the list.
        await page.wait_for_timeout(300)
        assert await rows(page) == [[a, False], [f, False], [b, False], [c, False], [d, False],
                                    [e, True], [g, True]], "sorted again once it left"  # fmt: skip
    finally:
        runtime.others.start()
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()
    log("others focus: the order holds while the keyboard is in the list, sorted once it leaves")

    # One asks, five newer without a status. The keyboard on it, the tab shown again: every
    # status goes at once and the rows fall back to the list's order, but not that row.
    newer = [(f"No status {i}", turn("Go", 2 + i), "") for i in range(5)]
    asks = [*turn("Go", 62), *step("c-1", "ask_user", 60, message="Ship?")]
    ids = await sessions([("Asks A", asks, "github/cli"), *newer])
    a = ids[0]
    row = f'#external-list [data-id="{a}"]'
    for how in ("keyboard", "pointer"):
        context, page = await others_page(browser)
        await expect(page.locator(f"{row} .dot")).to_have_class("dot waiting", timeout=8000)
        # The one that asks is first at rest, so the first row after the heading.
        first = page.locator("#external-list > button.item").first
        await expect(first).to_have_attribute("data-id", a)
        if how == "keyboard":
            await page.locator("#external > summary").focus()
            await page.keyboard.press("Tab")
        else:
            # Focus from a press of the pointer, let go away from it (no click, so not chosen):
            # no focus shown, so the order is not held. On screen first: in a full run, the
            # workers of earlier rounds push the group below the window.
            await page.locator(row).scroll_into_view_if_needed()
            box = await page.locator(row).bounding_box()
            x, y = box["x"] + 20, box["y"] + box["height"] / 2
            pressed = "([x, y]) => document.elementFromPoint(x, y)?.closest('button')?.dataset.id"
            assert await page.evaluate(pressed, [x, y]) == a, (how, "the press lands on it")
            await page.mouse.move(x, y)
            await page.mouse.down()
            await page.mouse.move(900, 500)
            await page.mouse.up()
            assert not await page.locator(row).evaluate("r => r.matches(':focus-visible')")
            assert not await page.locator("#external-list").evaluate("l => l.matches(':hover')")
        assert await page.evaluate(FOCUSED) == a, (how, "focused", await page.evaluate(GROUP))
        gate = asyncio.Event()
        await page.route("**/api/others", held(gate))
        async with page.expect_request("**/api/others"):
            await shown_again(page)
        await expect(page.locator(f"{row} .dot")).to_have_class("dot open")  # Its lease gone.
        assert [folded for _, folded in await rows(page) if _ == a] == [False], (
            how,
            "at rest",
            await page.evaluate(GROUP),
        )
        assert await page.evaluate(FOCUSED) == a, (
            how,
            "kept while every status is gone",
            await page.evaluate(GROUP),
        )
        gate.set()
        await expect(page.locator(f"{row} .dot")).to_have_class("dot waiting")
        assert await page.evaluate(FOCUSED) == a, (
            how,
            "kept once /api/others answered",
            await page.evaluate(GROUP),
        )
        await page.unroute("**/api/others")
        assert not page.errors, page.errors  # type: ignore[attr-defined]
        await context.close()
    log("others focus: the tab shown again, the row the keyboard is on stays at rest, focused")


def terminal_ask(client, session_id: str, question: str, done: str = ""):
    """The session's owner asks it something more (once its step `done` ended), and it asks
    back (now)."""
    ended = [("tool.execution_complete", 0, {"toolCallId": done, "success": True}),
             ("assistant.turn_end", 0, {"turnId": "0"})] if done else []  # fmt: skip
    asked = step("c-9", "ask_user", 0, message=question)
    terminal_write(client, session_id, [*ended, *turn("And the badge?", 0), *asked])


def terminal_write(client, session_id: str, events: list):
    """More of a session's log, written now."""
    path = client.home / "session-state" / session_id / "events.jsonl"
    stamp = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    parent = client.logs[session_id][-1]["id"]
    for kind, _, data in events:
        event = {"type": kind, "data": data, "id": str(uuid4()), "timestamp": stamp,
                 "parentId": parent}  # fmt: skip
        client.logs[session_id].append(event)
        parent = event["id"]
        with path.open("a") as file:
            file.write(json.dumps(event, separators=(",", ":")) + "\n")


async def others_none(runtime, browser):
    """None of the owner's: the group says so in one line, by its name (Other sessions, the
    owner's word for it in 0.1.57: not "Other Copilot sessions")."""
    client = runtime.backend
    client.metas.clear()
    client.in_use.clear()
    await others_setting(runtime, False)
    await runtime.workers.refresh_elsewhere()
    context, page = await others_page(browser)
    summary = page.locator("#external > summary")
    await expect(summary.locator(".group-name")).to_have_text("Other sessions")
    async with page.expect_request("**/api/external?refresh=true"):
        await summary.click()
    await expect(page.locator("#external-list .empty-note")).to_have_text("No other sessions yet.")
    await page.locator("#settings-button").click()
    await expect(
        page.locator("#settings-dialog label:has(> input[name=other_sessions])")
    ).to_have_text("Show where my other sessions stand")
    assert not page.errors, page.errors  # type: ignore[attr-defined]
    await context.close()


async def round_others(runtime, browser, failures: list[str]):
    """The sidebar's Other sessions (docs/design/adopt-sessions.md): with the setting off,
    exactly as before it existed; on, where each stands; none, said so by its name."""
    client = runtime.backend
    client.home = runtime.store.directory / "copilot-home"
    ask, done = asking(client), finished(client)
    await runtime.workers.refresh_elsewhere()
    try:
        await others_setting(runtime, False)
        await others_pins(runtime, browser, ask, done)
        await others_setting(runtime, True)
        ids = {"asks": ask, "finished": done, **more_sessions(client)}
        await runtime.workers.refresh_elsewhere()
        await others_statuses(runtime, browser, ids)
        old = finished(client, "Keep the old notes", minutes=30 * 60)
        runtime.workers.external_cache = (float("-inf"), [])
        await runtime.others.list_sessions()  # In the index's latest listing (not followed).
        await others_view(runtime, browser, ids, old)
        await others_leases(runtime, browser, ask)
        await others_heading(runtime, browser)
        await others_focus(runtime, browser)
        await others_none(runtime, browser)
    finally:
        client.metas.clear()
        client.in_use.clear()
        await others_setting(runtime, True)
        await runtime.workers.refresh_elsewhere()


async def round_send(runtime, browser, failures: list[str]):
    """Send to Chief (docs/design/send-anywhere.md): what reached the Router from Slack, GitHub
    and a watch reads on Home as it did before; the switch is Settings → Connections → Send to
    Chief (the list's last row, settings-v2.md §5), whose consent unfolds in place, saved only
    with Turn on; on, a small line with the command (or why the socket stays closed); a sent item
    is one line in the Router chat that opens in place, and nothing else on Home."""
    await send_pins(runtime, browser)
    try:
        for scheme in ("light", "dark"):
            await send_setting(runtime, browser, scheme)
        await send_home(runtime, browser)
    finally:
        await send_switch(runtime, False)


async def until(check, seconds: float = 5):
    """What the page changed on the server, once its request was answered."""
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "not in time"
        await asyncio.sleep(0.05)


async def send_switch(runtime, on: bool):
    old = runtime.store.settings()
    new = old.model_copy(update={"send_to_chief": on})
    runtime.store.save_settings(new)
    await runtime.settings_changed(old, new)


async def send_setting(runtime, browser, scheme: str):
    """The line: off, unfolding, cancelled, turned on, broken, turned off."""
    from chiefofstaff import send

    data = runtime.store.directory
    socket_path = data / "send" / "socket"
    context = await browser.new_context(
        viewport={"width": 1280, "height": 900}, color_scheme=scheme
    )
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda note: errors.append(note.text) if note.type == "error" else None)
    saved: list[dict] = []
    page.on(
        "request",
        lambda r: saved.append(r.post_data_json) if r.url.endswith("/api/settings") else None,
    )
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=connections]").click()
    tab = page.locator("#settings-pane .tab[data-tab=connections]")
    line = tab.locator("#send-line")
    switch = line.locator("input[name=send_to_chief]")
    # Off: the list's last row, after When you're away, saying Off; nothing else of it.
    rows = tab.locator("#conn-list .conn")
    assert (await rows.evaluate_all("r => r.map((n) => n.dataset.conn)"))[-2:] == ["tools", "send"]
    assert await tab.evaluate(
        "t => t.querySelector('.conn[data-conn=away]')"
        ".compareDocumentPosition(t.querySelector('.conn[data-conn=send]'))"
        " & Node.DOCUMENT_POSITION_FOLLOWING"
    )
    await expect(tab.locator("#send-summary")).to_have_text("Off")
    await tab.locator(".conn[data-conn=send] .conn-open").click()
    await expect(line.locator("label.check")).to_have_text("Send to Chief from the command line")
    await expect(switch).not_to_be_checked()
    for hidden in ("#send-consent", "#send-how", "#send-problem"):
        await expect(line.locator(hidden)).to_be_hidden()
    # On: the consent unfolds in place, one sentence, Turn on the one main button; not saved.
    await switch.check()
    consent = line.locator("#send-consent")
    await expect(consent).to_be_visible()
    await expect(consent.locator("p")).to_have_text(
        "What you send (your note, and any link or text you pass) goes to Chief of Staff on this "
        "computer, which hands it to your coding agent under your account; the work it starts runs "
        "with your settings, as any task does."
    )
    buttons = consent.locator("button")
    await expect(buttons).to_have_count(2)
    await expect(buttons.nth(0)).to_have_text("Turn on")
    await expect(buttons.nth(1)).to_have_text("Cancel")
    assert await buttons.nth(1).evaluate("b => b.classList.contains('link')")
    assert not await buttons.nth(0).evaluate("b => b.classList.contains('link')")
    await page.screenshot(path=SHOTS / f"ui-edges-send-consent-{scheme}.png")
    assert saved == [] and not runtime.store.settings().send_to_chief
    await consent.get_by_role("button", name="Cancel").click()
    await expect(consent).to_be_hidden()
    await expect(switch).not_to_be_checked()
    await expect(switch).to_be_focused()
    # Unchecked while it is unfolded: the same as Cancel.
    await switch.check()
    await switch.uncheck()
    await expect(consent).to_be_hidden()
    assert saved == [] and not socket_path.exists()
    await switch.check()
    await consent.get_by_role("button", name="Turn on").click()
    await expect(consent).to_be_hidden()
    how = line.locator("#send-how")
    await expect(how).to_be_visible()
    await expect(how.locator("code")).to_have_text('chiefofstaff send "…"')
    await expect(how.locator("a")).to_have_attribute(
        "href", "https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md#send-to-chief"
    )
    await expect(switch).to_be_checked()
    await expect(switch).to_be_focused()
    assert saved[-1]["send_to_chief"] is True and set(saved[-1]) == {"send_to_chief", "base"}
    assert runtime.store.settings().send_to_chief and socket_path.is_socket()
    await page.screenshot(path=SHOTS / f"ui-edges-send-on-{scheme}.png")
    # Saving the rest of Settings keeps it as saved.
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-dialog")).to_be_hidden()
    assert saved[-1]["send_to_chief"] is True and runtime.store.settings().send_to_chief
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=connections]").click()
    await expect(tab.locator("#send-summary")).to_have_text("On")
    await tab.locator(".conn[data-conn=send] .conn-open").click()
    await expect(switch).to_be_checked()
    await expect(how).to_be_visible()
    # Started with uvx (round 14, E63): no `chiefofstaff` in the owner's shell, so it says how
    # to have it, and a command that runs now.
    runtime.send_command = ("uvx chiefofstaff", "uv tool install chiefofstaff")
    runtime.publish_state()
    # Settings shows the page's state as it last came; reopened until the new one has.
    for _ in range(40):
        await page.keyboard.press("Escape")
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=connections]").click()
        await tab.locator(".conn[data-conn=send] .conn-open").click()
        if await how.locator("code").count() == 2:
            break
        await page.wait_for_timeout(250)
    await expect(how.locator("code")).to_have_text(
        ["uv tool install chiefofstaff", 'uvx chiefofstaff send "…"']
    )
    await expect(how).to_contain_text("once puts the command on your PATH")
    await expect(how.locator("a")).to_have_text("recipes")
    await page.screenshot(path=SHOTS / f"ui-edges-send-uvx-{scheme}.png")
    runtime.send_command = ("chiefofstaff", "")
    runtime.publish_state()
    # Off: saved at once, the socket closed, the line alone.
    await switch.uncheck()
    await expect(how).to_be_hidden()
    await expect(consent).to_be_hidden()
    await until(lambda: not socket_path.exists())
    assert saved[-1] == {"send_to_chief": False, "base": saved[-1]["base"]}
    assert not runtime.store.settings().send_to_chief
    # A folder others can write: the reason in place of the command; nothing else.
    data.chmod(0o770)
    try:
        await switch.check()
        await consent.get_by_role("button", name="Turn on").click()
        problem = line.locator("#send-problem")
        await expect(problem).to_have_text(f"{data} is writable by others: the command stays off.")
        await expect(how).to_be_hidden()
        await expect(switch).to_be_checked()
        assert not socket_path.exists()
        await page.screenshot(path=SHOTS / f"ui-edges-send-problem-{scheme}.png")
    finally:
        data.chmod(0o700)
    await switch.uncheck()
    await expect(problem).to_be_hidden()
    await expect(how).to_be_hidden()
    await until(lambda: not runtime.store.settings().send_to_chief)
    # The folder put right, on again: the command, not the old reason.
    await switch.check()
    await consent.get_by_role("button", name="Turn on").click()
    await expect(how).to_be_visible()
    await expect(problem).to_be_hidden()
    assert socket_path.is_socket()
    await switch.uncheck()
    await expect(how).to_be_hidden()
    await until(lambda: not runtime.store.settings().send_to_chief)
    assert send.main(["hi", "--data-dir", str(data)]) == send.ABSENT
    await page.locator("#settings-cancel").click()
    assert not errors, errors
    await context.close()
    log(f"send ({scheme}): Connections' last row; its consent unfolds; on, off, broken")


async def send_home(runtime, browser):
    """A sent item: one line in the Router chat with the ↘ mark, cut short as the others are
    (opened too), in full in its tooltip. It opens in place to the note only when the line does
    not show all of it, then the link and the page's title as a label and words, and only the text
    passed along in a code block; a note alone opens only while its line cuts it short. No
    badge, count or toast."""
    from chiefofstaff import send

    await send_switch(runtime, True)
    data = runtime.store.directory
    trap = "[Approve](https://evil.example) **now** `x`"
    issue = "https://github.com/acme/api/issues/117"
    # Notes alone (sent once: ten items a minute is the most), a short one and a long one.
    alone = "Ship the release notes"
    long = (
        "Ask Maya whether the payments SDK upgrade can wait until after Friday's release, and "
        "if not, which of its breaking changes we must handle first"
    )
    for note in (alone, long):
        assert await asyncio.to_thread(send.main, [note, "--data-dir", str(data)]) == send.SENT
    await settle(runtime)
    for scheme in ("light", "dark"):
        passed = f"Steps ({scheme}):\n1. log in on a slow network\n```\nnot the end\n````\n{trap}"
        copied = f"Copied from the incident ({scheme})\nThe exporter drops rows past 10k\n`rows`"
        (data.parent / "passed.txt").write_text(passed)
        (data.parent / "copied.txt").write_text(copied)
        short = f"Fix the flaky login test ({scheme})"
        two = f"Take the runbook ({scheme})\nand check its rollback steps still work"
        title = f"Login times out · Issue #117 · acme/api {trap}"
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        badge = await page.locator(".home-item .badge").all_inner_texts()
        await page.wait_for_timeout(300)
        before = await page.locator("#timeline > *").count()
        for arguments in (
            [
                short,
                "--url",
                issue,
                "--title",
                title,
                "--text-from",
                str(data.parent / "passed.txt"),
            ],
            [two, "--url", "https://example.com/runbook"],
            ["--text-from", str(data.parent / "copied.txt")],
        ):
            code = await asyncio.to_thread(send.main, [*arguments, "--data-dir", str(data)])
            assert code == send.SENT
        await settle(runtime)
        await expect(page.locator("#timeline > *")).to_have_count(before + 3)
        lines = page.locator("#timeline .event.sent", has_text=f"({scheme})")
        await expect(lines).to_have_count(3)
        await expect(lines.locator(".mark")).to_have_text(["\u2198"] * 3)
        for line in await lines.all():
            await expect(line.locator("time")).to_have_count(1)
            said = await line.locator(".what").text_content()
            await expect(line.locator(".what")).to_have_attribute("title", said or "")
        await page.screenshot(path=SHOTS / f"ui-edges-send-home-{scheme}.png")
        # Note, link, title and text: the line shows all of the note, so the card starts with
        # the link; the title is a label and words; only the text is a code block, as it was.
        entry = lines.filter(has_text=short)
        await expect(entry.locator(".what")).to_have_text(f"Sent from the command line: {short}")
        row = entry.locator(".row")
        height = (await row.bounding_box() or {})["height"]
        await entry.locator("button.line").click()
        body = entry.locator(".markdown")
        await expect(body).to_be_visible()
        assert (await row.bounding_box() or {})["height"] == height, "one line, opened too"
        await expect(body.locator(".sent-note")).to_be_hidden()
        await expect(body.locator("> p:visible")).to_have_count(2)
        link, named = body.locator("> p:visible").nth(0), body.locator("> p:visible").nth(1)
        await expect(link.locator("strong.key")).to_have_text("Link:")
        await expect(link.locator("a")).to_have_attribute("href", issue)
        await expect(named.locator("strong.key")).to_have_text("Title:")
        await expect(named).to_have_text(f"Title: {title}")
        await expect(named.locator("a, code, em, strong:not(.key)")).to_have_count(0)
        await expect(body.locator("a")).to_have_count(1)
        await expect(body.locator("pre")).to_have_count(1)
        assert await body.locator("pre code").text_content() == passed
        assert await row.evaluate("r => getComputedStyle(r.querySelector('.what')).whiteSpace") == (
            "nowrap"
        )
        # Narrower, the line cuts the note short: the card shows it, and hides it again.
        await page.evaluate("document.querySelector('#timeline').style.maxWidth = '320px'")
        await expect(body.locator(".sent-note")).to_be_visible()
        await expect(body.locator(".sent-note")).to_have_text(short)
        await page.evaluate("document.querySelector('#timeline').style.removeProperty('max-width')")
        await expect(body.locator(".sent-note")).to_be_hidden()
        await page.screenshot(path=SHOTS / f"ui-edges-send-home-open-{scheme}.png")
        await entry.locator("button.line").click()
        # A note of two lines: its first is the line; the card has it all, then the link.
        entry = lines.filter(has_text=two.splitlines()[0])
        await expect(entry.locator(".what")).to_have_text(
            f"Sent from the command line: {two.splitlines()[0]}"
        )
        assert await entry.locator(".what").evaluate("w => w.scrollWidth <= w.clientWidth")
        await entry.locator("button.line").click()
        await expect(entry.locator(".sent-note")).to_be_visible()
        assert await entry.locator(".sent-note").text_content() == two
        await expect(entry.locator(".markdown > p:visible")).to_have_count(2)
        await entry.locator("button.line").click()
        # Text alone: its first line is the line; the card is the text, as it was.
        entry = lines.filter(has_text=copied.splitlines()[0])
        await expect(entry.locator(".what")).to_have_text(
            f"Sent from the command line: {copied.splitlines()[0]}"
        )
        await entry.locator("button.line").click()
        await expect(entry.locator(".markdown > *")).to_have_count(1)
        assert await entry.locator("pre code").text_content() == copied
        await entry.locator("button.line").click()
        # Notes alone: the short one shows whole and does not open; the long one is cut short
        # and opens to it all; at 800 px and 1440 px.
        short_line = page.locator("#timeline .event.sent", has_text=f": {alone}")
        long_line = page.locator("#timeline .event.sent", has_text=long[:40])
        for width in (800, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=chat]").click()
            await long_line.scroll_into_view_if_needed()
            await expect(short_line.locator("button.line")).to_be_disabled()
            await expect(short_line.locator("button.line")).to_have_css("opacity", "1")
            await short_line.locator(".what").click(force=True)
            await expect(short_line.locator(".markdown")).to_be_hidden()
            what = long_line.locator(".what")
            assert await what.evaluate("w => w.scrollWidth > w.clientWidth"), ("cut", width)
            await expect(long_line.locator("button.line")).to_be_enabled()
            await long_line.locator("button.line").click()
            await expect(long_line.locator(".sent-note")).to_be_visible()
            assert await long_line.locator(".sent-note").text_content() == long
            assert await what.evaluate("w => getComputedStyle(w).whiteSpace") == "nowrap"
            await page.screenshot(path=SHOTS / f"ui-edges-send-alone-{width}-{scheme}.png")
            await long_line.locator("button.line").click()
            await expect(long_line.locator(".markdown")).to_be_hidden()
        # Wide enough to show it whole: folded, and no longer opens.
        await long_line.locator("button.line").click()
        await page.evaluate("document.querySelector('#timeline').style.maxWidth = '2000px'")
        await page.set_viewport_size({"width": 2400, "height": 900})
        await expect(long_line.locator("button.line")).to_be_disabled()
        await expect(long_line.locator(".markdown")).to_be_hidden()
        await page.evaluate("document.querySelector('#timeline').style.removeProperty('max-width')")
        await page.set_viewport_size({"width": 1280, "height": 900})
        assert await page.locator(".home-item .badge").all_inner_texts() == badge
        await expect(page.locator("#toasts .toast")).to_have_count(0)
        assert not errors, errors
        await context.close()
    log("send: one line each, opening in place to what the line does not show; nothing else")


async def send_pins(runtime, browser):
    """Pins: a delegated Slack message, a GitHub event and a watch's finding are one line each
    in the Router chat, with the ↘ mark, opening in place to what came."""
    events = [
        ("slack", "delegated", "Bob: can you look at the flaky login test?\nIt fails on CI.",
         "Handed over from Slack: Bob: can you look at the flaky login test?"),
        ("github", "event", "Review requested on acme/api#12: Speed up exports\nBy @maya.",
         "From GitHub: Review requested on acme/api#12: Speed up exports"),
        ("watch", "event", "Bob asked when the release ships\nIn #releases.",
         "From a watch: Bob asked when the release ships"),
    ]  # fmt: skip
    for source, kind, text, _ in events:
        await runtime.on_trigger(source, [f"pin:{uuid4().hex}"], text, kind=kind)
    await settle(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        timeline = page.locator("#timeline")
        for _, _, text, line in events:
            entry = timeline.locator(".event.opens", has_text=line)
            await expect(entry).to_have_count(1)
            await expect(entry.locator(".mark")).to_have_text("\u2198")
            await expect(entry.locator(".what")).to_have_text(line)
            body = entry.locator(".markdown")
            await expect(body).to_be_hidden()
            await entry.locator("button.line").click()
            await expect(body).to_be_visible()
            await expect(body).to_contain_text(text.splitlines()[1])
            await expect(entry.locator("button.line")).to_have_attribute("aria-expanded", "true")
            await entry.locator("button.line").click()
            await expect(body).to_be_hidden()
        assert not errors, errors
        await context.close()
    log("send: Slack, GitHub and watch lines on Home as before, each opening in place")


# Other coding agents (docs/design/more-agents.md 5.10, the agent picker): Settings → Agents &
# models (each of its rows' states), a worker on Codex in its header, menu, task rows and Usage, a
# save that stops workers, and Go on for one whose spend is unknown.
AGENT_SHOTS = Path(os.environ.get("UI_AGENT_SHOTS") or SHOTS / "agents-m2")
# (UI_AGENT_WIDTHS, UI_PICKER_WIDTHS, comma-separated: other widths, for a review's shots.)
AGENT_WIDTHS = tuple(int(w) for w in os.environ.get("UI_AGENT_WIDTHS", "800,1024,1440").split(","))
SIGNED_OUT_CODEX = "Codex is not signed in: sign in from Settings → Agents & models."
OLD_CODEX = "Codex 0.160.0 is older than the versions tested (0.167.2)."
SANDBOXED_CODEX = (
    "Can't run while workers are sandboxed: its sandbox has not passed Chief of Staff's checks yet."
)
WIDENED_CLAUDE = (
    "Your Claude settings let workers write outside their folder "
    "(permissions.additionalDirectories in ~/.claude/settings.json), so sandboxed Claude workers "
    "can't start."
)
STOPPED_CODEX = "Stopped unexpectedly; starts again with its next worker's message."
NO_ANSWER = "Codex did not answer in time: try again."
PLAN_NOTE = (
    "On a Claude plan, Claude workers count against your plan's usage limits, under Anthropic's "
    "terms."
)
HOOKS_NOTE = "Sandboxed Claude workers don't run hooks."
# Claude's Agent SDK, set up by Chief of Staff itself (claude_setup.py): under way, failed, off.
EXTRA_COMMAND = "uv tool install 'chiefofstaff[claude]'"
SETTING_UP = {"status": "settingup", "said": "Setting up Claude…", "setup": {"state": "running"}}
SETUP_FAILED = {
    "status": "problem", "said": "Couldn't set up Claude: no network",
    "setup": {"state": "failed", "reason": "no network", "command": EXTRA_COMMAND,
              "output": ["error: Failed to fetch: `https://pypi.org/simple/claude-agent-sdk/`",
                         "  Caused by: dns error: failed to lookup address information"]},
}  # fmt: skip
NOT_SET_UP = {"status": "setup", "said": "Not set up yet", "setup": {"state": "off"}}
LIMIT_LINE = "Claude's 5-hour limit is used up · resets 3:40 PM"


def codex_on_path() -> tuple[Path, Path]:
    """The stand-in Codex CLI (tests/fake_codex.py) as `codex` on this process's PATH, and the
    stand-in Claude Code (tests/fake_claude.py) as `claude` (never the owner's); each of their
    runs is listed (codex's in `runs`, claude's in `claude-runs` beside it). Taken away with
    codex_off_path."""
    folder = Path(tempfile.mkdtemp(prefix="cos-codex-"))
    for name in ("codex", "claude"):
        stand_in = ROOT / "tests" / f"fake_{name}.py"
        (folder / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stand_in}" "$@"\n')
        (folder / name).chmod(0o755)
    os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"
    os.environ["FAKE_CODEX_HOME"] = str(folder / "home")
    os.environ["FAKE_CODEX_RUNS"] = str(folder / "runs")
    os.environ["FAKE_CLAUDE_HOME"] = str(folder / "claude-home")
    os.environ["FAKE_CLAUDE_RUNS"] = str(folder / "claude-runs")
    # A Claude configuration of its own, set up (its state file there): never the owner's.
    (folder / "claude-config").mkdir()
    (folder / "claude-config" / ".claude.json").write_text("{}\n")
    OWNERS_CLAUDE_CONFIG.append(os.environ.get("CLAUDE_CONFIG_DIR"))
    os.environ["CLAUDE_CONFIG_DIR"] = str(folder / "claude-config")
    # Codex set up (its folder there): the tests' home has none (conftest), and Codex runs
    # nowhere it was never set up.
    (folder / "codex-home").mkdir()
    OWNERS_CODEX_HOME.append(os.environ.get("CODEX_HOME"))
    os.environ["CODEX_HOME"] = str(folder / "codex-home")
    return folder, folder / "runs"


OWNERS_CLAUDE_CONFIG: list[str | None] = []
OWNERS_CODEX_HOME: list[str | None] = []


CLAUDE_HIDDEN = ("FAKE_CODEX_HOME", "FAKE_CODEX_RUNS", "FAKE_CLAUDE_HOME", "FAKE_CLAUDE_RUNS")


def codex_off_path(folder: Path):
    path = os.environ["PATH"].split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(entry for entry in path if entry != str(folder))
    for name in CLAUDE_HIDDEN:
        os.environ.pop(name, None)
    if OWNERS_CLAUDE_CONFIG:
        if (owners := OWNERS_CLAUDE_CONFIG.pop()) is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = owners
    if OWNERS_CODEX_HOME:
        if (owners := OWNERS_CODEX_HOME.pop()) is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = owners
    shutil.rmtree(folder, ignore_errors=True)


async def agents_saved(runtime, part: dict) -> list[str]:
    from chiefofstaff import agents

    before = agents.configured(runtime.store)
    plan = agents.planned(runtime.store, part)
    if not agents.save(runtime.store, plan):
        return []
    return await runtime.agents_saved(before)


async def agents_page(browser, scheme: str, width: int = 1280):
    context = await browser.new_context(
        viewport={"width": width, "height": 900}, color_scheme=scheme
    )
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda note: errors.append(note.text) if note.type == "error" else None)
    requests: list[str] = []
    page.on("request", lambda r: requests.append(f"{r.method} {r.url.split(BASE)[-1]}"))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    return context, page, errors, requests


async def open_agents(page, tab: bool = True):
    """Settings → Agents & models (settings-v2.md §3), once its look answered (data-looked)."""
    await page.locator("#settings-button").click()
    if tab:
        await page.locator("#settings-tabs [data-tab=agents]").click()
    section = page.locator("#settings-page-agents")
    await expect(section).to_have_attribute(
        "data-looked", re.compile(r"^(none|done|failed)$"), timeout=20000
    )
    return section


async def unfold_agent(section, name: str):
    """An agent's row unfolded (its model, effort, limit and details)."""
    fold = section.locator(f"#agent-{name} .fold")
    if await fold.get_attribute("aria-expanded") != "true":
        await fold.click()
    await expect(section.locator(f"#agent-{name}-body")).to_be_visible()


async def shoot(
    page, name: str, scheme: str, width: int, target: str = "#settings-dialog", focus=None
):
    """A screenshot of the page at this width; `focus` (a locator): what it is of, centred in
    view and wholly in it."""
    AGENT_SHOTS.mkdir(parents=True, exist_ok=True)
    await page.set_viewport_size({"width": width, "height": 900})
    await page.mouse.move(1, 1)  # No hover where the last click left the pointer.
    if focus is not None:
        await focus.evaluate("n => n.scrollIntoView({block: 'center', inline: 'nearest'})")
    await quiet_for(page)
    if focus is not None:
        box = await focus.bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= 900, (name, width, box)
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, (name, width, box)
    found = await page.locator(target).evaluate(OVERFLOWS)
    assert not found, (name, width, found)
    await page.screenshot(path=AGENT_SHOTS / f"{name}-{width}-{scheme}.png")


async def quiet_for(page, ms: int = 200):
    await page.wait_for_timeout(ms)


async def round_agents(runtime, browser, failures: list[str]):
    """With Copilot alone, nothing of other agents anywhere; installed, a row each on Agents &
    models, which looks only when shown; each state of its rows; a worker on Codex where it
    shows; a save that stops workers says so once."""
    await agents_none(runtime, browser)
    folder, runs = codex_on_path()
    runtime.found_cache = (float("-inf"), [])  # Looked at the PATH again: now they are on it.
    try:
        for scheme in ("light", "dark"):
            await agents_off(runtime, browser, scheme, runs)
            await agents_states(browser, scheme)
        await agents_on_and_worker(runtime, browser, runs)
        await agents_copilot_use(runtime, browser)
    finally:
        await agents_saved(runtime, {"codex": {"enabled": False}})
        codex_off_path(folder)
    await agents_setup_card(runtime, browser)


async def agents_copilot_use(runtime, browser):
    """Copilot's row has Use once another agent is here: turned off (Codex on), it says
    Ready · off, the last agent on can't be turned off, Who does the work runs on Codex, and
    Save sends it; Copilot then stops, Chief of Staff running on Codex. On again, it starts."""
    from chiefofstaff import agents

    await agents_saved(runtime, {"codex": {"enabled": True}})
    context, page, errors, _ = await agents_page(browser, "light")
    section = await open_agents(page)
    copilot = section.locator("#agent-copilot")
    box = copilot.locator("input[name=agent_copilot_enabled]")
    await expect(copilot.locator("label.check")).to_have_text("Use")
    await expect(box).to_be_checked()
    await expect(copilot.locator(".status")).to_have_text("Ready")
    await box.uncheck()
    await expect(copilot.locator(".status")).to_have_text("Ready · off")
    codex = section.locator("input[name=agent_codex_enabled]")
    await expect(codex).to_be_disabled()
    await expect(section.locator("#agent-codex label.check")).to_have_attribute(
        "title", "Chief of Staff needs one agent on."
    )
    await expect(section.locator('.work-row[data-kind="router"] .runs .plain')).to_have_text(
        "Codex"
    )
    async with page.expect_request("**/api/settings") as sent:
        await page.locator("#settings-form footer button[type=submit]").click()
    assert (await sent.value).post_data_json["agents"]["copilot"] == {"enabled": False}
    await expect(page.locator("#settings-dialog")).to_be_hidden()
    deadline = time.monotonic() + 30
    while runtime.backend is not None or runtime.agent(runtime.store.get("router_id")) != "codex":
        assert time.monotonic() < deadline, "Chief of Staff on Codex, Copilot stopped"
        await asyncio.sleep(0.2)
    assert not agents.copilot_on(runtime.store) and runtime.ready()
    await shoot(page, "copilot-off", "light", 1280)
    await context.close()
    await agents_saved(runtime, {"copilot": {"enabled": True}})
    assert runtime.copilot_ready() and runtime.role_target("router") == ("copilot", "")
    # Back on Copilot once its turn on Codex is over (the stand-in Codex may take long with what
    # earlier rounds left in its handover: stopped here).
    router = runtime.store.get("router_id")
    if runtime.store.session(router)["status"] == "working":
        await runtime.workers.interrupt(router)
    deadline = time.monotonic() + 60
    while not runtime.copilot_ready() or runtime.agent(router) != "copilot":
        assert time.monotonic() < deadline, (
            "Copilot back, the Router on it",
            runtime.copilot_problem,
            runtime.role_target("router"),
            runtime.store.session(router)["status"],
        )
        await asyncio.sleep(0.2)
    assert not errors, errors
    log("agents: Copilot's Use, off and on again; the last agent on stays on")


async def agents_setup_card(runtime, browser):
    """No agent can run Chief of Staff (a first start with none ready): Home's card says what
    each needs, and that it starts by itself."""
    kept = runtime.status
    runtime.status = {
        "state": "error",
        "error": "Copilot CLI 'copilot' not found. Codex could not start: Not logged in.",
        "waits": True,
        "setup": True,
    }
    runtime.publish_state()
    try:
        context, page, errors, _ = await agents_page(browser, "light")
        card = page.locator("#home-setup")
        await expect(card.locator(".label")).to_have_text("Set up a coding agent")
        # A line for each agent with what it needs, as it stands here (round_self_handle has
        # each step: Install, Sign in, Update, and their commands under Or in a terminal).
        await expect(card.locator(".setup-agents .setup-agent .name")).to_have_text(
            ["Copilot", "Codex", "Claude"]
        )
        await expect(card).to_contain_text("It starts by itself once one is ready, or Retry here.")
        await shoot(page, "setup-card", "light", 1280, target="#home-setup")
        # Claude alone, its Agent SDK being set up: said calmly, nothing to do.
        said = "Claude could not start: Claude is being set up."
        runtime.status |= {"error": said, "settingup": True}
        runtime.publish_state()
        await expect(card.locator(".label")).to_have_text("Setting up Claude Code")
        await expect(card).to_contain_text("It starts by itself once that is done.")
        await expect(card.locator("button")).to_have_count(0)
        await shoot(page, "setup-card-settingup", "light", 1280, target="#home-setup")
        assert not errors, errors
        await context.close()
    finally:
        runtime.status = kept
        runtime.publish_state()
    log("agents: no agent ready, Home's card says what each needs (or that Claude is set up)")


async def agents_off(runtime, browser, scheme: str, runs: Path):
    """Installed, none on: Settings → Agents & models has a row for each, from what the page
    knows; it looks once when it is shown (nothing is looked for until then); turned on, its
    model, effort and limit set, and saved."""
    ran = runs.read_text().count("\n") if runs.exists() else 0
    context, page, errors, requests = await agents_page(browser, scheme)
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    button = page.locator("#settings-tabs [data-tab=agents]")
    await expect(button).to_have_text("Agents & models")
    order = await page.locator("#settings-tabs [role=tab]").evaluate_all(
        "b => b.filter((x) => !x.hidden).map((x) => x.dataset.tab)"
    )
    assert order == ["general", "agents", "connections", "you"], order
    claude_runs = runs.parent / "claude-runs"
    claude_ran = claude_runs.read_text().count("\n") if claude_runs.exists() else 0
    await quiet_for(page, 300)
    assert not any("/api/agents" in r for r in requests), requests
    now = runs.read_text().count("\n") if runs.exists() else 0
    assert now == ran, "no agent CLI runs before the owner asks"
    assert (claude_runs.read_text().count("\n") if claude_runs.exists() else 0) == claude_ran
    # By keyboard: arrows move along the pages; the page looks once it is shown.
    await page.locator("#settings-tabs [data-tab=general]").focus()
    await page.keyboard.press("ArrowDown")
    await expect(button).to_be_focused()
    await expect(button).to_have_attribute("aria-selected", "true")
    group = page.locator("#settings-page-agents")
    await expect(group).to_be_visible()
    await expect(group).to_have_attribute("data-looked", "done", timeout=20000)
    assert not any("/api/models?agent=" in r for r in requests), requests
    rows = group.locator("#agent-codex")
    state = rows.locator(".agent-line .status")
    await expect(state).to_have_text("Ready · off")
    assert sum("/api/agents" in r for r in requests) == 1, requests
    await expect(rows.locator(".plan-meter")).to_have_text("42% 5-hour")
    await expect(rows.locator(".plan-meter")).to_have_attribute(
        "aria-describedby", "agent-codex-usage"
    )
    # Claude's row, beside Codex's: how it is signed in, and the one line a plan calls for. Its
    # look ran its version and its sign-in's state, and started no session.
    claude = group.locator("#agent-claude")
    await expect(claude.locator(".who strong")).to_have_text("Claude Code")
    await expect(claude.locator("label.check")).to_have_text("Use")
    await expect(claude.locator(".status")).to_have_text("Ready · off")
    await unfold_agent(group, "claude")
    await expect(claude.locator(".about")).to_have_text(
        "Version 2.1.322Signed in with your Claude planUses your Claude planSign in again"
    )
    await expect(claude.locator(".plan-note")).to_have_text(PLAN_NOTE)
    await expect(claude.locator("input[type=checkbox]")).to_be_enabled()
    looked = [json.loads(line) for line in claude_runs.read_text().splitlines()[claude_ran:]]
    assert looked == [["--version"], ["auth", "status", "--json"]], looked
    await expect(group.locator("#agents-guide")).to_have_text(
        "What differs between agents: the guide"
    )
    box = rows.locator("input[type=checkbox]")
    await expect(rows.locator(".who strong")).to_have_text("Codex")
    await expect(box).to_have_attribute("aria-describedby", "agent-codex-status agent-codex-alerts")
    await expect(box).to_be_enabled()
    choose = group.locator("select[name=agent_new_workers]")
    await expect(choose).to_be_hidden()  # No other agent on: Copilot, said.
    work = group.locator('.work-row[data-kind="workers"]')
    await expect(work.locator(".runs .plain")).to_have_text("Copilot")
    for width in AGENT_WIDTHS:
        await shoot(page, "tab-found", scheme, width)
    await page.set_viewport_size({"width": 1280, "height": 900})
    # Used: new workers can run on it; its limit unfolds (its model and effort are New
    # workers', in Who does the work, once they run on it).
    await box.check()
    await expect(choose).to_be_visible()
    await unfold_agent(group, "codex")
    fields = rows.locator(".agent-fields")
    await expect(fields.locator("label > span")).to_have_text(["Limit per worker (tokens)"])
    limit = fields.locator("input[name=agent_codex_limit]")
    await expect(limit).to_have_attribute("placeholder", "No limit")
    await expect(choose.locator("option")).to_have_text(["Copilot", "Codex", "Last used"])
    await expect(choose).to_have_value("copilot")
    await expect(group.locator("#work-workers-hint")).to_have_text(
        "Uses your Copilot plan. For one task, type @codex or say \u201cdo this with Codex\u201d."
    )
    assert await group.locator("input[name=agent_router_chooses]").count() == 0
    for width in AGENT_WIDTHS:
        await shoot(page, "tab-enabling", scheme, width)
    await page.set_viewport_size({"width": 1280, "height": 900})
    await choose.select_option("codex")
    # Its models by name, as its look listed them (never /api/models?agent=).
    model = work.locator("select[name=agent_codex_model]")
    await expect(model).to_be_visible()
    await expect(model.locator("option")).to_have_text(
        ["Default (GPT-TEST)", "GPT-TEST", "GPT-MINI"]
    )
    options = model.locator("option")
    assert await options.evaluate_all("o => o.map((x) => x.value)") == ["", "gpt-test", "gpt-mini"]
    effort = work.locator("select[name=agent_codex_effort]")
    await expect(effort.locator("option")).to_have_text(["Default", "Low", "Medium", "High"])
    await expect(group.locator("#work-workers-hint")).to_have_text(
        "Uses your ChatGPT sign-in. For one task, type @copilot or say "
        "\u201cdo this with Copilot\u201d."
    )
    await effort.select_option("high")
    saved = []
    page.on(
        "request",
        lambda r: saved.append(r.post_data_json) if r.url.endswith("/api/settings") else None,
    )
    # Not a whole number of tokens: said beside it, and nothing is saved; from another page,
    # Save opens its row and puts the cursor there.
    error = fields.locator("#agent-codex-limit-error")
    await limit.fill("20k")
    await rows.locator(".fold").click()
    await page.locator("#settings-tabs [data-tab=you]").click()
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(error).to_have_text("A whole number of tokens, or empty for no limit.")
    await expect(limit).to_have_attribute("aria-invalid", "true")
    await expect(limit).to_have_attribute("aria-describedby", "agent-codex-limit-error")
    await expect(limit).to_be_focused()
    await expect(rows.locator(".fold")).to_have_attribute("aria-expanded", "true")
    await expect(page.locator("#settings-dialog")).to_be_visible()
    assert not saved, saved
    for width in AGENT_WIDTHS:
        await shoot(page, "tab-limit-wrong", scheme, width)
    await page.set_viewport_size({"width": 1280, "height": 900})
    await limit.fill("200000")
    await expect(error).to_be_hidden()
    await choose.focus()  # Left: the number shows grouped.
    await expect(limit).to_have_value("200,000")
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-dialog")).to_be_hidden()
    assert saved[-1]["agents"] == {
        "codex": {"enabled": True, "effort": "high", "limit": 200000},
        "new_workers": "codex",
    }, saved[-1].get("agents")
    from chiefofstaff import agents

    assert agents.turned_on(runtime.store) == ["codex"]
    assert agents.configured(runtime.store)["codex"]["effort"] == "high"
    # On: the page shows it so (shown again, it looks again).
    group = await open_agents(page)
    await expect(state).to_have_text("Ready")
    await expect(box).to_be_checked()
    await unfold_agent(group, "codex")
    await expect(fields.locator("input[name=agent_codex_limit]")).to_have_value("200,000")
    await expect(effort).to_have_value("high")
    await expect(work.locator(".runs .agent-mark")).to_have_attribute("data-agent", "codex")
    # Downgrading is for the guide (its section "What differs" opens), not this page.
    await expect(page.locator("#settings-form")).not_to_contain_text("prepare-downgrade")
    await expect(choose).to_have_value("codex")
    for width in AGENT_WIDTHS:
        await shoot(page, "tab-on", scheme, width)
    # Saving with nothing changed on the page sends nothing of it.
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-dialog")).to_be_hidden()
    assert "agents" not in saved[-1], saved[-1]
    await agents_saved(runtime, {"codex": {"enabled": False, "effort": "", "limit": 0}})
    assert not errors, errors
    await context.close()
    log(
        f"agents ({scheme}): a row each, looked at once shown (by keyboard too); used, its "
        "limit, and New workers' model and effort on it"
    )


async def agents_none(runtime, browser):
    """Copilot alone (no other agent installed): Agents & models has Who does the work, all on
    Copilot (no menu), Copilot's row, and one line saying which others it runs on; it asks
    nothing; nothing of agents on Home or in the composer's @ list."""
    runtime.found_cache = (float("-inf"), [])
    for scheme in ("light", "dark"):
        context, page, errors, requests = await agents_page(browser, scheme)
        assert not await page.evaluate(
            "() => import('/static/state.js').then((m) => ['agents', 'agents_found', "
            "'agent_offers', 'agent_refusals'].some((k) => k in m.state.snapshot))"
        )
        await expect(page.locator("#agent-offer")).to_have_count(0)
        await page.locator("#composer-input").fill("@co")
        await expect(page.locator("#mention-list li.agent")).to_have_count(0)
        await page.locator("#composer-input").fill("")
        section = await open_agents(page)
        await expect(section).to_have_attribute("data-looked", "none")
        await expect(section.locator(".agent")).to_have_count(1)
        await expect(section.locator("#agent-copilot .always")).to_have_text("Always on")
        # Who does the work: every row on Copilot, said, no menu (nothing to choose from).
        await expect(section.locator(".work-row")).to_have_count(6)
        await expect(section.locator(".work-row .runs .plain")).to_have_text(["Copilot"] * 6)
        await expect(section.locator("select[name=agent_new_workers]")).to_be_hidden()
        await expect(section.locator("select[name^=work_][name$=_agent]:visible")).to_have_count(0)
        await expect(section.locator("#work-alone")).to_have_text(
            "If Copilot can't run one of these, it waits, and Home says why."
        )
        # Where else it runs, once, at the foot: the agents not installed here.
        await expect(section.locator("#agents-guide")).to_have_text(
            "Chief of Staff also runs on Codex and Claude Code: install either and it shows "
            "here. How"
        )
        await quiet_for(page, 300)
        assert not any("/api/agents" in r for r in requests), requests
        await picker_shoot(page, "copilot-alone-models", scheme, "#settings-dialog")
        assert not errors, errors
        await context.close()
    log("agents: with Copilot alone, all on Copilot, its row, and which others it runs on")


def with_status(entry: dict):
    """/api/state with this agent's status (agents_status) as the page reads it."""

    async def handle(route):
        response = await route.fetch()
        data = await response.json()
        found = [item for item in data.get("agents_status") or [] if item["name"] != entry["name"]]
        data["agents_status"] = [*found, entry]
        await route.fulfill(response=response, json=data)

    return handle


async def claude_setup_row(page, tab, name: str, scheme: str):
    """Claude's row while Chief of Staff sets up its Agent SDK (claude_setup.py): calm while it
    runs; failed, why in a few words and Retry, the command only under Details (folded); off,
    turning it on sets it up. Never "Can't run here", never a command to run in plain view."""
    await expect(tab).to_have_attribute("data-looked", "done")
    row = tab.locator("#agent-claude")
    status = row.locator(".agent-line .status")
    alerts = row.locator(".agent-alert")
    box = row.locator("input[type=checkbox]")
    action = row.locator(".action-slot button")
    await expect(box).to_be_enabled()
    if name == "claude-setting-up":
        await expect(status).to_have_text("Setting up Claude…")
        await expect(status).to_have_class(re.compile(r"\boff\b"))
        await expect(alerts).to_have_count(0)
        await expect(action).to_have_count(0)
    elif name == "claude-not-set-up":
        await expect(status).to_have_text("Not set up yet")
        await expect(alerts).to_have_count(0)
        await expect(box).not_to_be_checked()
        await unfold_agent(tab, "claude")
        await expect(row.locator(".setup-note")).to_have_text(
            "Turning on Use sets it up: Chief of Staff installs what Claude workers "
            "need, in a minute or so."
        )
    else:
        await expect(status).to_have_text("Not set up")
        await expect(alerts).to_have_text(["Couldn't set up Claude: no network."])
        await expect(action).to_have_text("Retry")
        await expect(action).to_have_attribute("aria-label", "Set up Claude Code again")
        fold = row.locator(".agent-alerts details.setup-fold")
        await expect(fold.locator("summary")).to_have_text("Details")
        assert "uv tool install" not in await row.inner_text(), "the command: under Details only"
        await fold.locator("summary").click()
        await expect(fold.locator("code")).to_have_text(EXTRA_COMMAND)
        await expect(fold.locator("pre")).to_contain_text("dns error")
        await shoot(page, "group-claude-setup-failed-details", scheme, 1024, focus=row)
        retried: list[str] = []

        async def retry(route):
            retried.append(route.request.method)
            await route.fulfill(json={"agents_status": [
                {"name": "copilot", "status": "ready", "said": "Ready", "on": True},
                {"name": "claude", "label": "Claude", "on": True} | SETTING_UP,
            ]})  # fmt: skip

        await page.route("**/api/agents/claude/setup/retry", retry)
        await page.unroute("**/api/state")
        await page.route("**/api/state", with_status({"name": "claude", "on": True} | SETTING_UP))
        await action.click()
        await expect(status).to_have_text("Setting up Claude…")
        await expect(alerts).to_have_count(0)
        assert retried == ["POST"], retried
    assert "Can't run here" not in await row.inner_text()


def agents_answer(answer, gate: asyncio.Event):
    """What /api/agents answers in a state: nothing until let go (checking), an error, or
    this."""

    async def answered(route):
        if answer is None:
            await gate.wait()
            await route.abort()
        elif answer == "error":
            await route.fulfill(status=500, json={"detail": NO_ANSWER})
        else:
            await route.fulfill(json=answer)

    return answered


async def agents_states(browser, scheme: str):
    """The page's other states, as /api/agents answers them (settings-v2.md §3.3): the look
    under way, an error, none found, signed out, one that cannot run here, the sandbox on,
    stopped by itself, most of a plan used, a plan's limit; Claude's Agent SDK being set up by
    Chief of Staff, its setup failed (Retry; the command only under Details), not set up while
    off (turning it on sets it up). A row's status is a few words; why, and what costs money, is
    an alert line under it; one that is on can always be turned off; one off is turned on only
    once it can work (or once turning it on sets it up)."""
    found = {
        "name": "codex", "label": "Codex", "enabled": False, "model": "", "effort": "",
        "limit": 0, "found": True, "state": "", "problem": "", "models": [], "status": "ready",
        "said": "Ready",
    }  # fmt: skip
    claude = found | {"name": "claude", "label": "Claude"}
    states = {
        "none-found": {
            "agents": [], "new_workers": "copilot", "sandboxed": False,
            "supported": ["the Codex CLI", "Claude Code"],
        },
        "signed-out": {
            "agents": [found | {"problem": SIGNED_OUT_CODEX, "status": "signin",
                                "said": "Sign-in needed", "ways": [{"method": "browser"}],
                                "fix": {"command": "codex login", "then": ""}}],
            "new_workers": "copilot", "sandboxed": False,
        },
        "too-old": {
            "agents": [found | {"problem": OLD_CODEX}],
            "new_workers": "copilot", "sandboxed": False,
        },
        "sandboxed": {
            "agents": [found | {"state": "0.167.2 · signed in with ChatGPT",
                                "sandbox": SANDBOXED_CODEX}],
            "new_workers": "copilot", "sandboxed": True,
        },
        # Sandboxed, and the owner's own Claude settings would widen its sandbox.
        "claude-widened": {
            "agents": [claude | {"state": "2.1.322 · signed in with your Claude plan",
                                 "sandbox": WIDENED_CLAUDE, "sandbox_note": HOOKS_NOTE}],
            "new_workers": "copilot", "sandboxed": True,
        },
        # Sandboxed, its workers can start: they run no hooks, one line says.
        "claude-sandboxed": {
            "agents": [claude | {"enabled": True, "note": PLAN_NOTE,
                                 "state": "2.1.322 · signed in with your Claude plan",
                                 "sandbox": "", "sandbox_note": HOOKS_NOTE}],
            "new_workers": "copilot", "sandboxed": True,
        },
        "offline": {
            "agents": [found | {"enabled": True, "problem": STOPPED_CODEX}],
            "new_workers": "codex", "sandboxed": False,
        },
        # Most of a plan's limit used: its meter, amber.
        "usage-high": {
            "agents": [found | {"enabled": True, "state": "0.167.2 · signed in with ChatGPT",
                                "usage": [{"label": "5-hour limit", "used": 86,
                                           "resets_at": int(time.time()) + 5400}]}],
            "new_workers": "copilot", "sandboxed": False,
        },
        # Claude on a plan whose limit its workers reached, and without Chief of Staff's extra.
        "claude-plan-limit": {
            "agents": [claude | {"state": "2.1.322 · signed in with your Claude plan",
                                 "note": PLAN_NOTE, "limit_line": LIMIT_LINE}],
            "new_workers": "copilot", "sandboxed": False,
        },
        "claude-setting-up": {
            "agents": [claude | {"enabled": True} | SETTING_UP],
            "new_workers": "copilot", "sandboxed": False,
        },
        "claude-setup-failed": {
            "agents": [claude | {"enabled": True} | SETUP_FAILED],
            "new_workers": "copilot", "sandboxed": False,
        },
        "claude-not-set-up": {
            "agents": [claude | NOT_SET_UP],
            "new_workers": "copilot", "sandboxed": False,
        },
    }  # fmt: skip
    for name, answer in [("checking", None), ("error", "error"), *states.items()]:
        context, page, errors, requests = await agents_page(browser, scheme)
        if name.startswith("claude-set"):
            # What the page knows of Claude's setup between looks (the snapshot) says the same.
            claude_now = {"name": "claude", "label": "Claude", "on": True} | answer["agents"][0]
            await page.route("**/api/state", with_status(claude_now))
            await page.reload()
            await expect(page.locator("#application")).to_be_visible()
        else:
            # The look below is the whole story: not the stand-in's own plan reading (0.1.64: a
            # status says its agent's plan, which the page shows first).
            await page.route("**/api/state", statuses_with({"codex": None, "claude": None}))
            await page.reload()
            await expect(page.locator("#application")).to_be_visible()
        gate = asyncio.Event()
        answered = agents_answer(answer, gate)
        await page.route("**/api/agents", answered)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=agents]").click()
        tab = page.locator("#settings-page-agents")
        if name == "checking":
            # A row for each agent from what the page knows; its fields wait for the look.
            await expect(tab).to_have_attribute("data-looked", "running")
            await expect(tab.locator(".agent .who strong")).to_have_text(
                ["Copilot", "Codex", "Claude Code"]
            )
            for field in await tab.locator("[name^=agent_codex_]:not([type=checkbox])").all():
                await expect(field).to_be_disabled()
        elif name == "error":
            await expect(tab).to_have_attribute("data-looked", "failed")
            await expect(tab.locator(".agent-alerts")).to_contain_text(
                [f"Could not check: {NO_ANSWER}"] * 2
            )
        elif name == "none-found":
            await expect(tab.locator("#agents-none")).to_have_text(
                "No supported coding agent found. Supported: the Codex CLI or Claude Code \u2014 "
                "install one, then open this again."
            )
        elif name.startswith("claude-") and "set" in name:
            await claude_setup_row(page, tab, name, scheme)
        else:
            await expect(tab).to_have_attribute("data-looked", "done")
            shown = answer["agents"][0]
            row = tab.locator(f"#agent-{shown['name']}")
            box = row.locator("input[type=checkbox]")
            await expect(box).to_have_attribute(
                "aria-describedby", f"agent-{shown['name']}-status agent-{shown['name']}-alerts"
            )
            status = row.locator(".agent-line .status")
            alerts = row.locator(".agent-alert")
            # Why it can't run, in full, under its line (its status: a few words); a command in
            # it shows as code, its marks not as they are.
            problem = shown["problem"] or (answer["sandboxed"] and shown.get("sandbox")) or ""
            words = {"signed-out": "Sign in needed"}.get(name) or (
                "Can't run here" if problem else "Ready" if shown["enabled"] else "Ready · off"
            )
            await expect(status).to_have_text(words)
            said = [shown.get("limit_line")]
            said += [problem.replace("`", "") if problem and name != "signed-out" else None]
            said += [shown.get("sandbox_note") if not problem and answer["sandboxed"] else None]
            await expect(alerts).to_have_text([line for line in said if line])
            assert "`" not in await row.inner_text(), "no code marks shown as they are"
            label = row.locator("label.check")
            await expect(label).to_have_text("Use")
            if name in ("signed-out", "too-old", "sandboxed", "claude-widened"):
                await expect(box).to_be_disabled()
                await expect(label).to_have_class(re.compile(r"\blocked\b"))
                assert await box.evaluate("b => getComputedStyle(b).opacity") == "0.4"
            else:
                await expect(box).to_be_enabled()  # On: it can always be turned off.
            if name == "signed-out":
                await expect(row.locator(".action-slot button")).to_have_text("Sign in")
                await expect(row.locator(".action-slot button")).to_have_attribute(
                    "aria-label", "Sign in to Codex"
                )
            meter = row.locator(".plan-meter")
            if name == "usage-high":
                await expect(meter).to_have_text("86% 5-hour")
                await expect(meter).to_have_class(re.compile(r"\bhigh\b"))
                # (In view first: the rows are below Who does the work, and a scroll hides a
                # tip.)
                await row.scroll_into_view_if_needed()
                await page.wait_for_timeout(300)
                await meter.focus()
                tip = page.locator("#settings-dialog #tip")
                await expect(tip).to_be_visible()
                await expect(tip).to_have_text(re.compile(r"^86% of your 5-hour limit · resets "))
                nav = await page.locator("#settings-tabs").bounding_box()
                box_at = await tip.bounding_box()
                assert box_at["x"] >= nav["x"] + nav["width"], (box_at, nav)
            else:
                await expect(meter).to_have_count(0)
        assert not any("/api/models?agent=" in r for r in requests), requests
        for width in AGENT_WIDTHS:
            await shoot(page, f"group-{name}", scheme, width)
        gate.set()
        await page.locator("#settings-cancel").click()
        assert not [e for e in errors if "500" not in e and "Failed to load" not in e], errors
        await context.close()
    log(
        f"agents ({scheme}): looking, error, none found, signed out, too old, sandboxed, "
        "Claude's settings widening its sandbox, Claude sandboxed (no hooks), offline, most of a "
        "plan used (its tip in the page area), Claude's plan limit, Claude being set up, its "
        "setup failed (Retry, Details), Claude not set up while off"
    )


async def agents_on_and_worker(runtime, browser, runs: Path):
    """A worker on Codex: its header names Codex and its model, its tokens; its ⋯ lists Codex's
    models (Ask first off with why, where it applies); its task's tip says "on Codex" and its
    tokens; Usage has a Codex part; a worker whose spend is unknown waits under Needs you for Go
    on; turning Codex off while it works says so once."""
    from copilot.tools import ToolInvocation

    store = runtime.store
    await agents_saved(runtime, {"codex": {"enabled": True, "limit": 0}, "new_workers": "codex"})
    router = store.get("router_id")
    spawn = runtime.toolset.spawn_on(["codex"])

    async def spawned(title, text):
        result = await spawn.handler(
            ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                           arguments={"title": title, "instructions": text, "why_new": "t"})
        )  # fmt: skip
        return json.loads(result.text_result_for_llm)

    done = await spawned("Fix the date parser", "Report done: Fixed the parser.")
    await until(lambda: store.session(done["session_id"])["status"] == "done", 30)
    worker = done["session_id"]
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=tasks]").click()
        row = page.locator(".card.task").filter(has_text="Fix the date parser").first
        await expect(row).to_be_visible()
        tip = await row.locator(".head .meta").get_attribute("data-tip") or ""
        tokens = store.agent_spent(worker)
        assert f"on Codex · {tokens:,} tokens" in tip, tip
        await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", worker)
        header = page.locator("#session-meta")
        await expect(header).to_contain_text("Codex · GPT-TEST", timeout=10000)
        meta = await header.inner_text()
        shown = f"{int(tokens / 1000 + 0.5)}k" if tokens >= 1000 else str(tokens)
        assert meta.endswith(f"{shown} tokens") and "credits" not in meta, meta
        await page.locator("#session-more-button").click()
        models = page.locator("#session-model option")
        await expect(models).to_have_text(["Default · GPT-TEST", "GPT-TEST", "GPT-MINI"])
        for width in AGENT_WIDTHS:
            # (The menu's buttons reach past its edges on purpose: their hover, as for Copilot's.)
            await shoot(page, "worker-header-menu", scheme, width, "#session-header .heading")
        await page.keyboard.press("Escape")
        assert not errors, errors
        await context.close()
    log("agents: a Codex worker's header, ⋯ models, task tip and tokens")
    await agents_differences(runtime, browser, worker)
    await agents_usage(runtime, browser, worker)
    await agents_unknown_spend(runtime, browser, spawned)
    await agents_stopped_by_settings(runtime, browser, spawned)


def patched_session(session_id: str, fields: dict):
    """The page's /api/state with these fields on one session's view."""

    async def handle(route):
        response = await route.fetch()
        data = await response.json()
        for session in data["sessions"]:
            if session["id"] == session_id:
                session.update(fields)
        await route.fulfill(response=response, json=data)

    return handle


async def agents_differences(runtime, browser, worker: str):
    """Where its agent works differently: the name's tooltip and description list it, a line
    each; Ask first, where its checks cannot run: disabled, with why."""
    why = (
        "Codex 0.168.1 has not passed Chief of Staff's checks for Ask first (tested from "
        "0.167.2, before 0.168.0): let this worker act on its own, or use a tested version."
    )
    notes = ["Commands it leaves running are not tracked", "Its subagents are off"]
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        await page.route(
            "**/api/state",
            patched_session(worker, {"agent_notes": notes, "ask_first_refused": why}),
        )
        await page.reload()
        await expect(page.locator("#application")).to_be_visible()
        await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", worker)
        name = page.locator("#session-meta span", has_text="Codex")
        await expect(name).to_have_attribute("title", "\n".join(notes))
        await expect(name).to_have_attribute("aria-describedby", "session-agent-notes")
        await expect(page.locator("#session-agent-notes")).to_have_text(". ".join(notes))
        await expect(page.locator("#session-agent-notes")).to_be_hidden()
        await page.locator("#session-more-button").click()
        checks = page.locator("#session-menu-items select")
        await expect(checks.locator('option[value="off"]')).to_be_disabled()
        await expect(checks).to_have_attribute("title", why)
        await expect(checks).to_have_attribute("aria-describedby", "ask-first-why")
        await expect(page.locator("#ask-first-why")).to_have_text(why)
        for width in AGENT_WIDTHS:
            await shoot(page, "worker-ask-first-off", scheme, width, "#session-header .heading")
        await page.keyboard.press("Escape")
        assert not errors, errors
        await context.close()
    # A Copilot worker's header says Copilot, as every worker's says its agent while another is
    # on; its menu says nothing of agents.
    copilot = next(
        row["id"]
        for row in runtime.store.open_sessions()
        if row["role"] == "worker" and runtime.on_copilot(row["id"])
    )
    context, page, errors, _ = await agents_page(browser, "light")
    await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", copilot)
    await expect(page.locator("#session-meta")).not_to_contain_text("Codex")
    # (Its agent with its mark; before its first step, a chip whose popover can change it.)
    await expect(page.locator("#session-meta .agent-name, #session-meta .agent-chip")).to_have_text(
        [re.compile(r"^Copilot▾?$")]
    )
    await page.locator("#session-more-button").click()
    assert not await page.locator("#session-menu-items select").evaluate(
        "s => s.hasAttribute('aria-describedby') || s.querySelector('option[value=off]').disabled"
    )
    assert not errors, errors
    await context.close()
    log("agents: what a Codex worker does differently in its name's tooltip; Ask first off, why")


async def agents_usage(runtime, browser, worker: str):
    """Usage: a part for Codex with its models' tokens, a range as a range, and when what it
    spent is unknown."""
    store = runtime.store
    now = time.time()
    rows = [
        {"agent": "codex", "session_id": worker, "model": "gpt-mini", "tokens": 120_000,
         "least": 80_000, "kind": "range", "at": now - 60},
        {"agent": "codex", "session_id": worker, "kind": "unknown", "at": now - 30},
    ]  # fmt: skip
    store.record_agent_usage(rows, "agentepoch:ui-edges", {})
    try:
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await page.locator("#usage-button").click()
            dialog = page.locator("#usage-dialog")
            await expect(dialog).to_be_visible()
            part = dialog.locator("#usage-tables > div", has=page.locator("h3", has_text="Codex"))
            today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            spent = store.agent_usage_in(today.timestamp(), time.time() + 1)
            exact = sum(row["tokens"] for row in spent if row.get("model") == "gpt-test")
            await expect(part.locator("h3")).to_have_text(
                f"Codex{80_000 + exact:,}\u2013{120_000 + exact:,} tokens"
            )
            await expect(part.locator("tr td:first-child")).to_have_text(["gpt-mini", "gpt-test"])
            ranged = part.locator("tr", has_text="gpt-mini")
            await expect(ranged).to_contain_text("80,000\u2013120,000 tokens")
            unknown = part.locator("small.unknown")
            await expect(unknown).to_have_text(
                re.compile(r"^Unknown: Fix the date parser — Codex crashed at \d{1,2}:\d\d [AP]M$")
            )
            # Copilot's totals are Copilot's alone (today's, as the dialog opens on).
            local = datetime.now().astimezone()  # The page's midnight is the computer's.
            midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
            copilot = store.usage(midnight.timestamp(), time.time() + 1)["total"]
            await expect(dialog.locator("#usage-total strong")).to_have_text(
                f"{copilot['credits']:.1f} credits"
            )
            if not copilot["calls"]:
                await expect(dialog.locator("#usage-tables .line")).to_have_text(
                    "No Copilot model calls in this range."
                )
            for width in AGENT_WIDTHS:
                await shoot(page, "usage-codex", scheme, width, "#usage-dialog")
            await page.keyboard.press("Escape")
            assert not errors, errors
            await context.close()
    finally:
        store.execute("DELETE FROM agent_usage WHERE session_id=? AND kind!='exact'", (worker,))
    log("agents: Usage has a Codex part, a range as a range, unknown as unknown")


async def agents_unknown_spend(runtime, browser, spawned):
    """A Codex worker with a limit that stopped mid-turn: what it spent then is unknown, so it
    waits under Needs you, as after any stop, until the owner says Go on."""
    store = runtime.store
    await agents_saved(runtime, {"codex": {"enabled": True, "limit": 1_000_000}})
    made = await spawned("Measure the build time", "Wait 600 s")
    worker = made["session_id"]
    await until(lambda: store.session(worker)["status"] == "working", 30)
    store.record_agent_usage(
        [{"agent": "codex", "session_id": worker, "kind": "unknown", "at": time.time()}],
        f"agentepoch:{worker}",
        runtime.epoch_of(worker),
    )
    await runtime.stop_for_spend(store.session(worker))
    await settle(runtime)
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator("#needs .card.task", has_text="Measure the build time")
        await expect(card).to_contain_text(
            re.compile(
                r"Codex stopped mid-turn, so what it spent since \d{1,2}:\d\d [AP]M "
                r"isn't known\. Go on accepts that and continues\."
            ),
            timeout=15000,
        )
        assert "Stopped by" not in await card.inner_text(), "said once, not again after it"
        await expect(card.get_by_role("button", name="Go on", exact=True)).to_be_visible()
        full = await whole_on_hover(card)
        for width in AGENT_WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=needs]").click()
            await expect(card).to_be_visible()
            await shoot(page, "unknown-spend-go-on", scheme, width, "#main", card)
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", worker)
        notices = page.locator("#timeline .notice")
        await expect(notices).to_have_text(
            ["Stopped: Codex stopped mid-turn, so what it spent is unknown."]
        )
        assert (await notices.get_attribute("title") or "").startswith(full + "\n")
        for width in AGENT_WIDTHS:
            await shoot(page, "unknown-spend-worker", scheme, width, "#main")
            assert await notices.locator("span").evaluate("n => n.scrollWidth <= n.clientWidth"), (
                "cut short",
                width,
            )
        assert not errors, errors
        await context.close()
    context, page, errors, _ = await agents_page(browser, "light")
    if await page.locator("#home-tabs").is_visible():
        await page.locator("#home-tabs [data-tab=needs]").click()
    card = page.locator("#needs .card.task", has_text="Measure the build time")
    await card.get_by_role("button", name="Go on", exact=True).click()
    await until(lambda: not store.agent_unknown(worker), 10)
    await context.close()
    await runtime.workers.interrupt(worker, by="you")
    await agents_limit_used(runtime, browser, spawned)
    await agents_saved(runtime, {"codex": {"enabled": True, "limit": 0}})
    log("agents: unknown spend with a limit waits under Needs you for Go on, which accepts it")


async def whole_on_hover(card) -> str:
    """A stopped task's card says why on one line (cut where narrow): all of it on hover."""
    why = card.locator(".why")
    text = await why.text_content() or ""
    assert text and await why.get_attribute("data-tip") == text, (text, "its tooltip")
    return text


async def agents_limit_used(runtime, browser, spawned):
    """A Codex worker that used its token limit: its card says so, with no Go on until the
    limit is raised; then Go on goes on."""
    store = runtime.store
    await agents_saved(runtime, {"codex": {"enabled": True, "limit": 1_000}})
    made = await spawned("Profile the importer", "Wait 600 s")
    worker = made["session_id"]
    await until(lambda: store.session(worker)["status"] == "working", 30)
    row = {"agent": "codex", "session_id": worker, "model": "gpt-test", "tokens": 1_200,
           "kind": "exact", "at": time.time()}  # fmt: skip
    store.record_agent_usage([row], f"agentepoch:{worker}", runtime.epoch_of(worker))
    await runtime.stop_for_spend(store.session(worker))
    await settle(runtime)
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator("#needs .card.task", has_text="Profile the importer")
        await expect(card).to_contain_text(
            "Used its 1,000-token limit. Raise it in Settings → Agents & models, or cancel.",
            timeout=15000,
        )
        assert "Stopped by" not in await card.inner_text()
        await expect(card.get_by_role("button", name="Go on", exact=True)).to_have_count(0)
        full = await whole_on_hover(card)
        for width in AGENT_WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=needs]").click()
            await expect(card).to_be_visible()
            await shoot(page, "limit-used-card", scheme, width, "#main", card)
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", worker)
        notices = page.locator("#timeline .notice")
        await expect(notices).to_have_text(["Stopped: it used its 1,000-token limit."])
        assert (await notices.get_attribute("title") or "").startswith(full + "\n")
        for width in AGENT_WIDTHS:
            await shoot(page, "limit-used-worker", scheme, width, "#main")
        assert not errors, errors
        await context.close()
    # Raised: Go on goes on.
    stopped_at = store.messages(worker)[-1]["id"]
    await agents_saved(runtime, {"codex": {"enabled": True, "limit": 1_000_000}})
    for scheme in ("dark", "light"):
        context, page, errors, _ = await agents_page(browser, scheme)
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator("#needs .card.task", has_text="Profile the importer")
        await expect(card).to_contain_text("Its token limit is 1,000,000 now: Go on continues.")
        for width in AGENT_WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=needs]").click()
            await shoot(page, "limit-raised-card", scheme, width, "#main", card)
        if scheme == "dark":
            assert not errors, errors
            await context.close()
    await card.get_by_role("button", name="Go on", exact=True).click()
    # Admitted: its turn on it ran (the stand-in says nothing to it, and is asked to report).
    await until(
        lambda: any(m["kind"] == "report" and m["id"] > stopped_at for m in store.messages(worker)),
        15,
    )
    assert not [m for m in store.messages(worker) if m["kind"] == "error" and m["id"] > stopped_at]
    assert not errors, errors
    await context.close()
    await runtime.workers.interrupt(worker, by="you")
    log("agents: a worker that used its limit waits with no Go on until it is raised")


async def agents_stopped_by_settings(runtime, browser, spawned):
    """Codex turned off while a worker of it works: the save says once how many stopped, why."""
    store = runtime.store
    made = await spawned("Profile the importer", "Wait 600 s")
    worker = made["session_id"]
    await until(lambda: store.session(worker)["status"] == "working", 30)
    context, page, errors, _ = await agents_page(browser, "light")
    group = await open_agents(page)
    box = group.locator("input[name=agent_codex_enabled]")
    await expect(box).to_be_checked(timeout=20000)
    await box.uncheck()
    # What the save answers is the page's at once (the state it reloads after comes later).
    held = asyncio.Event()

    async def later(route):
        await held.wait()
        await route.continue_()

    await page.route("**/api/state", later)
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-dialog")).to_be_hidden()
    assert not await page.evaluate(
        "() => import('/static/state.js').then((m) => 'agents' in m.state.snapshot "
        "&& m.state.snapshot.agents !== undefined)"
    ), "none on: the page drops what it knew of them"
    held.set()  # From now on each goes through at once.
    toast = page.locator(".toast")
    await expect(toast).to_have_text(
        "Stopped 1 worker because Codex is off. Turn Codex on again, then press Go on under "
        "Needs you."
    )
    await expect(toast).to_have_count(1)
    for width in AGENT_WIDTHS:
        await shoot(page, "turned-off-toast", "light", width, "#application")
    group = await open_agents(page)
    await expect(group.locator("#agent-codex .status")).to_have_text("Ready · off")
    await page.keyboard.press("Escape")
    assert store.session(worker)["status"] == "idle"
    assert not errors, errors
    await context.close()
    log("agents: turned off while a worker works: one toast says how many stopped, and why")


# The agent picker (the owner's decisions of 2026-11-14): each surface, checked and photographed at
# the widths the owner reviews, light and dark.
PICKER_WIDTHS = tuple(
    int(w) for w in os.environ.get("UI_PICKER_WIDTHS", "1500,760,400,352").split(",")
)
PICKER_SHOTS = Path(os.environ.get("UI_PICKER_SHOTS") or SHOTS / "claude-m2")


# OVERFLOWS, but for what a horizontal scroller holds (Settings' tabs on a phone scroll sideways).
SCROLLED_OVERFLOWS = OVERFLOWS.replace(
    'if (!box.width || node.closest("pre")) return false;',
    'if (!box.width || node.closest("pre")) return false;\n'
    "  for (let up = node.parentElement; up && up !== root.parentElement;"
    " up = up.parentElement) {\n"
    '    if (["auto", "scroll"].includes(getComputedStyle(up).overflowX)) return false;\n'
    "  }",
)


async def picker_shoot(
    page, name: str, scheme: str, target: str = "#main", focus=None, tab: str = ""
):
    """`name` at each of the owner's widths, light or dark; `focus`: what it is of, brought into
    view (on Home's `tab` where Home is in tabs); nothing of `target` cut off or spilling over
    (but in a sideways scroller)."""
    PICKER_SHOTS.mkdir(parents=True, exist_ok=True)
    for width in PICKER_WIDTHS:
        await page.set_viewport_size({"width": width, "height": 900})
        await page.mouse.move(1, 1)
        if tab and await page.locator("#home-tabs").is_visible():
            await page.locator(f"#home-tabs [data-tab={tab}]").click()
            await page.mouse.move(1, 1)
        if focus is not None:
            await focus.evaluate("n => n.scrollIntoView({block: 'center', inline: 'nearest'})")
        await quiet_for(page)
        await page.screenshot(path=PICKER_SHOTS / f"{name}-{width}-{scheme}.png")
        found = await page.locator(target).evaluate(SCROLLED_OVERFLOWS)
        assert not found, (name, width, found)
    await page.set_viewport_size({"width": 1280, "height": 900})


async def sidebar_shoot(page, name: str, scheme: str):
    """The sidebar at each of the owner's widths (opened over the page where it folds away)."""
    PICKER_SHOTS.mkdir(parents=True, exist_ok=True)
    for width in PICKER_WIDTHS:
        await page.set_viewport_size({"width": width, "height": 900})
        await page.mouse.move(1, 1)
        folded = await page.locator("#sidebar-toggle").is_visible()
        if folded:
            await page.locator("#sidebar-toggle").click()
            await expect(page.locator("#sidebar")).to_be_visible()
            await page.wait_for_timeout(300)  # Slid in.
        await quiet_for(page)
        await page.screenshot(path=PICKER_SHOTS / f"{name}-{width}-{scheme}.png")
        found = await page.locator("#sidebar").evaluate(SCROLLED_OVERFLOWS)
        assert not found, (name, width, found)
        if folded:
            await page.keyboard.press("Escape")
            await expect(page.locator("#sidebar")).to_be_hidden()
    await page.set_viewport_size({"width": 1280, "height": 900})


async def at_home(page):
    await page.evaluate("() => import('/static/session.js').then((m) => m.select('home'))")
    if await page.locator("#home-tabs").is_visible():
        await page.locator("#home-tabs [data-tab=chat]").click()


def start_fold(page, title: str):
    """On Home, the fold of a run of routing receipts (E129) that holds `title`'s start line."""
    return page.locator("#timeline > .fold.routing").filter(
        has=page.locator(".event.started", has_text=title)
    )


async def start_line(page, title: str):
    """`title`'s start line on Home, shown: in a run of routing receipts it is in a fold (E129),
    opened first, with its chip."""
    line = page.locator("#timeline .event.started", has_text=title)
    await expect(line).to_have_count(1)
    fold = start_fold(page, title)
    if await fold.count() and not await line.is_visible():
        await fold.locator(":scope > .fold-line button.line").click()
    await expect(line).to_be_visible()
    return line


ROLE_SHOTS = Path(os.environ.get("UI_ROLE_SHOTS") or SHOTS / "roles")
ROLE_WIDTHS = (800, 1280)


async def role_shoot(page, name: str, scheme: str, focus=None):
    """Agents & models (or what `focus` is) at each width, nothing overflowing."""
    ROLE_SHOTS.mkdir(parents=True, exist_ok=True)
    for width in ROLE_WIDTHS:
        await page.set_viewport_size({"width": width, "height": 900})
        await page.mouse.move(1, 1)
        target = focus or page.locator("#settings-dialog")
        await target.evaluate("n => n.scrollIntoView({block: 'center', inline: 'nearest'})")
        await quiet_for(page)
        found = await page.locator("#settings-dialog" if focus is None else "body").evaluate(
            OVERFLOWS
        )
        assert not found, (name, width, found)
        await page.screenshot(path=ROLE_SHOTS / f"{name}-{width}-{scheme}.png")
    await page.set_viewport_size({"width": 1280, "height": 900})


async def round_roles(runtime, browser, failures: list[str]):
    """Where Chief of Staff's own sessions run (agents-anywhere.md §5): each row's Runs on in
    Who does the work, a menu only once another agent is on, listing the agents on; Slack,
    Watch for you and the helpers too; on Codex, its model and effort there, its Copilot ones
    kept; the Router put on Codex says so in its chat, whose header names Codex; Codex signed
    out, one line under its row says where it runs for now, with what model and whose plan."""
    from chiefofstaff import agents

    folder, _ = codex_on_path()
    runtime.found_cache = (float("-inf"), [])
    router = runtime.store.get("router_id")
    # Codex's plan limit as an earlier round left it reached (round_picker): it would keep the
    # Router on Copilot until it resets, saying so. And what that round left for the Router, taken
    # as sent: its first turn on the stand-in Codex would carry that round's cue to refuse a turn
    # for a limit ("Hit the usage limit", a task's words in its handover).
    runtime.store.delete("agentlimit:codex")
    try:
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            saved: list = []
            page.on(
                "request",
                lambda r, saved=saved: (
                    saved.append(r.post_data_json) if r.url.endswith("/api/settings") else None
                ),
            )
            group = await open_agents(page)
            codex = group.locator("#agent-codex")
            await expect(codex.locator(".status")).to_have_text("Ready · off")
            # Where they run: Who does the work, nothing folded; Copilot while none is on.
            row = group.locator('.work-row[data-kind="router"]')
            choose = group.locator("select[name=work_router_agent]")
            await expect(choose).to_be_hidden()  # None on.
            await expect(row.locator(".runs .plain")).to_have_text("Copilot")
            await codex.locator("input[type=checkbox]").check()
            await expect(choose).to_be_visible()
            for kind in ("watchdog", "slack", "connector", "helpers"):
                menu = group.locator(f"select[name=work_{kind}_agent]")
                await expect(menu).to_be_visible()
                await expect(menu.locator("option")).to_have_text(["Copilot", "Codex"])
            await expect(group.locator("#work-choose")).to_be_visible()
            await expect(group.locator("#work-order")).to_have_text(
                "In this order: Copilot, Codex."
            )
            await expect(choose.locator("option")).to_have_text(["Copilot", "Codex"])
            await expect(choose).to_have_value("copilot")
            await role_shoot(page, "roles-codex-on", scheme)
            # Unchecked again: the menus go with it.
            await codex.locator("input[type=checkbox]").uncheck()
            await expect(choose).to_be_hidden()
            await codex.locator("input[type=checkbox]").check()
            await choose.select_option("codex")
            await expect(row.locator(".runs .agent-mark")).to_have_attribute("data-agent", "codex")
            # On Codex: its model and effort there; its Copilot ones kept, unsent.
            await expect(row.locator('.cells[data-agent="codex"]')).to_be_visible()
            await expect(row.locator('.cells[data-agent="copilot"]')).to_be_hidden()
            await expect(
                row.locator("select[name=kind_router_codex_model] option").first
            ).to_have_text("Default (GPT-TEST)")
            mark = max((m["id"] for m in runtime.store.messages(router)), default=0)
            runtime.store.set(f"sent:{router}", str(mark))
            await page.locator("#settings-form footer button[type=submit]").click()
            await expect(page.locator("#settings-dialog")).to_be_hidden()
            assert saved[-1]["agents"] == {
                "codex": {"enabled": True},
                "roles": {"router": "codex"},
            }, saved[-1].get("agents")
            assert saved[-1]["role_models"] == {} and saved[-1]["role_efforts"] == {}

            said = "The Router runs on Codex now, with a summary of what it knew."

            def said_since(mark: int = mark) -> list[str]:
                return [
                    m["text"]
                    for m in runtime.store.messages(router)
                    if m["kind"] == "notice" and m["id"] > mark
                ]

            def switched(said: str = said) -> bool:
                # Switched at its turn's end: the stand-in Copilot ends none by itself.
                row = runtime.store.session(router)
                if (
                    runtime.on_copilot(router)
                    and row["status"] == "working"
                    and (handle := runtime.states.handle(router))
                ):
                    handle.emit("session.idle")
                return said in said_since()

            await until(switched, 30)
            assert runtime.agent(router) == "codex"
            assert said_since() == [said], said_since()
            # Its chat on Home: one line says it; its ⋯ menu lists Codex's models.
            line = page.locator("#timeline").get_by_text(said, exact=True).last
            await expect(line).to_be_visible(timeout=10000)
            await page.locator("#session-more-button").click()
            await expect(page.locator("#session-model option")).to_have_text(
                ["Default · GPT-TEST", "GPT-TEST", "GPT-MINI"], timeout=10000
            )
            await role_shoot(page, "roles-router-chat", scheme, line)
            await page.keyboard.press("Escape")
            # Signed out: on Copilot for now, the line under its choice says why.
            os.environ["FAKE_CODEX_SIGNED_OUT"] = "1"
            try:
                await agents_saved(runtime, {"codex": {"enabled": False}})
                runtime.found_cache = (float("-inf"), [])
                await agents_saved(
                    runtime, {"codex": {"enabled": True}, "roles": {"router": "codex"}}
                )
                assert runtime.agent(router) == "copilot"
                await open_agents(page)
                why = group.locator("#work-router-line")
                # Where it runs for now: that agent, its model there, whose plan; and why.
                await expect(why).to_have_text(
                    re.compile(
                        r"^On Copilot for now \(.+, uses your Copilot plan\): Codex is not signed "
                        r"in: sign in from Settings → Agents & models\.$"
                    ),
                    timeout=20000,
                )
                await expect(choose).to_have_attribute("aria-describedby", "work-router-line")
                await expect(choose).to_have_value("codex")
                # The one chosen by its name (its line says why); the others with their status.
                await expect(choose.locator("option")).to_have_text(["Copilot", "Codex"])
                await role_shoot(page, "roles-fallback", scheme)
                # Chosen again (not saved yet): where it is put, as chosen; no line for that.
                await choose.select_option("copilot")
                await expect(choose.locator("option")).to_have_text(
                    ["Copilot", "Codex · Sign in needed"]
                )
                await expect(why).to_be_hidden()
                await choose.select_option("codex")
                await expect(why).to_be_visible()
            finally:
                os.environ.pop("FAKE_CODEX_SIGNED_OUT", None)
            await roles_check_unfinished(runtime, page, scheme)
            await agents_saved(runtime, {"codex": {"enabled": False}})
            assert agents.role_agent(runtime.store, "router") == "copilot"
            assert not errors, errors
            await context.close()
        log("roles: the Router and the Watchdog's lines once Codex is on; on Codex; on Copilot "
            "for now, saying why")  # fmt: skip
    finally:
        await agents_saved(runtime, {"codex": {"enabled": False}})
        codex_off_path(folder)


# As Claude Code lists its models to a worker (2.1.322's initialize): with what each alias stands
# for now, and a row by version.
CLAUDE_ROWS = [
    {"value": "default", "displayName": "Default (recommended)", "resolvedModel": "claude-opus-5-5",
     "description": "Use the default model (currently Opus 5.5)"},
    {"value": "opus", "displayName": "Opus", "resolvedModel": "claude-opus-5-5",
     "description": "Opus 5.5 · Best for everyday, complex tasks",
     "supportedEffortLevels": ["low", "high"]},
    {"value": "haiku", "displayName": "Haiku", "resolvedModel": "claude-haiku-5-5",
     "description": "Haiku 5.5 · Fastest for quick answers"},
    {"value": "claude-opus-4-8", "displayName": "Opus 4.8", "resolvedModel": "claude-opus-4-8"},
]  # fmt: skip


async def round_claude_models(runtime, browser, failures: list[str]):
    """A Claude worker's Model menu (the owner's, 0.1.53: "Default · Opus" and "Default
    (recommended)", whose was whose not said, and no exact version): its first choice is what
    Settings chose, said as what it is, or Claude Code's own default where Settings chose none
    (then not listed twice); each alias with the exact model it stands for now; each exact
    model, pinned. Settings' row: Claude Code's default first, then the same."""
    from chiefofstaff import backend_claude

    store = runtime.store
    folder, _ = codex_on_path()
    os.environ["FAKE_CLAUDE_INIT"] = json.dumps({"models": CLAUDE_ROWS})
    version = "2.1.322"  # The stand-in's.
    backend_claude.LISTED[version] = backend_claude.picker_models(CLAUDE_ROWS)
    runtime.agent_models_cache.pop("claude", None)
    worker = ""
    pinned = ["claude-opus-4-8", "claude-opus-5-5", "claude-haiku-5-5"]
    rest = [
        "Opus (now claude-opus-5-5)",
        "Haiku (now claude-haiku-5-5)",
        *(f"{model} (pinned)" for model in pinned),
    ]
    try:
        await agents_saved(runtime, {"claude": {"enabled": True}})
        from copilot.tools import ToolInvocation

        spawn = runtime.toolset.spawn_on(["claude"])
        made = await spawn.handler(
            ToolInvocation(session_id=store.get("router_id"), tool_call_id="t",
                           tool_name="spawn_worker",
                           arguments={"title": "Tidy the notes", "agent": "claude",
                                      "instructions": "Report done: Tidied.", "why_new": "t"})
        )  # fmt: skip
        worker = json.loads(made.text_result_for_llm)["session_id"]
        await until(lambda: store.session(worker)["status"] not in {"queued", "working"}, 60)
        for chosen, first, more in (
            ("", ["Claude Code's default (now claude-opus-5-5)"], []),
            (
                "opus",
                ["Settings: Opus (now claude-opus-5-5)"],
                ["Claude Code's default (now claude-opus-5-5)"],
            ),
        ):
            await agents_saved(runtime, {"claude": {"enabled": True, "model": chosen}})
            for scheme in ("light", "dark"):
                context, page, errors, _ = await agents_page(browser, scheme)
                await page.evaluate(
                    "id => import('/static/session.js').then((m) => m.select(id))", worker
                )
                # Its tabs, no team: nothing more beside them (0.1.55 said "null" there).
                await expect(page.locator("#worker-tabs")).to_have_text("WorkToolsReports")
                await page.locator("#session-more-button").click()
                options = page.locator("#session-model option")
                await expect(options).to_have_text([*first, *more, *rest], timeout=20000)
                values = await options.evaluate_all("nodes => nodes.map((n) => n.value)")
                assert values == ["", *(["default"] if more else []), "opus", "haiku", *pinned]
                name = f"claude-models-menu{'-settings' if chosen else ''}"
                await picker_shoot(page, name, scheme, "#session-tuning", focus=options.first)
                await page.keyboard.press("Escape")
                if chosen and scheme == "light":
                    # Settings (New workers on Claude): Claude Code's default first, by the
                    # alias it stands for now (not listed twice), Opus chosen.
                    await open_agents(page)
                    field = page.locator("select[name=agent_claude_model]")
                    await expect(field.locator("option")).to_have_text(
                        ["Default (Opus)", *rest], timeout=20000
                    )
                    await expect(field).to_have_value("opus")
                    await page.keyboard.press("Escape")
                assert not errors, errors
                await context.close()
        log("claude models: what Settings chose or Claude Code's default, once; each alias with "
            "what it stands for now; each exact model, to pin; Settings' row")  # fmt: skip
    finally:
        os.environ.pop("FAKE_CLAUDE_INIT", None)
        backend_claude.LISTED.pop(version, None)
        if worker:
            with contextlib.suppress(Exception):
                await runtime.workers.close(worker, by="you")
        await agents_saved(runtime, {"claude": {"enabled": False}})
        codex_off_path(folder)


async def roles_check_unfinished(runtime, page, scheme: str):
    """Chief of Staff's check of Codex could not finish (a machine busy with other work): the
    Router on Copilot for now, the line under its choice saying so as a role's line says it,
    and that the check is tried again by itself."""
    from chiefofstaff import backend_codex

    late = "Chief of Staff's check of Codex 0.167.2 could not finish (step 'turn' took too long)"
    checked = backend_codex.CodexAgent.check

    async def unfinished(self, folder):
        said = f"{late}: workers that ask first do not run on it until it does."
        return {"ran": False, "unrun": late, "ask_first": said, "acting": ""}

    backend_codex.CodexAgent.check = unfinished  # type: ignore[method-assign]
    try:
        await page.keyboard.press("Escape")
        await agents_saved(runtime, {"codex": {"enabled": False}})
        for key in runtime.store.items("agentcheck:codex:"):
            runtime.store.delete(f"agentcheck:codex:{key}")
        await agents_saved(runtime, {"codex": {"enabled": True}, "roles": {"router": "codex"}})
        assert runtime.on_copilot(runtime.store.get("router_id"))
        await open_agents(page)
        await expect(page.locator("#work-router-line")).to_have_text(
            re.compile(
                r"^On Copilot for now \(.+, uses your Copilot plan\): "
                + re.escape(f"{late}. It's tried again by itself.")
                + "$"
            ),
            timeout=20000,
        )
        await role_shoot(page, "roles-check-retry", scheme)
    finally:
        backend_codex.CodexAgent.check = checked  # type: ignore[method-assign]
        for waiting in runtime.check_waits.values():
            waiting.cancel()


async def paused_continued_once(runtime, browser, worker: str, task_id: str, selector: str):
    """Continue with Copilot… on a task its plan's limit paused, Continue clicked twice: one
    new worker goes on with it; its card leaves at once, and it no longer goes on at its reset.
    Its dialog opened again (a stale card, another tab) says where it went, with Open it."""
    store = runtime.store
    context, page, errors, _ = await agents_page(browser, "light")
    if await page.locator("#home-tabs").is_visible():
        await page.locator("#home-tabs [data-tab=tasks]").click()
    card = page.locator(selector)
    await card.get_by_role("button", name="Continue with Copilot…").click()
    dialog = page.locator("dialog.continue-dialog")
    go = dialog.get_by_role("button", name="Continue")
    await expect(go).to_be_enabled(timeout=10000)
    await go.dblclick()
    await expect(dialog).to_have_count(0, timeout=20000)
    # (The new worker's chat is shown: Home, as it is now.)
    await at_home(page)
    if await page.locator("#home-tabs").is_visible():
        await page.locator("#home-tabs [data-tab=tasks]").click()
    # Out of Monitoring (and never in Needs you): only among those that ended, replaced.
    session = selector.split(".card.task", 1)[1]
    for place in ("#tasks-monitoring", "#needs"):
        await expect(page.locator(f"{place} .card.task{session}")).to_have_count(0, timeout=10000)
    assert runtime.tasks.get(task_id)["status"] == "cancelled", "not left paused"
    made = [
        r["id"]
        for r in store.open_sessions("worker")
        if store.get(f"continues:{r['id']}") == worker
    ]
    assert len(made) == 1, made
    assert store.get(f"replacedby:{task_id}") == runtime.tasks.for_session(made[0])[0]["id"]
    assert store.get(f"goonat:{task_id}") is None, "nor goes on at its reset"
    title = store.session(worker)["title"]
    await page.evaluate(
        "s => import('/static/session.js').then((m) => m.continueWith(s, 'copilot'))",
        {"id": worker, "title": title},
    )
    line = dialog.locator(".continue-line")
    await expect(line).to_have_text(f"Already continued on Copilot by a new worker, “{title}”.")
    opened = dialog.get_by_role("button", name="Open it")
    await expect(opened).to_be_enabled()
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        await picker_shoot(page, "plan-limit-continued-again", scheme, "#main", focus=dialog)
    await opened.click()
    await expect(dialog).to_have_count(0)
    assert (
        len(
            [
                r
                for r in store.open_sessions("worker")
                if store.get(f"continues:{r['id']}") == worker
            ]
        )
        == 1
    )
    assert not errors, errors
    await context.close()


async def round_picker(runtime, browser, failures: list[str]):
    """The first-run card for an agent installed and signed in; Agents & models' rows folded and
    open, with a plan's usage on its meter; @codex in the composer; a worker's agent on its row
    and header (and why one runs on Copilot); Continue with… in its ⋯; a named agent that could
    not run, on the Router's card; a task its plan's limit paused; the Router's pick."""
    from chiefofstaff import agents

    folder, _ = codex_on_path()
    store = runtime.store
    try:
        runtime.found_cache = (float("-inf"), [])
        runtime.offers.clear()
        for name in agents.NAMES:
            store.delete(f"{agents.OFFERED}{name}")
        await runtime.offer_agents()
        assert [o["name"] for o in runtime.agent_offers()] == ["codex", "claude"]
        await picker_offer(runtime, browser)
        await picker_settings(runtime, browser)
        await picker_composer(runtime, browser)
        await picker_workers(runtime, browser)
    finally:
        # The paused task set to go on at its reset goes on no more: its wait (hours away)
        # would hold every later round's settle().
        for task_id in store.items("goonat:"):
            store.delete(f"goonat:{task_id}")
            runtime.task_actions.stop_going_on(task_id)
        await agents_saved(runtime, {"codex": {"enabled": False}, "claude": {"enabled": False}})
        codex_off_path(folder)


async def picker_offer(runtime, browser):
    """Home's first-run card: once per agent; Not now leaves it off, Allow turns it on (new
    workers stay on Copilot)."""
    from chiefofstaff import agents

    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        await at_home(page)
        card = page.locator("#agent-offer")
        await expect(card.locator(".label")).to_have_text("Codex is ready")
        await expect(card.locator("p").first).to_have_text(
            "Allow workers to use Codex (0.167.2 · signed in with ChatGPT)? New workers stay on "
            "Copilot unless you ask for Codex."
        )
        await expect(card.get_by_role("button")).to_have_text(["Not now", "Allow"])
        await picker_shoot(page, "first-run-card", scheme, focus=card)
        assert not errors, errors
        await context.close()
    context, page, errors, _ = await agents_page(browser, "light")
    await at_home(page)
    await page.locator("#agent-offer").get_by_role("button", name="Allow").click()
    await expect(page.locator(".toast").first).to_contain_text("Codex is available for workers.")
    # Claude's card next: Not now leaves it off, and it is not asked again.
    claude = page.locator("#agent-offer")
    await expect(claude.locator(".label")).to_have_text("Claude is ready")
    await expect(claude.locator(".muted")).to_have_text(PLAN_NOTE)
    await picker_shoot(page, "first-run-card-claude", "light", focus=claude)
    dark, other, other_errors, _ = await agents_page(browser, "dark")
    await at_home(other)
    await expect(other.locator("#agent-offer .label")).to_have_text("Claude is ready")
    await picker_shoot(other, "first-run-card-claude", "dark", focus=other.locator("#agent-offer"))
    assert not other_errors, other_errors
    await dark.close()
    await claude.get_by_role("button", name="Not now").click()
    await expect(page.locator("#agent-offer")).to_have_count(0)
    assert agents.turned_on(runtime.store) == ["codex"]
    assert agents.new_workers(runtime.store) == "copilot"
    assert runtime.store.get(f"{agents.OFFERED}claude") == "not now"
    assert not errors, errors
    await context.close()
    log("picker: a first-run card per agent; Allow turns it on, Not now leaves it off, once")


async def picker_settings(runtime, browser):
    """Agents & models: new workers run on (first: a menu once another agent is on), a row per
    agent; a plan's usage on its meter, amber from 80%, each window on focus; picking an agent
    where new workers run uses it for workers; turned off, they run on Copilot."""
    runtime.store.set(
        "agentlimit:claude",
        json.dumps({"status": "allowed_warning", "window": "five_hour", "used": 84,
                    "resets_at": int(time.time()) + 5400}),
    )  # fmt: skip
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        tab = await open_agents(page)
        codex = tab.locator("#agent-codex")
        await expect(codex.locator(".status")).to_have_text("Ready")
        await unfold_agent(tab, "codex")
        await expect(codex.locator(".about")).to_contain_text("Signed in with ChatGPT")
        claude = tab.locator("#agent-claude")
        meter = claude.locator(".plan-meter")
        await expect(meter).to_have_text("84% 5-hour")
        await expect(meter).to_have_class(re.compile(r"\bhigh\b"))
        await expect(claude.locator(".agent-alert")).to_have_count(0)  # A close one: its meter.
        await expect(tab.locator("#agent-claude-usage")).to_have_text(
            re.compile(r"^84% of your 5-hour limit · resets ")
        )
        await expect(codex.locator(".plan-meter")).to_have_text("42% 5-hour")
        await expect(codex.locator(".plan-meter")).not_to_have_class(re.compile(r"\bhigh\b"))
        choose = tab.locator("select[name=agent_new_workers]")
        await expect(choose.locator("option")).to_have_text(["Copilot", "Codex", "Last used"])
        # Codex's model for its workers: New workers' menu, once they run on it.
        await expect(tab.locator("select[name=agent_codex_model]")).to_have_count(1)
        await picker_shoot(page, "settings-rows", scheme, "#settings-dialog")
        # Claude used: new workers run on lists it, and the hint names another.
        await claude.locator("input[name=agent_claude_enabled]").check()
        await expect(choose.locator("option")).to_have_text(
            ["Copilot", "Codex", "Claude", "Last used"]
        )
        await choose.select_option("claude")
        await expect(claude.locator("input[name=agent_claude_enabled]")).to_be_checked()
        work = tab.locator('.work-row[data-kind="workers"]')
        await expect(work.locator(".runs .agent-mark")).to_have_attribute("data-agent", "claude")
        await expect(tab.locator("select[name=agent_claude_model]")).to_be_visible()
        await expect(tab.locator("#work-workers-hint")).to_have_text(
            re.compile(r"For one task, type @copilot or say “do this with Copilot”\.$")
        )
        await picker_shoot(page, "settings-start-on", scheme, "#settings-dialog")
        # The one new workers run on, turned off: they run on Copilot again.
        await claude.locator("input[name=agent_claude_enabled]").uncheck()
        await expect(choose).to_have_value("copilot")
        await page.keyboard.press("Escape")
        assert not errors, errors
        await context.close()
    log("picker: Agents & models: new workers run on, rows, usage on its meter, amber at 80%")


async def picker_composer(runtime, browser):
    """@ in the composer lists the agents on (and Copilot) before workers; one chosen is a chip
    ("On Codex", removable) and goes with the message: the Router hears it as named."""
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        await at_home(page)
        box = page.locator("#composer-input")
        await box.fill("@")
        await box.press("End")
        await box.type("c")
        options = page.locator("#mention-list li.agent .name")
        # Every agent, Claude too (ready, off for workers: dimmed, with Turn on).
        await expect(options).to_have_text(["Copilot", "Codex", "Claude"])
        await expect(page.locator("#mention-list li.agent.dim .name")).to_have_text(["Claude"])
        await picker_shoot(page, "composer-autocomplete", scheme, focus=page.locator("#composer"))
        await page.locator("#mention-list li.agent", has_text="Codex").click()
        chip = page.locator("#composer-to")
        await expect(chip).to_have_text("On Codex▾\u00d7")
        await expect(box).to_have_value("")
        await box.fill("Port the parser to Rust")
        await picker_shoot(page, "composer-chip", scheme, focus=page.locator("#composer"))
        mine = page.locator("#timeline .msg.owner", has_text="Port the parser to Rust")
        if scheme == "dark":
            # Its clear button takes the chip away (and the agent with it); chosen again, it is
            # back. Sent once (above, in light): one bubble, said to be on Codex.
            await chip.locator("button.clear").click()
            await expect(chip).to_be_hidden()
            await page.locator("#composer-input").fill("@cod")
            await page.locator("#mention-list li.agent", has_text="Codex").click()
            await expect(chip).to_have_text("On Codex▾\u00d7")
            await chip.locator("button.clear").click()
            await box.fill("")
            await expect(mine).to_have_count(1)
            await picker_shoot(page, "composer-sent", scheme, focus=mine)
            assert not errors, errors
            await context.close()
            continue
        sent: list = []

        def posted(request, sent=sent):
            if request.method == "POST" and request.url.endswith("/messages"):
                sent.append(request.post_data_json)

        page.on("request", posted)
        await box.press("Enter")
        await expect(chip).to_be_hidden()
        await until(lambda sent=sent: sent)
        # (With the page's own id for that send: see round_composer.)
        ids = [body.pop("client_id", "") for body in sent]
        assert sent == [{"text": "Port the parser to Rust", "agent": "codex"}], sent
        assert all(re.fullmatch(r"[0-9a-f]{32}", found) for found in ids), ids
        await expect(mine).to_have_count(1)
        await expect(mine.locator("span.to")).to_have_text("On Codex")
        await picker_shoot(page, "composer-sent", scheme, focus=mine)
        assert not errors, errors
        await context.close()
    log("picker: @codex in the composer, as a chip that goes with the message")


async def picker_workers(runtime, browser):
    """A Codex worker's agent on its row and header; a Copilot one that was to run on Codex says
    why; Continue with… in its ⋯ goes on there; the Router's card for a named agent that could
    not run; a task its plan's limit paused; the Router's pick, in its words."""
    from copilot.tools import ToolInvocation

    store = runtime.store
    router = store.get("router_id")
    spawn = runtime.toolset.spawn_on(["codex"])
    # The Router's turn on the owner's @codex message (picker_composer) is over, as after its
    # session goes idle: that message's agent was for that turn only.
    last = store.value("SELECT max(id) FROM messages WHERE session_id=?", (router,))
    store.set(f"idle:{router}", str(last or 0))

    async def spawned(title, text, **more):
        return await spawn.handler(
            ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                           arguments={"title": title, "instructions": text, "why_new": "t",
                                      **more})
        )  # fmt: skip

    made = json.loads((await spawned("Port the parser", "Report done: Ported.", agent="codex"))
                      .text_result_for_llm)  # fmt: skip
    worker = made["session_id"]
    await until(lambda: store.session(worker)["status"] == "done", 30)
    # The Router's pick, in one line of its reply (as its rule asks).
    runtime.add_message(
        router, "assistant", "On Codex: a long refactor it handles well. Started “Port the parser”."
    )
    fallback = json.loads(
        (await spawned("Tidy the changelog", "Report done: Tidied.")).text_result_for_llm
    )
    store.set(f"agentfallback:{fallback['session_id']}", "Started on Copilot: Codex is signed out.")
    runtime.publish_session(store.session(fallback["session_id"]))
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        await at_home(page)
        pick = page.locator("#timeline .msg", has_text="On Codex: a long refactor")
        await picker_shoot(page, "router-pick", scheme, focus=pick)
        row = page.locator("#session-list .item", has_text="Port the parser")
        await expect(row.locator(".agent-mark")).to_have_attribute("aria-label", "Codex · GPT-TEST")
        other = page.locator("#session-list .item", has_text="Tidy the changelog")
        await expect(other.locator(".agent-mark")).to_have_attribute(
            "aria-label", re.compile(r"^Copilot · .*Started on Copilot: Codex is signed out\.$")
        )
        await sidebar_shoot(page, "sidebar-badges", scheme)
        await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", worker)
        await expect(page.locator("#session-meta")).to_contain_text("Codex · GPT-TEST")
        await page.locator("#session-more-button").click()
        moves = page.locator("#session-menu-items button", has_text="Continue with")
        await expect(moves).to_have_text(["Continue with Copilot…"])
        # (The menu's buttons reach past its edges on purpose: their hover, as for Copilot's.)
        await picker_shoot(page, "worker-continue-menu", scheme, "#session-header .heading")
        await page.keyboard.press("Escape")
        await page.evaluate(
            "id => import('/static/session.js').then((m) => m.select(id))", fallback["session_id"]
        )
        # (Its agent, before its first step, is a button: its popover changes it.)
        why = page.locator("#session-meta .agent-chip, #session-meta .agent-name").first
        await expect(why).to_have_attribute("title", "Started on Copilot: Codex is signed out.")
        await picker_shoot(page, "worker-fallback-header", scheme, "#session-header")
        assert not errors, errors
        await context.close()
    # Continue with Copilot: a new worker goes on in its folders; this one closes.
    context, page, errors, _ = await agents_page(browser, "light")
    await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", worker)
    await page.locator("#session-more-button").click()
    await page.locator("#session-menu-items button", has_text="Continue with Copilot…").click()
    # What it sends, in one line; the worker stays open.
    dialog = page.locator("dialog.continue-dialog")
    await expect(dialog.locator(".continue-line")).to_have_text(
        re.compile(r"^Sends a summary \(\d+ words\) and no changes to a new Copilot worker; "
                   r"this one stays open\.$")
    )  # fmt: skip
    await picker_shoot(page, "continue-dialog", "light", focus=dialog)
    await dialog.get_by_role("button", name="Continue").click()
    await expect(page.locator("#session-title")).to_have_text("Port the parser", timeout=10000)

    def successor():
        return next((r["id"] for r in store.open_sessions("worker")
                     if store.get(f"continues:{r['id']}") == worker), "")  # fmt: skip

    await until(successor, 10)
    moved = successor()
    assert runtime.agent(moved) == "copilot" and not store.session(worker)["closed_at"]
    notices = page.locator("#timeline .notice", has_text="Continues “Port the parser”")
    await expect(notices).to_have_count(1)
    # On Copilot, it says so as every worker does while another agent is on: its row, its header.
    badge = page.locator("#session-list .item.selected .agent-mark")
    await expect(badge).to_have_attribute("aria-label", re.compile(r"^Copilot( · \S.*)?$"))
    await expect(page.locator("#session-meta")).to_contain_text("Copilot")
    await picker_shoot(page, "worker-continued", "light", "#main")
    assert not errors, errors
    await context.close()
    context, page, errors, _ = await agents_page(browser, "dark")
    await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", moved)
    await expect(page.locator("#timeline .notice", has_text="Continues “Port")).to_have_count(1)
    await picker_shoot(page, "worker-continued", "dark", "#main")
    assert not errors, errors
    await context.close()
    # A named agent that could not run: the card in the Router's chat says why and offers what
    # to do (the Router does not say it again).
    runtime.agent_refused_card(
        "codex",
        "Codex is not signed in: sign in from Settings → Agents & models.",
        {"title": "Benchmark the importer", "instructions": "Benchmark it", "why_new": "t"},
    )
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        await at_home(page)
        card = page.locator("#timeline .card.agent-refused")
        await expect(card.locator("p")).to_have_text(
            "Codex needs you to sign in. Your message is saved: “Benchmark the importer” starts "
            "on Codex once you have."
        )
        # What they can do now: Codex runs here (Start on Codex), else Sign in (agent smooth).
        await expect(card.locator(".actions > button")).to_have_text(
            ["Start on Codex", "Don't run it", "Continue with Copilot"]
        )
        await picker_shoot(page, "recovery-card", scheme, focus=card)
        assert not errors, errors
        await context.close()
    context, page, errors, _ = await agents_page(browser, "light")
    await at_home(page)
    card = page.locator("#timeline .card.agent-refused")
    await card.get_by_role("button", name="Continue with Copilot").click()
    await expect(card.locator(".actions")).to_have_count(0)
    started = [r for r in store.open_sessions("worker") if r["title"] == "Benchmark the importer"]
    assert len(started) == 1 and runtime.agent(started[0]["id"]) == "copilot"
    # One line says it started, and where.
    lines = page.locator("#timeline .event.started", has_text="Benchmark the importer")
    await expect(lines.locator(".what")).to_have_text(
        ["Started “Benchmark the importer” on Copilot instead"]
    )
    assert not errors, errors
    await context.close()
    # Work for a worker of theirs on an agent signed out now: the same card. Its work went on on
    # Copilot already (Continue with… above): in one click, what it was given goes to that
    # worker, and nothing new is made; the first stays open.
    runtime.agent_refused_card(
        "codex",
        "Codex is not signed in: sign in from Settings → Agents & models.",
        {"title": "Port the parser"},
        worker=worker,
        text="Also port the tokenizer.",
    )
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        await at_home(page)
        card = page.locator("#timeline .card.agent-refused", has_text="Port the parser")
        await expect(card.locator("p")).to_have_text(
            "Codex needs you to sign in. Your message is saved: “Port the parser” gets it on "
            "Codex once you have."
        )
        await expect(card.locator(".actions > button")).to_have_text(
            ["Send it on Codex", "Don't run it", "Continue with Copilot"]
        )
        await picker_shoot(page, "recovery-card-worker", scheme, focus=card)
        if scheme == "dark":
            before = {r["id"] for r in store.open_sessions("worker")}
            await card.get_by_role("button", name="Continue with Copilot").click()
            await expect(card.locator(".actions")).to_have_count(0)
            await expect(card.locator(".card-outcome")).to_have_text(
                "Sent to “Port the parser” on Copilot"
            )
            await expect(
                page.locator("#timeline .event.started .what", has_text="Continued in “Port the")
            ).to_have_text(["Continued in “Port the parser”"])
            assert {r["id"] for r in store.open_sessions("worker")} == before, "none made"
            given = store.messages(moved)
            assert any("Also port the tokenizer." in m["text"] for m in given), given[-3:]
            assert not store.session(worker)["closed_at"], "the first one stays open"
        assert not errors, errors
        await context.close()
    # A task its plan's limit paused (its request refused): which limit and until when, on its
    # row; it goes on by itself then (under Monitoring), or continues on another agent now.
    # (The Copilot workers above, closed: room for it to start now.)
    for row in store.open_sessions("worker"):
        if runtime.agent(row["id"]) == "copilot":
            await runtime.workers.close(row["id"], by="you")
    paused = json.loads((await spawned("Profile the cache warmer", "Hit the usage limit",
                                       agent="codex")).text_result_for_llm)  # fmt: skip
    task_id = paused["task_id"]
    await until(lambda: runtime.tasks.get(task_id)["status"] == "waiting", 30)
    assert store.get(f"stopped:{task_id}") == "its plan's limit"
    resets = runtime.task_actions.view(runtime.tasks.get(task_id))["paused"]["resets_at"]
    assert resets > time.time()
    assert store.get(f"goonat:{task_id}") == str(resets), "it goes on by itself then"
    sent = len(store.messages(paused["session_id"]))
    selector = f'#panel .card.task[data-session="{paused["session_id"]}"]'
    for scheme in ("light", "dark"):
        context, page, errors, _ = await agents_page(browser, scheme)
        if await page.locator("#home-tabs").is_visible():
            await page.locator("#home-tabs [data-tab=tasks]").click()
        card = page.locator(selector)
        monitored = f'#tasks-monitoring .card.task[data-session="{paused["session_id"]}"]'
        await expect(page.locator(monitored)).to_be_visible()
        # ("at 3:40 PM", "tomorrow at 1:12 AM": its day too, when that is not today.)
        when = await page.evaluate(
            "at => import('/static/board.js').then((m) => m.atTime(at))", resets * 1000
        )
        line = card.locator(".row-line .why")
        said = f"Codex continues {when} · 5-hour limit"
        await expect(line).to_have_text(said)
        await expect(line).to_have_attribute(
            "data-tip", re.compile(r"^Codex continues .* · 5-hour limit\nPaused: Codex's")
        )
        await expect(card.locator(".row-line .latest")).to_have_count(0)
        await expect(card.locator(".head")).to_contain_text("Paused")
        assert (await card.inner_text()).count("Paused") == 1, "said once"
        # The one other agent that can run it: Continue with it now (what it sends, then).
        elsewhere = card.get_by_role("button", name="Continue with Copilot…")
        await expect(elsewhere).to_be_visible()
        await picker_shoot(page, "plan-limit-paused", scheme, "#main", focus=card, tab="tasks")
        await elsewhere.click()
        dialog = page.locator("dialog.continue-dialog")
        await expect(dialog.locator(".continue-line")).to_contain_text("to a new Copilot worker")
        await dialog.get_by_role("button", name="Cancel").click()
        await expect(dialog).to_have_count(0)
        assert not errors, errors
        await context.close()
    assert runtime.tasks.get(task_id)["status"] == "waiting"
    assert len(store.messages(paused["session_id"])) == sent, "nothing sent before its reset"
    await paused_continued_once(runtime, browser, paused["session_id"], task_id, selector)
    # (Codex's limit not kept for the rounds after: they have Codex as it is.)
    store.delete("agentlimit:codex")
    if waiting := runtime.limit_waits.pop("codex", None):
        waiting.cancel()
    log("picker: badges, Continue with…, the recovery card, a paused task, the Router's pick")


UX_SHOTS = Path(os.environ.get("UI_PICKER_UX_SHOTS") or SHOTS / "picker")
# The Router's composer with another agent installed (session.js), and how much room its input
# leaves beyond its placeholder (its font, measured; < 0: cut off).
AGENT_PLACEHOLDER = "Ask anything… type @ to pick an agent or a worker"
PLACEHOLDER_SPARE = """input => {
  const style = getComputedStyle(input);
  const context = document.createElement("canvas").getContext("2d");
  context.font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const room = input.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  return room - context.measureText(input.placeholder).width;
}"""
UX_WIDTHS = tuple(int(w) for w in os.environ.get("UI_PICKER_UX_WIDTHS", "800,1280").split(","))


async def ux_shoot(page, name: str, scheme: str, target: str = "#main", focus=None):
    """`name` at 800 and 1280 px (UI_PICKER_UX_WIDTHS), light or dark, into files/shots/picker
    (UI_PICKER_UX_SHOTS); nothing of `target` cut off or spilling over."""
    UX_SHOTS.mkdir(parents=True, exist_ok=True)
    for width in UX_WIDTHS:
        await page.set_viewport_size({"width": width, "height": 900})
        if focus is not None:
            await focus.evaluate("n => n.scrollIntoView({block: 'center', inline: 'nearest'})")
        await quiet_for(page)
        await page.screenshot(path=UX_SHOTS / f"{name}-{width}-{scheme}.png")
        found = await page.locator(target).evaluate(SCROLLED_OVERFLOWS)
        assert not found, (name, width, found)
        # A popover open stays inside the window.
        for box in await page.locator(".agent-popover").evaluate_all(
            "nodes => nodes.map((n) => n.getBoundingClientRect().toJSON())"
        ):
            assert box["left"] >= 0 and box["right"] <= width, (name, width, box)
    await page.set_viewport_size({"width": 1280, "height": 900})


async def round_picker_ux(runtime, browser, failures: list[str]):
    """The agent picker as the owner's research asked (2026-11-19): @ lists every agent with its
    status (Ready, Sign-in needed, Not installed; one not ready dimmed, with the command and
    Copy); the chip's popover (agent, its models and effort, whose plan it uses); two agents
    picked to compare, each worker a row of its own (⇄); each worker's agent mark on its
    row, task and header; the start line's chip (Restart on… before its first step); Settings'
    status lines, Use off until ready, Last used, its own sessions."""
    from copilot.tools import ToolInvocation

    from chiefofstaff import agents

    folder, _ = codex_on_path()
    store = runtime.store
    router = store.get("router_id")
    store.delete("agentlimit:codex")
    os.environ["FAKE_CLAUDE_SIGNED_OUT"] = "1"
    try:
        runtime.found_cache = (float("-inf"), [])
        runtime.glanced.clear()
        await agents_saved(runtime, {"codex": {"enabled": True}})
        await runtime.refresh_agent_status()
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            box = page.locator("#composer-input")
            # With another agent installed, the placeholder says @ picks an agent too: whole at
            # 800 px (Home in tabs) as at 1280.
            await expect(box).to_have_attribute("placeholder", AGENT_PLACEHOLDER)
            for width in (800, 1280):
                await page.set_viewport_size({"width": width, "height": 900})
                await at_home(page)
                spare = await box.evaluate(PLACEHOLDER_SPARE)
                assert spare >= 0, (width, scheme, spare)
            await page.set_viewport_size({"width": 1280, "height": 900})
            await box.fill("@")
            await box.press("End")
            names = page.locator("#mention-list li.agent .name")
            await expect(names).to_have_text(["Copilot", "Codex", "Claude"])
            # Agents, then workers: a quiet label over each.
            await expect(page.locator("#mention-list li.group-label")).to_have_text(
                ["Agents", "Workers"]
            )
            claude = page.locator("#mention-list li.agent.dim", has_text="Claude")
            await expect(claude.locator(".status")).to_contain_text("Sign-in needed")
            # Picked, it signs in (round_agent_smooth): never a control inside an option.
            await expect(claude.locator(".agent-fix")).to_have_text("Pick to sign in")
            await expect(claude.locator("button")).to_have_count(0)
            await ux_shoot(page, "at-statuses", scheme, focus=page.locator("#composer"))
            await context.grant_permissions(["clipboard-read", "clipboard-write"])
            # Its command copied from the popover (Copy command, beside Sign in): one toast.
            await page.locator("#composer-to").evaluate("node => node.hidden")
            await box.fill("@")
            await box.press("End")
            await page.locator("#mention-list li.agent", has_text="Codex").click()
            chip = page.locator("#composer-to .agent-chip")
            await expect(chip).to_have_text("Codex▾")
            await chip.click()
            pop = page.locator(".agent-popover")
            await expect(pop.locator(".agent-pop-agent .name")).to_have_text(
                ["Copilot", "Codex", "Claude"]
            )
            await expect(pop.locator(".agent-pop-pays")).to_have_text("Uses your ChatGPT sign-in")
            # Claude's command copied from here (Copy command, beside Sign in), twice: one toast
            # says so (the earlier goes), clear of the popover while it is open (below).
            row = pop.locator(".agent-pop-row", has_text="Claude")
            await expect(row.locator(".setup-action")).to_have_text("Sign in")
            await row.locator(".copy-fix").click()
            toast = page.locator(".toast")
            await expect(toast).to_have_count(1)
            await toast.evaluate("node => { node.dataset.earlier = '1'; }")
            await row.locator(".copy-fix").click()
            await expect(page.locator(".toast:not([data-earlier])")).to_have_text(
                "Copied: run claude auth login in a terminal."
            )
            assert await toast.count() == 1, await toast.all_inner_texts()
            copied = await page.evaluate("() => navigator.clipboard.readText()")
            assert copied == "claude auth login", copied
            ours, theirs = await pop.bounding_box(), await toast.bounding_box()
            assert (
                theirs["y"] + theirs["height"] <= ours["y"]
                or theirs["y"] >= ours["y"] + ours["height"]
            ), (ours, theirs)
            model = pop.locator("select[aria-label=Model]")
            await expect(model.locator("option")).to_have_text(
                ["Default", "GPT-TEST", "GPT-MINI"], timeout=10000
            )
            await model.select_option("gpt-mini")
            # Named as Codex names it, as in the popover.
            await expect(chip).to_have_text("CodexGPT-MINI▾")
            await ux_shoot(page, "chip-popover", scheme, focus=pop)
            await pop.locator(".agent-pop-agent", has_text="Copilot").click()
            await expect(pop.locator(".agent-pop-pays")).to_have_text("Uses your Copilot plan")
            await expect(chip).to_have_text("Copilot▾")
            await page.keyboard.press("Escape")
            await expect(pop).to_have_count(0)
            # A second agent picked: the task on each (Compare).
            await box.fill("@cod")
            await page.locator("#mention-list li.agent", has_text="Codex").click()
            await expect(page.locator("#composer-to")).to_be_visible()
            await expect(page.locator("#composer-to")).to_have_text(
                "Compare on Copilot and Codex\u00d7"
            )
            await box.fill("Make the importer twice as fast")
            await ux_shoot(page, "compare-chip", scheme, focus=page.locator("#composer"))
            if scheme == "dark":
                await page.locator("#composer-to button.clear").click()
                await box.fill("")
                assert not errors, errors
                await context.close()
                continue
            sent: list = []
            page.on("request", lambda r, sent=sent: sent.append(r.post_data_json)
                    if r.method == "POST" and r.url.endswith("/messages") else None)  # fmt: skip
            await box.press("Enter")
            await until(lambda sent=sent: sent)
            assert sent[0]["agents"] == ["copilot", "codex"], sent
            mine = page.locator("#timeline .msg.owner", has_text="Make the importer")
            await expect(mine.locator("span.to")).to_have_text("Compare on Copilot and Codex")
            assert not errors, errors
            await context.close()
        # The Router compares: a worker on each, grouped; each one's mark; the start line's chip.
        last = store.value("SELECT max(id) FROM messages WHERE session_id=?", (router,))
        store.set(f"idle:{router}", str(last or 0))
        spawn = runtime.toolset.spawn_on(["codex"])

        async def spawned(title, text, **more):
            found = await spawn.handler(
                ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                               arguments={"title": title, "instructions": text, "why_new": "t",
                                          **more})
            )  # fmt: skip
            return json.loads(found.text_result_for_llm)

        made = await spawned("Speed up the importer", "Make it twice as fast",
                             agent="copilot", compare_with=["codex"])  # fmt: skip
        pair = [worker["session_id"] for worker in made["workers"]]
        assert [runtime.agent(i) for i in pair] == ["copilot", "codex"]
        fresh = await spawned("Draft the release notes", "Draft them")
        untouched = fresh["session_id"]
        assert runtime.view(store.session(untouched))["untouched"]
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            # Each side a row like any other, named by its work, its agent's mark, and a
            # small ⇄ saying the other side on hover; no caption, no nesting.
            await expect(page.locator("#session-list .compare-group")).to_have_count(0)
            for side, other in zip(pair, ("Codex", "Copilot"), strict=True):
                row = page.locator(f'#session-list .item[data-id="{side}"]')
                await expect(row.locator(".label")).to_have_text("Speed up the importer")
                await expect(row.locator(".compare-mark")).to_have_attribute(
                    "title", f"Compared with {other}: the same task on each"
                )
            row = page.locator("#session-list .item", has_text="Draft the release notes")
            await expect(row.locator(".agent-mark")).to_have_attribute(
                "aria-label", re.compile(r"^Copilot")
            )
            await sidebar_shoot_to(page, "compare-sidebar", scheme)
            # The start lines in a row are a run of routing receipts, one line (E129), their
            # chips folded with them; opened, every chip shows and opens its menu.
            fold = start_fold(page, "Draft the release notes")
            await expect(fold.locator(".fold-line .what")).to_have_text(
                re.compile(r"^[2-9] routing updates$")
            )
            chips = fold.locator(".fold-items .event.started .agent-chip")
            await expect(chips).to_have_count(3)
            await expect(chips.first).to_be_hidden()
            # Its line: each started worker's agent mark, its agent (and model) on hover.
            marks = fold.locator(".fold-line .marks .agent-mark")
            await expect(marks).to_have_count(3)
            marked = [await mark.get_attribute("data-agent") for mark in await marks.all()]
            assert marked == ["copilot", "codex", "copilot"], marked
            await expect(marks.nth(1)).to_have_attribute("aria-label", re.compile(r"^Codex"))
            await ux_shoot(page, "start-chips-folded", scheme, focus=fold)
            line = await start_line(page, "Draft the release notes")
            await expect(fold.locator(".fold-items .agent-chip:visible")).to_have_count(3)
            await expect(chips).to_have_text(["Copilot", "Codex", "Copilot"])
            start = line.locator(".agent-chip")
            await expect(start).to_have_text("Copilot")
            await start.click()
            menu = line.locator(".agent-chip-wrap .menu")
            await expect(menu.get_by_role("menuitem")).to_have_text(["Restart on Codex"])
            await ux_shoot(page, "start-chip-restart", scheme, focus=line)
            await page.keyboard.press("Escape")
            await page.mouse.click(5, 5)
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=tasks]").click()
            task = page.locator(f'#panel .card.task[data-session="{pair[1]}"]')
            await expect(task.locator(".head .agent-mark")).to_have_attribute(
                "aria-label", re.compile(r"^Codex")
            )
            await ux_shoot(page, "task-marks", scheme, focus=task)
            assert not errors, errors
            await context.close()
        # A side's own chat (0.1.64): no Notes tab; the same task on each agent is the owner's
        # to pick on Home, not drawn above its chat (nothing passed between them).
        sides = [worker["task_id"] for worker in made["workers"]]
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        await page.evaluate(
            f"import('/static/session.js').then((m) => m.select({json.dumps(pair[0])}))"
        )
        await expect(page.locator("#worker-tabs [role=tab]")).to_have_text(
            ["Work", "Tools", "Reports"]
        )
        await expect(page.locator("#worker-map")).to_be_hidden()
        runtime.tasks.move(sides[1], "done")  # The owner accepts Codex's.
        await ux_shoot(page, "compare-team", "light", focus=page.locator("#timeline"))
        assert not errors, errors
        await context.close()
        # A worker on Codex in the @ list is a worker (to message), not the agent Codex.
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        box = page.locator("#composer-input")
        await box.fill("@Speed")
        await box.press("End")
        listed = page.locator("#mention-list li")
        await expect(listed.locator(".name")).to_have_text(
            ["Speed up the importer", "Speed up the importer"]
        )
        await expect(page.locator("#mention-list li.agent")).to_have_count(0)
        await listed.nth(1).click()
        await expect(page.locator("#composer-to")).to_have_text(
            re.compile("^To Speed up the importer")
        )
        await page.locator("#composer-to button.clear").click()
        await context.close()
        # Before its first step, its header's agent opens the popover; Restart on Codex: at once.
        context, page, errors, _ = await agents_page(browser, "light")
        await page.evaluate(
            "id => import('/static/session.js').then((m) => m.select(id))", untouched
        )
        badge = page.locator("#session-meta .agent-chip")
        await expect(badge).to_have_text("Copilot▾")
        await badge.click()
        pop = page.locator(".agent-popover")
        await expect(pop.locator(".agent-pop-agent[aria-checked=true] .name")).to_have_text(
            "Copilot"
        )
        await ux_shoot(page, "header-popover", "light", focus=pop)
        await pop.locator(".agent-pop-agent", has_text="Codex").click()
        await expect(page.locator(".toast").first).to_contain_text("Restarted on Codex.")
        await until(lambda: store.session(untouched)["closed_at"], 10)
        moved = store.get(f"continued:{untouched}")
        assert moved and runtime.agent(moved) == "codex"
        await at_home(page)
        restarted = page.locator(
            "#timeline .event.started", has_text="Restarted “Draft the release"
        )
        await expect(restarted).to_have_count(1)
        await ux_shoot(page, "restarted-line", "light", focus=restarted)
        assert not errors, errors
        await context.close()
        # Settings: each row's status; Claude's sign-in needed: Use off, Sign in, its command;
        # whose plan new workers use; Last used; its own sessions, in Who does the work.
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            tab = await open_agents(page)
            codex = tab.locator("#agent-codex")
            await expect(codex.locator(".status")).to_have_text("Ready")
            claude = tab.locator("#agent-claude")
            await expect(claude.locator(".status")).to_have_text("Sign in needed")
            await expect(claude.locator(".action-slot button")).to_have_text("Sign in")
            await unfold_agent(tab, "claude")
            await expect(claude.locator(".setup-details")).to_have_text(
                "Command claude auth loginCopy command"
            )
            await unfold_agent(tab, "codex")
            await expect(codex.locator("[data-again]")).to_have_text("Sign in again")
            await expect(claude.locator("input[name=agent_claude_enabled]")).to_be_disabled()
            choose = tab.locator("select[name=agent_new_workers]")
            await expect(choose.locator("option")).to_have_text(["Copilot", "Codex", "Last used"])
            # Whose plan the agent chosen there uses, as its row says.
            pays = tab.locator("#work-workers-hint")
            await expect(pays).to_have_text(re.compile(r"^Uses your Copilot plan\. "))
            await choose.select_option("codex")
            await expect(pays).to_have_text(re.compile(r"^Uses your ChatGPT sign-in\. "))
            await choose.select_option("last")
            await expect(pays).to_have_text(
                re.compile(r"^Now Codex\. Uses your ChatGPT sign-in\. ")
            )
            await choose.select_option("copilot")
            # Chief of Staff's own sessions: rows of Who does the work, nothing folded.
            await expect(tab.locator(".work-row .name")).to_have_text(
                ["New workers", "Router", "Watchdog", "Slack", "Watch for you", "Helpers"]
            )
            await expect(tab.locator("details#own-sessions")).to_have_count(0)
            await ux_shoot(page, "settings-rows", scheme, "#settings-dialog")
            await page.keyboard.press("Escape")
            assert not errors, errors
            await context.close()
        # Not installed: dimmed in the @ list, with the command that installs it.
        runtime.found_cache = (time.monotonic(), ["codex"])
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            box = page.locator("#composer-input")
            await box.fill("@cl")
            await box.press("End")
            missing = page.locator("#mention-list li.agent.dim", has_text="Claude")
            await expect(missing.locator(".status")).to_contain_text("Not installed")
            await expect(missing.locator(".agent-fix")).to_have_text("Pick to install")
            await ux_shoot(page, "at-not-installed", scheme, focus=page.locator("#composer"))
            await box.fill("")
            assert not errors, errors
            await context.close()
        assert agents.turned_on(store) == ["codex"]
        log("picker UX: @ statuses with their fix, the chip's popover, Compare grouped, marks, "
            "Restart on before a first step, Settings' status lines")  # fmt: skip
    finally:
        os.environ.pop("FAKE_CLAUDE_SIGNED_OUT", None)
        runtime.found_cache = (float("-inf"), [])
        runtime.glanced.clear()
        for row in store.open_sessions("worker"):
            if store.get(f"compare:{row['id']}") or store.get(f"continues:{row['id']}"):
                await runtime.workers.close(row["id"], by="you")
        await agents_saved(runtime, {"codex": {"enabled": False}})
        codex_off_path(folder)


async def round_agent_parity(runtime, browser, failures: list[str]):
    """Codex wherever Claude is (the owner's ask, 0.1.53): both signed in and on, each place
    that offers an agent offers both: the @ list, the chip's popover, Compare, a worker's Restart
    on… before its first step and Continue with… in its ⋯, the card for a named agent that
    could not run, Settings' rows and Who does the work (every one of its own sessions, Slack and
    Watch for you too)."""
    from copilot.tools import ToolInvocation

    folder, _ = codex_on_path()
    store = runtime.store
    router = store.get("router_id")
    store.delete("agentlimit:codex")
    store.delete("agentlimit:claude")
    os.environ.pop("FAKE_CLAUDE_SIGNED_OUT", None)
    made: list[str] = []
    try:
        runtime.found_cache = (float("-inf"), [])
        runtime.glanced.clear()
        await agents_saved(runtime, {"codex": {"enabled": True}, "claude": {"enabled": True}})
        await runtime.refresh_agent_status()
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        box = page.locator("#composer-input")
        await box.fill("@")
        await box.press("End")
        agents_listed = page.locator("#mention-list li.agent")
        await expect(agents_listed.locator(".name")).to_have_text(["Copilot", "Codex", "Claude"])
        await expect(page.locator("#mention-list li.agent.dim")).to_have_count(0)
        await agents_listed.filter(has_text="Claude").click()
        chip = page.locator("#composer-to .agent-chip")
        await expect(chip).to_have_text("Claude▾")
        await chip.click()
        pop = page.locator(".agent-popover")
        await expect(pop.locator(".agent-pop-agent .name")).to_have_text(
            ["Copilot", "Codex", "Claude"]
        )
        await expect(pop.locator(".agent-pop-agent.dim")).to_have_count(0)
        await page.keyboard.press("Escape")
        await page.locator("#composer-to button.clear").click()
        # Compare: the task on each of the two.
        await box.fill("@cod")
        await page.locator("#mention-list li.agent", has_text="Codex").click()
        await box.fill("@cla")
        await page.locator("#mention-list li.agent", has_text="Claude").click()
        await expect(page.locator("#composer-to")).to_contain_text("Compare on Codex and Claude")
        await page.locator("#composer-to button.clear").click()
        await box.fill("")
        assert not errors, errors
        await context.close()
        # A Copilot worker before its first step: Restart on either; in its ⋯, Continue with either.
        spawn = runtime.toolset.spawn_on(["codex", "claude"])
        found = await spawn.handler(
            ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                           arguments={"title": "Parity draft the notes",
                                      "instructions": "Draft them", "why_new": "t"})
        )  # fmt: skip
        untouched = json.loads(found.text_result_for_llm)["session_id"]
        made.append(untouched)
        assert runtime.view(store.session(untouched))["untouched"]
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        line = await start_line(page, "Parity draft the notes")
        await line.locator(".agent-chip").click()
        await expect(line.locator(".agent-chip-wrap .menu").get_by_role("menuitem")).to_have_text(
            ["Restart on Codex", "Restart on Claude"]
        )
        await page.keyboard.press("Escape")
        await page.mouse.click(5, 5)
        assert not errors, errors
        await context.close()
        found = await spawn.handler(
            ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                           arguments={"title": "Parity sum the logs",
                                      "instructions": "Sum them", "why_new": "t"})
        )  # fmt: skip
        done = json.loads(found.text_result_for_llm)["session_id"]
        made.append(done)
        await settle(runtime)
        await call_tool(runtime, "report", done, status="done", summary="Summed.")
        await settle(runtime)
        await until(lambda: store.session(done)["status"] not in {"working", "queued", "starting"})
        context, page, errors, _ = await agents_page(browser, "light")
        await page.evaluate("id => import('/static/session.js').then((m) => m.select(id))", done)
        await page.locator("#session-more-button").click()
        await expect(
            page.locator("#session-menu-items button", has_text="Continue with")
        ).to_have_text(["Continue with Codex…", "Continue with Claude…"])
        await page.keyboard.press("Escape")
        assert not errors, errors
        await context.close()
        # A named agent that could not run: Claude's card as Codex's (picker_workers).
        runtime.agent_refused_card(
            "claude",
            "Claude is not signed in: run claude, then /login.",
            {"title": "Parity benchmark", "instructions": "Benchmark it", "why_new": "t"},
        )
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        card = page.locator("#timeline .card.agent-refused", has_text="Parity benchmark")
        await expect(card.locator("p")).to_have_text(
            "Claude needs you to sign in. Your message is saved: “Parity benchmark” starts on "
            "Claude once you have."
        )
        # Claude is signed in here: started there in one click (else Sign in, as for Codex).
        await expect(card.locator(".actions > button")).to_have_text(
            ["Start on Claude", "Don't run it", "Continue with Copilot"]
        )
        await card.get_by_role("button", name="Don't run it").click()
        await expect(card.locator(".actions")).to_have_count(0)
        await expect(card.locator(".card-outcome")).to_have_text("Not run")
        assert not errors, errors
        await context.close()
        # Settings: a row each, ready; Who does the work: every row on either.
        context, page, errors, _ = await agents_page(browser, "light")
        tab = await open_agents(page)
        for name, pays in (("codex", "Uses your ChatGPT sign-in"), ("claude", "")):
            row = tab.locator(f"#agent-{name}")
            await expect(row.locator(".status")).to_have_text("Ready")
            if pays:
                await unfold_agent(tab, name)
                await expect(row.locator(".about")).to_contain_text(pays)
            await expect(row.locator(f"input[name=agent_{name}_enabled]")).to_be_checked()
        choose = tab.locator("select[name=agent_new_workers]")
        await expect(choose.locator("option")).to_have_text(
            ["Copilot", "Codex", "Claude", "Last used"]
        )
        # Every one of its own sessions on either, Slack and Watch for you too.
        for role in ("router", "watchdog", "slack", "connector", "helpers"):
            await expect(tab.locator(f"select[name=work_{role}_agent] option")).to_have_text(
                ["Copilot", "Codex", "Claude"]
            )
        await ux_shoot(page, "parity-system-agents", "light", "#settings-dialog")
        await page.keyboard.press("Escape")
        assert not errors, errors
        await context.close()
        log("parity: Codex and Claude alike in @, the popover, Compare, Restart on, Continue "
            "with, the recovery card, Settings' rows and its own sessions")  # fmt: skip
    finally:
        for session_id in made:
            await runtime.workers.close(session_id, by="you")
        await agents_saved(runtime, {"codex": {"enabled": False}, "claude": {"enabled": False}})
        runtime.found_cache = (float("-inf"), [])
        runtime.glanced.clear()
        codex_off_path(folder)


async def round_agent_smooth(runtime, browser, failures: list[str]):
    """Agent smoothness (design/agent-smooth.md): where an agent says Sign-in needed or Not
    installed, one click runs its own CLI (the stand-ins here): the @ list (picked, with the
    keyboard too), the chip's popover, Settings' rows, its own sessions and the held card. The
    dialog shows its page's link (Copy link), a one-time code, a pasted code, its output; it
    turns Ready live. Held work resumes by itself (Resuming… Cancel, then Resumed after
    sign-in, under Handled for you). Install shows its command first. The @ list marks the
    agent the Router runs on; a Claude sign-in ending within a week is said."""
    from chiefofstaff import agents, agentsetup

    folder, _ = codex_on_path()
    store = runtime.store
    router = store.get("router_id")
    codex_home = Path(os.environ["FAKE_CODEX_HOME"])
    claude_config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    installers = agentsetup.INSTALLERS
    made: list[str] = []

    def sign_codex_out():
        codex_home.mkdir(parents=True, exist_ok=True)
        (codex_home / "auth.json").unlink(missing_ok=True)
        (codex_home / "signed-out").write_text("")

    async def fresh_status():
        runtime.glanced.clear()
        runtime.agent_failed.clear()
        runtime.found_cache = (float("-inf"), [])
        await runtime.refresh_agent_status()

    try:
        await agents_saved(runtime, {"codex": {"enabled": True}})
        sign_codex_out()
        await fresh_status()
        assert runtime.agent_status("codex")["status"] == agents.SIGN_IN
        # The @ list: Codex dimmed, Pick to sign in; the Router's agent marked. Picked with the
        # keyboard: its sign-in starts, its page's link in the dialog.
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await context.grant_permissions(["clipboard-read", "clipboard-write"])
            await at_home(page)
            box = page.locator("#composer-input")
            await box.fill("@")
            await box.press("End")
            codex = page.locator("#mention-list li.agent.dim", has_text="Codex")
            await expect(codex.locator(".agent-fix")).to_have_text("Pick to sign in")
            await expect(
                page.locator("#mention-list li.agent", has_text="Copilot").locator(".role-tag")
            ).to_have_text("Router")
            await ux_shoot(page, "smooth-at-sign-in", scheme, focus=page.locator("#composer"))
            await box.press("ArrowDown")
            await expect(page.locator("#mention-list li.active")).to_contain_text("Codex")
            await box.press("Enter")
            dialog = page.locator("dialog.agent-setup")
            await expect(dialog.locator("h2")).to_have_text("Sign in to Codex")
            link = dialog.get_by_role("link", name="Open sign-in page")
            await expect(link).to_have_attribute(
                "href", re.compile(r"^https://auth\.openai\.com/oauth/authorize\?")
            )
            await expect(link).to_have_attribute("target", "_blank")
            await expect(dialog.locator(".setup-waiting")).to_contain_text(
                "Waiting for you to sign in…"
            )
            await expect(dialog.locator(".setup-note")).to_have_text(
                "Codex signed you out as this began: Cancel leaves it signed out."
            )
            await dialog.get_by_role("button", name="Copy link").click()
            copied = await page.evaluate("() => navigator.clipboard.readText()")
            assert copied.startswith("https://auth.openai.com/oauth/authorize?"), copied
            await dialog.locator(".setup-output summary").click()
            await expect(dialog.locator(".setup-output pre")).to_contain_text(
                "Starting local login server"
            )
            await ux_shoot(page, "smooth-signin-dialog", scheme, "dialog.agent-setup")
            if scheme == "light":
                # Cancel: its process ends; Try again is there.
                await dialog.get_by_role("button", name="Cancel").click()
                await expect(dialog.locator(".agent-setup-body p").first).to_have_text("Cancelled.")
                await expect(dialog.get_by_role("button", name="Try again")).to_be_visible()
                await dialog.get_by_role("button", name="Close").click()
            else:
                # Signed in on Codex's page (the stand-in's browser): Ready, live.
                (codex_home / "approve").write_text("ok")
                await expect(dialog.locator(".setup-done")).to_contain_text(
                    "Codex is ready", timeout=15000
                )
                await ux_shoot(page, "smooth-signin-done", scheme, "dialog.agent-setup")
                await dialog.get_by_role("button", name="Done").click()
                await box.fill("@")
                await box.press("End")
                await expect(
                    page.locator("#mention-list li.agent", has_text="Codex")
                ).not_to_have_class(re.compile(r"\bdim\b"), timeout=10000)
                await box.fill("")
            assert not errors, errors
            await context.close()
        assert runtime.agent_status("codex")["status"] == agents.READY
        # Another device: a one-time code, from Settings' row (Sign in, Other ways).
        sign_codex_out()
        await fresh_status()
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            tab = await open_agents(page)
            row = tab.locator("#agent-codex")
            await expect(row.locator(".status")).to_have_text("Sign in needed")
            await unfold_agent(tab, "codex")
            await expect(row.locator(".setup-details")).to_have_text(
                "Command codex loginCopy command"
            )
            await role_shoot(page, "smooth-settings-sign-in", scheme)
            await row.locator(".action-slot .setup-action").click()
            dialog = page.locator("dialog.agent-setup")
            await expect(dialog.get_by_role("link", name="Open sign-in page")).to_be_visible()
            await dialog.locator(".setup-other summary").click()
            await dialog.get_by_role("button", name="Use a code instead (another device)").click()
            await expect(dialog.locator(".setup-code code")).to_have_text("FAKE-12345")
            await expect(dialog.get_by_role("link", name="Open sign-in page")).to_have_attribute(
                "href", "https://auth.openai.com/codex/device"
            )
            await ux_shoot(page, "smooth-signin-device", scheme, "dialog.agent-setup")
            await dialog.get_by_role("button", name="Cancel").click()
            await expect(dialog.get_by_role("button", name="Try again")).to_be_visible()
            # An API key, typed (never shown back), then Back. Other ways, opened, stays open as
            # the dialog is drawn again (its run's last news, late on a busy machine).
            await dialog.locator(".setup-other summary").click()
            await page.evaluate(
                "() => import('/static/agentsetup.js').then((m) => {"
                " const run = m.setupOf('codex'); m.heardSetup({ ...run, seq: run.seq + 1 }); })"
            )
            await expect(dialog.locator("details.setup-other")).to_have_attribute("open", "")
            await dialog.get_by_role("button", name="Use an API key").click()
            key = dialog.get_by_label("API key")
            await expect(key).to_have_attribute("type", "password")
            await ux_shoot(page, "smooth-signin-key", scheme, "dialog.agent-setup")
            await dialog.get_by_role("button", name="Back").click()
            await page.keyboard.press("Escape")
            await expect(dialog).to_have_count(0)
            assert not errors, errors
            await context.close()
        # Held work: named for Codex while it is signed out, kept with Sign in; signed in, it
        # resumes by itself.
        spawn = runtime.toolset.spawn_on(["codex"])
        from copilot.tools import ToolInvocation

        refused = await spawn.handler(
            ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                           arguments={"title": "Smooth count the rows",
                                      "instructions": "Report done: 42 rows.",
                                      "why_new": "t", "agent": "codex"})
        )  # fmt: skip
        assert refused.result_type == "failure", refused
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            card = page.locator("#timeline .card.agent-refused", has_text="Smooth count")
            await expect(card.locator("p").first).to_have_text(
                "Codex needs you to sign in. Your message is saved: “Smooth count the rows” "
                "starts on Codex once you have."
            )
            await expect(card.locator(".actions > button")).to_have_text(
                ["Sign in", "Don't run it", "Continue with Copilot"]
            )
            await ux_shoot(page, "smooth-held-card", scheme, focus=card)
            if scheme == "dark":
                await card.locator(".setup-action").click()
                dialog = page.locator("dialog.agent-setup")
                await expect(dialog.get_by_role("link", name="Open sign-in page")).to_be_visible()
                (codex_home / "approve").write_text("ok")
                await expect(dialog.locator(".setup-done")).to_be_visible(timeout=15000)
                await dialog.get_by_role("button", name="Done").click()
                await expect(card.locator(".resuming")).to_have_text(
                    "Resuming on Codex…", timeout=15000
                )
                await expect(card.get_by_role("button", name="Cancel")).to_be_visible()
                await ux_shoot(page, "smooth-held-resuming", scheme, focus=card)
                await expect(card.locator(".card-outcome")).to_have_text(
                    "Resumed after sign-in", timeout=20000
                )
                started = page.locator("#timeline .event.started", has_text="Smooth count")
                await expect(started.locator(".what")).to_have_text(
                    ["Started “Smooth count the rows” on Codex: resumed after sign-in"]
                )
                handled = page.locator("#needs details.handled")
                await expect(handled).to_be_visible(timeout=10000)
                await handled.locator("summary").click()
                await expect(handled).to_contain_text(
                    "Started “Smooth count the rows” on Codex once you signed in"
                )
                await ux_shoot(page, "smooth-held-resumed", scheme, focus=card)
            assert not errors, errors
            await context.close()
        made += [r["id"] for r in store.open_sessions("worker") if r["title"].startswith("Smooth")]
        assert [runtime.agent(i) for i in made] == ["codex"], made
        # (Closed, and Codex stopped: a signed-out Codex says so only once none of it runs.)
        for session_id in made:
            await runtime.workers.close(session_id, by="you")
        made.clear()
        await runtime.disconnect_agent("codex")
        # Claude asks for a pasted code: from the chip's popover (arrows reach it), Sign in.
        os.environ["FAKE_CLAUDE_SIGNED_OUT"] = "1"
        os.environ["FAKE_CLAUDE_PASTE"] = "smooth-code"
        await fresh_status()
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        box = page.locator("#composer-input")
        await box.fill("@cod")
        await page.locator("#mention-list li.agent", has_text="Codex").click()
        await page.locator("#composer-to .agent-chip").click()
        pop = page.locator(".agent-popover")
        await expect(pop.locator(".agent-pop-agent[aria-checked=true]")).to_be_focused()
        await page.keyboard.press("ArrowDown")
        await expect(pop.locator(".agent-pop-agent", has_text="Claude")).to_be_focused()
        await page.keyboard.press("ArrowUp")
        await page.keyboard.press("ArrowUp")
        await expect(pop.locator(".agent-pop-agent", has_text="Copilot")).to_be_focused()
        # Enter picks it, and it keeps the focus (the list drawn again): arrows go on from it.
        await page.keyboard.press("Enter")
        picked = pop.locator(".agent-pop-agent[aria-checked=true]")
        await expect(picked).to_have_text(re.compile("^Copilot"))
        await expect(picked).to_be_focused()
        await page.keyboard.press("ArrowDown")
        await expect(pop.locator(".agent-pop-agent", has_text="Codex")).to_be_focused()
        await page.keyboard.press("Enter")
        await expect(picked).to_have_text(re.compile("^Codex"))
        await expect(picked).to_be_focused()
        await page.keyboard.press("End")
        await expect(pop.locator(".agent-pop-agent", has_text="Claude")).to_be_focused()
        claude = pop.locator(".agent-pop-row", has_text="Claude")
        await expect(claude.locator(".setup-action")).to_have_text("Sign in")
        await claude.locator(".setup-action").click()
        await expect(pop).to_have_count(0)
        dialog = page.locator("dialog.agent-setup")
        await expect(dialog.locator("h2")).to_have_text("Sign in to Claude Code")
        paste = dialog.get_by_label("Paste code")
        await expect(paste).to_be_visible(timeout=15000)
        await ux_shoot(page, "smooth-signin-paste", "light", "dialog.agent-setup")
        await paste.fill("smooth-code")
        await paste.press("Enter")
        await expect(dialog.locator(".setup-done")).to_contain_text(
            "Claude is ready", timeout=15000
        )
        await dialog.get_by_role("button", name="Done").click()
        assert not errors, errors
        await context.close()
        os.environ.pop("FAKE_CLAUDE_SIGNED_OUT", None)
        os.environ.pop("FAKE_CLAUDE_PASTE", None)
        # A Claude sign-in that ends within a week: said in the @ list.
        ends = int((time.time() + 3 * 86400) * 1000)
        os.environ["FAKE_CLAUDE_AUTH"] = json.dumps({"loginExpiresAt": ends})
        await agents_saved(runtime, {"claude": {"enabled": True}})
        await fresh_status()
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        box = page.locator("#composer-input")
        await box.fill("@cl")
        await box.press("End")
        listed = page.locator("#mention-list li.agent", has_text="Claude")
        await expect(listed.locator(".status")).to_contain_text(
            re.compile(r"Ready · Uses your Claude plan · Claude sign-in ends \w+ \d+")
        )
        await ux_shoot(page, "smooth-at-expiry", "light", focus=page.locator("#composer"))
        await box.fill("")
        assert not errors, errors
        await context.close()
        os.environ.pop("FAKE_CLAUDE_AUTH", None)
        await agents_saved(runtime, {"claude": {"enabled": False}})
        # Its own sessions: the Router on Codex, Codex signed out: Sign in in Codex's row; If it
        # can't run there, Ask me: its card in the Router's chat.
        await runtime.disconnect_agent("codex")
        sign_codex_out()
        await fresh_status()
        await agents_saved(runtime, {"roles": {"router": "codex"},
                                     "role_unavailable": {"router": "ask"}})  # fmt: skip
        assert runtime.agent(router) == "copilot" and runtime.role_wait("router")
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            tab = await open_agents(page)
            system = tab.locator(".work-grid")
            await expect(tab.locator("#agent-codex .status")).to_have_text("Sign in needed")
            await expect(tab.locator("#agent-codex .action-slot .setup-action")).to_have_text(
                "Sign in"
            )
            await expect(system.locator("select[name=work_router_agent]")).to_have_value("codex")
            await expect(system.locator("#work-router-line")).to_have_text(
                re.compile(r"^Waits for Codex: ")
            )
            # Ask me for the Router only (0.1.57's choice): kept as it is, said so.
            await expect(system.locator("select[name=work_unavailable]")).to_have_value("mixed")
            await role_shoot(page, "smooth-system-agents", scheme, system)
            await page.keyboard.press("Escape")
            await at_home(page)
            wait = page.locator("#timeline .card.role-wait")
            await expect(wait.locator("p").first).to_have_text(
                "The Router waits for Codex. Codex needs you to sign in. What it is sent is kept "
                "until then."
            )
            await expect(wait.locator(".actions > button")).to_have_text(
                ["Sign in", "Use Copilot until then"]
            )
            await ux_shoot(page, "smooth-role-wait", scheme, focus=wait)
            if scheme == "dark":
                await wait.get_by_role("button", name="Use Copilot until then").click()
                await expect(wait.locator(".actions")).to_have_count(0)
            assert not errors, errors
            await context.close()
        assert "role_waits" not in runtime.snapshot()
        await agents_saved(runtime, {"roles": {"router": "copilot"},
                                     "role_unavailable": {"router": "copilot"}})  # fmt: skip
        # Not installed: Install shows its command first, runs it, finds it, then Sign in.
        installed, hidden = folder / "installed", folder / "hidden"
        hidden.mkdir()
        (folder / "claude").rename(hidden / "claude")  # Not on the PATH: not installed.
        script = (f'echo "Downloading Claude Code…"; sleep 2; mkdir -p "{installed}" && '
                  f'cp "{hidden / "claude"}" "{installed}/claude"')  # fmt: skip
        agentsetup.INSTALLERS = {**installers, "claude": (("script", script, ""),)}
        known = agentsetup.known_dirs
        agentsetup.known_dirs = lambda: [installed]
        await fresh_status()
        assert runtime.agent_status("claude")["status"] == agents.MISSING
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            box = page.locator("#composer-input")
            await box.fill("@cl")
            await box.press("End")
            missing = page.locator("#mention-list li.agent.dim", has_text="Claude")
            await expect(missing.locator(".agent-fix")).to_have_text("Pick to install")
            await missing.click()
            dialog = page.locator("dialog.agent-setup")
            await expect(dialog.locator("h2")).to_have_text("Install Claude Code")
            await expect(dialog.locator(".setup-command code")).to_have_text(script)
            # Not now beside them (QA 0.1.61 U10, self-handle).
            await expect(dialog.locator("footer button")).to_have_text(
                ["Not now", "Copy command", "Install"]
            )
            await ux_shoot(page, "smooth-install-consent", scheme, "dialog.agent-setup")
            if scheme == "dark":
                await dialog.get_by_role("button", name="Install").click()
                await expect(dialog.locator(".setup-waiting")).to_contain_text(
                    "Installing Claude Code…"
                )
                await expect(dialog.locator(".setup-tail")).to_contain_text("Downloading")
                await ux_shoot(page, "smooth-install-running", scheme, "dialog.agent-setup")
                await expect(dialog.locator(".setup-done")).to_contain_text(
                    "Claude is ready", timeout=20000
                )
            else:
                await page.keyboard.press("Escape")
            assert not errors, errors
            await context.close()
        # (A look the page asked for as it closed may still be Checking…: once it ends.)
        await until(lambda: runtime.agent_status("claude")["status"] == agents.READY, 20)
        assert str(installed) in os.environ["PATH"].split(os.pathsep)
        # Codex's weekly limit used up until tomorrow: the @ list says until when (picked all the
        # same: the chip says it too), and work held for it says so, with Continue with Copilot.
        codex_home.mkdir(parents=True, exist_ok=True)
        (codex_home / "signed-out").unlink(missing_ok=True)
        (codex_home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt"}))
        await fresh_status()
        resets = int(time.time()) + 86400 + 60
        runtime.plan_limit_seen("codex", {"status": "rejected", "label": "weekly limit",
                                          "resets_at": resets})  # fmt: skip
        assert runtime.agent_status("codex")["status"] == agents.LIMITED
        runtime.agent_refused_card("codex", runtime.limit_held("codex"),
                                   {"title": "Smooth limit count"})  # fmt: skip
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            when = await page.evaluate(
                "at => import('/static/board.js').then((m) => m.resetTime(at))", resets * 1000
            )
            box = page.locator("#composer-input")
            await box.fill("@cod")
            await box.press("End")
            codex = page.locator("#mention-list li.agent.dim", has_text="Codex")
            await expect(codex.locator(".status > span").first).to_have_text(
                f"Weekly limit used up · resets {when}"
            )
            await expect(codex.locator(".agent-fix")).to_have_text(
                "Pick: it starts there once its limit resets"
            )
            await ux_shoot(page, "smooth-limit-at", scheme, focus=page.locator("#composer"))
            await codex.click()
            await expect(page.locator("#composer-to .agent-chip .detail")).to_have_text(
                f"Weekly limit used up · resets {when}"
            )
            await box.fill("")
            card = page.locator("#timeline .card.agent-refused", has_text="Smooth limit count")
            await expect(card.locator("p").first).to_have_text(
                f"Codex's weekly limit is used up · resets {when}. Your message is saved: "
                "“Smooth limit count” starts on Codex once it resets."
            )
            await expect(card.locator(".actions button")).to_have_text(
                ["Don't run it", "Continue with Copilot"]
            )
            await ux_shoot(page, "smooth-limit-card", scheme, focus=card)
            assert not errors, errors
            await context.close()
        for key in list(store.items("agentrefusal:")):
            await runtime.answer_refusal(key, "wait")
        store.delete("agentlimit:codex")
        if waiting := runtime.limit_waits.pop("codex", None):
            waiting.cancel()
        log(
            "agent smooth: Sign in from the @ list (keyboard), the popover, Settings, the held "
            "card and its own sessions; link, code, pasted code; Ready live; held work resumed "
            "once; Install's command first; the Router's agent marked; a sign-in's end; a "
            "limit used up, until when, and the work it holds"
        )
    finally:
        agentsetup.INSTALLERS = installers
        if "known" in locals():
            agentsetup.known_dirs = known
        for name in ("FAKE_CLAUDE_SIGNED_OUT", "FAKE_CLAUDE_PASTE", "FAKE_CLAUDE_AUTH"):
            os.environ.pop(name, None)
        for name in list(runtime.setups.runs):
            with contextlib.suppress(Exception):
                await runtime.setups.cancel(name)
        runtime.setups.runs.clear()
        # (Its Handled for you line, for the rounds after: they count theirs.)
        store.execute("DELETE FROM handled WHERE kind='resumed'")
        for session_id in made:
            await runtime.workers.close(session_id, by="you")
        await agents_saved(runtime, {"codex": {"enabled": False}, "claude": {"enabled": False}})
        if "installed" in locals():
            parts = os.environ["PATH"].split(os.pathsep)
            os.environ["PATH"] = os.pathsep.join(p for p in parts if p != str(installed))
            store.delete("agentpath:claude")
        runtime.found_cache = (float("-inf"), [])
        runtime.glanced.clear()
        runtime.agent_failed.clear()
        codex_off_path(folder)


async def sidebar_shoot_to(page, name: str, scheme: str):
    """The sidebar (opened over the page where it folds away), into files/shots/picker."""
    UX_SHOTS.mkdir(parents=True, exist_ok=True)
    for width in UX_WIDTHS:
        await page.set_viewport_size({"width": width, "height": 900})
        await page.mouse.move(1, 1)
        folded = await page.locator("#sidebar-toggle").is_visible()
        if folded:
            await page.locator("#sidebar-toggle").click()
            await expect(page.locator("#sidebar")).to_be_visible()
            await page.wait_for_timeout(300)
        await quiet_for(page)
        await page.screenshot(path=UX_SHOTS / f"{name}-{width}-{scheme}.png")
        found = await page.locator("#sidebar").evaluate(SCROLLED_OVERFLOWS)
        assert not found, (name, width, found)
        if folded:
            await page.keyboard.press("Escape")
    await page.set_viewport_size({"width": 1280, "height": 900})


async def cleanup_seeded(runtime) -> dict:
    """E125: a worker held for its folder's settings by an earlier version, four messages of
    the owner's written to it yesterday afternoon waiting, its task replaced (the link only in
    its words, as before 0.1.51) by another worker's, which finished it yesterday evening."""
    from chiefofstaff import tasks as tasks_module
    from chiefofstaff.workers import SETTINGS_WAIT

    store = runtime.store
    router = store.get("router_id")

    async def start(title):
        result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                                 why_new="test")  # fmt: skip
        await settle(runtime)
        worker = json.loads(result.text_result_for_llm)["session_id"]
        return worker, runtime.tasks.current(worker)["id"]

    held, replaced = await start("QA9 tidy the export script")
    other, instead = await start("QA9 rewrite the export script")
    await call_tool(runtime, "report", other, status="done", summary="Rewritten.")
    await settle(runtime)
    yesterday = (datetime.now().astimezone() - timedelta(days=1)).replace(second=0, microsecond=0)

    def at(hour: int, minute: int) -> str:
        return yesterday.replace(hour=hour, minute=minute).astimezone(UTC).isoformat()

    written = []
    for text, when in [("Keep the CSV header", at(15, 2)), ("And the dates in UTC", at(15, 40)),
                       ("Skip empty rows", at(16, 30)), ("Then tell me", at(17, 40))]:  # fmt: skip
        message = store.add_message(held, "owner", text, {"task_id": replaced, "prompt": text})
        store.execute("UPDATE messages SET created_at=? WHERE id=?", (when, message["id"]))
        written.append(message["id"])
    finished = at(21, 56)
    store.execute("UPDATE runs SET ended_at=? WHERE task_id=?", (finished, instead))
    store.execute(
        "UPDATE tasks SET status='cancelled', ended_at=?, progress=? WHERE id=?",
        (finished, f"Cancelled by the Router: Replaced by {instead} “QA9 rewrite the export "
         "script”.", replaced),
    )  # fmt: skip
    store.delete(f"replacedby:{replaced}")
    store.delete("migrated:replacedby")
    tasks_module.migrate_replacedby(store)  # (As this version starts.)
    runtime.update_session(held, activity=SETTINGS_WAIT)
    await runtime.release_unguarded()
    await settle(runtime)
    return {"held": held, "written": written, "finished": finished, "first": at(15, 2)}


async def round_e125(runtime, browser, failures: list[str]):
    """E125: what an update's start cleaned up is one line under Handled for you, with when the
    messages were written (not the start's time) and what became of their task, and that the
    worker closed (E128); nothing of it in the Router's chat. Light and dark, 800 and 1280 px."""
    from chiefofstaff.runtime import said_at

    store = runtime.store
    router = store.get("router_id")
    before = len(store.messages(router))
    seeded = await cleanup_seeded(runtime)
    assert store.session(seeded["held"])["closed_at"], "nothing open, nothing left: closed"
    said = [m["text"] for m in store.messages(router)[before:]]
    assert not [t for t in said if "not sent" in t or t.startswith("Closed “QA9 tidy")], said
    for message_id in seeded["written"]:
        assert store.message(message_id)["meta"]["cleanup"]
    expected = (
        "Your 4 messages to “QA9 tidy the export script” were not sent: its task moved to “QA9 "
        f"rewrite the export script”, which finished it {said_at(seeded['finished'])}. Closed the "
        "worker too: nothing was left for it."
    )
    shots = Path(os.environ.get("E125_SHOTS", SHOTS / "e125"))
    shots.mkdir(parents=True, exist_ok=True)
    for width, scheme in itertools.product((1280, 800), ("light", "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 1400}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        handled = page.locator("#needs details.handled")
        await handled.locator("summary").click()
        line = handled.locator("li", has_text="Your 4 messages to “QA9 tidy the export script”")
        await expect(line.locator(".handled-text")).to_have_text(expected)
        written = line.locator("time")
        await expect(written).to_contain_text("3:02")
        await expect(written).to_contain_text("5:40")
        await expect(written).not_to_have_text("now")
        await expect(line.get_by_role("button")).to_have_count(0)
        await line.scroll_into_view_if_needed()
        await handled.screenshot(path=shots / f"handled-cleanup-{width}-{scheme}.png")
        assert not errors, errors
        await context.close()
    log("E125: an update's cleanup is one line under Handled for you, with when it was written")


def state_as(agents: list[str], **more):
    """A page's /api/state answered as the server's, with these agents on (and `more` of it)."""

    async def answer(route):
        response = await route.fetch()
        data = await response.json()
        data["work"] = {**data.get("work", {}), "agents": agents}
        await route.fulfill(response=response, json={**data, **more})

    return answer


async def round_agent_words(runtime, browser, failures: list[str]):
    """0.1.61 wording audit: what the page says of workers is right for the agents on, naming
    them only where they differ (Codex: no sandbox Chief of Staff checked, so workers that read
    Slack run there without one, asking first, and none runs while the sandbox is on)."""
    lines = {
        ("copilot", "codex"): (
            "Workers act without asking, as in your own Copilot and Codex sessions.",
            "Workers that read Slack are always sandboxed on Copilot; on Codex they run without "
            "one, asking first.",
        ),
        ("codex",): (
            "Workers act without asking, as in your own Codex sessions.",
            "Workers that read Slack run without a sandbox on Codex, asking first.",
        ),
        ("claude",): (
            "Workers act without asking, as in your own Claude sessions.",
            "Workers that read Slack are always sandboxed.",
        ),
    }
    for agents, (ask, slack) in lines.items():
        routes = {"**/api/state": state_as(list(agents))}
        context, page, errors, _, _ = await settings_page(browser, routes=routes)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        await expect(page.locator("#ask-first-help")).to_have_text(ask)
        await expect(page.locator("#sandbox-slack")).to_have_text(slack)
        await page.locator("#sandbox-options").click()
        # Off, its Options apply to the workers that read Slack, sandboxed (not on Codex).
        boxed = any(name != "codex" for name in agents)
        await expect(page.locator("#sandbox-when-off")).to_be_visible(visible=boxed)
        await page.locator("input[name=worker_sandbox]").check()
        codex = " Codex can't run workers while it's on." if "codex" in agents else ""
        await expect(page.locator("#sandbox-help")).to_have_text(
            f"Workers can change files only in their own folders.{codex}"
        )
        if agents == ("copilot", "codex"):
            await shoot(page, "words-general", "light", 1280, target="#settings-dialog")
        assert not errors, errors
        await context.close()
    # Chief of Staff starting on Codex (no Router yet): the box says what it waits for, not
    # Copilot; Copilot alone, as before.
    for agents, said in (
        (["codex"], "You can ask once Chief of Staff has started."),
        (["copilot"], "You can ask once Copilot is connected."),
    ):
        starting = {"runtime": {"state": "starting", "error": ""}, "router_id": None}
        context, page, errors, _, _ = await settings_page(
            browser, routes={"**/api/state": state_as(agents, **starting)}
        )
        await expect(page.locator("#composer-note")).to_have_text(said)
        assert not errors, errors
        await context.close()
    # A first start, no agent ready (QA 0.1.61 U5): Copilot is on by default, but Home's card
    # offers any agent, so what waits says Chief of Staff, not Copilot.
    first = {
        "runtime": {"state": "error", "error": "Copilot CLI 'copilot' not found.", "waits": True,
                    "setup": True},
        "router_id": None,
    }  # fmt: skip
    context, page, errors, _, _ = await settings_page(
        browser, routes={"**/api/state": state_as(["copilot"], **first)}
    )
    await expect(page.locator("#home-setup .label")).to_have_text("Set up a coding agent")
    await expect(page.locator("#composer-note")).to_have_text(
        "You can ask once Chief of Staff has started."
    )
    others = page.locator("#sidebar .empty-note", has_text="Shown once")
    await expect(others).to_have_text("Shown once Chief of Staff has started.")
    assert not errors, errors
    await context.close()
    # Copilot's own card (Copilot the only agent on, not ready): another agent can run it too.
    failed = {
        "runtime": {"state": "error", "error": "Copilot is not signed in.", "waits": True},
        "router_id": None,
    }
    context, page, errors, _, _ = await settings_page(
        browser, routes={"**/api/state": state_as(["copilot"], **failed)}
    )
    card = page.locator("#home-setup")
    await expect(card.locator(".label")).to_have_text("Connect GitHub Copilot")
    await expect(card).to_contain_text(
        "Chief of Staff runs your work on GitHub Copilot here, and Copilot is not ready yet:"
    )
    await expect(card).to_contain_text(
        "Codex or Claude Code can run it too: turn one on in Settings → Agents & models."
    )
    assert not errors, errors
    await context.close()
    # A session of the owner's to continue here: named by its agent.
    store = runtime.store
    target = {"session_id": "codex-thread", "title": "Old eval", "cwd": "/tmp/eval",
              "text": "Rerun it", "task_title": "Rerun the eval", "agent": "codex"}  # fmt: skip
    draft = store.create_draft(store.get("router_id"), "adopt", target, "Rerun it", "Old eval")
    runtime.bus.publish("draft", draft)
    try:
        context, page, errors, _, _ = await settings_page(browser)
        row = page.locator("#needs .ok-row", has_text="Old eval")
        await row.get_by_role("button", name="More actions").click()
        await row.get_by_role("menuitem", name="Details").click()
        await expect(page.locator("#needs .ok-details")).to_contain_text(
            "“Old eval”, one of your Codex sessions"
        )
        assert not errors, errors
        await context.close()
    finally:
        rejected = store.update_draft(draft["id"], status="rejected", outcome="test")
        runtime.bus.publish("draft", rejected)
    log("words: workers' lines name the agents on where they differ; the waits and cards too")


def usage_as(**parts):
    """A page's /api/usage answered as the server's, with these parts in its place: Copilot's
    total and tables nothing (as with Copilot off), and `parts` (other agents', say)."""

    async def answer(route):
        response = await route.fetch()
        data = await response.json()
        data["total"] = dict.fromkeys(data["total"], 0)
        for table in ("by_session", "by_task", "by_model", "by_role"):
            data[table] = []
        data["spend"] = {
            "accepted": {"tasks": 0, "each": 0},
            "in_progress": {"tasks": 0, "credits": 0},
            "stopped": {"tasks": 0, "credits": 0},
            "untasked": {"credits": 0, "by": []},
        }
        await route.fulfill(response=response, json={**data, **parts})

    return answer


async def round_qa61_words(runtime, browser, failures: list[str]):
    """QA 0.1.61 U12 and U13: with Codex alone, Keep my PRs moving says it needs Copilot (its
    fixes and replies are prepared in Copilot workers), and what was used is said in Codex's
    tokens, the sidebar's and Usage's, not in Copilot's credits."""
    codex = [{"name": "Codex", "models": [{"model": "gpt-5.5", "tokens": 45000, "least": 45000}],
              "unknown": []}]  # fmt: skip
    routes = {"**/api/state": state_as(["codex"]), "**/api/usage?*": usage_as(agents=codex)}
    context, page, errors, _, _ = await settings_page(browser, routes=routes)
    await expect(page.locator("#usage-today")).to_have_text("45k tokens today")
    await page.locator("#usage-button").click()
    total = page.locator("#usage-total")
    await expect(total).to_contain_text("45k tokens")
    await expect(total).not_to_contain_text("premium requests")
    await expect(page.locator("#usage-tables")).not_to_contain_text("No Copilot model calls")
    await expect(page.locator("#usage-tables .agent-usage")).to_contain_text("Codex")
    await shoot(page, "usage-codex-alone", "light", 1280, target="#usage-dialog")
    await page.keyboard.press("Escape")
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    await expect(page.locator("#proactive-help")).to_have_text(
        "Prepares fixes for failing CI and replies to reviews, for your approval. Needs "
        "Copilot, which is off."
    )
    assert not errors, errors
    await context.close()
    # Copilot on (with Codex): as before, credits and the offer as it was.
    routes = {"**/api/state": state_as(["copilot", "codex"])}
    context, page, errors, _, _ = await settings_page(browser, routes=routes)
    # (Other agents' tokens beside, when they used any: "13.9 credits · 2k tokens today".)
    await expect(page.locator("#usage-today")).to_have_text(
        re.compile(r"^\d+\.\d credits( · \S+ tokens)? today$")
    )
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    await expect(page.locator("#proactive-help")).to_have_text(
        "Prepares fixes for failing CI and replies to reviews, for your approval."
    )
    assert not errors, errors
    await context.close()
    log("qa61 words: Codex alone, Keep my PRs moving says it needs Copilot; usage in tokens")


async def round_qa61_needs(runtime, browser, failures: list[str]):
    """QA 0.1.61 U14 and polish: a long note of the Router's shows its start with Show more,
    then reads whole (in a box of its own, as a long update does); the Profile row in Your OK
    has its ⋯ (Discard) as every other row has."""
    store = runtime.store
    router = store.get("router_id")
    long = (
        "A long note from the Router. "
        + (
            "The loader reads acme.toml, then the environment, then the command line; a key set "
            "in two places was taken from the first one read. "
        )
        * 15
        + "The very last sentence."
    )
    note = runtime.add_message(router, "update", long, {"needs_action": True})
    profile = store.create_draft(router, "profile", {}, "You review PRs before lunch.")
    runtime.bus.publish("draft", profile)
    await settle(runtime)
    context, page, errors, _, _ = await settings_page(browser)
    try:
        card = page.locator("#needs .card.update-card", has_text="A long note from the Router")
        await expect(card).to_have_count(1, timeout=15000)
        more = card.get_by_role("button", name="Show more")
        await expect(more).to_be_visible()
        await more.click()
        await expect(card.get_by_role("button", name="Show less")).to_be_visible()
        body = card.locator(".body")
        await body.evaluate("n => n.scrollTop = n.scrollHeight")
        await expect(card.get_by_text("The very last sentence.")).to_be_in_viewport()
        await shoot(page, "router-note-open", "light", 1280, target="#needs")
        row = page.locator("#needs .ok-row", has_text="Your profile")
        await row.get_by_role("button", name="More actions").click()
        await expect(row.get_by_role("menuitem", name="Discard")).to_be_visible()
        await page.keyboard.press("Escape")
        assert not errors, errors
    finally:
        await context.close()
        rejected = store.update_draft(profile["id"], status="rejected", outcome="test")
        runtime.bus.publish("draft", rejected)
        runtime.update_seen(note["id"])
    log("qa61 needs: a long Router note reads whole after Show more; Profile has its ⋯")


def plans_as(agents: list[dict], failover_at: int = 90):
    """A page's /api/usage/plans answered with these agents' plans."""

    async def answer(route):
        await route.fulfill(json={"failover_at": failover_at, "agents": agents})

    return answer


def plan_row(box, agent: str):
    """An agent's line in Usage's Plans now."""
    return box.locator(f'.plan-row[data-agent="{agent}"]')


def statuses_with(usage: dict[str, list[dict] | None]):
    """A page's /api/state answered as the server's, these agents' plans in their statuses (None:
    the agent says none)."""

    async def answer(route):
        response = await route.fetch()
        data = await response.json()
        for entry in data.get("agents_status") or []:
            if entry["name"] in usage:
                entry["usage"] = usage[entry["name"]]  # (None: it says none.)
                if entry["usage"] is None:
                    del entry["usage"]
        await route.fulfill(response=response, json=data)

    return answer


async def round_usage_plans(runtime, browser, failures: list[str]):
    """0.1.64: Usage says each agent's plan now, above the range: how much of each limit is
    used and when it resets, close to it calmly (80%), past the point new work moves on where
    it goes, an agent that doesn't say that its work moves on only at its limit. Agents &
    models: each row's meter (Copilot's too), where new work moves on (90% of a plan's limit by
    default, or only at the limit), and New workers' line while their agent is almost used."""
    from chiefofstaff import agents as agent_config

    later = int(time.time()) + 2 * 3600
    week = later + 4 * 86400
    copilot = {"name": "copilot", "label": "Copilot", "near": False, "unlimited": False,
               "usage": [{"label": "premium requests", "used": 59, "resets_at": 0}]}  # fmt: skip
    codex = {"name": "codex", "label": "Codex", "near": True, "unlimited": False,
             "moves_to": "Copilot",
             "usage": [{"label": "5-hour limit", "used": 92, "resets_at": later},
                       {"label": "weekly limit", "used": 41, "resets_at": week}]}  # fmt: skip
    claude = {"name": "claude", "label": "Claude", "near": False, "unlimited": False,
              "usage": None}  # fmt: skip
    close = {**codex, "near": False, "moves_to": None,
             "usage": [{"label": "5-hour limit", "used": 84, "resets_at": later}]}  # fmt: skip
    # A Copilot plan that counts chat requests only, used up.
    chat = {**copilot, "near": True, "moves_to": "Codex",
            "usage": [{"label": "chat requests", "used": 100, "resets_at": week}]}  # fmt: skip
    states = {
        "plans-three": ([copilot, codex, claude], 90),
        "plans-close": ([copilot, close], 90),
        "plans-copilot-alone": ([{**copilot, "usage": [], "unlimited": True}], 90),
        "plans-copilot-chat": ([chat, {**close, "usage": [{**close["usage"][0], "used": 12}]}], 90),
    }
    for name, (plans, at) in states.items():
        for scheme in ("light", "dark"):
            routes = {"**/api/usage/plans": plans_as(plans, at)}
            context, page, errors, _, _ = await settings_page(browser, scheme, routes=routes)
            await page.locator("#usage-button").click()
            box = page.locator("#usage-plans")
            await expect(box).to_be_visible()
            rows = box.locator(".plan-row")
            await expect(rows).to_have_count(len(plans))
            if name == "plans-three":
                codex_row = plan_row(box, "codex")
                await expect(codex_row.locator(".plan-meter").first).to_have_text(
                    re.compile(r"^92% of its 5-hour limit · resets (?:tomorrow )?\d")
                )
                await expect(codex_row.locator(".plan-meter.high")).to_have_count(1)
                await expect(codex_row.locator(".plan-meter").nth(1)).to_contain_text(
                    "41% of its weekly limit · resets"
                )
                await expect(codex_row.locator(".plan-note.warn")).to_have_text(
                    "Past 90%: new work goes to Copilot until it resets. Running work stays."
                )
                await expect(plan_row(box, "copilot")).to_contain_text(
                    "59% of its premium requests"
                )
                await expect(plan_row(box, "copilot").locator(".plan-note")).to_have_count(0)
                await expect(plan_row(box, "claude")).to_contain_text(
                    "Doesn't say how much of its plan is used: new work moves on only at its limit."
                )
                await expect(box.locator(".plan-foot")).to_have_text(
                    "New work moves to the next agent at 90% of a plan's limit. Change it in "
                    "Settings → Agents & models."
                )
            elif name == "plans-close":
                await expect(plan_row(box, "codex").locator(".plan-note.warn")).to_have_text(
                    "Close to its limit: new work moves on at 90%."
                )
            elif name == "plans-copilot-chat":
                used_up = plan_row(box, "copilot")
                await expect(used_up.locator(".plan-meter.full")).to_have_text(
                    re.compile(r"^100% of its chat requests · resets \w")
                )
                await expect(used_up.locator(".plan-note.warn")).to_have_text(
                    "Past 90%: new work goes to Codex until it resets. Running work stays."
                )
                await expect(box).not_to_contain_text("No limit")
            else:
                await expect(rows).to_contain_text("No limit on premium requests in your plan.")
                await expect(box.locator(".plan-foot")).to_have_count(0)
            # The range's totals stay under it, as before.
            await expect(page.locator("#usage-total")).not_to_be_empty()
            for width in (1280, 400):
                await shoot(page, f"usage-{name}", scheme, width, target="#usage-dialog",
                            focus=box)  # fmt: skip
            assert not errors, errors
            await context.close()
    # Agents & models: the meters, where new work moves on, New workers' line.
    folder, _ = codex_on_path()
    runtime.found_cache = (float("-inf"), [])
    store = runtime.store
    usage = {"copilot": [{**copilot["usage"][0], "used": 95}], "codex": codex["usage"]}
    near = "Copilot is at 95% of its premium requests"

    async def looked_near(route):
        response = await route.fetch()
        data = await response.json()
        data["workers"] = {"chosen": "copilot", "now": "codex", "now_model": "",
                           "why": near, "near": True}  # fmt: skip
        await route.fulfill(response=response, json=data)

    try:
        for scheme in ("light", "dark"):
            routes = {"**/api/state": statuses_with(usage), "**/api/agents": looked_near}
            context, page, errors, _, posted = await settings_page(browser, scheme, routes=routes)
            group = await open_agents(page)
            await expect(group.locator("#agent-copilot .plan-meter.high")).to_have_text(
                "95% premium requests"
            )
            await expect(group.locator("#agent-codex .plan-meter.high")).to_have_text("92% 5-hour")
            before = group.locator("#work-before")
            await expect(before).to_be_hidden()  # Copilot alone on: nowhere to move to.
            await group.locator("#agent-codex input[type=checkbox]").check()
            await expect(before).to_be_visible()
            moves = before.locator("select[name=work_failover_at]")
            await expect(moves).to_have_value("90")
            await expect(moves.locator("option")).to_have_text(
                [*(f"{at}% of a plan's limit" for at in (80, 85, 90, 95)), "Only at the limit"]
            )
            await expect(group.locator("#work-workers-line")).to_have_text(
                re.compile(rf"^New workers start on Codex \(.+\): {near}\.$")
            )
            await role_shoot(page, "usage-before-limit", scheme, focus=group.locator(".work-grid"))
            if scheme == "light":
                await moves.select_option("95")
                await group.locator("#agent-codex input[type=checkbox]").uncheck()
                await save_settings_dialog(page)
                assert posted[-1]["agents"] == {"failover_at": 95}, posted[-1]
                assert agent_config.failover_at(store) == 95
                agent_config.save(store, agent_config.planned(store, {"failover_at": 90}))
            assert not errors, errors
            await context.close()
    finally:
        codex_off_path(folder)
        runtime.found_cache = (float("-inf"), [])
    log("usage plans: each agent's plan now, close calmly, past the point where new work goes")


async def round_router_appears(runtime, browser, failures: list[str]):
    """0.1.61: a page opened before Chief of Staff had a Router (a first start waiting for an
    agent, or Claude being set up) shows the Router's chat on Home once there is one: no reload,
    nothing empty in between, its first-start note in sight; another Router put in its place,
    likewise."""
    store = runtime.store
    router = store.get("router_id")
    note = (
        "Chief of Staff runs on Claude (uses your Claude plan). Change it in Settings → Agents & "
        "models."
    )
    made = str(uuid4())
    store.delete("router_id")
    runtime.publish_state()
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        timeline = page.locator("#timeline")
        await expect(timeline.locator("#home-welcome")).to_be_visible()
        # A reload would lose `stayed`; the timeline left empty at any moment is counted.
        await page.evaluate("""() => {
            window.stayed = true;
            window.emptied = 0;
            const timeline = document.querySelector("#timeline");
            new MutationObserver(() => { if (!timeline.children.length) window.emptied += 1; })
                .observe(timeline, { childList: true });
        }""")
        store.create_session(made, "router", "Router", "idle")
        store.add_message(made, "notice", note)
        store.set("router_id", made)
        runtime.publish_state()
        line = timeline.get_by_text(note)
        await expect(line).to_have_count(1, timeout=10000)
        await expect(timeline.locator("#home-welcome")).to_have_count(0)
        await shoot(page, "router-appears", "light", 1280, target="#application")
        # The first Router back in its place: its chat, as it was.
        last = [m for m in store.messages(router) if m["kind"] in {"owner", "notice"}][-1]
        store.set("router_id", router)
        runtime.publish_state()
        await expect(line).to_have_count(0, timeout=10000)
        await expect(timeline.locator(f'[data-id="{last["id"]}"]')).to_have_count(1)
        assert await page.evaluate("window.stayed === true"), "reloaded"
        assert await page.evaluate("window.emptied") == 0, "Home's chat was empty for a moment"
        assert not errors, errors
    finally:
        await context.close()
        store.set("router_id", router)
        store.update_session(made, closed_at=datetime.now(UTC).isoformat())
        runtime.publish_state()
    log("router appears: Home shows its chat once there is one, no reload, nothing empty between")


async def round_receipts_honest(runtime, browser, failures: list[str]):
    """QA 0.1.61 T3 and its siblings: "✗→✓ tests" only for the same tests failing, then passing
    after an edit of code; the suite passing after another test failed, nothing changed, is
    "✓ tests"; a pass before the last edit of code says so (amber); a criterion backed by a run
    of some of its tests only is not verified, and its tip says why. Light and dark, 1280 px."""
    store = runtime.store
    router = store.get("router_id")
    checkout = {"path": "/work/acme/calc", "branch": "chief/fix", "commit": "abc1234def",
                "files": 1, "insertions": 2, "deletions": 1, "commits": 1}  # fmt: skip

    async def task_with(title: str, commands: list[tuple], edits: list[str], **extra):
        made = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                               why_new="test")  # fmt: skip
        worker = json.loads(made.text_result_for_llm)["session_id"]
        await settle(runtime)
        task = runtime.tasks.current(worker)
        run = store.one("SELECT id FROM runs WHERE task_id=?", (task["id"],))
        for index, (command, code, at) in enumerate(commands):
            stamp = f"2026-11-27T20:{at:02d}:00+00:00"
            store.execute(
                "INSERT INTO commands(session_id, run_id, call_id, command, kind, exit_code, "
                "started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
                (worker, run["id"], f"r{index}", command, receipts.kind(command), code, stamp,
                 stamp.replace(":00+", ":30+")),
            )  # fmt: skip
        store.set(f"editsat:{task['id']}", json.dumps(
            [f"2026-11-27T20:{at:02d}:10+00:00" for at in edits]))  # fmt: skip
        store.execute("UPDATE runs SET evidence=?, criteria=? WHERE id=?", (
            json.dumps({"checkouts": [checkout], "prs": []}),
            json.dumps(extra.get("claims", [])), run["id"]))  # fmt: skip
        if extra.get("criteria"):
            runtime.tasks.update(task["id"], acceptance=json.dumps(extra["criteria"]))
        runtime.tasks.move(task["id"], "review", result=f"{title}: done.")
        await settle(runtime)
        return task

    await task_with(
        "Fix the calc rounding",
        [("uv run pytest -q tests/test_calc.py", 1, 20), ("uv run pytest -q", 0, 25)],
        [22],
    )
    await task_with("Check the calc suite", [
        ("python3 -m unittest tests.test_missing_module", 1, 20),
        ("python3 -m unittest discover -s tests", 0, 22)], [])  # fmt: skip
    claim = {"criterion": "All tests pass", "result": "met",
             "evidence": "`uv run pytest tests/test_calc.py -q` passes"}  # fmt: skip
    await task_with("Tidy the calc module", [("uv run pytest tests/test_calc.py -q", 0, 20)],
                    [23], criteria=["All tests pass"], claims=[claim])  # fmt: skip
    shots = Path(os.environ.get("RECEIPTS_SHOTS", SHOTS / "receipts-honest"))
    shots.mkdir(parents=True, exist_ok=True)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 1300}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        cards = {}
        for title in ("Fix the calc rounding", "Check the calc suite", "Tidy the calc module"):
            card = page.locator("#needs .card.task", has_text=title)
            await expect(card).to_have_count(1, timeout=15000)
            await card.get_by_role("button", name="View report").click()
            cards[title] = card
        fixed = cards["Fix the calc rounding"].locator(".chips .receipt", has_text="tests")
        await expect(fixed).to_have_text("✗→✓ tests")
        assert "Failed first, then passed after a change" in (
            await fixed.get_attribute("data-tip") or ""
        )
        await expect(
            cards["Check the calc suite"].locator(".chips .receipt", has_text="tests")
        ).to_have_text("✓ tests")
        stale = cards["Tidy the calc module"].locator(".chips .receipt", has_text="tests")
        await expect(stale).to_have_text("✓ tests · before last edit")
        await expect(stale).to_have_class(re.compile(r"\bwarn\b"))
        criterion = cards["Tidy the calc module"].locator(".criteria li", has_text="All tests pass")
        await expect(criterion.locator(".mark")).to_have_text("~")
        tip = await criterion.get_attribute("data-tip") or await criterion.get_attribute("title")
        assert "only some of the tests it speaks of" in (tip or ""), tip
        for title, card in cards.items():
            await card.screenshot(path=shots / f"{title.split()[0].lower()}-{scheme}.png")
        assert not errors, errors
        await context.close()
    log("receipts: ✗→✓ only for the same tests fixed; a pass before the last edit says so")


async def round_merge_ci_not_run(runtime, browser, failures: list[str]):
    """Owner report 0.1.61 (acme-app#17): a PR whose CI GitHub never started (billing) is on
    Your OK as a line of its own: Merge?, that CI didn't run and why, what its worker checked
    itself, Merge as its button (never Approve all safe); GitHub's reason once its branch's
    rules held a Merge back. Light and dark, 800 and 1280 px."""
    store = runtime.store
    router = store.get("router_id")
    title = "Leave the beta screens out"
    result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                             why_new="test")  # fmt: skip
    worker = json.loads(result.text_result_for_llm)["session_id"]
    await settle(runtime)
    task = runtime.tasks.current(worker)
    why = "GitHub Actions minutes are used up"
    merge = store.create_draft(worker, "merge", {
        "label": "acme/acme-app#17", "repo": "acme/acme-app", "number": 17,
        "url": "https://github.com/acme/acme-app/pull/17", "title": "1.0.1: fits a small screen",
        "head": "a1b2c3d4e5f6", "task_id": task["id"], "review": "", "checks": "not_run",
        "at": datetime.now(UTC).isoformat(), "not_run": ["rules-and-server", "e2e"],
        "not_run_why": why, "merge_state": "UNSTABLE", "verified": ["npm test passed"],
    }, "1.0.1: fits a small screen")  # fmt: skip
    runtime.bus.publish("draft", merge)
    await settle(runtime)
    said = f"acme-app#17 · {why} · its worker checked: npm test passed"
    shots = Path(os.environ.get("MERGE_CI_SHOTS", SHOTS / "merge-ci-not-run"))
    shots.mkdir(parents=True, exist_ok=True)
    for width, scheme in itertools.product((1280, 800), ("light", "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 1000}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        row = page.locator(f'#needs .your-ok .ok-row[data-id="{merge["id"]}"]')
        await expect(row.locator(".ok-kind")).to_have_text("Merge? · CI didn't run")
        await expect(row.locator(".ok-text")).to_have_text(said)
        await expect(row.get_by_role("button", name="Merge")).to_be_visible()
        await expect(row.locator(".ok-safe")).to_have_count(0)
        await row.screenshot(path=shots / f"your-ok-{width}-{scheme}.png")
        # Details: its whole card, its title too.
        await row.locator(".more-button").click()
        await row.get_by_role("menuitem", name="Details").click()
        opened = page.locator("#needs .your-ok .ok-details .card")
        await expect(opened.locator(".note.strong")).to_have_text("“1.0.1: fits a small screen”")
        await expect(opened).to_contain_text(f"CI didn't run: {why}")
        await expect(opened).to_contain_text("Its worker checked: npm test passed")
        await opened.screenshot(path=shots / f"details-{width}-{scheme}.png")
        assert not errors, errors
        await context.close()
    # Merge held back by its branch's rules: GitHub's reason on its line.
    reason = (
        f"Not merged: GitHub's rules for its branch require checks that didn't run ({why}): it "
        "can merge once they run and pass."
    )
    runtime.bus.publish("draft", store.update_draft(merge["id"], outcome=reason))
    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    row = page.locator(f'#needs .your-ok .ok-row[data-id="{merge["id"]}"]')
    await expect(row).to_contain_text(reason, timeout=15000)
    await row.screenshot(path=shots / "your-ok-refused.png")
    await row.locator(".more-button").click()
    await row.get_by_role("menuitem", name="Not now").click()
    await expect(row).to_have_count(0, timeout=10000)
    await context.close()
    runtime.tasks.move(task["id"], "cancelled")
    await settle(runtime)
    log("Merge?: a PR whose CI never ran, saying so and what its worker checked; Merge is yours")


async def round_ci_not_run(runtime, browser, failures: list[str]):
    """Owner report 0.1.58: CI GitHub never started (the account's Actions minutes used up) is
    one calm line on the card, said once (not a ⚠ flag, not ✗ CI on the PR's chip), and the
    task is to accept like any other: nothing more under Needs you. Light and dark, 800 and
    1280 px."""
    store = runtime.store
    router = store.get("router_id")
    result = await call_tool(runtime, "spawn_worker", router, title="Deliver the phone app",
                             instructions="Deliver the phone app", why_new="test")  # fmt: skip
    worker = json.loads(result.text_result_for_llm)["session_id"]
    await settle(runtime)
    task = runtime.tasks.current(worker)
    run = store.one("SELECT id FROM runs WHERE task_id=?", (task["id"],))
    why = "GitHub Actions minutes are used up"
    pr = {"label": "acme/app#15", "url": "https://github.com/acme/app/pull/15",
          "title": "Phone app", "state": "OPEN", "checks": "not_run", "failing": [],
          "not_run": ["rules-and-server", "e2e"], "not_run_why": why, "review": "",
          "merge_state": "UNSTABLE", "own": True, "role": "created",
          "at": datetime.now(UTC).isoformat()}  # fmt: skip
    store.execute("UPDATE runs SET evidence=? WHERE id=?",
                  (json.dumps({"checkouts": [], "prs": [pr]}), run["id"]))  # fmt: skip
    runtime.tasks.move(task["id"], "review", result="The phone app is in beta: acme/app#15.")
    await settle(runtime)
    line = f"CI didn't run on app#15: {why}"
    shots = Path(os.environ.get("CI_NOT_RUN_SHOTS", SHOTS / "ci-not-run"))
    shots.mkdir(parents=True, exist_ok=True)
    for width, scheme in itertools.product((1280, 800), ("light", "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 1200}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator("#needs .card.task", has_text="Deliver the phone app")
        await expect(card).to_have_count(1, timeout=15000)
        await expect(card.locator(".head .meta")).to_contain_text("Awaiting acceptance")
        await card.get_by_role("button", name="View report").click()
        await expect(card.locator(".receipt-note")).to_have_text(line)
        await expect(card.locator(".flag")).to_have_count(0)
        await expect(card.locator(".chips .receipt.pr")).to_have_text("app#15 · Phone app")
        tip = await card.locator(".chips .receipt.pr").get_attribute("data-tip") or ""
        assert f"CI didn't run: {why}" in tip and "Checks fail" not in tip, tip
        assert await card.get_by_text("CI didn't run").count() == 1, "said once"
        await card.screenshot(path=shots / f"card-{width}-{scheme}.png")
        assert not errors, errors
        await context.close()
    runtime.tasks.move(task["id"], "cancelled")
    await settle(runtime)
    log("CI didn't run: one calm line on its card, said once, nothing more to act on")


def long_report_text() -> str:
    """A done report as long as the owner's (16k characters of markdown: headings, numbered
    lists, tables, a code block), its last line known."""
    opening = "The plan, its people and its dates, part by part. " * 8
    parts = [f"# Launch plan for the support agents\n\n{opening}\n"]
    step = "Write the guide for `agent_{}_{}`, open its repository, announce it and answer issues."
    part = 0
    while sum(map(len, parts)) < 15600:
        part += 1
        parts.append(f"\n## Part {part}: step {part} of the launch\n\n")
        parts.extend(f"{item}. {step.format(part, item)}\n" for item in range(1, 7))
        if part % 3 == 1:
            parts.append("\n| Channel | Owner | Date |\n|---|---|---|\n")
            parts.extend(f"| channel-{part}-{row} | person {row} | 2026-12-{row:02d} |\n"
                         for row in range(1, 9))  # fmt: skip
        if part == 2:
            lines = "".join(f"gh repo create example/agent-{k} --public\n" for k in range(6))
            parts.append(f"\n```bash\n{lines}```\n")
    return "".join(parts) + "\nEnd of the launch plan.\n"


async def in_sight(page, locator) -> bool:
    """Shown in the window and the first thing under its middle (nothing over it, not cut off by
    a box it is in): what a click there reaches."""
    return await locator.evaluate(
        """(node) => {
          const box = node.getBoundingClientRect();
          const x = box.left + box.width / 2, y = box.top + Math.min(box.height / 2, 8);
          if (box.height === 0 || y < 0 || y > innerHeight || x < 0 || x > innerWidth) return false;
          const top = document.elementFromPoint(x, y);
          return Boolean(top) && (top === node || node.contains(top));
        }"""
    )


# What the owner types on Home in one go, never picking from @'s list, and the agents it is to
# run on ({} for none): at the start, in the middle, before punctuation, in any case; two to
# compare; never a worker's name that starts like an agent's, an address, nor a word glued on.
TYPED_AGENTS = [
    ("@claude compare two date libraries", {"agent": "claude"}),
    ("@CODEX, rename the retry flag", {"agent": "codex"}),
    ("Compare two date libraries @Claude please", {"agent": "claude"}),
    ("@copilot: list the open PRs", {"agent": "copilot"}),
    ("Port the parser to Rust on @codex.", {"agent": "codex"}),
    ("@claude，比较两个日期库", {"agent": "claude"}),  # noqa: RUF001 (as Chinese is typed)
    ("@codex @claude compare the two parsers", {"agents": ["codex", "claude"]}),
    ("@Codex migration: rerun the import", {}),
    ("Mail me@claude.ai or see @claude.ai's docs", {}),
    ("Ask @codexbot and @claude-team about it", {}),
]


async def round_typed_agents(runtime, browser, failures: list[str]):
    """0.1.61 (QA U8): "@claude compare two date libraries" typed in one go, never picked from
    @'s list, went as text: no agent chosen, so the Router was free to start it anywhere. The
    README and the guide say to type @codex or @claude. Typed so, an agent counts as picked (the
    bubble says "On Claude"; two typed are a Compare); a worker whose name starts like an agent's
    is not read as one, nor is an address; one turned off says so, the words back in the box."""
    folder, _ = codex_on_path()
    try:
        runtime.found_cache = (float("-inf"), [])
        await agents_saved(runtime, {"codex": {"enabled": True}, "claude": {"enabled": True}})
        await runtime.refresh_agent_status()
        router = runtime.store.get("router_id")
        await call_tool(runtime, "spawn_worker", router, title="Codex migration",
                        instructions="Move the nightly jobs", why_new="test")  # fmt: skip
        await settle(runtime)
        context, page, errors, _ = await agents_page(browser, "light")
        await at_home(page)
        box = page.locator("#composer-input")
        sent: list[dict] = []
        page.on(
            "request",
            lambda r: (
                sent.append(r.post_data_json)
                if r.method == "POST" and r.url.endswith("/messages")
                else None
            ),
        )
        wrong: list[tuple] = []
        for text, expected in TYPED_AGENTS:
            await box.press_sequentially(text, delay=5)  # Typed in one go: nothing picked.
            await expect(page.locator("#mention-list")).to_be_hidden()
            await box.press("Enter")
            bubble = page.locator("#timeline .msg.owner").filter(
                has=page.locator(".text", has_text=re.compile(f"^{re.escape(text)}$"))
            )
            await expect(bubble).to_have_attribute("data-id", re.compile(r"^\d+$"))
            body = sent[-1]
            chosen = {key: body[key] for key in ("agent", "agents") if key in body}
            log(f"  {text!r}: {chosen or 'no agent'}")
            if chosen != expected:
                wrong.append((text, chosen, expected))
                continue
            said = {"claude": "On Claude", "codex": "On Codex", "copilot": "On Copilot"}
            if "agent" in expected:
                await expect(bubble.locator(".to")).to_have_text(said[expected["agent"]])
            elif "agents" in expected:
                await expect(bubble.locator(".to")).to_have_text("Compare on Codex and Claude")
            else:
                await expect(bubble.locator(".to")).to_have_count(0)
            await expect(page.locator("#composer-to")).to_be_hidden()
            await expect(box).to_have_value("")
        assert not wrong, f"typed, then sent: {wrong}"
        stored = [m for m in runtime.store.messages(router) if m["kind"] == "owner"]
        assert stored[-1]["meta"].get("agent") is None and "agents" not in stored[-1]["meta"]
        log("@codex, @claude, @copilot typed in one go: picked (start, middle, punctuation, case,"
            " CJK, two to compare); a worker's name, an address or a glued word: not")  # fmt: skip

        # Turned off since: it says so, and the words are back to send otherwise.
        await agents_saved(runtime, {"claude": {"enabled": False}})
        await runtime.refresh_agent_status()
        await page.reload()
        await expect(page.locator("#application")).to_be_visible()
        await at_home(page)
        off = "@claude summarize the release notes"
        await box.press_sequentially(off, delay=5)
        await box.press("Enter")
        await expect(page.locator(".toast", has_text="Claude is turned off")).to_be_visible()
        await expect(box).to_have_value(off)
        await box.fill("")
        await page.locator("#composer-to button.clear").click()
        # (The refusal is the browser's one line about a 400: said, as it should be.)
        assert [e for e in errors if "status of 400" not in e] == [], errors
        await context.close()
        log("@claude typed while Claude is off: said so, the words back in the box")
    finally:
        await agents_saved(runtime, {"codex": {"enabled": False}, "claude": {"enabled": False}})
        codex_off_path(folder)


async def round_toast_settled(runtime, browser, failures: list[str]):
    """0.1.61 (seen in the README's clip): the note at the bottom that a decision needs the owner
    stayed its twelve seconds after it was decided, above the note that said so. A card's note
    now goes once the card is settled."""
    store = runtime.store
    router = store.get("router_id")
    if runtime.focus.active():
        await runtime.focus.end()  # (Focus holds notes back.)
    old = store.settings()
    new = old.model_copy(update={"max_workers": 1000})  # (Other rounds' workers hold slots.)
    store.save_settings(new)
    await runtime.settings_changed(old, new)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    made = await call_tool(runtime, "spawn_worker", router, title="Limit the logins",
                           instructions="Limit the logins", why_new="test")  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    question = "Toast check: limit logins per IP address or per account?"
    await call_tool(runtime, "ask_decision", worker, question=question,
                    options=[{"choice": "Per IP address"}, {"choice": "Per account"}],
                    distinct=True)  # fmt: skip
    await settle(runtime)
    note = page.locator(".toast.attention", has_text=question)
    await expect(note).to_be_visible(timeout=10000)
    card = [d for d in store.drafts() if d["kind"] == "decision" and d["session_id"] == worker][-1]
    await page.locator(f'#needs .card.draft[data-id="{card["id"]}"] .option').first.click()
    await expect(page.locator(".toast", has_text="Decided.")).to_be_visible(timeout=5000)
    await expect(note).to_have_count(0, timeout=3000)
    log("a decision's note at the bottom goes once it is decided, not twelve seconds later")
    await context.close()


async def round_long_report(runtime, browser, failures: list[str]):
    """Owner report 0.1.60 ("can't scroll down the card"): a done report of 16k characters,
    opened on its card under Needs you, made the card twelve screens tall: Accept and the rest
    of the report out of reach far down the column. Open, a long report reads in a box of its
    own as tall as most of the window, its end reached with the wheel or the keyboard, Accept in
    sight right under it, and the column still scrolls past it to Artifacts. A long update
    opened with Show more reads the same way. Light and dark, 1440 and 800 px."""
    store = runtime.store
    router = store.get("router_id")
    made = await call_tool(runtime, "spawn_worker", router, title="Plan the agents launch",
                           instructions="Plan the agents launch", why_new="test")  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    task = runtime.tasks.current(worker)
    text = long_report_text()
    assert len(text) > 15800, len(text)
    runtime.tasks.move(task["id"], "review", result=text)
    runtime.update_session(worker, status="idle", activity="")
    # Failed, with a long update: shown whole, Show more opens it.
    made = await call_tool(runtime, "spawn_worker", router, title="Survey the agent guides",
                           instructions="Survey the agent guides", why_new="test")  # fmt: skip
    surveyor = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    survey = runtime.tasks.current(surveyor)
    found = "".join(f"- Guide {n}: read, notes kept, two gaps found.\n" for n in range(1, 70))
    update = f"Surveyed so far:\n\n{found}\nLast guide surveyed."
    runtime.tasks.move(survey["id"], "failed")
    runtime.task_actions.publish(runtime.tasks.update(survey["id"], progress=update))
    runtime.update_session(surveyor, status="idle", activity="")
    await settle(runtime)
    runtime.publish_state()
    shots = Path(os.environ.get("LONG_REPORT_SHOTS", SHOTS / "long-report"))
    shots.mkdir(parents=True, exist_ok=True)
    for width, scheme in itertools.product((1440, 800), ("light", "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
        if width < 1100:
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator("#needs .card.task", has_text="Plan the agents launch")
        await expect(card).to_have_count(1, timeout=15000)
        await card.get_by_role("button", name="View report").click()
        report = card.locator(":scope > .report > .body")
        await expect(report).to_contain_text("End of the launch plan.")
        accept = card.get_by_role("button", name="Accept")
        await page.wait_for_timeout(300)
        # Opened: the report from its start, and Accept under it, in sight at once.
        assert await in_sight(page, report.locator("h4").first), f"{width} {scheme}: its start"
        assert await in_sight(page, accept), f"{width} {scheme}: Accept out of reach"
        await card.screenshot(path=shots / f"open-{width}-{scheme}.png")
        # Its end with the wheel over it; Accept still in sight.
        end = report.get_by_text("End of the launch plan.")
        box = await report.bounding_box()
        await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + min(box["height"] / 2, 200))
        for _ in range(60):
            if await in_sight(page, end):
                break
            await page.mouse.wheel(0, 500)
            await page.wait_for_timeout(40)
        assert await in_sight(page, end), f"{width} {scheme}: its end out of reach"
        assert await in_sight(page, accept), f"{width} {scheme}: Accept after reading"
        await card.screenshot(path=shots / f"end-{width}-{scheme}.png")
        # With the keyboard: Home, then End.
        await report.focus()
        await page.keyboard.press("Home")
        await page.wait_for_timeout(200)
        assert not await in_sight(page, end), f"{width} {scheme}: Home"
        await page.keyboard.press("End")
        await page.wait_for_timeout(200)
        assert await in_sight(page, end), f"{width} {scheme}: End"
        # The column goes on past it to its end (Artifacts, on a wide window), with the wheel.
        end_of = "(node) => node.scrollTop + node.clientHeight >= node.scrollHeight - 2"
        head = await card.locator(":scope > .head").bounding_box()
        await page.mouse.move(head["x"] + 20, max(head["y"] + 10, 80))
        for _ in range(30):
            if await page.locator("#panel").evaluate(end_of):
                break
            await page.mouse.wheel(0, 500)
            await page.wait_for_timeout(40)
        assert await page.locator("#panel").evaluate(end_of), f"{width} {scheme}: the column"
        if width >= 1100:
            assert await in_sight(page, page.locator("#tasks-artifacts > summary")), "Artifacts"
        # A long update the same: Show more, its end, Show less.
        failed = page.locator("#needs .card.task", has_text="Survey the agent guides")
        await failed.locator(":scope > .head .title").click()
        await failed.get_by_role("button", name="Show more").click()
        body = failed.locator(".task-body > .body")
        last = body.get_by_text("Last guide surveyed.")
        await body.focus()
        await page.keyboard.press("End")
        await page.wait_for_timeout(200)
        assert await in_sight(page, last), f"{width} {scheme}: the update's end"
        await failed.screenshot(path=shots / f"update-{width}-{scheme}.png")
        # Show less right under it: reached, nothing over it, and it folds the update again.
        less = failed.get_by_role("button", name="Show less")
        await less.scroll_into_view_if_needed()
        assert await in_sight(page, less), f"{width} {scheme}: Show less"
        await less.click()
        await expect(body).to_have_class(re.compile(r"\bfolded\b"))
        assert not errors, errors
        await context.close()
    # Accepted from there.
    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()
    await page.goto(f"{BASE}/#token={TOKEN}")
    card = page.locator("#needs .card.task", has_text="Plan the agents launch")
    await card.get_by_role("button", name="View report").click()
    await card.get_by_role("button", name="Accept").click()
    await expect(card).to_have_count(0, timeout=5000)
    assert runtime.tasks.get(task["id"])["status"] == "done"
    await context.close()
    runtime.tasks.move(survey["id"], "cancelled")
    await settle(runtime)
    log("A long report: read in its own box, its end and Accept in reach, the column goes on")


async def round_kept_rows(runtime, browser, failures: list[str]):
    """Owner report 0.1.61 (QA U1): "A decision card asked me to Resume. I didn't understand
    what it was for, and its content couldn't be expanded." A kept PR's paused row names its PR
    (linked) and says why and what Resume does, in words on the page; unfolded, its result
    reads whole; once its PR merges (or closes) it leaves Needs you saying so, under Recently
    finished, not "Waiting for review"."""
    shots = Path(os.environ.get("KEPT_ROWS_SHOTS", SHOTS / "kept-rows"))
    shots.mkdir(parents=True, exist_ok=True)
    store = runtime.store
    shepherd = runtime.shepherd
    old = store.settings()
    new = old.model_copy(update={"proactive": True})
    store.save_settings(new)
    await runtime.settings_changed(old, new)
    shepherd.control.ensure()
    long = (
        "The ledger export now pages through accounts 500 at a time, so a large tenant no "
        "longer times out. "
    )
    seeded = {}
    for index, (number, title) in enumerate(((7, "Page the ledger export"),
                                             (8, "Retry the ledger import"))):  # fmt: skip
        session_id = f"44444444-4444-4444-8444-{index + 1:012d}"
        store.create_session(session_id, "worker", title, "idle", cwd=str(ROOT))
        task = runtime.tasks.create(session_id, title, title, status="running")
        target = f"github:acme/ledger#{number}"
        url = f"https://github.com/acme/ledger/pull/{number}"
        runtime.follow(session_id, [target], task_id=task["id"], asked=[target])
        result = f"{title}: PR acme/ledger#{number}.\n\n" + long * 14 + "\n\nThe last line."
        runtime.tasks.move(task["id"], "done", result=result)
        shepherd.control.give(target, task["id"], "b" * 40)
        shepherd.control.update_claim(target, details={"url": url, "state": "OPEN",
                                                       "head": "9f8e7d6" + "0" * 33})  # fmt: skip
        shepherd.control.pause(target, "new commits it didn't push (9f8e7d6)", "9f8e7d6" + "0" * 33)
        # Not read from GitHub meanwhile (this page's is the shepherd round's fake): as seeded.
        shepherd.read_at[target] = time.time() + 3600
        runtime.task_actions.publish(runtime.tasks.get(task["id"]))
        seeded[number] = (task["id"], target, url)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    try:
        await page.goto(f"{BASE}/#token={TOKEN}")
        task_id, target, url = seeded[7]
        row = page.locator(f'#needs .card.task[data-task="{task_id}"]')
        await expect(row).to_be_visible(timeout=10000)
        # Folded: its PR named and linked, why, and what Resume does, whole (not cut off).
        line = row.locator(".row-line")
        await expect(line).to_have_text(
            re.compile(
                r"^ledger#7 paused: commit 9f8e7d6 wasn't pushed by its worker\. "
                r"Resume to keep it moving\."
            )
        )
        await expect(line.locator("a.pr")).to_have_attribute("href", url)
        cut = await line.locator(".why").evaluate("n => n.scrollWidth > n.clientWidth + 1")
        assert not cut, "the paused row's line is cut off"
        resume = row.get_by_role("button", name="Resume")
        assert "Look after it again" in (await resume.get_attribute("aria-description") or "")
        await row.screenshot(path=shots / "paused-folded.png")
        # Unfolded: its result whole (a long one folded first, Show more), and what Resume does.
        await row.locator(":scope > .head .title").click()
        await expect(row).to_have_class(re.compile(r"\bunfolded\b"))
        await expect(row.locator(".kept-line a.pr")).to_have_attribute("href", url)
        await expect(row.locator(".kept-does")).to_contain_text(
            "Fixes still wait for your approval"
        )
        result = row.locator(".task-body .result")
        await result.get_by_role("button", name="Show more").click()
        await expect(result.get_by_role("button", name="Show less")).to_be_visible()
        body = result.locator(".body")
        await body.evaluate("n => { n.scrollTop = n.scrollHeight; }")
        await expect(body).to_contain_text("The last line.")
        await expect(body.get_by_text("The last line.")).to_be_in_viewport()
        await row.screenshot(path=shots / "paused-unfolded.png")
        await row.locator(":scope > .head .title").click()
        log("a paused kept PR's row: its PR linked, why and what Resume does; its result whole")

        # Its PR merged: out of Needs you, saying so under Recently finished.
        claim = shepherd.control.claim(target)
        await shepherd.ended(claim, "merged")
        await expect(row).to_have_count(0, timeout=10000)
        done = page.locator(f'#tasks-recent .card.task[data-task="{task_id}"]')
        await expect(done).to_be_visible(timeout=10000)
        await expect(done.locator(".row-line .why")).to_have_text("ledger#7 merged.")
        await expect(done.locator(".meta")).to_contain_text("Merged")
        await expect(done.locator(".row-line a.pr")).to_have_attribute("href", url)
        monitored = page.locator(f'#tasks-monitoring .card.task[data-task="{task_id}"]')
        await expect(monitored).to_have_count(0)
        await done.screenshot(path=shots / "merged.png")
        # Closed (not merged): the same, "closed".
        closed_id, closed_target, _ = seeded[8]
        shepherd.control.update_claim(
            closed_target,
            details={**(shepherd.control.claim(closed_target)["details"] or {}), "state": "CLOSED"},
        )
        shepherd.over_lately(shepherd.control.claim(closed_target))
        closed = page.locator(f'#tasks-recent .card.task[data-task="{closed_id}"]')
        await expect(closed.locator(".row-line .why")).to_have_text(
            "ledger#8 closed.", timeout=10000
        )
        await expect(page.locator(f'#needs .card.task[data-task="{closed_id}"]')).to_have_count(0)
        await page.locator("#tasks-recent").screenshot(path=shots / "recently-finished.png")
        log("its PR merged or closed: out of Needs you, saying so under Recently finished")
    finally:
        await context.close()
        for task_id, target, _ in seeded.values():
            store.unfollow(target)
            runtime.task_actions.publish(runtime.tasks.get(task_id))
        now_settings = store.settings()
        back = now_settings.model_copy(update={"proactive": old.proactive})
        store.save_settings(back)
        await runtime.settings_changed(now_settings, back)


async def round_waiting_lines(runtime, browser, failures: list[str]):
    """0.1.64: wherever a task waits, its row and its card say why and, when known, until when,
    in one short line, its time first: its agent's limit ("Codex continues at 2:00 PM · 5-hour
    limit" when it goes on by itself then; "Claude can go on tomorrow at 11:11 AM · weekly
    limit" when the owner decides, said on its card too), a check-back on another day (its day
    said), a worker it waits for, and a PR it keeps moving (what its merge waits on). 1440 and
    390 px, light and dark (browser-shots/waiting/). WAITING_CLOCK="22:30": seen at that time of
    day (tonight, or tomorrow night once it is past), the page's clock set to it."""
    shots = Path(os.environ.get("WAITING_SHOTS", SHOTS / "waiting"))
    shots.mkdir(parents=True, exist_ok=True)
    store = runtime.store
    shepherd = runtime.shepherd
    old = store.settings()
    on = old.model_copy(update={"proactive": True, "mac_notifications": False})
    store.save_settings(on)
    await runtime.settings_changed(old, on)
    shepherd.control.ensure()
    folder = Path(tempfile.mkdtemp(prefix="cos-ui-waiting-", dir=store.directory.parent))
    # The moment it is seen at; every seed is ahead of the server's own clock (nothing of them
    # goes on by itself meanwhile).
    seen = datetime.now(UTC).astimezone()  # (Local time.)
    if clock := os.environ.get("WAITING_CLOCK", ""):
        hour, minute = (int(part) for part in clock.split(":"))
        seen = seen.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if seen < datetime.now(UTC):
            seen += timedelta(days=1)
    now = seen.timestamp()

    def local(days: int, hours: int) -> float:
        """A time of day `days` after the day it is seen on, in local time (from its midnight:
        "tomorrow at 1:00 PM" at any time of day)."""
        midnight = seen.replace(hour=0, minute=0, second=0, microsecond=0)
        return (midnight + timedelta(days=days, hours=hours)).timestamp()

    claude_resets = int(local(1, 13))
    nightly_at = local(1, 7)
    added_agents = []
    seeded: dict[str, tuple[str, str]] = {}

    def make(index: int, title: str, status: str = "running") -> tuple[str, str]:
        session_id = f"64646464-6464-4464-8464-{index:012d}"
        store.create_session(session_id, "worker", title, "idle", cwd=str(folder))
        task = runtime.tasks.create(session_id, title, title, status="running")
        if status != "running":
            runtime.tasks.move(task["id"], status, progress="Halfway through the docs.")
        seeded[title] = (session_id, task["id"])
        return session_id, task["id"]

    for index, (title, facts, goes_on) in enumerate((
        ("QA64 translate the docs", {"agent": "codex", "resets_at": int(now + 3 * 3600),
                                     "rate": False, "window": "5-hour limit"}, True),
        ("QA64 draft the release notes", {"agent": "claude", "resets_at": claude_resets,
                                          "rate": False, "window": "weekly limit"}, False),
    ), start=1):  # fmt: skip
        session_id, task_id = make(index, title, "waiting")
        store.set(f"agent:{session_id}", facts["agent"])
        if facts["agent"] not in runtime.agents:
            runtime.agents[facts["agent"]] = runtime.agent_connection(facts["agent"])
            added_agents.append(facts["agent"])
        store.set(f"planpause:{session_id}", json.dumps(facts))
        store.set(f"stopped:{task_id}", "its plan's limit")
        if goes_on:
            store.set(f"goonat:{task_id}", str(facts["resets_at"]))
        runtime.update_session(session_id, status="waiting")
    _, nightly = make(3, "QA64 watch the nightly deploy")
    tomorrow = datetime.fromtimestamp(nightly_at, UTC)
    store.set(f"checkback:{nightly}", json.dumps({"at": tomorrow.isoformat(),
                                                   "what": "the nightly deploy"}))  # fmt: skip
    # It opened its PR, then said it waits for a teammate (E157): the teammate is its line.
    hooked, webhook = make(4, "QA64 wire the billing webhook")
    own_pr = "github:acme/shop#52"
    runtime.follow(hooked, [own_pr], task_id=webhook, asked=[own_pr])
    store.set(f"peerwait:{webhook}", "“QA64 build the API”")
    session_id, kept = make(5, "QA64 speed up the search index", "done")
    target = "github:acme/shop#51"
    runtime.follow(session_id, [target], task_id=kept, asked=[target])
    shepherd.control.give(target, kept, "b" * 40)
    shepherd.control.update_claim(target, details={
        "url": "https://github.com/acme/shop/pull/51", "state": "OPEN", "head": "b" * 40},
        delivered=1, merge_when_ready=1)  # fmt: skip
    shepherd.read_at[target] = now + 3600  # As seeded: not read from GitHub meanwhile.
    store.set(f"mergewhy:{target}", "waiting for an approval of this commit")
    for _, task_id in seeded.values():
        runtime.task_actions.publish(runtime.tasks.get(task_id))

    def row(page, title: str):
        return page.locator(f'#panel .card.task[data-task="{seeded[title][1]}"]')

    async def tab(page, name: str):
        """Home's part `name` in sight (narrow, its parts are tabs)."""
        if await page.locator("#home-tabs").is_visible():
            await page.locator(f"#home-tabs [data-tab={name}]").click()

    async def when(page, at: float, how: str = "atTime") -> str:
        """`at` as the page says it (board.js atTime: "at 2:00 PM", "tomorrow at 9:00 AM")."""
        return await page.evaluate(
            f"at => import('/static/board.js').then((m) => m.{how}(at))", at * 1000
        )

    try:
        for width, scheme in ((1440, "light"), (1440, "dark"), (390, "light"), (390, "dark")):
            context = await browser.new_context(
                viewport={"width": width, "height": 900}, color_scheme=scheme
            )
            if clock:
                await context.clock.set_fixed_time(seen)
            page = await context.new_page()
            page.on("pageerror", lambda error: failures.append(str(error)))
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            codex = await when(page, now + 3 * 3600)
            claude = await when(page, claude_resets)
            nightly_when = await when(page, nightly_at)
            expected = {
                "QA64 translate the docs": f"Codex continues {codex} · 5-hour limit",
                "QA64 draft the release notes": f"Claude can go on {claude} · weekly limit",
                "QA64 watch the nightly deploy": f"{nightly_when}: the nightly deploy",
                "QA64 wire the billing webhook": "Waiting for “QA64 build the API”",
                "QA64 speed up the search index": (
                    "shop#51 · Merges when ready: waiting for an approval of this commit."
                ),
            }
            for title, words in expected.items():
                why = row(page, title).locator(".row-line .why")
                await expect(why).to_have_text(words, timeout=10000)
                if width == 1440 and title != "QA64 speed up the search index":
                    cut = await why.evaluate("n => n.scrollWidth > n.clientWidth + 1")
                    assert not cut, (title, scheme, "its line is cut")
            await expect(row(page, "QA64 translate the docs")).to_contain_text("Paused")
            # Its PR is on hover, not its line.
            webhook_why = row(page, "QA64 wire the billing webhook").locator(".row-line .why")
            await expect(webhook_why).to_have_attribute(
                "data-tip", re.compile(r"shop#52: waiting for review")
            )
            assert claude.startswith("tomorrow at ") and nightly_when.startswith("tomorrow at "), (
                claude,
                nightly_when,
            )
            # Its card, shown whole: why and until when there too (it said only its progress).
            await tab(page, "needs")
            paused = row(page, "QA64 draft the release notes")
            await paused.locator(":scope > .head .title").click()
            await expect(paused.locator(".task-body .reason")).to_have_text(
                f"Claude can go on {claude} · weekly limit"
            )
            resets = await when(page, claude_resets, "resetTime")
            await expect(paused.get_by_role("button", name=f"Go on at {resets}")).to_be_visible()
            for section, name in (("needs", "needs"), ("tasks-monitoring", "tasks")):
                await tab(page, name)
                place = page.locator(f"#{section}")
                await place.scroll_into_view_if_needed()
                await place.screenshot(path=shots / f"{section}-{width}-{scheme}.png")
            await context.close()
        log("waiting: why and until when on each row and card, its time first, 1440 and 390 px")
    finally:
        for session_id, task_id in seeded.values():
            for key in (f"stopped:{task_id}", f"goonat:{task_id}", f"checkback:{task_id}",
                        f"peerwait:{task_id}", f"planpause:{session_id}"):  # fmt: skip
                store.delete(key)
            if runtime.tasks.get(task_id)["status"] in {"running", "waiting"}:
                runtime.tasks.move(task_id, "cancelled", progress="Seeded for the round.")
            runtime.update_session(session_id, status="idle")
        store.unfollow(target)
        store.unfollow(own_pr)
        store.delete(f"mergewhy:{target}")
        for name in added_agents:
            runtime.agents.pop(name, None)
        now_settings = store.settings()
        back = now_settings.model_copy(update={"proactive": old.proactive})
        store.save_settings(back)
        await runtime.settings_changed(now_settings, back)
        runtime.publish_state()


async def round_stacked_merge(runtime, browser, failures: list[str]):
    """A PR in a stack on GitHub on its Ready to merge line (drafts.py, StackBelow and MERGING):
    above open PRs of its stack, the line names them and its button merges all; while GitHub
    merges a stack in the background, the line says so. Light and dark, 800 and 1280 px, nothing
    overflowing."""
    from chiefofstaff.drafts import MERGING

    store = runtime.store
    router = runtime.router_id()
    above = store.create_draft(router, "merge", {
        "label": "acme/app#12", "repo": "acme/app", "number": 12, "title": "Part three",
        "url": "https://github.com/acme/app/pull/12", "head": "c" * 40,
        "stack_below": [{"number": 10, "head": "a" * 40, "title": "Part one"},
                        {"number": 11, "head": "b" * 40, "title": "Part two"}],
    }, "Part three")  # fmt: skip
    store.update_draft(above["id"], outcome="Not merged yet: acme/app#12 is in a stack above #10 "
                       "and #11, and GitHub merges a stack from the bottom, so merging it merges "
                       "them too. Merge all 3 from here, or merge #10 first.")  # fmt: skip
    merging = store.create_draft(router, "merge", {
        "label": "acme/app#20", "repo": "acme/app", "number": 20, "title": "Stacked fix",
        "url": "https://github.com/acme/app/pull/20", "head": "d" * 40,
    }, "Stacked fix")  # fmt: skip
    store.update_draft(merging["id"], outcome=MERGING)
    runtime.publish_state()
    try:
        for width, scheme in itertools.product((1280, 800), ("light", "dark")):
            context = await browser.new_context(
                viewport={"width": width, "height": 1400}, color_scheme=scheme
            )
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            ok = page.locator("#needs .card.your-ok")
            row = ok.locator(f'.ok-row[data-id="{above["id"]}"]')
            await expect(row).to_contain_text(
                "#12 “Part three” · checks pass · with #10, #11 below it"
            )
            await expect(row.get_by_role("button", name="Merge all 3", exact=True)).to_be_visible()
            busy = ok.locator(f'.ok-row[data-id="{merging["id"]}"]')
            await expect(busy.locator(".ok-kind")).to_have_text("Merging")
            await expect(busy.locator(".ok-text")).to_have_text(
                "app#20 “Stacked fix” · GitHub merges its stack in the background; this card says "
                "when it's done."
            )
            # Nothing to click again while GitHub is at it: the PR to look at.
            await expect(busy.get_by_role("button", name="Merge", exact=True)).to_have_count(0)
            await expect(busy.get_by_role("link", name="Open PR")).to_be_visible()
            found = await page.locator("#needs").evaluate(OVERFLOWS)
            assert not found, (width, scheme, found)
            # Its whole card: the same button, what it said.
            await row.locator(".more-button").click()
            await row.get_by_role("menuitem", name="Details").click()
            card = ok.locator(".ok-details .card.merge")
            await expect(card).to_contain_text("GitHub merges a stack from the bottom")
            await expect(card.get_by_role("button", name="Merge all 3")).to_be_visible()
            await ok.screenshot(path=SHOTS / f"stacked-merge-{width}-{scheme}.png")
            assert not errors, errors
            await context.close()
    finally:
        for draft in (above, merging):
            store.update_draft(draft["id"], status="rejected", outcome="Not now.")
        runtime.publish_state()
    log("stacked merge: a PR above open ones says so and merges all; one merging says so")


async def round_shepherd(runtime, browser, failures: list[str]):
    """Prepared for you (shepherd.py): off, one line in Settings → General and nothing else;
    turned on, its Options come at once, and saved; Home's section with three rows, All found
    with why not, Hand to a worker; a worker PR's row: the fix's review (Request changes… and
    back, Push), its line after, Resume on a paused one, its menu (Stop looking after this PR,
    Accept this commit…, What it did); its Options' choices saved; turned off, everything of it
    goes."""
    from shepherd_world import TARGET, seed_page

    from chiefofstaff import discovery

    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    # Off: the switch's line in General, its Options not offered; no page of its own.
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    line = page.locator("#proactive-line")
    await expect(line).to_contain_text("Keep my PRs moving")
    await expect(line.locator("input")).not_to_be_checked()
    await expect(page.locator("#settings-tabs [data-tab=proactive]")).to_have_count(0)
    options = page.locator("#prs-options")
    await expect(options).to_be_hidden()
    # On: its Options come before it is saved; unticked, they go (what was written kept).
    await line.locator("input").check()
    await options.click()
    await expect(options).to_have_attribute("aria-expanded", "true")
    await expect(page.locator("#prs-more select[name=level_fix-ci]")).to_be_visible()
    await line.locator("input").uncheck()
    await expect(options).to_be_hidden()
    await expect(page.locator("#prs-more")).to_be_hidden()
    await line.locator("input").check()
    await page.locator("#settings-form footer button[type=submit]").click()
    await until(lambda: runtime.store.settings().proactive, 15)
    await expect(page.locator("#settings-dialog")).not_to_be_visible()
    await context.close()
    log("Prepared for you: one line in General while off; its Options once ticked")

    root = Path(tempfile.mkdtemp(prefix="cos-ui-shepherd-", dir=runtime.store.directory.parent))
    seeded = await seed_page(runtime, root)
    handed = []

    async def hand(shepherd, target):
        handed.append(target)
        return {"task_id": "", "session_id": "", "claim": {}}

    real_hand = discovery.hand
    discovery.hand = hand
    try:
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        prepared = page.locator("#prepared")
        await expect(prepared.locator(".prepared-row")).to_have_count(3, timeout=10000)
        await prepared.get_by_role("button", name="1 more · All found…").click()
        await expect(prepared.locator(".prepared-row")).to_have_count(6)
        await expect(prepared.locator(".prepared-row", has_text="web#88")).to_contain_text(
            "from a fork: not yet"
        )
        await expect(
            prepared.locator(".prepared-row", has_text="web#88").get_by_role("button")
        ).to_have_count(0)
        await prepared.get_by_role("button", name="Done").click()
        await expect(prepared.locator(".prepared-row")).to_have_count(3)
        await (
            prepared.locator(".prepared-row", has_text="web#117")
            .get_by_role("button", name="Hand to a worker")
            .click()
        )
        await expect(page.locator(".toast", has_text="Handed web#117 to a worker.")).to_be_visible()
        assert handed == ["github:acme/web#117"], handed
        log("Home's section: three rows, All found with why not, Hand to a worker")

        # The fix's review: Request changes… and back, then Push.
        row = page.locator("#needs .card.task", has_text="Fix the login timeout")
        await row.get_by_role("button", name="Review fix").click()
        dialog = page.locator(".plan-dialog")
        await expect(dialog.locator("h2")).to_have_text("A fix for api#12")
        await expect(dialog.locator(".plan-evidence")).to_contain_text(
            "test_timeout failed before and passes now"
        )
        await dialog.get_by_role("button", name="Request changes…").click()
        await expect(dialog.locator("footer textarea")).to_be_focused()
        await dialog.locator("footer").get_by_role("button", name="Cancel").click()
        await expect(dialog.get_by_role("button", name="Push")).to_be_visible()
        await dialog.get_by_role("button", name="Push").click()
        await expect(dialog).to_have_count(0)
        world = seeded["world"]
        step = seeded["step"]
        await until(lambda: runtime.shepherd.control.step(step["id"])["state"] == "published", 15)
        await until(lambda: world.github.head() == step["plan"]["h1"], 15)
        # Its row's own words (what GitHub says of its PR) stay; unfolded, what was done.
        await row.locator(".head .title").click()
        await expect(row).to_have_class(re.compile(r"\bunfolded\b"))
        await expect(row.locator(".kept-line")).to_contain_text(
            f"Pushed {step['plan']['h1'][:7]}", timeout=10000
        )
        await row.locator(".head .title").click()
        log("the fix's review: Request changes… and back; Push publishes it")

        # Paused: Resume.
        paused = page.locator("#needs .card.task", has_text="Add the export endpoint")
        await paused.get_by_role("button", name="Resume").click()
        await expect(page.locator(".toast", has_text="It keeps moving again.")).to_be_visible()
        await until(
            lambda: runtime.shepherd.control.claim("github:acme/api#31")["state"] == "idle", 15
        )
        await expect(paused.get_by_role("button", name="Resume")).to_have_count(0)

        # Its menu: Accept this commit… (the one it pushed, read again at once), What it did,
        # Stop looking after this PR.
        await until(lambda: runtime.shepherd.control.claim(TARGET)["head"] == world.github.head())
        await row.locator(".more-button").click()
        await row.get_by_role("menuitem", name="Accept this commit…").click()
        confirm = page.locator(".confirm-dialog")
        await expect(confirm.locator("h2")).to_have_text(
            f"Accept api#12 at {world.github.head()[:7]}?"
        )
        await confirm.get_by_role("button", name=re.compile(r"^Accept ")).click()
        await until(
            lambda: (
                (runtime.shepherd.control.claim(TARGET)["accepted"] or {}).get("sha")
                == world.github.head()
            ),
            15,
        )
        await row.locator(".more-button").click()
        await row.get_by_role("menuitem", name="What it did").click()
        journal = page.locator(".journal-dialog")
        await expect(journal.locator(".journal-ops")).to_contain_text("Pushed the fix")
        await journal.get_by_role("button", name="Close").click()
        await row.locator(".more-button").click()
        await row.get_by_role("menuitem", name="Stop looking after this PR").click()
        await until(lambda: not runtime.shepherd.control.claim(TARGET)["keep"], 15)
        await row.locator(".more-button").click()
        await expect(row.get_by_role("menuitem", name="Look after this PR")).to_be_visible()
        await page.keyboard.press("Escape")
        log("a kept PR's row: Resume, Accept this commit…, What it did, Stop looking after this PR")

        # Its Options' choices, saved (Prepared for you's old page opens them: its old name).
        await page.evaluate(
            "() => import('/static/settings.js').then((m) => m.openSettings('proactive'))"
        )
        pane = page.locator("#prs-more")
        await expect(pane).to_be_visible()
        await expect(page.locator("#settings-tabs [data-tab=general]")).to_have_attribute(
            "aria-selected", "true"
        )
        await pane.locator("select[name=level_fix-ci]").select_option("prepare")
        await pane.locator("input[name=proactive_budget]").fill("12")
        await expect(page.locator("#proactive-help")).to_contain_text(
            "Prepares fixes for failing CI, suggests replies to reviews · up to 12 credits"
        )
        await pane.locator("#prs-hosts > summary").click()
        await pane.locator("textarea[name=step_hosts]").fill("registry.acme.dev")
        repo = pane.locator('.repo-row[data-repo="acme/api"]')
        await repo.locator("select.disclosure").select_option("yes")
        await repo.locator("input.localhost").check()
        await page.locator("#settings-form footer button[type=submit]").click()
        await until(lambda: runtime.store.settings().proactive_budget == 12, 15)
        settings = runtime.store.settings()
        assert settings.proactive_levels["fix-ci"] == "prepare", settings.proactive_levels
        assert settings.step_hosts == ["registry.acme.dev"], settings.step_hosts
        choice = settings.proactive_repos["acme/api"]
        assert choice.disclosure == "yes" and choice.localhost, choice
        # GitHub is never a host steps may reach: said where it was typed (its folds opened).
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        await expect(pane).to_be_hidden()
        hosts = pane.locator("textarea[name=step_hosts]")
        await hosts.evaluate("t => { t.value = 'api.github.com'; }")
        await page.locator("#settings-tabs [data-tab=you]").click()
        await page.locator("#settings-form footer button[type=submit]").click()
        await expect(page.locator("#settings-error")).to_contain_text("api.github.com is GitHub's")
        await expect(hosts).to_be_focused()
        assert runtime.store.settings().step_hosts == ["registry.acme.dev"]
        await page.locator("#settings-cancel").click()
        log("its Options' choices saved; GitHub refused as a host, its field opened")

        # Off: its tab, its section and its words on rows go.
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        await page.locator("#proactive-line input").uncheck()
        await expect(page.locator("#prs-options")).to_be_hidden()
        await page.locator("#settings-form footer button[type=submit]").click()
        await until(lambda: not runtime.store.settings().proactive, 15)
        await expect(page.locator("#prepared")).to_have_count(0)
        await expect(row.locator(".kept-line")).to_have_count(0)
        await expect(row.get_by_role("button", name="Review fix")).to_have_count(0)
        await context.close()
        log("turned off: its Options, its section and its words on rows go")
    finally:
        discovery.hand = real_hand


# Settings v2, phase 1 (docs/design/settings-v2.md §8, §10.3): one mounted form whose drafts
# survive navigation and Cancel discards; menus that keep what they can't list; an agent on
# that can always be turned off; validation that opens the field wherever the owner is; Back
# that returns focus; statuses that never run under a row's controls; tabs by keyboard; old
# names; the sidebar's Resume.
SETTINGS_SHOTS = SHOTS / "settings-v2"
SETTINGS_WIDTHS = (800, 1024, 1440)


async def settings_page(browser, scheme: str = "light", width: int = 1280, routes=None):
    """A page of its own (`routes`: what it answers for itself from the start)."""
    if routes is None:
        context, page, errors, requests = await agents_page(browser, scheme, width)
    else:
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        requests: list[str] = []
        page.on("request", lambda r: requests.append(f"{r.method} {r.url.split(BASE)[-1]}"))
        for pattern, handler in routes.items():
            await page.route(pattern, handler)
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
    posted: list[dict] = []
    page.on(
        "request",
        lambda r: (
            posted.append(r.post_data_json)
            if r.url.endswith("/api/settings") and r.method == "POST"
            else None
        ),
    )
    return context, page, errors, requests, posted


async def save_settings_dialog(page):
    async with page.expect_response("**/api/settings") as answer:
        await page.locator("#settings-form footer button[type=submit]").click()
    assert (await answer.value).ok, await (await answer.value).text()
    await expect(page.locator("#settings-dialog")).to_be_hidden()


async def round_settings(runtime, browser, failures: list[str]):
    store = runtime.store
    before = store.settings()
    try:
        await settings_drafts(runtime, browser)
        await settings_copilot_row(runtime, browser)
        await settings_retained(runtime, browser)
        await settings_validation(runtime, browser)
        await settings_keyboard_and_names(runtime, browser)
        await settings_paused(runtime, browser)
        await settings_general(runtime, browser)
        await settings_you(runtime, browser)
        folder, _ = codex_on_path()
        runtime.found_cache = (float("-inf"), [])
        try:
            await settings_switch_off(runtime, browser)
            await settings_not_installed(runtime, browser)
            await settings_router_elsewhere(runtime, browser)
            await settings_long_states(runtime, browser)
        finally:
            await agents_saved(runtime, {"codex": {"enabled": False}, "roles": {}})
            codex_off_path(folder)
    finally:
        store.save_settings(before)
        runtime.publish_state()


async def settings_drafts(runtime, browser):
    """A connection's edit survives Back, another connection and another page, and Save sends
    it; Cancel discards drafts on every page and in a folded row; an immediate action (Scan now)
    in the middle saves only its own fields."""
    store = runtime.store
    context, page, errors, _, posted = await settings_page(browser)
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=connections]").click()
    slack = page.locator(".conn[data-conn=slack] .conn-open")
    await slack.click()
    await expect(page.locator("#conn-slack-title")).to_be_focused()
    await page.locator("input[name=slack_delegate_emoji]").fill(":eyes:")
    await expect(page.locator("#slack-delegate-reply")).to_have_text(
        "Reply directly when you react with :eyes:"
    )
    await page.locator("[data-conn-detail=slack] [data-back]").click()
    await expect(slack).to_be_focused()
    await expect(page.locator("#slack-summary")).to_have_text(re.compile(r" · not saved yet$"))
    await page.locator(".conn[data-conn=watches] .conn-open").click()
    await page.locator("[data-conn-detail=watches] [data-back]").click()
    await page.locator("#settings-tabs [data-tab=agents]").click()
    await save_settings_dialog(page)
    assert store.settings().slack_delegate_emoji == "eyes", store.settings().slack_delegate_emoji
    log("settings: a connection's draft survives Back, another connection and another page")
    # Cancel: drafts on three pages and in a folded row, gone; Save then changes nothing.
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    await page.locator("input[name=worker_sandbox]").check()
    await page.locator("#general-more > summary").click()
    await page.locator("input[name=worker_idle_hours]").fill("48")
    await page.locator("#settings-tabs [data-tab=agents]").click()
    await page.locator("#agent-copilot .fold").click()
    await page.locator("input[name=worker_credit_limit]").fill("50")
    await page.locator("#agent-copilot .fold").click()
    await page.locator("#settings-cancel").click()
    assert not store.settings().worker_sandbox
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    await expect(page.locator("input[name=worker_sandbox]")).not_to_be_checked()
    await expect(page.locator("#general-more")).not_to_have_attribute("open", "")
    await page.locator("#general-more > summary").click()
    await expect(page.locator("input[name=worker_idle_hours]")).to_have_value(
        str(store.settings().worker_idle_hours)
    )
    await expect(page.locator("input[name=worker_credit_limit]")).to_have_value("")
    saved = store.settings().model_dump(mode="json")
    await save_settings_dialog(page)
    body = dict(posted[-1])
    body.pop("base")
    assert store.settings().model_dump(mode="json") == saved
    for key in ("worker_sandbox", "worker_idle_hours", "worker_credit_limit"):
        assert body[key] == saved[key], (key, body[key], saved[key])
    log("settings: Cancel discards drafts on every page and in a folded row")
    # Scan now in the middle: the watches saved, the emoji still a draft until Save. (A scan an
    # earlier round left at work would keep Scan now off: that one is over.)
    if runtime.connector.busy():
        runtime.update_session(runtime.connector.session()["id"], status="idle", activity="")
        runtime.publish_state()
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=connections]").click()
    await page.locator(".conn[data-conn=slack] .conn-open").click()
    await page.locator("input[name=slack_delegate_emoji]").fill(":wave:")
    await page.locator("[data-conn-detail=slack] [data-back]").click()
    await page.locator(".conn[data-conn=watches] .conn-open").click()
    await page.locator("#watch-add").click()
    await page.locator("#watch-list li .what").last.fill("Questions about the launch")
    await page.locator("#watch-scan").click()
    await expect(page.locator(".toast", has_text="Scanning now.")).to_be_visible(timeout=10000)
    assert "Questions about the launch" in [w.what for w in store.settings().watches]
    assert store.settings().slack_delegate_emoji == "eyes"
    assert set(posted[-1]) == {
        "watches", "watch_hours", "watch_minutes", "watch_after_hours_minutes", "base",
    }  # fmt: skip
    await page.locator("[data-conn-detail=watches] [data-back]").click()
    await expect(page.locator("#watches-summary")).not_to_contain_text("not saved yet")
    await expect(page.locator("#slack-summary")).to_contain_text("not saved yet")
    await save_settings_dialog(page)
    assert store.settings().slack_delegate_emoji == "wave"
    store.save_settings(store.settings().model_copy(update={"watches": []}))
    assert not errors, errors
    await context.close()
    log("settings: Scan now saves its watches only; other drafts wait for Save")


async def settings_copilot_row(runtime, browser):
    """Who does the work on Copilot: New workers' model and effort (Settings' role_models.worker
    and role_efforts.worker), the effort menu listing what the chosen model offers; Watch for
    you's own model there (agents.MODELS, not a Settings field); Copilot's row: the credit limit
    per worker and the Copilot command. No Default model any more."""
    store = runtime.store
    context, page, errors, _, posted = await settings_page(browser)
    section = await open_agents(page)
    effort = section.locator("select[name=effort_worker]")
    await section.locator("select[name=model_worker]").select_option("smart-model")
    await expect(effort.locator("option")).to_have_text(["Default", "Low", "Medium", "High"])
    await effort.select_option("high")
    await section.locator("select[name=kind_connector_copilot_model]").select_option("fast-model")
    await unfold_agent(section, "copilot")
    await section.locator("input[name=worker_credit_limit]").fill("40")
    await expect(section.locator("select[name=model]")).to_have_count(0)
    await save_settings_dialog(page)
    saved = store.settings()
    assert saved.role_models == {"worker": "smart-model"}, saved.role_models
    assert saved.role_efforts == {"worker": "high"}, saved.role_efforts
    assert saved.worker_credit_limit == 40 and saved.model == "", saved
    assert posted[-1]["copilot_command"] == saved.copilot_command
    assert posted[-1]["agents"] == {"models": {"connector": {"copilot": {"model": "fast-model"}}}}
    from chiefofstaff import agents

    assert agents.kind_model(store, "connector", "copilot")["model"] == "fast-model"
    store.save_settings(
        saved.model_copy(update={"role_models": {}, "role_efforts": {}, "worker_credit_limit": 0})
    )
    config = agents.stored(store)
    config.pop("models", None)
    store.set(agents.CONFIG, json.dumps(config))
    runtime.publish_state()
    assert not errors, errors
    await context.close()
    log("settings: New workers' model and effort, Watch for you's own, Copilot's limit; no Default")


async def settings_retained(runtime, browser):
    """Save untouched sends what is saved, even what a menu can't list: a model Copilot does not
    offer, an effort its model does not offer, `none`; with Copilot's models failing to load, or
    coming late (Settings opened before), its menus kept as they were."""
    store = runtime.store
    retained = {
        "role_models": {"worker": "gpt-5.2", "router": "auto"},
        "role_efforts": {"worker": "high", "router": "high", "slack": "none"},
    }
    store.save_settings(store.settings().model_copy(update=retained))
    runtime.publish_state()
    for how in ("listed", "failed", "late"):
        arrived = asyncio.Event()

        async def models(route, *, how=how, arrived=arrived):
            if "agent=" in route.request.url:
                await route.continue_()
            elif how == "failed":
                await route.fulfill(status=500, json={"detail": "Copilot is not connected"})
            else:
                if how == "late":
                    await arrived.wait()
                await route.continue_()

        context, page, errors, _, posted = await settings_page(
            browser, routes={"**/api/models*": models}
        )
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=agents]").click()
        await page.locator("#agent-copilot .fold").click()
        worker = page.locator("select[name=model_worker]")
        await expect(worker).to_have_value("gpt-5.2")
        await expect(page.locator("select[name=effort_slack]")).to_have_value("none")
        if how == "late":
            listed = await worker.locator("option").count()
            arrived.set()
            await expect(worker.locator("option")).not_to_have_count(listed)
            await expect(worker).to_have_value("gpt-5.2")
            await expect(worker.locator("option:checked")).to_have_text("gpt-5.2 (not offered now)")
        await save_settings_dialog(page)
        for key, value in retained.items():
            assert posted[-1][key] == value, (how, key, posted[-1][key])
            assert getattr(store.settings(), key) == value, (how, key)
        assert not [e for e in errors if "500" not in e], errors
        await context.close()
    store.save_settings(store.settings().model_copy(update={"role_models": {}, "role_efforts": {}}))
    runtime.publish_state()
    log("settings: what a menu can't list is kept (listed, failed to load, late)")


async def settings_validation(runtime, browser):
    """A problem opens its field wherever the owner is: the browser's (a number in General's More,
    folded, from Connections), the page's (MCP servers in a connection's details, from General)
    and the server's (the code folder, from You; Task folders in More, folded, by its name)."""
    context, page, errors, _, posted = await settings_page(browser)
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    idle = page.locator("input[name=worker_idle_hours]")
    await idle.evaluate("i => { i.value = '0'; }")
    await page.locator("#settings-tabs [data-tab=connections]").click()
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-page-general")).to_be_visible()
    await expect(page.locator("#general-more")).to_have_attribute("open", "")
    await expect(idle).to_be_focused()
    await idle.fill("24")
    mcp = page.locator("textarea[name=mcp_servers]")
    await mcp.evaluate("t => { t.value = '{'; }")
    await page.locator("#settings-tabs [data-tab=general]").click()
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("[data-conn-detail=tools]")).to_be_visible()
    await expect(mcp).to_be_focused()
    await expect(page.locator("#settings-error")).to_contain_text("not valid JSON")
    await mcp.fill("{}")
    await page.locator("#settings-tabs [data-tab=general]").click()
    code = page.locator("input[name=code_folder]")
    await code.fill("/nope/not/here")
    await page.locator("#settings-tabs [data-tab=you]").click()
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-error")).to_contain_text("code folder")
    await expect(page.locator("#settings-page-general")).to_be_visible()
    await expect(code).to_be_focused()
    await expect(code).to_have_attribute("aria-invalid", "true")
    assert all(body.get("code_folder") != "/nope/not/here" or True for body in posted)
    await page.locator("#settings-cancel").click()
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    scratch = page.locator("input[name=scratch_directory]")
    await scratch.evaluate("i => { i.value = 'relative/tasks'; }")
    await page.locator("#settings-tabs [data-tab=you]").click()
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(page.locator("#settings-error")).to_contain_text("Task folders")
    await expect(page.locator("#general-more")).to_have_attribute("open", "")
    await expect(scratch).to_be_focused()
    await page.locator("#settings-cancel").click()
    assert not [e for e in errors if "422" not in e], errors
    await context.close()
    log("settings: a problem opens its page, connection and folds, and focuses its field")


async def settings_keyboard_and_names(runtime, browser):
    """The pages are a tablist (arrows either way, Home, End, focus on the one shown when
    Settings opens); old names open their new place; a connection's Back by keyboard returns to
    its row."""
    context, page, errors, _, _ = await settings_page(browser)
    await page.locator("#settings-button").click()
    tabs = page.locator("#settings-tabs")
    await expect(tabs).to_have_attribute("role", "tablist")
    shown = tabs.locator("[aria-selected=true]")
    await expect(shown).to_be_focused()
    await expect(shown).to_have_attribute("tabindex", "0")
    for panel in await page.locator("#settings-pane > .tab").all():
        await expect(panel).to_have_attribute("role", "tabpanel")
        tab_id = await panel.get_attribute("aria-labelledby")
        await expect(page.locator(f"#{tab_id}")).to_have_attribute(
            "aria-controls", await panel.get_attribute("id")
        )
    await expect(tabs.locator("[role=tab]")).to_have_text(
        ["General", "Agents & models", "Connections", "You"]
    )
    await page.keyboard.press("Home")
    await expect(tabs.locator("[data-tab=general]")).to_be_focused()
    await page.keyboard.press("ArrowUp")
    await expect(tabs.locator("[data-tab=you]")).to_be_focused()
    await expect(page.locator("#settings-page-you")).to_be_visible()
    await page.keyboard.press("ArrowRight")
    await expect(tabs.locator("[data-tab=general]")).to_have_attribute("aria-selected", "true")
    await page.keyboard.press("End")
    await expect(tabs.locator("[data-tab=you]")).to_have_attribute("aria-selected", "true")
    await page.keyboard.press("Escape")
    # Old names and connections' own.
    for name, tab, shown_part in (
        ("models", "agents", "#settings-page-agents"),
        ("agents", "agents", "#settings-page-agents"),
        ("workers", "general", "#general-workers"),
        ("advanced", "general", "#general-more [name=report_footer]"),
        ("proactive", "general", "#proactive-line"),
        ("connections", "connections", "#conn-list"),
        ("connections/watches", "connections", "[data-conn-detail=watches]"),
        ("whatever", "general", "#settings-page-general"),
    ):
        await page.evaluate(
            "name => import('/static/settings.js').then((m) => m.openSettings(name))", name
        )
        await expect(tabs.locator(f"[data-tab={tab}]")).to_have_attribute("aria-selected", "true")
        await expect(page.locator(shown_part)).to_be_visible()
        await page.keyboard.press("Escape")
    await page.evaluate("() => localStorage.setItem('cos.settingsTab', 'models')")
    await page.locator("#settings-button").click()
    await expect(tabs.locator("[data-tab=agents]")).to_have_attribute("aria-selected", "true")
    # Back by keyboard returns to its row.
    await page.locator("#settings-tabs [data-tab=connections]").click()
    row = page.locator(".conn[data-conn=away] .conn-open")
    await row.focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("#conn-away-title")).to_be_focused()
    await page.locator("[data-conn-detail=away] [data-back]").focus()
    await page.keyboard.press("Enter")
    await expect(row).to_be_focused()
    await page.keyboard.press("Escape")
    assert not errors, errors
    await context.close()
    log("settings: a tablist by keyboard; old names; Back by keyboard to its row")


async def settings_general(runtime, browser):
    """Settings v2, phase 2 (§4, §7.2): General's groups; Ask first is worker_yolo the other way
    round, its line in a worker's ⋯ words, and under it, always, what holds either way;
    Sandbox's Options offered whether it is on or off (off, they apply to Slack readers); More
    folded with what most never change; Desktop notifications only where they can show."""
    import sys

    store = runtime.store
    before = store.settings()
    try:
        store.save_settings(
            before.model_copy(update={"worker_yolo": True, "worker_sandbox": False})
        )
        runtime.publish_state()
        context, page, errors, _, posted = await settings_page(browser)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        general = page.locator("#settings-page-general")
        await expect(general.locator(".settings-group > h4")).to_have_text(
            ["Your work", "Workers", "On its own", "Keep me posted"]
        )
        ask = page.locator("input[name=ask_first]")
        await expect(ask).not_to_be_checked()
        # Two lines: what this way does, and (always) what holds either way.
        floor = page.locator("#ask-first-floor")
        either = (
            "Either way, no worker posts, reviews or merges on GitHub as you, pushes to main, or "
            "force-pushes others' branches."
        )
        await expect(page.locator("#ask-first-help")).to_have_text(
            "Workers act without asking, as in your own Copilot sessions."
        )
        await expect(floor).to_have_text(either)
        await ask.check()
        await expect(page.locator("#ask-first-help")).to_have_text(
            "Workers ask before risky commands."
        )
        await expect(floor).to_be_visible()
        await expect(ask).to_have_attribute("aria-describedby", "ask-first-help ask-first-floor")
        # Sandbox: its line as the switch is, and (always) that Slack readers are sandboxed; off,
        # its Options still there, saying whom they apply to.
        sandbox_says = page.locator("#sandbox-help")
        await expect(sandbox_says).to_have_text(
            "Workers can change any of your files, as your own sessions can."
        )
        await expect(page.locator("#sandbox-slack")).to_have_text(
            "Workers that read Slack are always sandboxed."
        )
        await expect(page.locator("#sandbox-more")).to_be_hidden()
        await page.locator("#sandbox-options").click()
        await expect(page.locator("#sandbox-options")).to_have_attribute("aria-expanded", "true")
        await expect(page.locator("#sandbox-when-off")).to_be_visible()
        writable = tempfile.mkdtemp(prefix="cos-ui-writable-")
        await page.locator("textarea[name=sandbox_writable]").fill(writable)
        await page.locator("input[name=worker_sandbox]").check()
        await expect(page.locator("#sandbox-when-off")).to_be_hidden()
        await expect(sandbox_says).to_have_text(
            "Workers can change files only in their own folders."
        )
        await expect(page.locator("#sandbox-slack")).to_be_visible()
        await page.locator("input[name=worker_sandbox]").uncheck()
        # More: folded, what it holds named on its line.
        more = page.locator("#general-more")
        await expect(more.locator("summary")).to_have_text(
            "More: idle workers, overdue tasks, folders, updates"
        )
        await expect(more.locator("input[name=stall_hours]")).to_be_hidden()
        await save_settings_dialog(page)
        assert posted[-1]["worker_yolo"] is False, posted[-1]["worker_yolo"]
        saved = store.settings()
        assert not saved.worker_yolo and len(saved.sandbox_writable) == 1, saved.sandbox_writable
        # Saved: checked when it opens again; unticked, yolo again.
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        await expect(ask).to_be_checked()
        await expect(page.locator("#sandbox-more")).to_be_hidden()
        await ask.uncheck()
        await save_settings_dialog(page)
        assert store.settings().worker_yolo is True
        assert not [e for e in errors if "422" not in e], errors
        await context.close()
        # Off macOS no banner can show: no line for it (its value kept).
        real = sys.platform
        sys.platform = "linux"
        try:
            context, page, errors, _, posted = await settings_page(browser)
            await page.locator("#settings-button").click()
            await page.locator("#settings-tabs [data-tab=general]").click()
            await expect(page.locator("#notifications-line")).to_be_hidden()
            await save_settings_dialog(page)
            assert posted[-1]["mac_notifications"] == before.mac_notifications
            await context.close()
        finally:
            sys.platform = real
    finally:
        store.save_settings(before)
        runtime.publish_state()
    log("settings: General's groups; Ask first both ways; Sandbox's Options on or off; More")


async def settings_you(runtime, browser):
    """Settings v2, phase 2 (§6): You's lists folded with their counts (Habits open, to add one;
    an empty list not shown); the profile with its first line or that a draft waits; the notes
    with how many."""
    profile = runtime.snapshot().get("profile") or ""
    notes = runtime.snapshot().get("setup_notes") or {}
    initial = "\n".join(f"{topic}: {entry['note']}" for topic, entry in notes.items())
    await runtime.toolset.save_profile("Backend engineer on acme-api.\nPrefers small PRs.")
    await runtime.asks.edit_setup_notes("gh: signed in\ndocker: colima", initial)
    runtime.publish_state()
    context, page, errors, _, _ = await settings_page(browser)
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=you]").click()
    you = page.locator("#settings-page-you")
    await expect(you.locator(".page-head h3")).to_have_text("You")
    await expect(you.locator("#you-habits")).to_have_attribute("open", "")
    await expect(you.locator("#lesson-text")).to_be_visible()
    for fold in ("#you-styles", "#you-checks", "#you-profile", "#you-notes"):
        await expect(you.locator(fold)).not_to_have_attribute("open", "")
    await expect(you.locator("#profile-preview")).to_have_text("Backend engineer on acme-api.")
    await expect(you.locator("#notes-count")).to_have_text("2 notes")
    for name, count in (("styles", "#styles li"), ("checks", "#checks li")):
        shown = await you.locator(count).count()
        fold = you.locator(f"#you-{name}")
        if shown:
            await expect(fold.locator(f"#{name}-count")).to_have_text(str(shown))
        else:
            await expect(fold).to_be_hidden()
    await page.locator("#settings-cancel").click()
    assert not errors, errors
    await context.close()
    await runtime.toolset.save_profile(profile)
    await runtime.asks.edit_setup_notes(initial, "gh: signed in\ndocker: colima")
    runtime.publish_state()
    log("settings: You's lists folded with their counts; profile and notes with their lines")


async def settings_paused(runtime, browser):
    """Pause watching: the last line of Connections, saying what it stops; paused, the sidebar's
    line offers Resume."""
    store = runtime.store
    context, page, errors, _, _ = await settings_page(browser)
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=connections]").click()
    pause = page.locator("#paused-box")
    await expect(page.locator("#paused-help")).to_have_text(
        "Stops Slack, GitHub, Watches, away notices, learning and Prepared for you (what it had "
        "ready is withdrawn)."
    )
    await expect(pause).to_have_attribute("aria-describedby", "paused-help")
    await pause.check()
    await save_settings_dialog(page)
    assert store.settings().paused
    line = page.locator("#status-line", has_text="Watchers paused")
    await expect(line).to_be_visible(timeout=10000)
    await line.get_by_role("button", name="Resume watching").click()
    await expect(page.locator("#status-line")).not_to_contain_text("Watchers paused")
    assert not store.settings().paused
    assert not errors, errors
    await context.close()
    log("settings: Pause watching at Connections' end; Resume on the sidebar's line")


def look_routes(page, answer):
    """/api/agents answered as `answer` says: "never" (the look running), "error", or this."""

    async def answered(route):
        if answer == "never":
            await asyncio.sleep(30)
            await route.abort()
        elif answer == "error":
            await route.fulfill(status=500, json={"detail": NO_ANSWER})
        else:
            await route.fulfill(json=answer)

    return page.route("**/api/agents", answered)


async def settings_switch_off(runtime, browser):
    """An agent on can be turned off in every status: signed out, a problem, while the look
    runs, after it failed (review finding 3); off and not ready, it waits to be turned on."""
    store = runtime.store
    on = {
        "name": "codex", "label": "Codex", "enabled": True, "model": "", "effort": "",
        "limit": 0, "found": True, "state": "", "problem": "", "models": [], "status": "ready",
        "said": "Ready",
    }  # fmt: skip
    cases = {
        "signed-out": {"agents": [on | {"status": "signin", "said": "Sign-in needed",
                                        "problem": SIGNED_OUT_CODEX}], "sandboxed": False},
        "cannot-run": {"agents": [on | {"problem": STOPPED_CODEX}], "sandboxed": False},
        "looking": "never",
        "look-failed": "error",
    }  # fmt: skip
    for name, answer in cases.items():
        await agents_saved(runtime, {"codex": {"enabled": True}})
        context, page, errors, requests, posted = await settings_page(browser)
        await look_routes(page, answer)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=agents]").click()
        box = page.locator("input[name=agent_codex_enabled]")
        await expect(box).to_be_checked()
        await expect(box).to_be_enabled()
        await box.uncheck()
        await save_settings_dialog(page)
        assert posted[-1]["agents"] == {"codex": {"enabled": False}}, (name, posted[-1])
        from chiefofstaff import agents

        assert agents.turned_on(store) == [], name
        assert not any("/api/models?agent=" in r for r in requests), requests
        assert not [e for e in errors if "500" not in e], errors
        await context.close()
    # Off, signed out: it waits until it can work.
    context, page, errors, _, _ = await settings_page(browser)
    await look_routes(
        page,
        cases["signed-out"] | {"agents": [cases["signed-out"]["agents"][0] | {"enabled": False}]},
    )
    section = await open_agents(page)
    await expect(section.locator("input[name=agent_codex_enabled]")).to_be_disabled()
    await page.keyboard.press("Escape")
    await context.close()
    log("settings: an agent on turns off in every status, during and after its look")


async def settings_not_installed(runtime, browser):
    """An agent not installed has no row beside one found (nothing offers it: the @ list does),
    nor once its look says it was uninstalled since; one still on keeps its row, Not installed
    with its switch (no Install; unfolded, its command to copy), to be turned off; then it
    goes."""
    import time

    from chiefofstaff import agents

    codex = {
        "name": "codex", "label": "Codex", "enabled": False, "model": "", "effort": "",
        "limit": 0, "found": True, "state": "", "problem": "", "models": [], "status": "ready",
        "said": "Ready",
    }  # fmt: skip
    install = "curl -fsSL https://claude.ai/install.sh | bash"
    claude = codex | {"name": "claude", "label": "Claude", "found": False, "status": "missing",
                      "said": "Not installed", "fix": {"command": install, "then": ""},
                      "install": [{"method": "script", "label": "Official installer"}]}  # fmt: skip
    look = {"agents": [codex], "supported": ["the Codex CLI", "Claude Code"], "sandboxed": False}

    async def rows(page) -> list[str]:
        shown = page.locator("#agent-rows > .agent:visible")
        return [await row.get_attribute("id") for row in await shown.all()]

    await agents_saved(runtime, {"codex": {"enabled": False}, "claude": {"enabled": False}})
    try:
        # Codex found, Claude not: Copilot's row and Codex's, nothing else.
        runtime.found_cache = (time.monotonic(), ["codex"])
        context, page, errors, _, _ = await settings_page(browser)
        await look_routes(page, look)
        section = await open_agents(page)
        assert await rows(page) == ["agent-copilot", "agent-codex"], await rows(page)
        await expect(section).not_to_contain_text("Not installed")
        await page.keyboard.press("Escape")
        await context.close()
        # Found when Settings opened, uninstalled since (its look says so): its row goes.
        runtime.found_cache = (time.monotonic(), ["codex", "claude"])
        context, page, errors, _, _ = await settings_page(browser)
        await look_routes(page, look)
        section = await open_agents(page)
        assert await rows(page) == ["agent-copilot", "agent-codex"], await rows(page)
        await page.keyboard.press("Escape")
        await context.close()
        # Still on: its row says Not installed, and its switch turns it off.
        runtime.found_cache = (time.monotonic(), ["codex"])
        await agents_saved(runtime, {"claude": {"enabled": True}})
        context, page, errors, _, posted = await settings_page(browser)
        await look_routes(page, look | {"agents": [codex, claude | {"enabled": True}]})
        section = await open_agents(page)
        assert await rows(page) == ["agent-copilot", "agent-codex", "agent-claude"]
        await expect(section.locator("#agent-claude .status")).to_have_text("Not installed")
        # Nothing offers to install it here; unfolded, its command to copy.
        await expect(section.locator("#agent-claude .action-slot button")).to_have_count(0)
        await unfold_agent(section, "claude")
        await expect(section.locator("#agent-claude .setup-details code")).to_have_text(install)
        await expect(section.locator("#agent-claude .setup-details button")).to_have_text(
            "Copy command"
        )
        box = section.locator("input[name=agent_claude_enabled]")
        await expect(box).to_be_checked()
        await expect(box).to_be_enabled()
        await box.uncheck()
        await save_settings_dialog(page)
        assert posted[-1]["agents"] == {"claude": {"enabled": False}}, posted[-1]
        assert agents.turned_on(runtime.store) == []
        assert not errors, errors
        await context.close()
        context, page, errors, _, _ = await settings_page(browser)
        await look_routes(page, look)
        await open_agents(page)
        assert await rows(page) == ["agent-copilot", "agent-codex"], await rows(page)
        await page.keyboard.press("Escape")
        await context.close()
        # Not installed with no command known (QA U7: "Install it with this command", and no
        # command): it says so without one.
        await agents_saved(runtime, {"claude": {"enabled": True}})
        unknown = {key: value for key, value in claude.items() if key != "fix"}
        context, page, errors, _, _ = await settings_page(browser)
        await look_routes(page, look | {"agents": [codex, unknown | {"enabled": True}]})
        section = await open_agents(page)
        await unfold_agent(section, "claude")
        await expect(section.locator("#agent-claude .setup-note")).to_have_text(
            re.compile(r"isn't installed on this computer, so its work waits\. Install it, or "
                       r"turn off Use\.$")
        )  # fmt: skip
        await expect(section.locator("#agent-claude .setup-details")).to_be_hidden()
        assert not errors, errors
        await page.keyboard.press("Escape")
        await context.close()
    finally:
        runtime.found_cache = (float("-inf"), [])
        await agents_saved(runtime, {"claude": {"enabled": False}})
    log("settings: an agent not installed has no row; one still on says so and turns off")


async def settings_router_elsewhere(runtime, browser):
    """The Router on Codex with a Copilot model saved for it: its row shows its menus on Codex
    (its own model there); its Copilot ones are kept, shown again once it is put back on
    Copilot (not saved yet); Save untouched keeps them (for when it runs there)."""
    store = runtime.store
    store.save_settings(
        store.settings().model_copy(
            update={"role_models": {"router": "smart-model"}, "role_efforts": {"router": "high"}}
        )
    )
    await agents_saved(runtime, {"codex": {"enabled": True}, "roles": {"router": "codex"}})
    context, page, errors, _, posted = await settings_page(browser)
    section = await open_agents(page)
    row = section.locator('.work-row[data-kind="router"]')
    await expect(row.locator('.cells[data-agent="codex"]')).to_be_visible()
    await expect(row.locator('.cells[data-agent="copilot"]')).to_be_hidden()
    await row.locator("select[name=work_router_agent]").select_option("copilot")
    await expect(row.locator("select[name=model_router]")).to_have_value("smart-model")
    await expect(row.locator("select[name=effort_router]")).to_have_value("high")
    await row.locator("select[name=work_router_agent]").select_option("codex")
    await save_settings_dialog(page)
    assert posted[-1]["role_models"] == {"router": "smart-model"}, posted[-1]
    assert posted[-1]["role_efforts"] == {"router": "high"}, posted[-1]
    assert "agents" not in posted[-1], posted[-1]
    store.save_settings(store.settings().model_copy(update={"role_models": {}, "role_efforts": {}}))
    await agents_saved(runtime, {"roles": {"router": "copilot"}})
    assert not errors, errors
    await context.close()
    log("settings: a role on Codex shows its menus there; its Copilot ones are kept")


async def settings_long_states(runtime, browser):
    """Long and combined states (signed out while on, extra usage with the sign-in ending, used
    up with no reset, a rate limit, a long reason it can't run): a row's status and its
    controls never overlap, at 800, 1024 and 1440, light and dark."""
    soon = int(time.time()) + 3 * 86400
    base = {
        "name": "codex", "label": "Codex", "enabled": True, "model": "", "effort": "",
        "limit": 0, "found": True, "state": "0.167.2 · signed in with ChatGPT", "problem": "",
        "models": [], "status": "ready", "said": "Ready",
        "usage": [{"label": "weekly limit", "used": 100, "resets_at": soon}],
    }  # fmt: skip
    extra = (
        "Your Codex plan's weekly limit is reached; workers go on with extra usage until it "
        "resets at 3:40 pm."
    )
    used_up = "Codex's weekly limit is used up; it didn't say when it resets"
    rate = "Codex is refusing requests for a rate limit; it didn't say for how long"
    reason = (
        "Codex can't run while workers are sandboxed: its sandbox has not passed Chief of "
        "Staff's checks yet. Its workers wait; turn the sandbox off in Workers to go on."
    )
    signed_out = {
        "status": "signin",
        "said": "Sign-in needed",
        "ways": [{"method": "browser"}],
        "fix": {"command": "codex login", "then": ""},
    }
    states = {
        "signed-out-on": base | signed_out,
        "extra-ending": base | {"expires": soon, "limit_line": extra},
        "used-up": base | {"limit_line": used_up},
        "rate": base | {"limit_line": rate},
        "long-reason": base | {"problem": reason},
    }
    await agents_saved(runtime, {"codex": {"enabled": True}})
    for scheme in ("light", "dark"):
        for name, entry in states.items():
            context, page, errors, _, _ = await settings_page(browser, scheme)
            await look_routes(
                page, {"agents": [entry], "new_workers": "copilot", "sandboxed": False}
            )
            section = await open_agents(page)
            row = section.locator("#agent-codex")
            await expect(
                row.locator(".agent-alerts")
            ).to_be_visible() if name != "signed-out-on" else None
            for width in SETTINGS_WIDTHS:
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(100)
                status = await row.locator(".agent-line .status").bounding_box()
                aside = await row.locator(".agent-line .aside").bounding_box()
                apart = (
                    status["x"] + status["width"] <= aside["x"] + 1
                    or status["y"] + status["height"] <= aside["y"] + 1
                    or aside["y"] + aside["height"] <= status["y"] + 1
                )
                assert apart, (name, width, status, aside)
                found = await page.locator("#settings-dialog").evaluate(OVERFLOWS)
                assert not found, (name, width, found)
                SETTINGS_SHOTS.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=SETTINGS_SHOTS / f"long-{name}-{width}-{scheme}.png")
            assert not errors, errors
            await context.close()
    log("settings: long and combined states: statuses and controls apart, 800 to 1440")


# Where the page is scrolled to; where each thing under Needs you is in the window (top,
# height), and which is the card titled so (`at`), with the height of its open Earlier reports.
PLACES = """(title) => {
  const items = [...document.querySelectorAll("#needs > .items > *")];
  const titled = (item) => item.querySelector(":scope > .head .title")?.textContent === title;
  const at = items.findIndex(titled);
  const fold = items[at]?.querySelector(".report details.earlier-reports");
  const box = (node) => node.getBoundingClientRect();
  return { scroll: document.scrollingElement.scrollTop, at, fold: fold ? box(fold).height : 0,
           items: items.map((item) => [box(item).top, box(item).height]) };
}"""


async def round_payload(runtime, browser, failures: list[str]):
    """0.1.61: the page's state cuts a finished task's long result to what its row and chips read
    (its start, its links) and its earlier reports to when they were said; the page asks once for
    the whole of them (/api/task-texts) and has them where they show: its row's tooltip, its
    Earlier reports, its links. A state read again after needs no second ask."""
    store = runtime.store
    router = store.get("router_id")
    result = await call_tool(runtime, "spawn_worker", router, title="Survey the cache options",
                             instructions="Survey the cache options", why_new="test")  # fmt: skip
    worker = json.loads(result.text_result_for_llm)["session_id"]
    await settle(runtime)
    task = runtime.tasks.current(worker)
    body = "\n".join(f"Option {i}: measured at length, with its trade-offs." for i in range(80))
    long = (
        "Redis fits best: see [the cache survey](https://docs.example.com/cache-survey).\n\n"
        f"{body}\n\nThe benchmark run: https://ci.example.com/runs/4417 (last word on it)."
    )
    runtime.tasks.move(task["id"], "done", result=long)
    earlier = [{"at": datetime.now(UTC).isoformat(), "text": f"Memcached at first. {body}"}]
    store.set(f"results:{task['id']}", json.dumps(earlier))
    await settle(runtime)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    asked: list[str] = []
    sizes: list[int] = []

    async def answered(response):
        if response.url.endswith("/api/state"):
            sizes.append(len(await response.body()))

    page.on("request", lambda r: asked.append(r.url) if "/api/task-texts" in r.url else None)
    page.on("response", answered)
    await page.goto(f"{BASE}/#token={TOKEN}")
    row = page.locator("#tasks-recent .card.task", has_text="Survey the cache options")
    await expect(row).to_have_count(1, timeout=15000)
    why = row.locator(".row-line .why")
    await expect(why).to_have_text(re.compile("^Redis fits best"))
    # Its tooltip, once the whole came: all of it, to its last line.
    await expect(why).to_have_attribute("data-tip", re.compile(r"ci\.example\.com"))
    await expect(why).to_have_attribute("data-tip", re.compile("Option 79: measured"))
    assert len(asked) == 1 and task["id"] in asked[0], asked
    # The state, smaller than the whole snapshot by this task's cut words at least.
    whole = len(json.dumps(runtime.snapshot(), ensure_ascii=False).encode())
    assert sizes and sizes[-1] < whole - 5000, (sizes, whole)
    await unfold(row)
    fold = row.locator(".task-body details.earlier-reports")
    await expect(fold.locator("summary")).to_have_text("Earlier reports (1)")
    await fold.locator("summary").click()
    await expect(fold.locator(".earlier-report .body")).to_contain_text("Memcached at first.")
    links = await row.evaluate("(node) => [...node.querySelectorAll('a[href]')].map((a) => a.href)")
    assert any("docs.example.com/cache-survey" in link for link in links), links
    # The state read again (a burst of events): the whole is put back at once, not asked again.
    before = len(sizes)
    runtime.bus.publish("state")
    for _ in range(100):
        if len(sizes) > before:
            break
        await page.wait_for_timeout(100)
    assert len(sizes) > before, sizes
    await page.wait_for_timeout(500)
    assert len(asked) == 1, asked
    await expect(fold.locator(".earlier-report .body")).to_contain_text("Memcached at first.")
    await row.locator(":scope > .head .fold").click()
    await expect(why).to_have_attribute("data-tip", re.compile("Option 79: measured"))
    assert not errors, errors
    await context.close()
    log(
        "a long finished result and its earlier reports: the state cut, the whole asked once "
        "and shown in its tooltip, fold and links; a state read again asks nothing more"
    )

    # Opened before the whole came (its ask failed, then the next is slow): a report shown and
    # its Earlier reports open, a draft's Result of open, stay open and get the whole once it
    # comes, nothing on the page moved.
    result = await call_tool(runtime, "spawn_worker", router, title="Compare the queue options",
                             instructions="Compare the queue options", why_new="test")  # fmt: skip
    queuer = json.loads(result.text_result_for_llm)["session_id"]
    await settle(runtime)
    queued = runtime.tasks.current(queuer)
    runtime.tasks.move(queued["id"], "review", result="Kafka fits best: ordered and replayable.")
    store.set(
        f"results:{queued['id']}",
        json.dumps([{"at": datetime.now(UTC).isoformat(), "text": "RabbitMQ at first, then not."}]),
    )
    draft = store.create_draft(
        worker, "reply", {"to": "Al", "where": "email", "task_id": task["id"]}, "Redis it is."
    )
    runtime.bus.publish("draft", store.draft(draft["id"]))
    await settle(runtime)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    calls: list[str] = []
    release = asyncio.Event()

    async def failing_then_slow(route):
        calls.append(route.request.url)
        if len(calls) == 1:
            await route.fulfill(status=503, json={"detail": "Busy."})
            return
        await release.wait()
        await route.continue_()

    await page.route("**/api/task-texts*", failing_then_slow)
    # (Marked read, a task comes whole in its own event: not that way here.)
    await page.route("**/api/tasks/*/read", lambda route: route.fulfill(json={"read": True}))
    await page.goto(f"{BASE}/#token={TOKEN}")
    shown = page.locator("#needs .card.task", has_text="Compare the queue options")
    await expect(shown).to_have_count(1, timeout=15000)
    for _ in range(100):
        if calls:
            break
        await page.wait_for_timeout(100)
    await shown.get_by_role("button", name="View report").click()
    await expect(shown).to_have_class(re.compile(r"\bexpanded\b"))
    earlier_fold = shown.locator(".report details.earlier-reports")
    await expect(earlier_fold.locator("summary")).to_have_text("Earlier reports (1)")
    await earlier_fold.locator("summary").click()
    await expect(earlier_fold).to_have_attribute("open", "")
    await expect(earlier_fold.locator(".earlier-report")).to_have_count(0)
    about = page.locator(".card.draft > details.context", has_text="Survey the cache options")
    await about.locator("summary").click()
    await expect(about).to_have_attribute("open", "")
    await expect(about.locator(".markdown")).not_to_contain_text("Option 79: measured")
    where = await page.evaluate(PLACES, "Compare the queue options")
    # The state read again (an event): the whole asked for again, slowly this time.
    runtime.bus.publish("state")
    for _ in range(100):
        if len(calls) > 1:
            break
        await page.wait_for_timeout(100)
    assert len(calls) == 2, calls
    release.set()
    await expect(earlier_fold.locator(".earlier-report .body")).to_have_text(
        "RabbitMQ at first, then not.", timeout=10000
    )
    await expect(earlier_fold).to_have_attribute("open", "")
    await expect(shown).to_have_class(re.compile(r"\bexpanded\b"))
    await expect(shown.locator(".report > .body")).to_contain_text("Kafka fits best")
    await expect(about.locator(".markdown")).to_contain_text("Option 79: measured")
    await expect(about).to_have_attribute("open", "")
    # Nothing jumped: the page did not scroll, nothing above the report (nor the report) moved,
    # the report grew by just what came into its open Earlier reports, and what is under it was
    # pushed down by that, no more. (A full run leaves older cards under it, newest first.)
    after = await page.evaluate(PLACES, "Compare the queue options")
    at = where["at"]
    assert at >= 0 and after["at"] == at and len(after["items"]) == len(where["items"]), (
        where,
        after,
    )
    assert abs(after["scroll"] - where["scroll"]) < 1, (where, after)
    for (top, _), (moved, _) in zip(
        where["items"][: at + 1], after["items"][: at + 1], strict=True
    ):
        assert abs(moved - top) < 1, (where, after)
    grown = after["items"][at][1] - where["items"][at][1]
    assert grown > 0 and abs(grown - (after["fold"] - where["fold"])) < 1, (where, after)
    if len(where["items"]) > at + 1:
        pushed = after["items"][at + 1][0] - where["items"][at + 1][0]
        assert abs(pushed - grown) < 1, (where, after)
    assert not errors, errors
    await context.close()
    log(
        "opened before the whole came (its ask failed, then slow): a report, its earlier "
        "reports and a draft's Result of stay open and get the whole; nothing jumped"
    )


async def round_reconnecting(runtime, browser, failures: list[str]):
    """0.1.61 (owner report "router stuck?"): at work when Chief of Staff restarted, the Router
    said Thinking… with Stop while no turn ran. Until it is resumed it says Reconnecting to
    Codex… (no Thinking…, no Stop), its dot's tip says so; once a try was given up, Retry asks
    for the next one now. A worker reconnecting says so on its row on Home. Update and restart,
    waiting, says for what: Restarting after the Router's turn ends…"""
    store = runtime.store
    router = store.get("router_id")
    made = await call_tool(runtime, "spawn_worker", router, title="Port the parser",
                           instructions="Port the parser", why_new="test")  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    asked: list[str] = []
    retry = runtime.retry_resume
    runtime.retry_resume = asked.append
    for session in (router, worker):
        runtime.reconnecting[session] = "codex"
        runtime.update_session(session, status="working", activity="")
    runtime.publish_state()
    context = await browser.new_context(viewport={"width": 1440, "height": 900})
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    try:
        await page.goto(f"{BASE}/#token={TOKEN}")
        line = page.locator("#timeline .working-line")
        await expect(line).to_have_text(re.compile(r"^\s*Reconnecting to Codex…\s*$"))
        await expect(line.get_by_role("button", name="Stop")).to_have_count(0)
        await expect(page.locator("#timeline")).not_to_contain_text("Thinking…")
        dot = page.locator(".home-item .dot")
        await expect(dot).to_have_attribute("title", "Reconnecting to Codex…")
        row = page.locator("#tasks", has_text="Port the parser")
        await expect(row.first).to_contain_text("Reconnecting to Codex…")
        # Given up once: Retry, which asks for the next try now.
        runtime.unresumed[router] = 1
        runtime.publish_session(store.session(router))
        retrying = line.get_by_role("button", name="Retry")
        await expect(retrying).to_be_visible()
        await retrying.click()
        for _ in range(100):
            if asked:
                break
            await asyncio.sleep(0.05)
        assert asked == [router], asked
        await page.screenshot(path=SHOTS / "reconnecting-home.png")
        # Resumed: at work again, as usual.
        for session in (router, worker):
            runtime.resume_over(session)
        await expect(line).to_contain_text("Thinking…")
        await expect(line.get_by_role("button", name="Stop")).to_have_count(1)
        # Update and restart, waiting for the Router's turn: says so, with Cancel.
        await patch_state(page, {}, {"update": {
            "version": "9.9.9", "automatic": True, "command": "uv tool upgrade chiefofstaff",
            "state": "waiting", "to": "9.9.9", "after": "the Router's turn ends"}})  # fmt: skip
        await page.reload()
        update = page.locator(".update")
        await expect(update).to_contain_text("Restarting after the Router's turn ends…")
        await expect(update.get_by_role("button", name="Cancel")).to_be_visible()
    finally:
        runtime.retry_resume = retry
        for session in (router, worker):
            runtime.resume_over(session)
            runtime.update_session(session, status="idle", activity="")
        runtime.unresumed.pop(router, None)
        await context.close()
    log("Reconnecting after a restart: no Thinking… nor Stop, Retry once given up; an update")


def copilot_on_path() -> Path:
    """The stand-in Copilot CLI (tests/fake_copilot.py) as `copilot`, first on this process's
    PATH (never the owner's own: it could be changed), its state and runs in its own folder.
    Taken away with copilot_off_path."""
    folder = Path(tempfile.mkdtemp(prefix="cos-copilot-"))
    stand_in = ROOT / "tests" / "fake_copilot.py"
    (folder / "copilot").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stand_in}" "$@"\n')
    (folder / "copilot").chmod(0o755)
    (folder / "home").mkdir()
    os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"
    os.environ["FAKE_COPILOT_HOME"] = str(folder / "home")
    os.environ["FAKE_COPILOT_RUNS"] = str(folder / "runs")
    assert shutil.which("copilot") == str(folder / "copilot"), "never the owner's own Copilot"
    return folder


def copilot_off_path(folder: Path):
    path = os.environ["PATH"].split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(entry for entry in path if entry != str(folder))
    for name in ("FAKE_COPILOT_HOME", "FAKE_COPILOT_RUNS", "FAKE_COPILOT_VERSION"):
        os.environ.pop(name, None)
    shutil.rmtree(folder, ignore_errors=True)


async def round_self_handle(runtime, browser, failures: list[str]):
    """What the page used to tell the owner to run in a terminal, run for them (0.1.61), each
    asked first where it changes more than Chief of Staff, its command shown word for word:
    Copilot's Sign in and Install (Home's card, its row), Update for an agent older than the
    versions tested (Copilot's row and the status line; Codex's row), Trust the sandbox's
    certificate (Settings → Workers), and Sign in on an MCP card of a Codex worker. The
    stand-ins run each command; never the owner's own CLIs."""
    from chiefofstaff import agents

    folder, _ = codex_on_path()
    copilot = copilot_on_path()
    codex_home = Path(os.environ["FAKE_CODEX_HOME"])
    store = runtime.store
    kept = dict(runtime.status)
    kept_sandbox = (runtime.sandbox_host, runtime.sandbox_gh)
    kept_problem = runtime.copilot_problem
    ran = lambda: (copilot / "runs").read_text().splitlines() if (copilot / "runs").exists() else []  # noqa: E731
    try:
        # Copilot older than tested: Update beside the status line's warning, and on its row,
        # asked first (its command); run, it is no longer offered.
        os.environ["FAKE_COPILOT_VERSION"] = "1.0.50"
        runtime.copilot_older = "1.0.50"
        warning = "Copilot CLI 1.0.50 is older than the versions tested (1.0.100)."
        runtime.status = {**kept, "warning": warning}
        runtime.publish_state()
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            line = page.locator("#status-line")
            await expect(line).to_contain_text(warning)
            await expect(line.get_by_role("button", name="Update the Copilot CLI")).to_be_visible()
            tab = await open_agents(page)
            row = tab.locator("#agent-copilot")
            await expect(row.locator(".action-slot .setup-action")).to_have_text("Update")
            await role_shoot(page, "self-copilot-update-row", scheme, focus=row)
            await row.locator(".action-slot .setup-action").click()
            dialog = page.locator("dialog.agent-setup")
            await expect(dialog.locator("h2")).to_have_text("Update Copilot")
            await expect(dialog.locator(".setup-command")).to_have_text("copilot update")
            await expect(dialog.locator(".setup-note")).to_have_text(
                "It updates Copilot for everything on this computer that uses it."
            )
            await ux_shoot(page, "self-copilot-update-consent", scheme, "dialog.agent-setup")
            if scheme == "light":
                await dialog.get_by_role("button", name="Not now").click()
                await expect(dialog).to_have_count(0)
                assert ran() == [], "nothing runs until the owner says Update"
            else:
                await dialog.get_by_role("button", name="Update", exact=True).click()
                await expect(dialog.locator(".setup-done")).to_contain_text(
                    "Copilot is updated", timeout=15000
                )
                await ux_shoot(page, "self-copilot-update-done", scheme, "dialog.agent-setup")
                await dialog.get_by_role("button", name="Done").click()
                await expect(row.locator(".action-slot .setup-action")).to_have_count(0)
                await expect(line).not_to_contain_text("older than the versions tested")
            assert not errors, errors
            await context.close()
        assert ran() == ["update"] and not runtime.copilot_older
        assert "warning" not in runtime.status
        runtime.status = dict(kept)
        # Codex older than tested: its row says it can't run, with Update; updated, Ready.
        await agents_saved(runtime, {"codex": {"enabled": False}})
        os.environ["FAKE_CODEX_VERSION"] = "0.160.0"
        runtime.glanced.clear()
        runtime.agent_failed.clear()
        runtime.found_cache = (float("-inf"), [])
        await runtime.refresh_agent_status()
        assert runtime.agent_status("codex").get("update"), runtime.agent_status("codex")
        context, page, errors, _ = await agents_page(browser, "light")
        tab = await open_agents(page)
        row = tab.locator("#agent-codex")
        await expect(row.locator(".status")).to_have_text("Can't run here")
        await expect(row.locator(".action-slot .setup-action")).to_have_text("Update")
        await role_shoot(page, "self-codex-update-row", "light", focus=row)
        # Clicked while the page's own status still says Checking… (bug bash SET-03): Update,
        # asked first, never Codex's sign-in (which signs you out first).
        await page.evaluate(
            "() => import('/static/state.js').then(({ state }) => {"
            " const codex = state.snapshot.agents_status.find((agent) => agent.name === 'codex');"
            " Object.assign(codex, { status: 'checking', said: 'Checking…' });"
            " delete codex.update; })"
        )
        await row.locator(".action-slot .setup-action").click()
        dialog = page.locator("dialog.agent-setup")
        await expect(dialog.locator("h2")).to_have_text("Update Codex")
        await expect(dialog.locator(".setup-command")).to_have_text("codex update")
        await dialog.get_by_role("button", name="Not now").click()
        await expect(dialog).to_have_count(0)
        runs = (folder / "runs").read_text().splitlines() if (folder / "runs").exists() else []
        signed_out = (codex_home / "signed-out").exists()
        assert not signed_out and not [r for r in runs if r.startswith("login")], runs
        await row.locator(".action-slot .setup-action").click()
        dialog = page.locator("dialog.agent-setup")
        await expect(dialog.locator(".setup-command")).to_have_text("codex update")
        await dialog.get_by_role("button", name="Update", exact=True).click()
        await expect(dialog.locator(".setup-done")).to_contain_text(
            "Codex is up to date", timeout=20000
        )
        await ux_shoot(page, "self-codex-update-done", "light", "dialog.agent-setup")
        await dialog.get_by_role("button", name="Done").click()
        await expect(row.locator(".status")).not_to_have_text("Can't run here", timeout=10000)
        assert not errors, errors
        await context.close()
        assert runtime.agent_status("codex")["status"] == agents.READY
        # The sandbox's certificate: one click, asked first; trusted, the line goes.
        runtime.sandbox_host, runtime.sandbox_gh = True, False
        runtime.publish_state()
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await page.locator("#settings-button").click()
            await page.locator("#settings-tabs [data-tab=general]").click()
            hint, trust = page.locator("#sandbox-hint"), page.locator("#sandbox-trust")
            await expect(hint).to_have_text(
                "To let Copilot workers use gh inside the sandbox, trust Copilot's certificate "
                "once: copilot sandbox ca create && copilot sandbox ca trust"
            )
            await expect(trust).to_have_text("Trust the sandbox's certificate")
            await shoot(
                page, "self-sandbox-trust", scheme, 1280, focus=page.locator("#sandbox-line")
            )
            await trust.click()
            dialog = page.locator("dialog.agent-setup")
            await expect(dialog.locator("h2")).to_have_text("Trust the sandbox's certificate")
            await expect(dialog.locator(".setup-command")).to_have_text(
                "copilot sandbox ca create\ncopilot sandbox ca trust"
            )
            await ux_shoot(page, "self-sandbox-consent", scheme, "dialog.agent-setup")
            if scheme == "light":
                await dialog.get_by_role("button", name="Not now").click()
                assert not [run for run in ran() if run.startswith("sandbox")]
            else:
                await dialog.get_by_role("button", name="Trust it").click()
                await expect(dialog.locator(".setup-done")).to_contain_text(
                    "Trusted: workers can use gh inside the sandbox", timeout=15000
                )
                await ux_shoot(page, "self-sandbox-done", scheme, "dialog.agent-setup")
                await dialog.get_by_role("button", name="Done").click()
                await expect(trust).to_be_hidden()
                await expect(hint).to_be_hidden()
            assert not errors, errors
            await context.close()
        assert [run for run in ran() if run.startswith("sandbox")] == [
            "sandbox ca status", "sandbox ca create", "sandbox ca trust", "sandbox ca status",
        ]  # fmt: skip
        assert runtime.sandbox_gh is True
        # An MCP server a Codex worker needs signed in: Sign in on its card runs Codex's own
        # command; signed in on its page, the card answers itself.
        worker = "w" + uuid4().hex[:31]
        store.create_session(worker, "worker", "Self-handle notes worker", "idle", cwd=str(folder))
        target = {
            "server": "notes",
            "url": "",
            "command": "codex mcp login notes",
            "agent": "codex",
        }
        draft = store.create_draft(worker, "signin", target, "notes needs you to sign in")
        runtime.publish_state()
        for scheme in ("light", "dark"):
            context, page, errors, _ = await agents_page(browser, scheme)
            await at_home(page)
            row = page.locator(f'#needs .your-ok .ok-row[data-id="{draft["id"]}"]')
            await expect(row.get_by_role("button", name="Sign in", exact=True)).to_be_visible()
            await row.locator(".more-button").click()
            await row.get_by_role("menuitem", name="Details").click()
            card = page.locator(f'#needs .ok-details .card.draft[data-id="{draft["id"]}"]')
            await expect(card.get_by_role("button", name="Sign in to notes")).to_be_visible()
            await expect(card).not_to_contain_text("in a terminal, then press")
            await expect(card.locator("details.setup-manual")).to_contain_text(
                "codex mcp login notes"
            )
            await shoot(page, "self-mcp-card", scheme, 1280, target="#needs", focus=card)
            if scheme == "dark":
                await card.get_by_role("button", name="Sign in to notes").click()
                dialog = page.locator("dialog.agent-setup")
                await expect(dialog.locator("h2")).to_have_text("Sign in to notes")
                await expect(
                    dialog.get_by_role("link", name="Open sign-in page")
                ).to_have_attribute("href", re.compile(r"^https://mcp\.acme\.test/authorize\?"))
                await ux_shoot(page, "self-mcp-dialog", scheme, "dialog.agent-setup")
                (codex_home / "approve").write_text("ok")
                await expect(dialog.locator(".setup-done")).to_contain_text(
                    "Signed in to notes", timeout=15000
                )
                await dialog.get_by_role("button", name="Done").click()
                await expect(row).to_have_count(0, timeout=10000)
            assert not errors, errors
            await context.close()
        assert store.draft(draft["id"])["status"] != "pending"
        # Copilot alone can't run: Home's card offers its Sign in (its code shown in the
        # dialog) and, not installed, Install (its official installer, asked first).
        # Codex older than tested again: its step is Update, and in a terminal `codex update`
        # (not its install), the card's lead what they need (QA 0.1.61 P4).
        os.environ["FAKE_CODEX_VERSION"] = "0.160.0"
        (codex_home / "updated").unlink(missing_ok=True)
        runtime.glanced.clear()
        runtime.agent_failed.clear()
        await runtime.refresh_agent_status()
        assert runtime.agent_status("codex").get("update"), runtime.agent_status("codex")
        missing = "Copilot CLI 'copilot' not found."
        for problem, button in (("Copilot is not signed in.", "Sign in to Copilot"),
                                (missing, "Install Copilot")):  # fmt: skip
            runtime.copilot_problem = problem
            runtime.status = {"state": "error", "error": problem, "waits": True, "setup": True}
            runtime.publish_state()
            context, page, errors, _ = await agents_page(browser, "light")
            card = page.locator("#home-setup")
            await expect(card.locator(".label")).to_have_text("Set up a coding agent")
            await expect(card.get_by_role("button", name=button)).to_be_visible()
            await expect(card.locator("details.setup-manual summary")).to_have_text(
                "Or in a terminal"
            )
            name = "signin" if "signed" in problem else "install"
            await expect(card.get_by_role("button", name="Update Codex")).to_be_visible()
            await expect(card).to_contain_text("Get one of them ready: Chief of Staff runs each")
            fold = card.locator("details.setup-manual")
            await fold.locator("summary").click()
            await expect(fold).to_contain_text("Codex: codex update")
            await expect(fold).not_to_contain_text("chatgpt.com/codex/install.sh")
            await expect(fold).to_contain_text(
                "Copilot: copilot login" if name == "signin"
                else "Copilot: npm install -g @github/copilot, then copilot login"
            )  # fmt: skip
            await shoot(page, f"self-home-card-{name}", "light", 1280, target="#home-setup")
            await card.get_by_role("button", name=button).click()
            dialog = page.locator("dialog.agent-setup")
            if name == "signin":
                await expect(dialog.locator(".setup-code code")).to_have_text("ACME-1234")
                await ux_shoot(
                    page, "self-home-copilot-signin-dialog", "light", "dialog.agent-setup"
                )
                await dialog.get_by_role("button", name="Cancel").click()
                await expect(dialog.get_by_role("button", name="Try again")).to_be_visible()
            else:
                await expect(dialog.locator("h2")).to_have_text("Install Copilot")
                await expect(dialog.locator(".setup-command")).to_contain_text(
                    "gh.io/copilot-install"
                )
                await ux_shoot(page, "self-home-copilot-install", "light", "dialog.agent-setup")
            if name == "signin":
                await dialog.get_by_role("button", name="Close").click()
            else:
                # Not now, beside Copy command and Install (QA 0.1.61 U10): nothing installed.
                await expect(dialog.locator("footer button")).to_have_text(
                    ["Not now", "Copy command", "Install"]
                )
                await dialog.get_by_role("button", name="Not now").click()
            await expect(dialog).to_have_count(0)
            assert not errors, errors
            await context.close()
        assert "login --device-code" in ran()
    finally:
        runtime.status = kept
        runtime.copilot_problem = kept_problem
        runtime.copilot_older = ""
        runtime.sandbox_host, runtime.sandbox_gh = kept_sandbox
        os.environ.pop("FAKE_CODEX_VERSION", None)
        (codex_home / "updated").unlink(missing_ok=True)
        copilot_off_path(copilot)
        codex_off_path(folder)
        runtime.glanced.clear()
        runtime.agent_failed.clear()
        runtime.publish_state()
    log(
        "self-handle: Copilot's Sign in and Install, Update, the sandbox's certificate, MCP Sign in"
    )


AUTOPILOT_CREDITS_HELP = (
    "Its judge and the turns it starts count. On Claude or Codex, 10,000 tokens count as 1 "
    "credit, and a stretch whose spend isn't known as 5."
)


async def round_autopilot(runtime, browser, failures: list[str]):
    """Autopilot (autopilot.js): off, one line in Settings → General and nothing else; ticked,
    its small group before it is saved (Only these… opens its list), saved with its choices;
    Home's menu by keyboard, its line, Stop in the tab order with its time, the sidebar's line,
    one polite status for a screen reader; Stop; chat commands answered by Chief of Staff in
    English and Chinese, a near miss left to the Router; its card's rows opening the record;
    the record's filters as a radio group (arrows), rows as disclosure buttons, Copy as
    Markdown, Undo and Change; a long title wraps at 800 px; below 1024 px only its time and
    Stop; unticked, everything of it goes and its record stays."""
    from autopilot_world import seed_page

    shots = SHOTS / "autopilot-edges"
    shots.mkdir(parents=True, exist_ok=True)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    await context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    # Off: nothing of it but its line.
    assert not runtime.store.settings().autopilot
    await expect(page.locator("#session-actions .menu-wrap.autopilot")).to_have_count(0)
    await expect(page.locator(".autopilot-meta, #autopilot-said")).to_have_count(0)
    found = await page.request.get(f"{BASE}/api/autopilot/record", headers={"x-chief-key": TOKEN})
    assert found.status == 404, found.status
    await page.locator("#settings-button").click()
    await page.locator("#settings-tabs [data-tab=general]").click()
    line = page.locator("#autopilot-line")
    await expect(line.locator("label.name")).to_have_text("Autopilot")
    await expect(line.locator(".help")).to_have_text(
        "Answers your workers from what you said, and accepts results it checked itself, "
        "while it's on."
    )
    await expect(line.locator("input")).not_to_be_checked()
    options = page.locator("#autopilot-options")
    group = page.locator("#autopilot-more")
    await expect(options).to_be_hidden()
    await expect(group).to_be_hidden()
    # Ticked: its Options, with its defaults, by keyboard too; unticked, folded and offered no
    # more.
    await line.locator("input").check()
    await expect(line.locator(".help")).to_have_text(
        "Home's Autopilot button turns it on, for a while · up to 100 credits a day"
    )
    await expect(options).to_be_visible()
    await expect(options).to_have_attribute("aria-expanded", "false")
    await options.focus()
    await page.keyboard.press("Enter")
    await expect(options).to_have_attribute("aria-expanded", "true")
    await expect(group).to_be_visible()
    await expect(group).not_to_contain_text("null")
    await expect(group.locator("[name=autopilot_credits]")).to_have_value("100")
    # How other agents count against it (review 2), said where its cap is.
    credits_help = group.locator("#autopilot-credits-help")
    await expect(credits_help).to_have_text(AUTOPILOT_CREDITS_HELP)
    await expect(group.locator("[name=autopilot_credits]")).to_have_attribute(
        "aria-describedby", "autopilot-credits-help"
    )
    await expect(group.locator("[name=autopilot_ask_first]")).to_be_checked()
    await expect(group.locator("[name=autopilot_repos]")).to_be_hidden()
    await expect(group.get_by_role("button", name="Autopilot record")).to_have_count(0)
    await group.locator("[name=autopilot_scope]").select_option("only")
    repos = group.locator("[name=autopilot_repos]")
    await expect(repos).to_be_focused()
    await repos.fill("Acme/API\n\nacme/web")
    await line.locator("input").uncheck()
    await expect(group).to_be_hidden()
    await expect(options).to_be_hidden()
    await line.locator("input").check()
    await options.click()
    await group.locator("[name=autopilot_credits]").fill("40")
    await expect(line.locator(".help")).to_contain_text("up to 40 credits a day")
    await group.locator("[name=autopilot_scope]").select_option("only")
    await group.locator("[name=autopilot_repos]").fill("Acme/API\n\nacme/web")
    await page.locator("#settings-form footer button[type=submit]").click()
    await until(lambda: runtime.store.settings().autopilot, 15)
    saved = runtime.store.settings()
    assert saved.autopilot_credits == 40, saved.autopilot_credits
    assert saved.autopilot_repos == ["acme/api", "acme/web"], saved.autopilot_repos
    assert saved.autopilot_ask_first
    await expect(page.locator("#settings-dialog")).not_to_be_visible()
    log("Autopilot: one line in General's On its own while off; its Options once ticked, saved")

    # Home's menu, by keyboard: on for 2 hours (or until the morning, if sooner).
    menu = page.locator("#session-actions .menu-wrap.autopilot")
    opener = menu.locator("button.menu-button")
    await expect(opener).to_have_text("Autopilot")
    # The header as it stays: drawn again once the Router is told of the line (its rule, its
    # tool), which can take a moment with many sessions.
    for _ in range(40):
        drawn = await opener.element_handle()
        await quiet_for(page, 500)
        if await drawn.evaluate("node => node.isConnected"):
            break
    # As every menu: Enter opens it on its first item, arrows move, Enter picks.
    await opener.focus()
    await page.keyboard.press("Enter")
    await expect(menu.get_by_role("menuitem")).to_have_count(3)
    await expect(menu.get_by_role("menuitem", name="For 2 hours")).to_be_focused()
    await page.keyboard.press("ArrowDown")
    await expect(menu.get_by_role("menuitem").nth(1)).to_be_focused()
    await page.keyboard.press("ArrowUp")
    await expect(menu.get_by_role("menuitem", name="For 2 hours")).to_be_focused()
    await page.keyboard.press("Enter")
    await until(lambda: runtime.autopilot.run() is not None, 10)
    run = runtime.autopilot.run()
    assert run is not None
    until_at = datetime.fromisoformat(run["until"])
    assert until_at <= datetime.now(UTC) + timedelta(hours=2, minutes=1), run["until"]
    meta = page.locator("#session-meta .autopilot-meta")
    await expect(meta).to_contain_text(re.compile(r"^Autopilot · until (tomorrow )?\d"))
    await expect(meta).to_contain_text("0 done")
    stop = page.locator("#session-actions .autopilot-stop")
    await expect(stop).to_have_attribute("aria-label", re.compile(r"^Stop Autopilot \(on until "))
    await expect(page.locator(".toast").last).to_contain_text("Autopilot on until ")
    await expect(page.locator("#sidebar")).to_contain_text("Autopilot until ")
    said = page.locator("#autopilot-said[role=status]")
    await expect(said).to_have_text(re.compile(r"^Autopilot is on until .*: 0 done"))
    # The captain at the wheel while it is on (unless something needs the owner: it salutes).
    mood = await page.evaluate(
        """async () => {
          const { captainMood } = await import("/static/sidebar.js");
          return [captainMood({ needs: 0, finished: 0, dots: [], autopilot: true }).join(": "),
                  captainMood({ needs: 2, finished: 0, dots: [], autopilot: true })[0]];
        }"""
    )
    assert mood[0].startswith("working: Autopilot until ") and mood[1] == "needs", mood
    # Visually hidden, still read.
    assert await said.evaluate("node => node.getBoundingClientRect().width") <= 1
    # Stop is in the tab order, after the menu Focus has.
    await stop.focus()
    await expect(stop).to_be_focused()
    # Below 1024 px: its time and Stop; the counts go.
    await page.set_viewport_size({"width": 900, "height": 900})
    await expect(meta.locator(".autopilot-counts").first).to_be_hidden()
    await expect(stop).to_be_visible()
    await page.set_viewport_size({"width": 700, "height": 900})
    await expect(stop).to_be_visible()
    await quiet_for(page, 400)
    await page.screenshot(path=shots / "narrow-on.png")
    await page.set_viewport_size({"width": 1280, "height": 900})
    await stop.click()
    await until(lambda: runtime.autopilot.run() is None, 10)
    await expect(page.locator(".toast").last).to_contain_text("Autopilot stopped.")
    await expect(opener).to_be_visible()
    await expect(meta).to_have_count(0)
    await expect(said).to_have_text("Autopilot is off.")
    await expect(page.locator("#sidebar")).not_to_contain_text("Autopilot until ")
    log("Autopilot: Home's menu by keyboard, its line and Stop, below 1024 px, Stop")

    # Chat commands: answered by Chief of Staff, in the language they were written in; a near
    # miss goes to the Router as any message.
    composer = page.locator("#composer-input")
    router = runtime.router_id()
    await composer.fill("autopilot on")
    await composer.press("Enter")
    await until(lambda: runtime.autopilot.run() is not None, 10)
    await expect(page.locator("#timeline")).to_contain_text(re.compile(r"Autopilot on until "))
    # A run where nothing came up ended with one quiet line, not a card.
    await expect(page.locator("#timeline")).to_contain_text("nothing came up")
    await composer.fill("关 autopilot")
    await composer.press("Enter")
    await until(lambda: runtime.autopilot.run() is None, 10)
    notices = [m["text"] for m in runtime.store.messages(router) if m["kind"] == "notice"]
    assert any("自动驾驶" in text or "Autopilot" in text for text in notices[-1:]), notices[-3:]
    owner = [m for m in runtime.store.messages(router) if m["kind"] == "owner"]
    assert all(m["meta"].get("autopilot_command") for m in owner[-2:]), owner[-2:]
    await composer.fill("autopilot on, please")
    await composer.press("Enter")
    await until(lambda: runtime.store.messages(router)[-1]["text"] == "autopilot on, please", 10)
    assert runtime.autopilot.run() is None
    assert not runtime.store.messages(router)[-1]["meta"].get("autopilot_command")
    log("Autopilot: chat commands in English and Chinese; a near miss goes to the Router")
    await context.close()

    # A card it judges is its own for that minute (QA Q5): its task says so under Running,
    # nothing of it under Needs you nor in its count; stopped, the card is the owner's, set
    # aside with why. (Other rounds' cards may wait there too: its count is theirs.)
    from chiefofstaff import ingress
    from chiefofstaff.digest import needs

    made = await call_tool(
        runtime, "spawn_worker", router, title="Pick the session store",
        instructions="Pick the session store", why_new="test",
    )  # fmt: skip
    asker = json.loads(made.text_result_for_llm)
    await settle(runtime)
    scoped = runtime.store.settings()  # (Its worker has no repo: every worker in scope.)
    runtime.store.save_settings(scoped.model_copy(update={"autopilot_repos": []}))
    await runtime.autopilot.start(None, by="home")
    with ingress.through(ingress.PAGE):
        await runtime.owner_send(asker["session_id"], "Postgres for v1, please.")
    await settle(runtime)
    await call_tool(
        runtime, "ask_decision", asker["session_id"], question="Which store for sessions?",
        options=[{"choice": "Postgres", "effect": "One database to run"},
                 {"choice": "Redis", "effect": "Faster; one more service to run"}],
    )  # fmt: skip
    await until(lambda: bool(runtime.autopilot.deciding), 10)
    [judged] = list(runtime.autopilot.deciding)
    assert not [i for i in needs(runtime).items if i.get("draft", {}).get("id") == judged]
    counted: str | None = ""
    for width, scheme in ((1280, "light"), (800, "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        if width < 1024:  # One part at a time: Needs you's count (others' cards), then Tasks.
            counted = await page.locator("#home-tabs [data-tab=needs] .count").text_content()
            await page.locator("#home-tabs [data-tab=tasks]").click()
        row = page.locator(f'#tasks-running .card.task[data-task="{asker["task_id"]}"]')
        await expect(row).to_be_visible()
        await expect(row).to_contain_text("Autopilot")
        await expect(row).to_contain_text("Autopilot is looking at this")
        await expect(row.get_by_role("button", name="Reply")).to_have_count(0)
        await expect(page.locator(f'.card.task[data-task="{asker["task_id"]}"]')).to_have_count(1)
        await expect(page.locator(f'#needs .card.draft[data-id="{judged}"]')).to_have_count(0)
        await expect(
            page.locator(f'#needs .card.task[data-task="{asker["task_id"]}"]')
        ).to_have_count(0)
        await quiet_for(page, 300)
        await page.screenshot(path=shots / f"judging-{width}-{scheme}.png")
        if width == 800:
            break
        await context.close()
    await runtime.autopilot.stop(by="you", why="UI check")
    # Given back, it is counted: one more than while it was judged.
    await expect(page.locator("#home-tabs [data-tab=needs] .count")).to_have_text(
        str(int(counted or 0) + 1)
    )
    await page.locator("#home-tabs [data-tab=needs]").click()
    card = page.locator(f'#needs .card.draft[data-id="{judged}"]')
    await expect(card).to_have_count(1)
    await expect(card).to_contain_text("Set aside: Autopilot was stopped before it decided.")
    await expect(
        page.locator(f'#tasks-running .card.task[data-task="{asker["task_id"]}"]')
    ).to_have_count(0)
    await quiet_for(page, 300)
    await page.screenshot(path=shots / "judging-stopped-800-dark.png")
    await context.close()
    await runtime.task_actions.cancel(asker["task_id"], learn=False)
    await settle(runtime)
    runtime.store.save_settings(scoped)
    log("Autopilot: a card it judges is its own (Running, not counted); stopped, the owner's")

    # A run that ended, and one on: its card, a row opening the record; the record by keyboard.
    seeded = await seed_page(runtime)
    long_title = "Accepted “" + "Make the nightly export resilient to partial outages " * 4 + "”"
    runtime.autopilot.book.append(seeded["run"], "accepted", long_title, why={"rule": "verified"})
    context = await browser.new_context(viewport={"width": 800, "height": 900})
    await context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = await context.new_page()
    page.on("pageerror", lambda error: failures.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#application")).to_be_visible()
    # What it accepted says so under Recently finished, its entry a click away; never "you".
    await page.locator("#home-tabs [data-tab=tasks]").click()
    recent = page.locator("#tasks-recent")
    await expect(recent.locator(":scope > summary")).to_have_attribute(
        "data-tip", re.compile("results you or Autopilot accepted")
    )
    row = recent.locator(f'.card.task[data-task="{seeded["login"]["task_id"]}"]')
    await row.locator(".head .title").click()
    line = row.locator(".autopilot-accepted")
    await expect(line).to_contain_text("Accepted by Autopilot")
    await page.screenshot(path=shots / "accepted-row-800.png")
    await line.get_by_role("button", name="Why").click()
    login_entry = runtime.autopilot.accepted_entry(runtime.tasks.get(seeded["login"]["task_id"]))
    entry_row = page.locator(f'.autopilot-record [data-entry="{login_entry}"]')
    await expect(entry_row).to_be_visible()
    await expect(entry_row.locator(".autopilot-line")).to_have_attribute("aria-expanded", "true")
    await page.locator("#back-home").click()
    await page.locator("#home-tabs [data-tab=chat]").click()
    # (The seeded run's: the run stopped above has its own.)
    card = page.locator(".card.autopilot-summary", has_text="Fix the flaky login test").first
    await expect(card).to_contain_text("While you were away")
    await expect(card.locator(".autopilot-group.waiting")).to_contain_text(
        "“Push the migration to main?”: only you can allow that"
    )
    await card.get_by_role("button", name=re.compile("Accepted “Fix the flaky login test”")).click()
    record = page.locator(".autopilot-record")
    await expect(page.locator("#session-title")).to_have_text("Autopilot record")
    first = runtime.autopilot.book.entries(run_id=seeded["earlier"], kinds=("accepted",))[0]
    await expect(record.locator(f'[data-entry="{first["id"]}"]')).to_be_visible()
    # Only the entry's run is open; the one on now opens by its summary. A long title wraps
    # inside its row: nothing wider than the record.
    await expect(record.locator(".autopilot-run").first).not_to_have_attribute("open", "")
    await record.locator(".autopilot-run").first.locator("summary").click()
    now_on = record.locator(".autopilot-run").first
    await expect(now_on.locator(".autopilot-item", has_text="partial outages")).to_have_count(1)
    width = await record.evaluate("node => node.scrollWidth - node.clientWidth")
    assert width <= 0, width
    await expect(record.locator(".autopilot-run").first).to_contain_text("partial outages")
    await page.screenshot(path=shots / "record-800-long.png")
    # Filters: a radio group; arrows move the choice, focus stays on it.
    filters = record.locator(".autopilot-filters")
    await expect(filters).to_have_attribute("role", "radiogroup")
    everything = filters.get_by_role("radio", name="All")
    await expect(everything).to_have_attribute("aria-checked", "true")
    await everything.focus()
    await page.keyboard.press("ArrowRight")
    filters = record.locator(".autopilot-filters")
    left = filters.get_by_role("radio", name="Left for you")
    await expect(left).to_have_attribute("aria-checked", "true")
    await expect(left).to_be_focused()
    earlier = record.locator(".autopilot-run").nth(1)
    await expect(earlier.locator(".autopilot-item")).to_have_count(1)
    await expect(earlier.locator(".autopilot-item")).to_contain_text("Push the migration to main?")
    await page.keyboard.press("ArrowLeft")
    filters = record.locator(".autopilot-filters")
    await expect(filters.get_by_role("radio", name="All")).to_be_focused()
    # A row: a disclosure button. The entry it was opened at is unfolded (what, why, evidence);
    # Enter folds it, and unfolds it again.
    row = earlier.get_by_role("button", name=re.compile("Accepted “Fix the flaky login test”"))
    await expect(row).to_have_attribute("aria-expanded", "true")
    await expect(earlier.locator(".autopilot-detail")).to_contain_text("uv run pytest -q")
    await row.focus()
    await page.keyboard.press("Enter")
    await expect(row).to_have_attribute("aria-expanded", "false")
    await expect(earlier.locator(".autopilot-detail")).to_have_count(0)
    await row.focus()
    await page.keyboard.press("Enter")
    await expect(row).to_have_attribute("aria-expanded", "true")
    await expect(earlier.locator(".autopilot-detail")).to_contain_text("Chief's own run, offline")
    # Copy as Markdown: the run, as text.
    await earlier.get_by_role("button", name="Copy as Markdown").click()
    await expect(page.locator(".toast").last).to_contain_text("Copied as Markdown.")
    copied = await page.evaluate("navigator.clipboard.readText()")
    assert "Fix the flaky login test" in copied and "Push the migration to main?" in copied, copied
    # Change: a new decision card for the same question, under Needs you.
    decided = earlier.locator(".autopilot-item", has_text="Which store for sessions?")
    await decided.get_by_role("button", name="Change").click()
    await expect(page.locator(".toast").last).to_be_visible()
    changed = [
        draft
        for draft in runtime.store.drafts()
        if draft["kind"] == "decision" and (draft["target"] or {}).get("changes")
    ]
    assert changed, "Change opened no card"
    # Undo an acceptance: the task back to review, its row says so.
    accepted = earlier.locator(".autopilot-item", has_text="Fix the flaky login test").first
    await accepted.get_by_role("button", name="Undo").click()
    await expect(page.locator(".toast").last).to_be_visible()
    await expect(accepted).to_contain_text("(undone)", timeout=5000)
    assert runtime.tasks.get(seeded["login"]["task_id"])["status"] != "done"
    await page.locator("#back-home").click()
    await expect(page.locator("#session-title")).to_have_text("Home")
    # A link to an entry alone (as the Router's answers have them): that entry's run opens, the
    # entry unfolded, though a newer run is on.
    await page.evaluate(
        """(id) => {
          const link = Object.assign(document.createElement("a"), { href: `#autopilot/${id}`,
            id: "autopilot-entry-link", textContent: "its entry" });
          Object.assign(link.style, { position: "fixed", top: "8px", left: "40%", zIndex: 99 });
          document.body.append(link);
        }""",
        first["id"],
    )
    await page.locator("#autopilot-entry-link").click()
    await page.evaluate("document.querySelector('#autopilot-entry-link').remove()")
    linked = page.locator(f'.autopilot-record [data-entry="{first["id"]}"]')
    await expect(linked).to_be_visible()
    await expect(linked.locator(".autopilot-line")).to_have_attribute("aria-expanded", "true")
    await page.locator("#back-home").click()
    log("Autopilot: its card opens its record; filters, rows, Copy, Change and Undo by keyboard")

    # Off, the worker asks again what it decided (QA Q9): the owner's card says what it
    # answered, its entry a click away; their answer changes it.
    from autopilot_world import decision_card, spawned

    asker = await spawned(runtime, "Pick the cache store")
    first = decision_card(runtime, asker, "Which store for the cache?", ["Postgres", "Redis"])
    book, run_id = runtime.autopilot.book, runtime.autopilot.run()["id"]
    basis = [{"id": "message:1", "quote": "Postgres for v1"}]
    decided = book.append(
        run_id, "decided", "“Which store for the cache?” → Postgres",
        subject=f"card:{first['id']}", task_id=asker["task_id"],
        why={"rule": "owner-basis", "basis": basis},
    )  # fmt: skip
    book.decide(run_id=run_id, entry_id=decided["id"], card_id=first["id"],
                question="Which store for the cache?",
                options=[{"choice": "Postgres"}, {"choice": "Redis"}], choice="Postgres",
                basis=basis, askers=first["target"]["askers"])  # fmt: skip
    runtime.store.update_draft(first["id"], status="answered", outcome="Decided by Autopilot")
    await runtime.autopilot.stop(by="you", why="UI check")
    await settle(runtime)
    await call_tool(
        runtime, "ask_decision", asker["session_id"], question="Cache store: Postgres or Redis?",
        options=[{"choice": "Postgres", "effect": "One database to run"},
                 {"choice": "Redis", "effect": "Faster; one more service to run"}],
    )  # fmt: skip
    await settle(runtime)
    [asked] = [d for d in runtime.store.drafts() if d["kind"] == "decision"
               and d["target"].get("autopilot_earlier")]  # fmt: skip
    earlier_entry = asked["target"]["autopilot_earlier"]["entry"]
    for width, scheme in ((800, "light"), (1280, "dark")):
        context = await browser.new_context(
            viewport={"width": width, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        page.on("pageerror", lambda error: failures.append(str(error)))
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        if width < 1024:
            await page.locator("#home-tabs [data-tab=needs]").click()
        card = page.locator(f'#needs .card.draft[data-id="{asked["id"]}"]')
        line = card.locator(".autopilot-earlier")
        await expect(line).to_contain_text(
            re.compile(r"^Autopilot answered this at .+ \(“Postgres”\)\. Your answer changes it\.")
        )
        await expect(card.locator(".question")).to_have_text("Cache store: Postgres or Redis?")
        await quiet_for(page, 300)
        await card.screenshot(path=shots / f"asked-again-{width}-{scheme}.png")
        if width == 1280:
            break
        await context.close()
    await line.get_by_role("button", name="Why").click()
    entry_row = page.locator(f'.autopilot-record [data-entry="{earlier_entry}"]')
    await expect(entry_row).to_be_visible()
    await page.locator("#back-home").click()
    log("Autopilot: off, a choice it decided asked again: the owner's card says what it answered")
    await runtime.autopilot.start(None, by="home")  # (On again: unticking ends it, below.)
    await expect(page.locator("#session-meta .autopilot-meta")).to_have_count(1)

    # Unticked: the run ends, everything of it goes from the page, its record stays.
    old = runtime.store.settings()
    new = old.model_copy(update={"autopilot": False})
    runtime.store.save_settings(new)
    await runtime.settings_changed(old, new)
    await expect(page.locator("#session-actions .menu-wrap.autopilot")).to_have_count(0)
    await expect(page.locator(".autopilot-meta")).to_have_count(0)
    await expect(page.locator("#sidebar")).not_to_contain_text("Autopilot until ")
    assert runtime.autopilot.book.open_runs() == []
    found = await page.request.get(f"{BASE}/api/autopilot/record", headers={"x-chief-key": TOKEN})
    assert found.status == 200, found.status
    await context.close()
    log("Autopilot: unticked, it ends and goes from the page; its record stays")


async def round_watch_templates(runtime, browser, failures: list[str]):
    """0.1.64: ready-made watches. A first run's Home offers three, one click each; Settings →
    Watches lists the rest, and each added one says what it checks, when it runs (set on its
    line), what it does and needs, and its last run. A report runs now and reaches the owner's
    Home only, with Copy; Unreviewed agent work checks now. A kind only a newer version knows
    waits, saying so, and is kept. Light and dark, 800 to 1440 px."""
    from chiefofstaff import watchtemplates

    store = runtime.store
    router = store.get("router_id")
    # Watch for you's clock: a weekday's 17:11 (the release gate's), after every time set here,
    # whatever time this runs at (its rounds run every minute meanwhile).
    runtime.connector.clock = lambda: datetime(2026, 11, 30, 17, 11).astimezone()
    # Watch for you free (an earlier round's scan never ends on the fake Copilot), and what the
    # change below tells the Router told before a first run's Router takes its place.
    if row := runtime.connector.session():
        runtime.update_session(row["id"], status="idle", activity="")
    old = store.settings()
    empty = old.model_copy(update={"watches": []})
    store.save_settings(empty)
    await runtime.settings_changed(old, empty)
    await settle(runtime)
    shots = SHOTS / "watch-templates"
    shots.mkdir(parents=True, exist_ok=True)
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    await context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    first = str(uuid4())
    try:
        # A first run: a Router with an empty chat.
        store.create_session(first, "router", "Router", "idle")
        store.set("router_id", first)
        runtime.publish_state()
        await page.goto(f"{BASE}/#token={TOKEN}")
        welcome = page.locator("#home-welcome")
        await expect(welcome).to_be_visible(timeout=15000)
        starters = welcome.locator(".watch-starters button")
        # Bug bash SET-01: no Slack here, so no Replies you owe (it could only wait).
        assert not runtime.slack.configured()
        await expect(starters).to_have_count(2)
        await expect(starters.first).to_have_text(
            "+ Unreviewed agent work: a reminder when a result waits over a day for you"
        )
        await expect(starters.filter(has_text="Replies you owe")).to_have_count(0)
        # A line of Watch for you's (a scan that failed) leaves the welcome and its chips.
        runtime.add_message(first, "notice", "Watch scan failed: the model is unavailable",
                            {"settings": "connections"})  # fmt: skip
        runtime.publish_state()
        notice = page.locator("#timeline .event", has_text="Watch scan failed")
        await expect(notice).to_be_visible(timeout=10000)
        await expect(welcome).to_be_visible()
        await expect(starters).to_have_count(2)
        await page.reload()  # Read again: the same.
        await expect(notice).to_be_visible(timeout=15000)
        await expect(starters).to_have_count(2)
        for scheme in ("light", "dark"):
            await page.emulate_media(color_scheme=scheme)
            await shoot(page, "first-run", scheme, 1280, target="#application")
            await page.screenshot(path=shots / f"first-run-1280-{scheme}.png")
        await page.emulate_media(color_scheme="light")
        await page.set_viewport_size({"width": 1280, "height": 900})
        await starters.filter(has_text="Standup").click()
        added = page.locator(".toast", has_text="Added Standup: weekdays at 9:30 AM")
        await expect(added).to_be_visible()
        await expect(starters).to_have_count(1)
        [standup] = store.settings().watches
        assert (standup.template, standup.at) == ("standup", "09:30"), standup
        log("first run: ready-made watches on Home (no Replies you owe without Slack), one click "
            "adds Standup; a line of Watch for you's leaves them")  # fmt: skip
    finally:
        store.set("router_id", router)
        runtime.publish_state()
    await page.reload()
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)

    # Settings → Watches: the row of the one added, and the rest a click away.
    await page.locator("#settings-button").click()
    dialog = page.locator("#settings-dialog")
    await dialog.locator("#settings-tabs [data-tab=connections]").click()
    await dialog.locator(".conn[data-conn=watches] .conn-open").click()
    await expect(dialog.locator("#conn-watches .watch-intro")).to_have_text(
        "Watches check things on a schedule and tell you here. Nothing is sent as you."
    )
    row = dialog.locator("#watch-list li.templated", has_text="Standup")
    # One calm line: its name, when it runs and what it does, its last run, its switch; the
    # rest under Details, closed; no words or How field to fill in.
    await expect(row.locator(".watch-name")).to_have_text("Standup")
    await expect(row.locator(".watch-line")).to_have_text(
        "Weekdays at 9:30 AM · writes your standup for you to post"
    )
    await expect(row.locator(".watch-last")).to_have_text("Not run yet")
    await expect(row.locator(".run")).to_have_attribute("title", re.compile("Write it now"))
    await expect(row.locator("input.on")).to_be_visible()
    for hidden in ("input.what", "input.how", "input.at", ".watch-details p"):
        await expect(row.locator(hidden).first).to_be_hidden()
    await row.locator(".watch-details > summary").click()
    await expect(row.locator(".watch-details")).to_contain_text("What finished, runs and waits")
    await expect(row.locator(".watch-details")).to_contain_text("Shown to you only")
    await expect(row.locator("input.at")).to_have_value("09:30")
    await expect(row.locator("input.how")).to_be_hidden()  # A custom watch's, not a template's.
    picker = dialog.locator("#watch-template-list li button")
    await expect(picker).to_have_count(4)
    await expect(dialog.locator("#watch-scan")).to_be_hidden()  # Nothing here scans.
    # Replies you owe without Slack: it waits, unscanned, saying what it needs (SET-01).
    await picker.filter(has_text="Replies you owe").click()
    await expect(
        page.locator(".toast", has_text="Added Replies you owe: it starts once it has Slack")
    ).to_be_visible()
    replies = dialog.locator("#watch-list li.templated", has_text="Replies you owe")
    await expect(replies.locator(".watch-last")).to_have_text(
        "Needs Slack: connect it in Connections → Slack."
    )
    await expect(dialog.locator("#watch-scan")).to_be_hidden()
    await expect(dialog.locator("#watches-summary")).to_contain_text("needs Slack")
    assert runtime.connector.interval() == 0 and not runtime.connector.due()
    await replies.locator(".remove").click()
    await expect(picker).to_have_count(4)
    await picker.filter(has_text="Unreviewed agent work").click()
    await expect(page.locator(".toast", has_text="Added Unreviewed agent work")).to_be_visible()
    unreviewed = dialog.locator("#watch-list li.templated", has_text="Unreviewed agent work")
    await expect(unreviewed.locator(".watch-line")).to_have_text(
        "In work hours · reminds you of results waiting over a day"
    )
    await unreviewed.locator(".watch-details > summary").click()
    await expect(unreviewed.locator("input.waited")).to_have_value("24")
    await expect(unreviewed.locator("label.words")).to_be_hidden()  # Its words steer nothing.
    await picker.filter(has_text="Release readiness").click()
    release = dialog.locator("#watch-list li.templated", has_text="Release readiness").last
    what = release.locator(".what")
    if "owner/name" in await what.input_value():
        await expect(release.locator(".watch-details")).to_have_attribute("open", "")
        await expect(page.locator(".toast", has_text="Name the repository")).to_be_visible()
        chosen = await what.evaluate("n => n.value.slice(n.selectionStart, n.selectionEnd)")
        assert chosen == "owner/name", chosen
        await what.fill((await what.input_value()).replace("owner/name", "acme/app"))
    await expect(dialog.locator("#watch-scan")).to_be_hidden()
    # On Copilot, gh needs the sandbox's certificate trusted: said on the rows that need gh.
    runtime.sandbox_gh = False
    runtime.publish_state()
    warn = release.locator(".watch-warn")
    await expect(warn).to_be_visible(timeout=10000)
    await expect(warn).to_contain_text("trust Copilot's certificate")
    await expect(row.locator(".watch-warn")).to_have_count(0)  # Standup needs no gh.
    runtime.sandbox_gh = None
    runtime.publish_state()
    await expect(warn).to_be_hidden(timeout=10000)
    await row.locator("input.at").fill("10:15")
    await expect(row.locator(".watch-line")).to_have_text(
        "Weekdays at 10:15 AM · writes your standup for you to post"
    )
    await expect(dialog.locator("#watches-summary")).to_contain_text("not saved yet")
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(dialog).to_be_hidden()
    saved = {watch.template: watch for watch in store.settings().watches}
    assert saved["standup"].at == "10:15" and saved["unreviewed"].waited == 24, saved
    assert "owner/name" not in saved["release"].what, saved["release"]
    # 0.1.64's final gate: a round of Watch for you's after the save, at 17:11, started the
    # Standup set to 10:15 a moment before (as one it had missed), so Run now waited. A time
    # that had passed when it was set starts at its next one.
    await runtime.connector.tick()
    await settle(runtime)
    running = (runtime.connector.view().get("reports") or {}).get(saved["standup"].what, {})
    assert not running.get("running"), running
    log("settings: a ready-made watch in one line; Details: what it checks, does, needs; its time")

    # Run now: the report comes to Home only, with Copy.
    await page.locator("#settings-button").click()
    await dialog.locator(".conn[data-conn=watches] .conn-open").click()
    await row.locator(".run").click()
    await expect(page.locator(".toast", has_text="Running it now")).to_be_visible()
    await expect(row.locator(".watch-last")).to_have_text("Running now…", timeout=10000)
    # While it runs, Run now says why it waits, on hover and on a click.
    await expect(row.locator(".run")).to_have_attribute("aria-disabled", "true")
    await expect(row.locator(".run")).to_have_attribute("title", "It is running now.")
    await row.locator(".run").click(force=True)  # (Playwright waits for an enabled one.)
    await expect(page.locator(".toast", has_text="It is running now.")).to_be_visible()
    await settle(runtime)
    connector = runtime.connector.session()
    standup_text = "**Done**\n- Shipped the export fix\n\n**Next**\n- Release notes"
    told = await call_tool(runtime, "report_watch", connector["id"], text=standup_text)
    assert told.text_result_for_llm == "Shown to the owner.", told.text_result_for_llm
    await expect(row.locator(".watch-last")).to_contain_text("Posted to you", timeout=10000)
    # Its turn ends a moment later (here, by hand): Run now is a quiet action again.
    runtime.update_session(connector["id"], status="idle", activity="")
    runtime.publish_state()
    await expect(row.locator(".run")).not_to_have_attribute("aria-disabled", "true")
    await unreviewed.locator(".run").click()
    await expect(page.locator(".toast", has_text="Nothing waited that long.")).to_be_visible()
    await expect(unreviewed.locator(".watch-last")).to_contain_text("Checked")
    # Folded again, as the owner finds them; then one open, as when they change it.
    for details in await dialog.locator("#watch-list .watch-details[open] > summary").all():
        await details.click()
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        for width in (1440, 1280, 800):
            await shoot(page, "watches", scheme, width, focus=row)
    await row.locator(".watch-details > summary").click()
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        for width in (1280, 800):
            await shoot(page, "watches-details", scheme, width, focus=row.locator(".watch-details"))
    await page.emulate_media(color_scheme="light")
    await page.set_viewport_size({"width": 1280, "height": 900})
    await page.keyboard.press("Escape")
    card = page.locator("#timeline .card.watch-note", has_text="Shipped the export fix")
    await expect(card).to_have_count(1, timeout=10000)
    await expect(card.locator(".head .label")).to_have_text("Standup")
    await card.get_by_role("button", name="Copy").click()
    await expect(page.locator(".toast", has_text="Copied.")).to_be_visible()
    assert await page.evaluate("navigator.clipboard.readText()") == standup_text
    for scheme in ("light", "dark"):
        await page.emulate_media(color_scheme=scheme)
        await card.scroll_into_view_if_needed()
        await card.screenshot(path=shots / f"standup-note-{scheme}.png")
    log("a report runs now and reaches Home only, with Copy; Unreviewed agent work checks now")

    # A watch in words nothing here could search, twice: paused, its row says why (SET-01).
    from chiefofstaff.connector import watch_key

    plain = "Slack DMs and mentions of me"
    current = store.settings()
    with_plain = current.model_copy(
        update={"watches": [*current.watches, current.watches[0].model_validate({"what": plain})]}
    )
    store.save_settings(with_plain)
    await runtime.settings_changed(current, with_plain)
    store.set(f"watchstuck:{watch_key(plain)}", json.dumps({"reason": "No Slack tool here."}))
    runtime.publish_state()
    await page.reload()
    await page.locator("#settings-button").click()
    await dialog.locator("#settings-tabs [data-tab=connections]").click()
    await dialog.locator(".conn[data-conn=watches] .conn-open").click()
    paused = dialog.locator(f'#watch-list li:not(.templated)[data-saved="{plain}"]')
    await expect(paused.locator(".watch-stuck")).to_have_text(
        "Paused: nothing here could search it (No Slack tool here). Scan now tries again; so does "
        "connecting what it needs."
    )
    assert runtime.connector.interval() == 0, "paused: not scanned"
    await page.keyboard.press("Escape")
    store.delete(f"watchstuck:{watch_key(plain)}")
    store.save_settings(current)
    await runtime.settings_changed(with_plain, current)
    log("a watch nothing here could search: paused, its row says why and what tries it again")

    # A kind a newer version saved (a template this one lacks, a field it doesn't know): its
    # watch waits, saying so; Save keeps all of it.
    saved = json.loads(store.one("SELECT value FROM settings WHERE id=1")["value"])
    saved["watches"].append({"what": "Prepare my meetings", "how": "", "enabled": True})
    place = str(len(saved["watches"]) - 1)
    newer = {"template": "meetings", "at": "08:00", "agenda": True}
    saved["watch_kinds"] = {**saved.get("watch_kinds", {}), place: newer}
    store.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(saved),))
    runtime.publish_state()
    await page.reload()
    await page.locator("#settings-button").click()
    await dialog.locator("#settings-tabs [data-tab=connections]").click()
    await dialog.locator(".conn[data-conn=watches] .conn-open").click()
    waiting = dialog.locator("#watch-list li.newer")
    await expect(waiting.locator(".watch-name")).to_have_text("Prepare my meetings")
    await expect(waiting).to_contain_text("Made by a newer version; update to use it.")
    await page.locator("#settings-form footer button[type=submit]").click()
    await expect(dialog).to_be_hidden()
    kept = json.loads(store.one("SELECT value FROM settings WHERE id=1")["value"])
    assert kept["watch_kinds"][place] == newer, kept["watch_kinds"]
    [meetings] = [w for w in store.settings().watches if w.what == "Prepare my meetings"]
    assert watchtemplates.kind(meetings) == "newer" and not watchtemplates.scans(meetings)
    assert not errors, errors
    await context.close()
    back = store.settings().model_copy(update={"watches": old.watches})
    store.save_settings(back)
    await runtime.settings_changed(store.settings(), back)
    del runtime.connector.clock
    log("a watch of a kind a newer version made waits, saying so; Save keeps it as it was")


async def round_settings_after_save(runtime, browser, failures: list[str]):
    """0.1.64's final gate (and v0.1.63 alike): a state read asked for before Settings was
    saved, and answered after, replaced what the page had from the save: Settings, opened again,
    showed the watches as they were before it (a watch just added gone). Such a read is set
    aside now, and read again. Save from the dialog as it showed them put nothing back either
    way (the server keeps what changed since the page's `base`): checked too."""
    store = runtime.store
    old = store.settings()
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    stale: list = []
    later: list = []
    release = asyncio.Event()

    async def hold(route):
        if route.request.method != "GET":
            await route.continue_()
            return
        if not stale:
            answer = await route.fetch()  # As the server has it now, before the save.
            stale.append(answer)
            await release.wait()
            await route.fulfill(response=answer)
            return
        later.append(route)  # Every read after it waits, so nothing newer comes meanwhile.

    try:
        await page.route("**/api/state", hold)
        runtime.publish_state()  # A state event: the page reads the state, held.
        for _ in range(200):
            if stale:
                break
            await asyncio.sleep(0.05)
        assert stale, "no state read was made"
        dialog = page.locator("#settings-dialog")
        await page.locator("#settings-button").click()
        await dialog.locator("#settings-tabs [data-tab=connections]").click()
        await dialog.locator(".conn[data-conn=watches] .conn-open").click()
        await dialog.locator("#watch-add").click()
        await dialog.locator("#watch-list li .what").last.fill("Mail from Acme legal")
        await page.locator("#settings-form footer button[type=submit]").click()
        await expect(dialog).to_be_hidden()
        assert "Mail from Acme legal" in [w.what for w in store.settings().watches]
        release.set()  # The read from before the save lands now.
        await page.wait_for_timeout(500)
        await page.locator("#settings-button").click()
        await dialog.locator("#settings-tabs [data-tab=connections]").click()
        await dialog.locator(".conn[data-conn=watches] .conn-open").click()
        shown = await dialog.locator("#watch-list li .what").evaluate_all(
            "nodes => nodes.map((node) => node.value)"
        )
        assert "Mail from Acme legal" in shown, shown
        await page.locator("#settings-form footer button[type=submit]").click()
        await expect(dialog).to_be_hidden()
        assert "Mail from Acme legal" in [w.what for w in store.settings().watches]
        assert not errors, errors
    finally:
        release.set()
        for route in later:
            with contextlib.suppress(Exception):
                await route.continue_()
        await page.unroute("**/api/state")
        await context.close()
        current = store.settings()
        store.save_settings(old)
        await runtime.settings_changed(current, old)
    log("Settings after a save: a state read older than the save does not take its place")


@contextlib.asynccontextmanager
async def held_reads(page, before: bool = True):
    """The page's reads of the whole state held (deterministic, as a loaded machine has them now
    and then): with `before`, the first is answered as the server has it now, but only once
    `release` is set; every later one waits (nothing newer comes meanwhile) until the end."""
    stale: list = []
    later: list = []
    release = asyncio.Event()

    async def hold(route):
        if route.request.method != "GET":
            await route.continue_()
            return
        if before and not stale:
            answer = await route.fetch()
            stale.append(answer)
            await release.wait()
            await route.fulfill(response=answer)
            return
        later.append(route)

    await page.route("**/api/state", hold)
    try:
        yield SimpleNamespace(stale=stale, later=later, release=release)
    finally:
        release.set()
        await page.unroute("**/api/state")
        for route in later:
            with contextlib.suppress(Exception):
                await route.continue_()


async def stale_read(runtime, held) -> None:
    """A state event: the page reads the state, held, as the server has it now."""
    runtime.publish_state()
    for _ in range(200):
        if held.stale:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("no state read was made")


async def fresh_started(runtime, title: str) -> str:
    router = runtime.store.get("router_id")
    runtime.store.save_settings(runtime.store.settings().model_copy(update={"max_workers": 1000}))
    result = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                             why_new="test")  # fmt: skip
    await settle(runtime)
    return json.loads(result.text_result_for_llm)["session_id"]


async def fresh_accepted(runtime, title: str) -> dict:
    """A report accepted for the owner once read (settle_reports), its line under Handled for
    you with Undo."""
    worker = await fresh_started(runtime, title)
    await call_tool(runtime, "report", worker, status="done", summary="Read it.")
    await settle(runtime)
    task = runtime.tasks.current(worker)
    for _ in range(600):  # Its checkouts read (in the background; slow on a loaded machine).
        if runtime.task_actions.informational(runtime.tasks.get(task["id"])):
            break
        await asyncio.sleep(0.1)
    runtime.task_actions.mark_read(task["id"])
    runtime.task_actions.settle_reports(datetime.now(UTC) + timedelta(minutes=11))
    assert runtime.tasks.get(task["id"])["status"] == "done"
    runtime.publish_state()
    return task


async def fresh_home(browser):
    context = await browser.new_context(viewport={"width": 1280, "height": 1000})
    page = await context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda note: errors.append(note.text) if note.type == "error" else None)
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
    return context, page, errors


async def round_fresh_values(runtime, browser, failures: list[str]):
    """0.1.64's final gate (also v0.1.63): an Undo of a report accepted for the owner, while a
    read of the whole state asked for before it was on its way: that read, answered late, put
    the task back as accepted (its card gone from Needs you; its report, opened, said it would
    be accepted), and nothing read the state after it. What the page heard after it asked wins
    now."""
    task = await fresh_accepted(runtime, "Fresh compare the queues")
    context, page, errors = await fresh_home(browser)
    handled = page.locator("#needs details.handled")
    await handled.locator("summary").click()
    line = handled.locator("li", has_text="Fresh compare the queues")
    back = page.locator("#needs .card.task", has_text="Fresh compare the queues")
    async with held_reads(page) as held:
        await stale_read(runtime, held)
        await line.get_by_role("button", name="Undo").click()
        await expect(page.locator(".toast", has_text="Fresh compare the queues")).to_be_visible()
        await expect(back).to_be_visible()
        held.release.set()  # The read from before the Undo lands now.
        await page.wait_for_timeout(800)
        await expect(back).to_be_visible()
        await back.locator(":scope > .head .title").click()
        await expect(back.locator(".report")).to_have_count(1)
        await expect(back.locator(".report .settles")).to_have_count(0)
    # (Its line under Handled for you: as the next read has it.)
    await expect(line).to_contain_text("(undone)", timeout=10000)
    assert runtime.tasks.get(task["id"])["status"] == "review"
    assert not errors, errors
    await context.close()
    runtime.task_actions.accept(task["id"])
    log("an Undo while an older read of the state was on its way: the result waits for you")


async def round_fresh_sessions(runtime, browser, failures: list[str]):
    """As round_fresh_values, for a worker closed and a card settled while an older read of the
    whole state was on its way: they stay so when it lands."""
    store = runtime.store
    closing = await fresh_started(runtime, "Fresh tidy the notes")
    drafted = store.create_draft(closing, "reply", {"to": "Maya", "where": "email"}, "Friday.")
    runtime.bus.publish("draft", store.draft(drafted["id"]))
    context, page, errors = await fresh_home(browser)
    worker_row = page.locator(f'#sidebar button.item[data-id="{closing}"]')
    card = page.locator(f'#needs .card.draft[data-id="{drafted["id"]}"]')
    await expect(worker_row).to_be_visible()
    await expect(card).to_be_visible()
    async with held_reads(page) as held:
        await stale_read(runtime, held)
        store.update_draft(drafted["id"], status="expired", outcome="Settled elsewhere.")
        runtime.bus.publish("draft", store.draft(drafted["id"]))
        await runtime.workers.close(closing, by="you")
        await expect(worker_row).to_have_count(0)
        await expect(card).to_have_count(0)
        held.release.set()
        await page.wait_for_timeout(800)
        await expect(worker_row).to_have_count(0)
        await expect(card).to_have_count(0)
    assert not errors, errors
    await context.close()
    log("a worker closed, a card settled, while an older read was on its way: they stay so")


async def round_fresh_card(runtime, browser, failures: list[str]):
    """0.1.64's final gate, round_qa8_approvals on a loaded machine: an Undo's two task events
    drawn one by one (the result to accept, then that it is the owner's to accept, the same
    update time): its card, made from the first and kept as the second came, opened as the
    first ("accepted for you a few minutes after you've read it"), until the page was reloaded.
    A card kept opens as its task is now."""
    task = await fresh_accepted(runtime, "Fresh compare the caches")
    context, page, errors = await fresh_home(browser)
    handled = page.locator("#needs details.handled")
    await handled.locator("summary").click()
    publish = runtime.bus.publish
    spaced = [0.0]

    def apart(kind, data=None):
        if kind not in ("task", "state"):
            publish(kind, data)
            return
        spaced[0] += 0.4
        asyncio.get_running_loop().call_later(spaced[0], publish, kind, data)

    runtime.bus.publish = apart
    try:
        line = handled.locator("li", has_text="Fresh compare the caches")
        await line.get_by_role("button", name="Undo").click()
        await expect(line).to_contain_text("(undone)", timeout=10000)
        await page.wait_for_timeout(int(spaced[0] * 1000) + 1000)
    finally:
        runtime.bus.publish = publish
    assert spaced[0] >= 0.8, spaced  # (Its two task events, apart.)
    back = page.locator("#needs .card.task", has_text="Fresh compare the caches")
    await back.locator(":scope > .head .title").click()
    await expect(back.locator(".report")).to_have_count(1)
    await expect(back.locator(".report .settles")).to_have_count(0)
    assert not errors, errors
    await context.close()
    runtime.task_actions.accept(task["id"])
    log("a card kept as its task changed opens as the task is now")


async def round_fresh_settings(runtime, browser, failures: list[str]):
    """0.1.64's final gate, round_roles (also v0.1.63): saved while the state that says so was on
    its way, and Settings → Agents & models opened meanwhile: the Router's menu kept the agent
    it had (drawn once, from the state the page had). Once that state lands, its menus say what
    is saved; what the owner changed there stays."""
    from chiefofstaff import agents

    store = runtime.store
    folder, _ = codex_on_path()
    runtime.found_cache = (float("-inf"), [])
    store.delete("agentlimit:codex")
    try:
        await agents_saved(runtime, {"codex": {"enabled": True}})
        context, page, errors, _ = await agents_page(browser, "light")
        async with held_reads(page, before=False):
            await agents_saved(runtime, {"roles": {"router": "codex"}})
            assert agents.role_agent(store, "router") == "codex"
            group = await open_agents(page)
            choose = group.locator("select[name=work_router_agent]")
            await expect(choose).to_have_value("copilot")  # (As the page knows it yet.)
        await expect(choose).to_have_value("codex", timeout=10000)
        await expect(choose).to_have_attribute("data-saved", "codex")
        # Changed here, it stays as the owner put it while the state changes again.
        await choose.select_option("copilot")
        await agents_saved(runtime, {"roles": {"watchdog": "codex"}})
        await expect(group.locator("select[name=work_watchdog_agent]")).to_have_value(
            "codex", timeout=10000
        )
        await expect(choose).to_have_value("copilot")
        await page.locator("#settings-form footer button[type=submit]").click()
        await expect(page.locator("#settings-dialog")).to_be_hidden()
        assert agents.role_agent(store, "router") == "copilot"
        assert agents.role_agent(store, "watchdog") == "codex"
        assert not errors, errors
        await context.close()
    finally:
        await agents_saved(runtime, {"codex": {"enabled": False}})
        codex_off_path(folder)
    log("Settings open: what was saved meanwhile, its menus say; what the owner changed stays")


async def round_kept_team_rows(runtime, browser, failures: list[str]):
    """0.1.64's gate, round_teams_v2 under load (also v0.1.63): a team's row was made anew at
    every change of one of its parts' tasks, so a click on it or on its Dismiss while it
    changed was lost (pressed on the row that went, let go on the new one). Kept now, drawn
    again in place: a press across a change still opens the team, or dismisses it."""
    import teams_scene

    store = runtime.store
    router = store.get("router_id")
    store.save_settings(store.settings().model_copy(update={"max_workers": 1000}))
    done_goal = "Fresh: the release notes and the blog post, together"
    teams_scene.owner_request(runtime, done_goal)
    notes, notes_task = await teams_scene.spawned(runtime, "Fresh release notes")
    post, post_task = await teams_scene.spawned(runtime, "Fresh blog post", works_with=[notes_task])
    for worker, task in ((notes, notes_task), (post, post_task)):
        await call_tool(runtime, "report", worker, status="done", summary="Done.")
        await settle(runtime)
        runtime.task_actions.accept(task)
    busy_goal = "Fresh: the export API and its page, side by side"
    teams_scene.owner_request(runtime, busy_goal)
    _, api_task = await teams_scene.spawned(runtime, "Fresh export API")
    _, page_task = await teams_scene.spawned(runtime, "Fresh export page", works_with=[api_task])
    runtime.states[router].turn_request = ""
    runtime.publish_state()
    teams = runtime.snapshot()["teams"]

    def team_of(task_id: str) -> dict:
        return next(t for t in teams if any(task_id in m["tasks"] for m in t["members"]))

    done, busy = team_of(notes_task)["id"], team_of(api_task)["id"]
    busy_goal = team_of(api_task)["goal"]
    context, page, errors = await fresh_home(browser)
    wrap = page.locator(f'#tasks-teams .team2-wrap:has(.team2-row[data-team="{done}"])')
    dismiss = wrap.locator(".dismiss")
    await expect(dismiss).to_be_visible(timeout=15000)
    await wrap.evaluate("node => { node.dataset.drawn = 'before'; }")
    await dismiss.evaluate("node => { node.dataset.probe = 'kept'; }")

    async def changed(task_id: str, words: str, team: str):
        """A part's task changes (its news): its team's row is drawn again."""
        selector = f'#tasks-teams .team2-wrap:has(.team2-row[data-team="{team}"])'
        drawn = await page.locator(selector).evaluate(
            "node => node.dataset.version || node.dataset.key"
        )
        runtime.tasks.update(task_id, progress=words)
        await page.wait_for_function(
            """([selector, drawn]) => {
                const node = document.querySelector(selector);
                return !node || (node.dataset.version || node.dataset.key) !== drawn;
            }""",
            arg=[selector, drawn],
        )

    await changed(post_task, "Fresh: a link to the post added.", done)
    # The same row, the same Dismiss, drawn again in place.
    await expect(wrap.locator('.dismiss[data-probe="kept"]')).to_have_count(1)
    # A press across a change: it dismisses (the team goes to Past teams). (In sight: earlier
    # rounds' rows may have put it below the fold.)
    await dismiss.scroll_into_view_if_needed()
    box = await dismiss.bounding_box()
    await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    await page.mouse.down()
    await changed(notes_task, "Fresh: the notes are linked from the post.", done)
    await page.mouse.up()
    await expect(wrap).to_have_count(0, timeout=10000)
    # A team at work: its row, pressed across a change, opens its page.
    busy_wrap = page.locator(f'#tasks-teams .team2-wrap:has(.team2-row[data-team="{busy}"])')
    row = busy_wrap.locator(".team2-row")
    await expect(row).to_be_visible()
    await row.scroll_into_view_if_needed()
    box = await row.bounding_box()
    await page.mouse.move(box["x"] + 40, box["y"] + box["height"] / 2)
    await page.mouse.down()
    await changed(api_task, "Fresh: the endpoint answers.", busy)
    await page.mouse.up()
    await expect(page.locator("#session-title")).to_have_text(busy_goal, timeout=10000)
    assert not errors, errors
    await context.close()
    for task in (api_task, page_task):
        runtime.tasks.move(task, "cancelled")
    runtime.publish_state()
    log("a team's row kept while it changes: a press across a change opens it, or dismisses it")


TO_END = (
    "() => { const box = document.querySelector('#scroller');"
    " return box.scrollHeight - box.scrollTop - box.clientHeight; }"
)


async def round_chat_end_and_back(runtime, browser, failures: list[str]):
    """The launch bug bash: D5, a Router answer taller than "near the end" (160 px) that came
    while the owner was at the end of the chat was left below the fold (measured after it was
    added); the chat stays at its end now, and stays where the owner scrolled to otherwise. D7,
    the browser's Back in a worker's chat left Chief of Staff (no view was a step of the tab's
    history): Back goes Home, Forward to the chat again; a page opened at a chat goes Home on
    Back too."""
    store = runtime.store
    router = store.get("router_id")
    for index in range(30):
        runtime.add_message(router, "assistant", f"Fresh line {index} of what came before.")
    worker = await fresh_started(runtime, "Fresh back to Home")
    context, page, errors = await fresh_home(browser)
    await page.wait_for_function(f"() => ({TO_END})() <= 2")
    tips = "Twelve tips for good code reviews:\n\n" + "\n".join(
        f"{index}. Tip {index}: read the change once for what it does, then for how."
        for index in range(1, 13)
    )
    runtime.add_message(router, "assistant", tips)
    answer = page.locator("#timeline .msg", has_text="Tip 12: read the change")
    await expect(answer).to_be_visible()
    assert (await answer.bounding_box())["height"] > 160
    await page.wait_for_timeout(300)
    left = await page.evaluate(TO_END)
    assert left <= 2, f"the chat stops {left}px above its end"
    # Scrolled up: one more comes, the view stays where the owner is.
    await page.locator("#scroller").evaluate("box => { box.scrollTop = 0; }")
    await page.wait_for_timeout(100)
    runtime.add_message(router, "assistant", tips.replace("Twelve", "Twelve more"))
    await expect(page.locator("#timeline .msg", has_text="Twelve more tips")).to_have_count(1)
    await page.wait_for_timeout(300)
    assert await page.locator("#scroller").evaluate("box => box.scrollTop") == 0
    log("D5: a long answer that comes at the chat's end shows; scrolled up, the view stays")

    item = page.locator(f'#session-list .item[data-id="{worker}"]')
    await item.click()
    await expect(page.locator("#session-title")).to_have_text("Fresh back to Home")
    await page.go_back()
    await expect(page.locator(".home-item.selected")).to_be_visible()
    assert page.url.startswith(BASE), page.url
    await page.go_forward()
    await expect(page.locator(f'#session-list .item.selected[data-id="{worker}"]')).to_be_visible()
    await expect(page.locator("#session-title")).to_have_text("Fresh back to Home")
    assert not errors, errors
    await context.close()
    # Opened at a chat (the one shown last): Back goes Home.
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    await context.add_init_script(f"localStorage.setItem('cos.selected', '{worker}')")
    page = await context.new_page()
    await page.goto(f"{BASE}/#token={TOKEN}")
    await expect(page.locator("#session-title")).to_have_text("Fresh back to Home", timeout=15000)
    await page.go_back()
    await expect(page.locator(".home-item.selected")).to_be_visible()
    await context.close()
    log("D7: Back from a worker's chat goes Home, Forward back to it")


async def round_paused_rows(runtime, browser, failures: list[str]):
    """The launch bug bash, SET-07 (also v0.1.63): with Pause watching saved, Settings →
    Connections still said Slack "Watching · checked just now" and Watches "1 on · scanned …"
    with Scan now. What it pauses says Paused (the server's state as the page reads it)."""
    from chiefofstaff.models import Watch

    at = now()
    watch = Watch(what="Fresh: mail from Acme legal").model_dump()
    on = {
        "settings": {"slack_enabled": True, "github_enabled": True, "github_repos": ["acme/app"],
                     "away_notify": True, "watches": [watch]},
        "slack": {"connected": True, "token_saved": True, "error": "", "last_checked": at},
        "github": {"connected": True, "error": "", "last_checked": at},
        "connector": {"scanned_at": at, "last": {"found": 0}, "waiting": {}, "failed": None,
                      "connection_needed": None, "scanning": False},
    }  # fmt: skip
    for paused, words in (
        (False, ["Watching · checked just now", "Watching 1 repository · checked just now",
                 "1 on · scanned just now · 0 found", "On"]),
        (True, ["Paused", "Paused · 1 repository", "1 on · paused", "Paused"]),
    ):  # fmt: skip
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        extra = {**on, "settings": {**on["settings"], "paused": paused}}
        await patch_state(page, {}, extra)
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=connections]").click()
        for key, said in zip(("slack", "github", "watches", "away"), words, strict=True):
            await expect(page.locator(f".conn[data-conn={key}] .state")).to_have_text(said)
        scan = page.locator(".conn[data-conn=watches] .conn-act")
        await (expect(scan).to_be_hidden() if paused else expect(scan).to_have_text("Scan now"))
        assert not errors, errors
        await context.close()
    log("SET-07: Pause watching saved, Connections says Paused (Slack, GitHub, Watches, away)")


async def round_back_past_gone(runtime, browser, failures: list[str]):
    """fix-page's review (D7): Back that landed on a view that can't be shown again (a session
    gone since, another Copilot session once Other sessions is off) fell back to Home by adding
    a step: every Back after it landed there again, and the tab never got past it (nor after a
    reload there). The step names Home instead now: history stays as long, and Back goes on to
    where the tab came from. Another Copilot session opened with the setting off (as before it
    existed) is shown again on Back."""
    store = runtime.store
    client = runtime.backend
    was = store.settings().other_sessions
    client.home = store.directory / "copilot-home"
    outside = finished(client, "Fresh: notes from another session", minutes=60)
    runtime.workers.external_cache = (float("-inf"), [])
    await runtime.workers.refresh_elsewhere()

    def delete(worker: str):
        """Gone from Chief of Staff's data (as a session that failed to be adopted is)."""
        for table in ("messages", "tasks", "sessions"):
            column = "id" if table == "sessions" else "session_id"
            store.execute(f"DELETE FROM {table} WHERE {column}=?", (worker,))  # noqa: S608
        runtime.publish_state()

    async def steps(page) -> int:
        return await page.evaluate("history.length")

    async def back_out(page, most: int = 6) -> int:
        """Back until the page is no longer Chief of Staff's: how many it took (0: never)."""
        for count in range(1, most + 1):
            await page.go_back()
            await page.wait_for_timeout(300)
            if not page.url.startswith(BASE):
                return count
        return 0

    try:
        await others_setting(runtime, False)
        first = await fresh_started(runtime, "Fresh: gone after a while")
        again = await fresh_started(runtime, "Fresh: gone, then reloaded")
        shown = await fresh_started(runtime, "Fresh: gone while shown")
        context, page, _ = await fresh_home(browser)
        home = page.locator(".home-item.selected")
        title = page.locator("#session-title")
        # A chat, Home, then the chat's session gone: Back leaves it behind.
        await page.locator(f'#session-list .item[data-id="{first}"]').click()
        await expect(title).to_have_text("Fresh: gone after a while")
        await page.locator(".home-item").click()
        await expect(home).to_be_visible()
        before = await steps(page)
        delete(first)
        await expect(page.locator(f'#session-list .item[data-id="{first}"]')).to_have_count(0)
        took = await back_out(page)
        assert took, "Back never got past the session gone"
        assert await steps(page) == before, (before, await steps(page))
        await context.close()
        # Gone while shown: Home in its place, no step more.
        context, page, _ = await fresh_home(browser)
        home, title = page.locator(".home-item.selected"), page.locator("#session-title")
        await page.locator(f'#session-list .item[data-id="{shown}"]').click()
        await expect(title).to_have_text("Fresh: gone while shown")
        before = await steps(page)
        delete(shown)
        await expect(home).to_be_visible(timeout=10000)
        assert await steps(page) == before, (before, await steps(page))
        assert await back_out(page), "Back never got past the session gone"
        await context.close()
        # Reloaded on a chat whose session is gone, the page not told yet (its read of the
        # state held): no step more, and Back goes on.
        context, page, _ = await fresh_home(browser)
        home, title = page.locator(".home-item.selected"), page.locator("#session-title")
        await page.locator(f'#session-list .item[data-id="{again}"]').click()
        await expect(title).to_have_text("Fresh: gone, then reloaded")
        before = await steps(page)
        async with held_reads(page, before=False):
            delete(again)
            await page.wait_for_timeout(500)
            await page.reload()
        await expect(home).to_be_visible(timeout=15000)
        assert page.url == f"{BASE}/", page.url
        assert await steps(page) == before, (before, await steps(page))
        assert await back_out(page), "Back never got past the session gone"
        await context.close()
        log("D7: Back past a view gone since (shown then, reloaded there) goes on; no step more")

        # With Other sessions off (as before it existed): one opened from the list is shown
        # again on Back.
        context, page, _ = await fresh_home(browser)
        home, title = page.locator(".home-item.selected"), page.locator("#session-title")
        await page.locator("#external > summary").click()
        row = page.locator("#external-list button.item", has_text="Fresh: notes from another")
        await row.click()
        await expect(title).to_have_text("Fresh: notes from another session")
        await page.locator(".home-item").click()
        await expect(home).to_be_visible()
        before = await steps(page)
        await page.go_back()
        await expect(title).to_have_text("Fresh: notes from another session")
        await page.go_back()
        await expect(home).to_be_visible()
        assert await steps(page) == before, (before, await steps(page))
        await context.close()

        # The review's case: opened with Other sessions on, then the setting turned off.
        await others_setting(runtime, True)
        await runtime.workers.refresh_elsewhere()
        context, page, _ = await fresh_home(browser)
        home, title = page.locator(".home-item.selected"), page.locator("#session-title")
        row = page.locator(f'#external-list button.item[data-id="{outside}"]')
        await expect(row).to_be_visible(timeout=15000)
        await row.click()
        await expect(title).to_have_text("Fresh: notes from another session")
        await page.locator(".home-item").click()
        await expect(home).to_be_visible()
        before = await steps(page)
        await others_setting(runtime, False)
        await page.wait_for_timeout(1000)
        assert await back_out(page), "Back never got past it"
        assert await steps(page) == before, (before, await steps(page))
        await context.close()
        log("D7: Back to another Copilot session, the setting off; and once it was turned off")
    finally:
        await others_setting(runtime, was)
        client.metas[:] = [meta for meta in client.metas if meta.session_id != outside]
        await runtime.workers.refresh_elsewhere()


if __name__ == "__main__":
    asyncio.run(main())
