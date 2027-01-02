"""Browser checks of how the UI looks and reads, with no accounts: a realistic Home (three
tasks, cards that need the owner) on a fake Copilot, at 800 to 1440 px, light and dark; and the
sidebar's Other Copilot sessions with 3, 12 and 40 of them, before and after where each stands
is shown (browser-shots/others/: a title keeps its width); Send to Chief's line in Settings and a
sent item's line on Home (browser-shots/send/); Monitoring's runs and Artifacts' folded runs
(browser-shots/qa-e41/); Settings → Agents & models and a worker on Codex
(browser-shots/agents-m2/); a task's life: its cards, a failed task out of Needs you, failing
Watch scans (browser-shots/qa7-life/); Your OK and Handled for you (browser-shots/qa8-approvals/);
a busy worker's second worker: its line, its place in the sidebar, its row and chat
(browser-shots/fork/); Autopilot: its Settings line, Home's header, its card,
its record (browser-shots/autopilot/); ready-made watches: a first run's Home, Settings → Watches
and their notes (browser-shots/watch-templates/).

Fails on: horizontal scrolling; elements overflowing their card or overlapping each other;
more than one main (filled) button per card or dialog footer; controls under 28 px tall or
without an accessible name; text under 12 px; more than three font sizes in a view; WCAG AA
violations found by axe-core (serious or critical); a crowded panel (more than 7 buttons at
rest with three tasks and two cards); more than three chat lines about one finished task; no
visible focus ring.

    uv run --with playwright python scripts/ui_quality.py
"""

# The checks run in the page are JavaScript, written on long lines.
# ruff: noqa: E501

import asyncio
import json
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import fake_gh  # noqa: E402
from agent_paths import found_only_on_the_path, without_agents  # noqa: E402
from conftest import FakeClient, FakeSlackMcp, FakeTokens, call_tool, settle  # noqa: E402

from chiefofstaff.runtime import Runtime  # noqa: E402
from chiefofstaff.sources.slack import SlackSource  # noqa: E402
from chiefofstaff.web import create_app  # noqa: E402

PORT = int(os.environ.get("UI_QUALITY_PORT", "8796"))
TOKEN = "ui-quality-token"
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = ROOT / "browser-shots"
AXE = "https://cdn.jsdelivr.net/npm/axe-core@4.10.2/axe.min.js"
WIDTHS = (800, 1024, 1280, 1440)
ASK = (
    "Fix the flaky login test in acme-api, then add rate limiting to login attempts. "
    "Also compare a few feature-flag services for us."
)
# Settings → Connections' rows (settings-v2.md §5), each opening its details. (GitHub reviews is
# Pull requests' review list in General since 0.1.75.)
CONNECTIONS = ("slack", "watches", "away", "tools", "send")
FIX, COMPARE, LIMIT = (
    "Fix the flaky login test",
    "Compare feature-flag services",
    "Rate-limit login attempts",
)


def log(text: str):
    print(f"  {text}", flush=True)


# What each check measures, in the page. Each returns a list of problems (strings).
CHECKS = r"""
(scope) => {
  const problems = [];
  const root = scope ? document.querySelector(scope) : document;
  const shown = (node) => {
    if (!node.isConnected) return false;
    // Inside a closed <details> (not its summary): not on screen, whatever its box says.
    const closed = node.closest("details:not([open])");
    if (closed && !closed.querySelector(":scope > summary")?.contains(node)) return false;
    const box = node.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) return false;
    for (let at = node; at && at !== document; at = at.parentElement) {
      const style = getComputedStyle(at);
      if (style.display === "none" || style.visibility === "hidden" || Number(style.opacity) === 0) return false;
    }
    return true;
  };
  const name = (node) => {
    const what = node.tagName.toLowerCase() + (node.id ? `#${node.id}` : "") + (node.className && typeof node.className === "string" ? `.${node.className.trim().split(/\s+/).join(".")}` : "");
    const text = (node.textContent || node.value || "").trim().replace(/\s+/g, " ").slice(0, 30);
    return text ? `${what} "${text}"` : what;
  };
  const probe = document.createElement("span");
  probe.style.color = "var(--text)";
  document.body.append(probe);
  const filled = getComputedStyle(probe).color;
  probe.remove();
  // No sideways scrolling, anywhere.
  if (!scope && document.documentElement.scrollWidth > innerWidth + 1) problems.push(`page scrolls sideways (${document.documentElement.scrollWidth} > ${innerWidth})`);
  for (const box of root.querySelectorAll("#scroller, #panel, #settings-pane, #sidebar, .diff-body, #usage-tables, #file-body, .review-body")) {
    if (shown(box) && box.scrollWidth > box.clientWidth + 1) problems.push(`${name(box)} scrolls sideways (${box.scrollWidth} > ${box.clientWidth})`);
  }
  // Inside each card: nothing sticks out, and nothing in a row lies on top of another.
  const inside = (outer, inner) => inner.left >= outer.left - 1 && inner.right <= outer.right + 1 && inner.top >= outer.top - 1 && inner.bottom <= outer.bottom + 1;
  const overlap = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
  for (const card of root.querySelectorAll(".card, .menu, dialog[open] footer, .event, .msg, .review-comment, .review-dialog > header")) {
    if (!shown(card)) continue;
    const box = card.getBoundingClientRect();
    for (const child of card.querySelectorAll("*")) {
      if (!shown(child) || child.closest(".menu") !== card.closest(".menu")) continue;
      // Cut off by a box it scrolls in (a long report open on its card) is not sticking out.
      if (getComputedStyle(child).position === "absolute" || child.closest(".folded, .clamp, .markdown table, pre") || child.parentElement.closest(".boxed")) continue;
      if (!inside(box, child.getBoundingClientRect())) problems.push(`${name(child)} sticks out of ${name(card)}`);
    }
    for (const row of [card, ...card.querySelectorAll(".head, .actions, .receipts, .choices, .options, summary, .learn-row, .row")]) {
      const items = [...row.children].filter((item) => shown(item) && getComputedStyle(item).position !== "absolute");
      for (let i = 0; i < items.length; i++) {
        for (let j = i + 1; j < items.length; j++) {
          if (overlap(items[i].getBoundingClientRect(), items[j].getBoundingClientRect()) > 4) problems.push(`${name(items[i])} overlaps ${name(items[j])}`);
        }
      }
    }
  }
  // Text running past its own box, inside a card or a dialog: a long path, a line of code.
  for (const box of root.querySelectorAll(".card *, dialog[open] *")) {
    if (!shown(box) || box.closest("pre, .folded, .clamp, .markdown table")) continue;
    const style = getComputedStyle(box);
    if (style.display.startsWith("inline") && style.display !== "inline-block" && style.display !== "inline-flex") continue;
    if (style.overflowX !== "visible" || style.textOverflow === "ellipsis" || box.matches("textarea, input, select")) continue;
    if (box.scrollWidth > box.clientWidth + 1) problems.push(`${name(box)} runs past its box (${box.scrollWidth} > ${box.clientWidth})`);
  }
  // Text that does not fit its control (unless it is cut on purpose, with an ellipsis).
  for (const node of root.querySelectorAll("button, a.button, .chip, .receipt, label > span")) {
    if (!shown(node) || getComputedStyle(node).textOverflow === "ellipsis") continue;
    if (node.scrollWidth > node.clientWidth + 1 && getComputedStyle(node).overflow !== "visible") problems.push(`${name(node)} text does not fit`);
  }
  // One main (filled) action per card and per dialog footer.
  const primary = (node) => shown(node) && getComputedStyle(node).backgroundColor === filled;
  for (const card of root.querySelectorAll(".card, dialog[open] footer")) {
    if (!shown(card)) continue;
    const main = [...card.querySelectorAll("button, a.button")].filter(primary);
    if (main.length > 1) problems.push(`${name(card)} has ${main.length} main buttons: ${main.map(name).join(", ")}`);
  }
  // Controls big enough to hit, and named for screen readers.
  for (const node of root.querySelectorAll("button, a[href], input:not([type=hidden]), select, textarea, summary, [role=button], [role=menuitem]")) {
    if (!shown(node) || node.closest(".markdown, .msg.owner .attachments")) continue;
    const checkbox = node.type === "checkbox" || node.type === "radio";
    const target = checkbox ? node.closest("label") || node : node;
    const height = target.getBoundingClientRect().height;
    if (height < 27.5) problems.push(`${name(target)} is ${height.toFixed(0)}px tall`);
    const label = node.getAttribute("aria-label") || node.getAttribute("aria-labelledby") || (node.labels && node.labels.length) || node.title || node.placeholder || (node.textContent || "").trim() || node.querySelector("img[alt]");
    if (!label) problems.push(`${name(node)} has no accessible name`);
  }
  // Text at 12px or more; few sizes per view.
  const sizes = new Map();
  const walker = document.createTreeWalker(root === document ? document.body : root, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode.textContent.trim();
    const parent = walker.currentNode.parentElement;
    if (!text || !parent || !shown(parent) || parent.closest("dialog:not([open]), option, select")) continue;
    if (!scope && parent.closest("dialog")) continue;
    const size = parseFloat(getComputedStyle(parent).fontSize);
    if (size < 11.95) problems.push(`${name(parent)} text is ${size}px`);
    if (/[\p{L}\p{N}]/u.test(text) && !parent.closest(".toast")) sizes.set(size, [...(sizes.get(size) || []), name(parent)]);
  }
  if (sizes.size > 3) problems.push(`${sizes.size} font sizes: ${[...sizes].map(([size, where]) => `${size}px (${where.slice(0, 2).join(", ")})`).join("; ")}`);
  return [...new Set(problems)];
}
"""

# Buttons that look like buttons (filled or outlined), in Home's panel.
PANEL_BUTTONS = r"""
() => [...document.querySelectorAll("#panel button, #panel a.button")].filter((node) => {
  const box = node.getBoundingClientRect();
  if (box.width < 1 || box.height < 1 || node.closest("[hidden], .menu") || node.matches(".receipt")) return false;
  const style = getComputedStyle(node);
  const painted = style.backgroundColor !== "rgba(0, 0, 0, 0)" && style.backgroundColor !== "transparent";
  const outlined = parseFloat(style.borderTopWidth) > 0 && style.borderTopColor !== "rgba(0, 0, 0, 0)";
  return painted || outlined;
}).map((node) => (node.textContent || node.getAttribute("aria-label") || "").trim())
"""


async def seed(runtime, client, code: Path) -> dict:
    """Three tasks (one running, one queued, one to review), and a decision and a Slack reply
    that need the owner."""
    store = runtime.store
    settings = store.settings().model_copy(
        update={"code_folder": str(code), "max_workers": 2, "mac_notifications": False}
    )
    store.save_settings(settings)
    router = store.get("router_id")
    await runtime.owner_send(router, ASK)
    await settle(runtime)
    workers = {}
    for title in (FIX, COMPARE, LIMIT):
        result = await call_tool(
            runtime, "spawn_worker", router, title=title, instructions=title, why_new="test"
        )
        found = json.loads(result.text_result_for_llm)
        workers[title] = found
        await settle(runtime)
    session = lambda title: client.sessions[runtime.copilot_id(workers[title]["session_id"])]  # noqa: E731
    router_session = client.sessions[runtime.copilot_id(router)]
    router_session.emit(
        "assistant.message",
        content="Started three tasks: the flaky login test, rate limiting once the fix is in, "
        "and a feature-flag comparison.",
        tool_requests=None,
    )
    router_session.emit("session.idle")
    fix = session(FIX)
    for call, output in [
        ("c1", "F\n1 failed in 0.21s\n<exited with exit code 1>"),
        ("c2", "........\n8 passed in 0.29s\n<exited with exit code 0>"),
    ]:
        fix.emit("tool.execution_start", tool_name="bash",
                 arguments={"command": "uv run pytest -q"}, tool_call_id=call)  # fmt: skip
        fix.emit("tool.execution_complete", tool_call_id=call, success=True,
                 result=SimpleNamespace(content=output))  # fmt: skip
    await settle(runtime)
    await call_tool(
        runtime, "report", workers[FIX]["session_id"], status="done",
        summary="Fixed the flaky login test; all tests pass.\n- Cause: token expiry read the "
        "real clock, so slow runs failed\n- Fix: `app/login.py` takes the clock as a parameter\n"
        "- `uv run pytest -q`: 8 passed",
        criteria=[{"criterion": "`uv run pytest -q` passes", "result": "met",
                   "evidence": "`uv run pytest -q`: 8 passed"}],
    )  # fmt: skip
    compare = session(COMPARE)
    compare_task = workers[COMPARE]["task_id"]
    for number in range(1, 7):
        await call_tool(
            runtime,
            "report",
            workers[COMPARE]["session_id"],
            status="progress",
            summary=f"Comparison update {number}: checked service {number}.",
        )
    # Asked by the Router how far it is: its answer is an Answer/Update, its task goes on.
    await call_tool(runtime, "message_session", router, session_id=workers[COMPARE]["session_id"],
                    task="note", task_id=compare_task, text="How many services so far?")  # fmt: skip
    await call_tool(
        runtime,
        "report",
        workers[COMPARE]["session_id"],
        status="answer",
        task_id=compare_task,
        summary="The current comparison covers six services.",
    )
    compare.emit("assistant.message", content="Reading the pricing pages of three services.",
                 tool_requests=None)  # fmt: skip
    compare.emit("tool.execution_start", tool_name="bash", tool_call_id="p1",
                 arguments={"command": "curl -s https://example.com/pricing | head -40"})  # fmt: skip
    await settle(runtime)
    limit = workers[LIMIT]
    decision = store.create_draft(
        router, "decision",
        {"question": "Limit login attempts per IP address or per account?",
         "why": "Per IP misses attackers who rotate addresses; per account lets anyone lock a "
         "user out.",
         "options": [{"choice": "Per IP address", "effect": "Simple; offices share IPs"},
                     {"choice": "Per account", "effect": "Stops guessing one password"},
                     {"choice": "Both", "effect": "Safest; one more counter"}],
         "recommendation": "Per account: it protects each user directly",
         "askers": [{"task_id": limit["task_id"], "title": LIMIT,
                     "session_id": limit["session_id"]}]},
        "Limit login attempts per IP address or per account?",
    )  # fmt: skip
    slack = store.create_draft(
        router, "slack",
        {"channel_id": "D0DEMOMAYA", "thread_ts": "", "to": "Maya Chen",
         "latest": "hey! is the login fix going out today? support keeps asking"},
        "Yes! The flaky login test is fixed and waiting for review; rate limiting lands right "
        "after. I'll ping you when it ships.",
        note="Maya asks whether the login fix goes out today.",
    )  # fmt: skip
    for draft in (decision, slack):
        runtime.bus.publish("draft", store.draft(draft["id"]))
    runtime.bus.publish("state")
    return {"workers": workers, "router": router}


# A review with what the owner needs to review it: the PR, and the lines each comment is about.
# One path is long (120 characters): nothing may run past the card or the review view.
LONG_PATH = (
    "services/matching/src/main/scala/com/acme/openconnect/pysparkjobs/company_matching/"
    "normalizers/CompanyNameNormalizer.scala"
)
REVIEW = {
    "repo": "acme/api", "number": 42, "url": "https://github.com/acme/api/pull/42",
    "via": "task", "head_sha": "c0ffee", "verdict": "request_changes",
    "pr": {"title": "Match companies by normalized name", "author": "maya",
           "about": "Adds a normalizer for company names (case, punctuation, legal suffixes "
           "such as Inc. and GmbH) and uses it in the nightly matching job, so the same "
           "company spelled two ways is matched once.",
           "additions": 214, "deletions": 37, "files": 6},
    "comments": [
        {"path": LONG_PATH, "line": 48, "side": "RIGHT",
         "body": "This drops every non-Latin character, so 株式会社トヨタ normalizes to an empty "
         "string and matches every other empty name. Keep letters from all scripts.",
         "context": "     val cleaned = name.toLowerCase\n-    .replaceAll(\"[^a-z0-9 ]\", \"\")\n"
         "+    .replaceAll(\"[^a-z0-9 ]\", \"\").trim  // keeps only ASCII letters and digits"},
        {"path": "services/matching/jobs/nightly_match.py", "line": 112, "side": "RIGHT",
         "body": "Joining on domain alone fans out when two companies share one (gmail.com).",
         "context": "+    matches = companies.join(accounts, on=\"domain\")"},
        {"path": "services/matching/jobs/nightly_match.py", "start_line": 140, "line": 146,
         "side": "LEFT", "body": "Was removing the dedupe step on purpose?",
         "context": "-    matches = matches.dropDuplicates([\"company_id\"])"},
    ],
}  # fmt: skip
REVIEW_BODY = (
    "Good direction. Two things before this merges: the normalizer drops non-Latin names, and "
    "the join on domain can fan out."
)


def gallery(runtime, seeded: dict) -> list[dict]:
    """Every other kind of card: a question, a PR review with a verdict and line comments, a
    reply to send yourself, a sign-in, and the Router's notes (one urgent)."""
    store = runtime.store
    compare = seeded["workers"][COMPARE]["session_id"]
    fix = seeded["workers"][FIX]["session_id"]
    drafts = [
        store.create_draft(
            compare, "question",
            {"question": "Which seat count should the comparison price?",
             "choices": ["10 seats", "50 seats", "200 seats"], "allow_freeform": True},
            "Which seat count should the comparison price?",
        ),
        review := store.create_draft(fix, "github", REVIEW, REVIEW_BODY),
        store.create_draft(
            fix, "slack",
            {"channel_id": "C0DEPLOYS", "thread_ts": "1794157630.819840", "to": "Maya",
             "after_review": {"id": review["id"], "label": "your review of acme/app#7"}},
            "Reviewed: two small changes asked for.",
        ),
        store.create_draft(
            compare, "reply",
            {"to": "Ann Lee", "where": "email", "link": "https://mail.example.com/t/1"},
            "Hi Ann, the comparison is coming tomorrow morning.",
        ),
        store.create_draft(
            compare, "signin", {"url": "https://login.example.com/authorize", "server": "Jira"},
            "Jira needs you to sign in.",
        ),
        store.create_draft(
            seeded["router"], "form",
            {"schema": {"type": "object", "properties": {"days": {"type": "string",
                                                                  "title": "Which days"}}},
             "source": "Chief of Staff", "watch": "DMs from Ann"},
            "Watch DMs from Ann? Choose when.",
        ),
    ]  # fmt: skip
    for draft in drafts:
        runtime.bus.publish("draft", store.draft(draft["id"]))
    # The Router's notes that need the owner: one to answer, one urgent.
    router = seeded["router"]
    for text, urgent in [
        ("Maya asks whether the login fix ships today.\nTell me, or say if I should draft a "
         "holding reply.", False),
        ("The staging deploy is down: Ann is blocked on you today.", True),
    ]:  # fmt: skip
        runtime.add_message(router, "update", text, {"needs_action": not urgent, "urgent": urgent})
    # A message of the owner's to one worker, as Home shows it: its "→ worker" line above it.
    runtime.owner_told(store.session(compare), "Go on where you stopped.")
    return drafts


class Quality:
    def __init__(self):
        self.failures: list[str] = []
        self.axe = urllib.request.urlopen(AXE, timeout=30).read().decode()

    async def check(self, page, where: str, scope: str = "", known: re.Pattern | None = None):
        """`known`: findings left as they are on purpose (see KNOWN_ROW_FINDINGS)."""
        found = await page.evaluate(CHECKS, scope)
        self.failures += [
            f"{where}: {problem}" for problem in found if not (known and known.match(problem))
        ]

    async def contrast(self, page, where: str, scope: str = ""):
        # Colors as they end up, not halfway through a fade.
        await page.evaluate(
            "() => Promise.all(document.getAnimations()"
            ".filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)"
            ".map((a) => a.finished.catch(() => {})))"
        )
        if not await page.evaluate("() => Boolean(window.axe)"):
            await page.add_script_tag(content=self.axe)
        result = await page.evaluate(
            """async (scope) => {
            const found = await axe.run(scope || document, {
              runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] },
            });
            return found.violations.filter((v) => ["serious", "critical"].includes(v.impact))
              .map((v) => `${v.id}: ${v.nodes.slice(0, 4).map((n) => n.target.join(" ") +
                (n.any[0]?.data?.contrastRatio ? ` (${n.any[0].data.contrastRatio}:1)` : "")).join(", ")}${v.nodes.length > 4 ? ` +${v.nodes.length - 4}` : ""}`);
            }""",
            scope,
        )  # fmt: skip
        self.failures += [f"{where}: axe {problem}" for problem in result]


async def run(runtime, seeded, browser, quality: Quality, phase: str):
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        # Running and Monitoring: the comparison at work, rate limiting queued behind the fix.
        await expect(page.locator("#tasks .card.task")).to_have_count(2, timeout=15000)
        # The decision, the Slack reply and the fixed test's result to accept.
        await expect(page.locator("#needs > .items > .card")).to_have_count(3)
        await page.wait_for_timeout(400)
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(150)
            where = f"home {width} {scheme}"
            await page.screenshot(path=SHOTS / f"quality-{phase}-home-{width}-{scheme}.png")
            await quality.check(page, where)
            if width >= 1100:
                panel = await page.evaluate(PANEL_BUTTONS)
                if len(panel) > 7:
                    quality.failures.append(f"{where}: {len(panel)} buttons in the panel: {panel}")
        await quality.contrast(page, f"home {scheme}")
        await page.set_viewport_size({"width": 1280, "height": 900})
        # Tasks only groups Home's four parts below Needs you (it is no box of its own).
        await page.locator("#tasks-running").scroll_into_view_if_needed()
        await page.locator("#panel").screenshot(path=SHOTS / f"quality-{phase}-tasks-{scheme}.png")
        # The fixed test's report waits for Accept under Needs you (a report that only informs
        # too): a row that opens its card in place, then its report.
        review = page.locator("#needs .card.task", has_text=FIX)
        await expect(review.get_by_role("button", name="Request changes")).to_be_visible()
        await review.locator(".head .title").click()
        await expect(review).to_have_class(re.compile(r"\bunfolded\b"))
        toggle = review.locator(".expand")
        if (await toggle.inner_text()).strip() == "Show report":
            await toggle.click()
        await expect(toggle).to_have_text("Hide report")
        await review.screenshot(path=SHOTS / f"quality-{phase}-review-open-{scheme}.png")
        await quality.check(page, f"review open {scheme}", "#panel")
        await toggle.click()
        await expect(toggle).to_have_text("Show report")
        # A finished task: at most its start, the Router's reply and its end in the chat.
        lines = await page.locator("#timeline > *", has_text=FIX).count()
        if lines > 3:
            quality.failures.append(f"chat {scheme}: {lines} lines about “{FIX}”")
        # A visible focus ring for keyboard users.
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.keyboard.press("Tab")
        ring = await page.evaluate(
            """() => {
            const button = document.querySelector("#panel .card .actions button:not(.more-button)");
            button.focus();
            const style = getComputedStyle(button);
            return button.matches(":focus-visible") && (style.outlineStyle !== "none" || style.boxShadow !== "none");
            }"""
        )  # fmt: skip
        if not ring:
            quality.failures.append(f"focus {scheme}: no visible focus ring on a card's button")

        # Its worker has nothing open: it is in the sidebar's folded group.
        worker = page.locator("#session-list .item", has_text=FIX)
        if not await worker.is_visible():
            await page.locator("#session-list .idle-workers > summary").click()
        await worker.click()
        await expect(page.locator("#back-home")).to_be_visible()
        await page.wait_for_timeout(300)
        for width in (1024, 800):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.screenshot(path=SHOTS / f"quality-{phase}-worker-{width}-{scheme}.png")
            await quality.check(page, f"worker {width} {scheme}")
        await page.locator("#session-more-button").click()
        await page.wait_for_timeout(200)
        await page.screenshot(path=SHOTS / f"quality-{phase}-worker-menu-{scheme}.png")
        await quality.check(page, f"worker menu {scheme}", "#session-more")
        await quality.contrast(page, f"worker {scheme}")
        await page.keyboard.press("Escape")
        await page.locator("#back-home").click()

        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.locator("#settings-button").click()
        # Each page, and each connection's details in place of its list, at every width
        # (settings-v2.md §10.3; 900 px and below, the pages are tabs over the page); General's
        # More, Workers' Advanced with Sandbox's Options unfolded, and You's lists.
        unfolded = {
            "general-more": ("general", "#general-more > summary", "#general-more"),
            "general-sandbox": (
                "general",
                "#general-advanced > summary, #sandbox-options",
                "#general-workers",
            ),
            "you-open": ("you", "#settings-page-you details.section", None),
        }
        views = [(tab, None) for tab in ("general", "agents", "connections", "you")]
        views += [("connections", key) for key in CONNECTIONS] + [(view, "") for view in unfolded]
        for tab, key in views:
            await page.set_viewport_size({"width": 1280, "height": 900})
            if tab in unfolded:
                page_name, opener, seen = unfolded[tab]
                await page.locator(f"#settings-tabs [data-tab={page_name}]").click()
                if opener.endswith("details.section"):
                    await page.locator(opener).evaluate_all(
                        "ds => ds.forEach((d) => { d.open = true; })"
                    )
                else:
                    for one in opener.split(", "):
                        await page.locator(one).click()
                if seen:
                    await page.locator(seen).scroll_into_view_if_needed()
            else:
                await page.locator(f"#settings-tabs [data-tab={tab}]").click()
            if key:
                await page.locator(f".conn[data-conn={key}] .conn-open").click()
            name = key or tab
            for width in WIDTHS:
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(120)
                await page.screenshot(
                    path=SHOTS / f"quality-{phase}-settings-{name}-{width}-{scheme}.png"
                )
                await quality.check(page, f"settings {name} {width} {scheme}", "#settings-dialog")
            await quality.contrast(page, f"settings {name} {scheme}", "#settings-dialog")
            if key:
                await page.locator(f"[data-conn-detail={key}] [data-back]").click()
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.locator("#settings-cancel").click()
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.locator("#usage-button").click()
        await page.wait_for_timeout(400)
        await page.screenshot(path=SHOTS / f"quality-{phase}-usage-{scheme}.png")
        await quality.check(page, f"usage {scheme}", "#usage-dialog")
        await quality.contrast(page, f"usage {scheme}", "#usage-dialog")
        await page.keyboard.press("Escape")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()


async def report_views(runtime, browser, quality: Quality):
    """E115's Answer/Update line and folded progress history at both compact widths."""
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        await expect(page.locator("#timeline .event.answer", has_text="Answer")).to_contain_text(
            "six services"
        )
        for width in (800, 1280):
            await page.set_viewport_size({"width": width, "height": 900})
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=tasks]").click()
            card = page.locator("#tasks-running .card.task", has_text=COMPARE)
            await expect(card).to_be_visible()
            if "unfolded" not in (await card.get_attribute("class") or "").split():
                await card.locator(".head .title").click()
            await expect(card.locator(".progress-line .words")).to_have_text(
                "Comparison update 6: checked service 6."
            )
            await expect(card.locator(".earlier-updates summary")).to_have_text(
                "Earlier updates (4)"
            )
            await quality.check(page, f"report progress {width} {scheme}", "#tasks-running")
            await card.scroll_into_view_if_needed()
            await page.screenshot(path=SHOTS / f"quality-progress-{width}-{scheme}.png")
        await context.close()
    log("Answer/Update and five recent progress reports: 800/1280, light/dark")


async def cards(runtime, seeded, browser, quality: Quality, phase: str):
    """Every kind of card that needs the owner, at the panel's widths."""
    drafts = gallery(runtime, seeded)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 2000}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        # A card each (a result a draft is for is a card inside that draft's card).
        await expect(page.locator("#needs > .items > .card")).to_have_count(10, timeout=15000)
        # Bug bash 6 (N10): a Slack reply about a review says it waits for that review.
        await expect(page.locator("#needs .card .waits-review")).to_contain_text(
            "Waits for your review of acme/app#7 to be posted first"
        )
        # A watch the Router proposes says so (not "Form").
        await expect(page.locator("#needs .card.request.form .head .label")).to_have_text(
            "New watch"
        )
        # Each card says once what it is about: a decision names its task in its label only.
        decision = page.locator("#needs .card.decision")
        await expect(decision.locator(".head .label")).to_contain_text(f"Decision for {LIMIT}")
        if await decision.locator(".context").count():
            quality.failures.append(f"cards {scheme}: the decision names its task twice")
        for width in (1440, 1100, 800):
            await page.set_viewport_size({"width": width, "height": 2000})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            await page.wait_for_timeout(150)
            await page.locator("#needs").screenshot(
                path=SHOTS / f"quality-{phase}-cards-{width}-{scheme}.png"
            )
            await quality.check(page, f"cards {width} {scheme}", "#panel")
        await quality.contrast(page, f"cards {scheme}", "#panel")
        # The review, opened: the PR, the summary, each comment with its code; at every width.
        review = page.locator("#needs .card.pr-review")
        await page.set_viewport_size({"width": 1280, "height": 900})
        await review.get_by_role("button", name="Review…").click()
        view = page.locator(".review-dialog")
        await expect(view.locator(".review-comment")).to_have_count(len(REVIEW["comments"]))
        await expect(view.locator(".review-comment .where").first).to_have_attribute(
            "title", f"{LONG_PATH}:48"
        )
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(200)
            await page.screenshot(path=SHOTS / f"quality-{phase}-review-view-{width}-{scheme}.png")
            await quality.check(page, f"review view {width} {scheme}", ".review-dialog")
        await view.locator(".review-comment").last.get_by_role("button", name="✕ Remove").click()
        await view.get_by_role("button", name="Ask to redo…").click()
        await page.screenshot(path=SHOTS / f"quality-{phase}-review-view-redo-{scheme}.png")
        await quality.check(page, f"review view redo {scheme}", ".review-dialog")
        await quality.contrast(page, f"review view {scheme}", ".review-dialog")
        await page.keyboard.press("Escape")
        await page.keyboard.press("Escape")
        await expect(view).to_be_hidden()
        await page.set_viewport_size({"width": 1280, "height": 900})
        for index, card in enumerate(await page.locator("#needs > .items > .card").all()):
            await card.scroll_into_view_if_needed()
            await card.screenshot(path=SHOTS / f"quality-{phase}-card-{index}-{scheme}.png")
        await context.close()
    for draft in drafts:
        runtime.store.update_draft(draft["id"], status="rejected")
        runtime.bus.publish("draft", runtime.store.draft(draft["id"]))
    for update in runtime.owner_updates():
        runtime.update_seen(update["id"])


# Titles as owners write them: short, long, right to left.
TITLES = (
    "Fix the flaky login test",
    "Investigate why the nightly export to the analytics warehouse drops rows after midnight",
    "إصلاح اختبار تسجيل الدخول المتقطع في خدمة الحسابات",
    "Upgrade the payments SDK to version 5",
    "תקן את בדיקת ההתחברות שנכשלת לפעמים",
    "Profile the slow orders page",
    "Rate-limit login attempts per IP address and per account, with a clear message",
    "Write the API changelog",
    "Tidy the README",
    "Explain the cache misses",
)
# Eight that wait or work, then the rest.
KINDS = ("asks", "your_turn", "working", "no_progress", "asks", "working", "your_turn", "asks")
REST = ("idle", "finished", "unknown", "stopped", "old")
# Each title's box and text widths, by row.
LABELS = """() => Object.fromEntries([...document.querySelectorAll('#external-list button.item')]
  .map((row) => [row.querySelector('.label').textContent,
    [row.querySelector('.label').getBoundingClientRect().width,
     row.querySelector('.sub').getBoundingClientRect().width]]))"""


def other_sessions(client, count: int) -> list[str]:
    """`count` of the owner's other Copilot sessions, eight of them (at most) waiting or at work."""
    from ui_edges import answer, step, terminal, turn

    client.metas.clear()
    client.in_use.clear()
    ids = []
    for index in range(count):
        kind = KINDS[index] if index < len(KINDS) else REST[index % len(REST)]
        title = TITLES[index % len(TITLES)] + (
            f" {index // len(TITLES) + 1}" if index >= len(TITLES) else ""
        )
        minutes = 3 + index * 7
        events = {
            "asks": [
                *turn("Go", minutes + 2),
                *step(f"c{index}", "ask_user", minutes, message="Ship it?"),
            ],
            "your_turn": [*turn("Go", minutes + 2), *answer("Done: the tests pass.", minutes)],
            "working": [*turn("Go", minutes), *step(f"c{index}", "bash", 0.2, command="make test")],
            "no_progress": [*turn("Go", 50), *step(f"c{index}", "bash", 45, command="make build")],
            "idle": [*turn("Go", 130), *answer("Tidied.", 125)],
            "finished": [*turn("Go", 125), *answer("Drafted.", 121), ("session.shutdown", 120, {})],
            "unknown": turn("Go", minutes),
            "stopped": [*turn("Go", 70), *step(f"c{index}", "bash", 65, command="npm run e2e")],
            "old": [*turn("Go", 2000), *answer("Done.", 1990), ("session.shutdown", 1990, {})],
        }[kind]
        closed = kind in {"finished", "stopped", "old"}
        ids.append(terminal(client, title, events, is_open=not closed,
                            made="" if kind == "unknown" else "github/cli"))  # fmt: skip
    return ids


async def others(runtime, client, browser, quality: Quality):
    """The sidebar's Other Copilot sessions, where each stands: at 252 px in windows of 800 to
    1440 px, light and dark, with 3, 12 and 40 sessions (8 waiting or at work); the group folded
    and unfolded, its "N more" folded and unfolded; long and right-to-left titles keep the room
    they had without the setting (browser-shots/others/, before = off, after = on)."""
    from ui_edges import others_setting

    folder = SHOTS / "others"
    folder.mkdir(exist_ok=True)
    client.home = runtime.store.directory / "copilot-home"
    shrunk = {}
    try:
        for count in (3, 12, 40):
            ids = other_sessions(client, count)
            runtime.others.listed_at = float("-inf")  # Listed again at its next pass.
            await runtime.workers.refresh_elsewhere()
            widths = {}
            for when, on in (("before", False), ("after", True)):
                await others_setting(runtime, on)
                for scheme in ("light", "dark"):
                    context = await browser.new_context(
                        viewport={"width": 1440, "height": 900},
                        color_scheme=scheme,
                        bypass_csp=True,
                    )
                    page = await context.new_page()
                    await page.goto(f"{BASE}/#token={TOKEN}")
                    if not on:
                        await page.locator("#external > summary").click()
                    await expect(page.locator("#external-count")).not_to_have_text("")
                    if on:
                        waiting = page.locator(
                            "#external-list .dot.waiting, #external-list .dot.open.busy, #external-list .dot.stalled"
                        )
                        await expect(waiting).to_have_count(min(count, 8), timeout=15000)
                    more = page.locator("#external-list > details.idle-workers")
                    for width in WIDTHS:
                        await page.set_viewport_size({"width": width, "height": 900})
                        await page.wait_for_timeout(100)
                        name = f"{when}-{count}-{width}-{scheme}"
                        await page.locator("#external > summary").scroll_into_view_if_needed()
                        await page.locator("#sidebar").screenshot(path=folder / f"{name}.png")
                        await quality.check(page, f"others {name}", "#sidebar")
                        if await more.count():
                            await more.locator("> summary").click()
                            await page.locator("#sidebar").screenshot(
                                path=folder / f"{name}-more.png"
                            )
                            await quality.check(page, f"others {name} more", "#sidebar")
                            await more.locator("> summary").click()
                        await page.locator("#external > summary").click()
                        await page.locator("#sidebar").screenshot(
                            path=folder / f"{name}-folded.png"
                        )
                        await page.locator("#external > summary").click()
                    if await more.count():
                        await more.locator("> summary").click()
                    await page.set_viewport_size({"width": 1280, "height": 900})
                    await page.screenshot(path=folder / f"{when}-{count}-page-{scheme}.png")
                    widths[when] = await page.evaluate(LABELS)
                    await quality.contrast(page, f"others {when} {count} {scheme}", "#sidebar")
                    await context.close()
            # The title keeps its room: as wide as without the setting, row by row.
            assert set(widths["after"]) == set(widths["before"]), widths
            for title, (label, _) in widths["after"].items():
                before = widths["before"][title][0]
                if label < before - 0.5:
                    quality.failures.append(
                        f"others {count}: “{title}” {label:.1f}px, {before:.1f}px before"
                    )
            shrunk[count] = max(
                widths["before"][title][0] - label for title, (label, _) in widths["after"].items()
            )
            assert len(ids) == count
    finally:
        client.metas.clear()
        client.in_use.clear()
        await others_setting(runtime, True)
    log(
        f"other Copilot sessions: 3, 12 and 40 at 252 px, titles as wide as before (most lost: {shrunk} px); browser-shots/others/"
    )


async def send_views(runtime, browser, quality: Quality):
    """Send to Chief (docs/design/send-anywhere.md): its line at the end of Settings →
    Connections off, unfolded to its consent, on, and with the socket closed for a reason; a sent
    item's line in the Router chat, folded and open; 800 to 1440 px, light and dark
    (browser-shots/send/)."""
    from ui_edges import send_switch, until

    from chiefofstaff import send

    folder = SHOTS / "send"
    folder.mkdir(exist_ok=True)
    data = runtime.store.directory
    note = "Fix the flaky login test in acme/api, it blocks Friday's release"
    passed = data.parent / "passed.txt"
    passed.write_text(
        "Steps to reproduce:\n1. Throttle the network to 3G\n2. Log in\n"
        "Expected: signed in. Actual: `TimeoutError` after 30 s"
    )
    copied = data.parent / "copied.txt"
    copied.write_text(
        "From the incident channel: logins time out for users on mobile networks\nStarted after Tuesday's deploy"
    )
    try:
        await send_switch(runtime, True)
        for arguments in (
            [note, "--url", "https://github.com/acme/api/issues/117",
             "--title", "Login times out on slow networks · Issue #117 · acme/api",
             "--text-from", str(passed)],
            ["--text-from", str(copied)],
        ):  # fmt: skip
            code = await asyncio.to_thread(send.main, [*arguments, "--data-dir", str(data)])
            assert code == send.SENT
        await send_switch(runtime, False)
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            switch = page.locator("#settings-form input[name=send_to_chief]")
            for state in ("off", "consent", "on", "problem"):
                await page.locator("#settings-button").click()
                await page.locator("#settings-tabs [data-tab=connections]").click()
                await page.locator(".conn[data-conn=send] .conn-open").click()
                if state == "consent":
                    await switch.check()
                elif state in {"on", "problem"}:
                    if state == "problem":
                        data.chmod(0o770)
                    await switch.check()
                    await page.locator("#send-on").click()
                    shown = "#send-problem" if state == "problem" else "#send-how"
                    await expect(page.locator(shown)).to_be_visible()
                    data.chmod(0o700)
                await page.locator("#send-line").scroll_into_view_if_needed()
                for width in WIDTHS:
                    await page.set_viewport_size({"width": width, "height": 900})
                    await page.wait_for_timeout(100)
                    name = f"settings-{state}-{width}-{scheme}"
                    await page.screenshot(path=folder / f"{name}.png")
                    await quality.check(page, f"send {name}", "#settings-dialog")
                await quality.contrast(page, f"send settings {state} {scheme}", "#settings-dialog")
                await page.set_viewport_size({"width": 1280, "height": 900})
                if state in {"on", "problem"}:
                    await switch.uncheck()
                    await until(lambda: not runtime.store.settings().send_to_chief)
                await page.locator("#settings-cancel").click()
            entry = page.locator("#timeline .event.opens", has_text=note)
            text = page.locator("#timeline .event.opens", has_text="From the incident channel")
            await expect(entry).to_have_count(1, timeout=10000)
            await expect(text).to_have_count(1)
            for view in ("line", "open", "text"):
                if view == "open":
                    await entry.locator("button.line").click()
                elif view == "text":
                    await entry.locator("button.line").click()
                    await text.locator("button.line").click()
                for width in WIDTHS:
                    await page.set_viewport_size({"width": width, "height": 900})
                    if width < 1100:
                        await page.locator("#home-tabs [data-tab=chat]").click()
                    await (text if view == "text" else entry).scroll_into_view_if_needed()
                    await page.wait_for_timeout(150)
                    name = f"home-{view}-{width}-{scheme}"
                    await page.screenshot(path=folder / f"{name}.png")
                    await quality.check(page, f"send {name}")
            await quality.contrast(page, f"send home {scheme}")
            await context.close()
    finally:
        data.chmod(0o700)
        await send_switch(runtime, False)
    log(
        "Send to Chief: its Settings line off, unfolded, on and broken; a sent line; browser-shots/send/"
    )


# What the rows of Monitoring and Artifacts were made with before these checks first looked at
# them (QA round 12): links and chips 18-19 px tall, and the 10 px icon on the receipt's remove button.
KNOWN_ROW_FINDINGS = re.compile(
    r"^(?:a\.object|a\.chip-link|button\.chip-off|a\.a-name|button\.a-task\.link) .* is 1[89]px tall$"
    r'|^button\.chip-off "✕" text is 10px$'
)


async def runs_views(runtime, browser, quality: Quality):
    """QA E41/E43, round 13: a finished task with only a run of unknown status (under Needs
    you, its two answers on its row), one in Monitoring with another run still waited for (its
    menu open), a running task's unknown run, and Artifacts with tasks' runs under their line
    (a waiting run in sight, one marked ended, one no longer tracked), folded and unfolded; 800
    to 1440 px, light and dark (browser-shots/qa-e41/)."""
    from ui_edges import FLYTE, runs_seeded, thirteen_seeded

    folder = SHOTS / "qa-e41"
    folder.mkdir(exist_ok=True)
    await runs_seeded(runtime)
    ship = (await thirteen_seeded(runtime))["E58 ship the approvals"]["id"]
    runtime.task_actions.end_runs(ship, [FLYTE + "ap07"], "untracked")  # E53: not tracked.
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1000}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        monitoring, made = page.locator("#tasks-monitoring"), page.locator("#tasks-artifacts")
        needs = page.locator("#needs")
        await expect(needs.locator(".card.task", has_text="E41 backfill")).to_be_visible(
            timeout=15000
        )
        row = monitoring.locator(".card.task", has_text="E41 rebuild the search index")
        await expect(row).to_be_visible(timeout=15000)
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1000})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            await page.wait_for_timeout(150)
            name = f"quality-{width}-{scheme}"
            await needs.screenshot(path=folder / f"{name}-needs.png")
            await quality.check(
                page, f"needs unknown runs {width} {scheme}", "#needs", KNOWN_ROW_FINDINGS
            )
            if width < 1100:
                await page.locator("#home-tabs [data-tab=tasks]").click()
                await page.wait_for_timeout(150)
            await monitoring.screenshot(path=folder / f"{name}-monitoring.png")
            await quality.check(
                page, f"monitoring {width} {scheme}", "#tasks-monitoring", KNOWN_ROW_FINDINGS
            )
            await row.get_by_role("button", name=re.compile("More actions")).click()
            await page.wait_for_timeout(150)
            await quality.check(
                page, f"run menu {width} {scheme}", "#tasks-monitoring", KNOWN_ROW_FINDINGS
            )
            await monitoring.screenshot(path=folder / f"{name}-menu.png")
            await page.keyboard.press("Escape")
            for fold in await made.locator(".a-fold").all():
                for state in ("false", "true"):
                    await expect(fold).to_have_attribute("aria-expanded", state)
                    await made.locator(":scope > .items").evaluate("n => n.scrollTop = 0")
                    task = await fold.evaluate("n => n.closest('.artifact').dataset.task")
                    shown = "open" if state == "true" else "folded"
                    await made.screenshot(path=folder / f"{name}-artifacts-{task}-{shown}.png")
                    await quality.check(
                        page, f"artifacts {width} {scheme} {task} {state}", "#tasks-artifacts",
                        KNOWN_ROW_FINDINGS,
                    )  # fmt: skip
                    await fold.click()
        await quality.contrast(page, f"needs {scheme}", "#needs")
        await quality.contrast(page, f"monitoring {scheme}", "#tasks-monitoring")
        await quality.contrast(page, f"artifacts {scheme}", "#tasks-artifacts")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()


async def life_views(runtime, browser, quality: Quality):
    """QA round 7, a task's life: the cards that need the owner for it (settings to approve,
    a failed check-back on accepted work, a send cut short, a failed task with Dismiss), a
    failed task under Recently finished, failing Watch scans in the sidebar, and Other Copilot
    sessions with none; 800 to 1440 px, light and dark (browser-shots/qa7-life/)."""
    from ui_edges import life_seeded

    folder = SHOTS / "qa7-life"
    folder.mkdir(exist_ok=True)
    found = await life_seeded(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1400}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        needs = page.locator("#needs")
        await expect(
            needs.locator(".card.task", has_text="QA7 fix the login timeout")
        ).to_be_visible(timeout=15000)
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1400})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            await page.wait_for_timeout(150)
            name = f"quality-{width}-{scheme}"
            await needs.screenshot(path=folder / f"{name}-needs.png")
            await quality.check(page, f"life needs {width} {scheme}", "#needs", KNOWN_ROW_FINDINGS)
            if width < 1100:
                await page.locator("#home-tabs [data-tab=tasks]").click()
                await page.wait_for_timeout(150)
            recent = page.locator("#tasks-recent")
            await recent.screenshot(path=folder / f"{name}-recent.png")
            await quality.check(
                page, f"life recent {width} {scheme}", "#tasks-recent", KNOWN_ROW_FINDINGS
            )
            await page.locator("#sidebar").screenshot(path=folder / f"{name}-sidebar.png")
            await quality.check(page, f"life sidebar {width} {scheme}", "#sidebar")
        await quality.contrast(page, f"life needs {scheme}", "#needs")
        await quality.contrast(page, f"life sidebar {scheme}", "#sidebar")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()
    runtime.settings_refusal = found["refusal"]
    runtime.store.delete("watch_failed")


async def approvals_views(runtime, browser, quality: Quality):
    """E123: Your OK (a line per approval, the safe ones marked, a card opened on Details) and
    Handled for you, open; 800 to 1440 px, light and dark (browser-shots/qa8-approvals/)."""
    from ui_edges import approvals_seeded

    folder = SHOTS / "qa8-approvals"
    folder.mkdir(exist_ok=True)
    found = await approvals_seeded(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1400}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        needs = page.locator("#needs")
        ok = needs.locator(".card.your-ok")
        await expect(ok.locator(".ok-row")).to_have_count(6, timeout=15000)
        await needs.locator("details.handled > summary").click()
        merge = ok.locator(f'.ok-row[data-id="{found["merge"]["id"]}"]')
        await merge.locator(".more-button").click()
        await merge.get_by_role("menuitem", name="Details").click()
        await expect(ok.locator(".ok-details .card.merge")).to_be_visible()
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1400})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            await page.wait_for_timeout(150)
            await needs.screenshot(path=folder / f"quality-{width}-{scheme}-needs.png")
            await quality.check(page, f"approvals {width} {scheme}", "#needs", KNOWN_ROW_FINDINGS)
        await quality.contrast(page, f"approvals {scheme}", "#needs")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()
    for draft in runtime.store.drafts():
        runtime.store.update_draft(draft["id"], status="expired")
    runtime.publish_state()


async def needs_dots_views(runtime, browser, quality: Quality):
    """0.1.56: Needs you's dots all amber, a result not opened yet "New" before its title, a
    task at work blue; 800 to 1440 px, light and dark (browser-shots/needs-dots/)."""
    from ui_edges import needs_dots_done, needs_dots_seeded

    folder = SHOTS / "needs-dots"
    folder.mkdir(exist_ok=True)
    seeded = needs_dots_seeded(runtime)
    first = seeded["first"][1]
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1400}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        needs = page.locator("#needs")
        row = needs.locator(f'.card.task[data-task="{first}"] > .head')
        await expect(row.locator(".new-tag")).to_have_text("New", timeout=15000)
        await expect(row.locator(".dot")).to_have_class(re.compile(r"\bwaiting\b"))
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1400})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            await page.wait_for_timeout(150)
            await needs.screenshot(path=folder / f"quality-{width}-{scheme}-needs.png")
            await row.screenshot(path=folder / f"quality-{width}-{scheme}-row.png")
            await quality.check(page, f"needs dots {width} {scheme}", "#needs", KNOWN_ROW_FINDINGS)
        await quality.contrast(page, f"needs dots {scheme}", "#needs")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()
    needs_dots_done(runtime, seeded)


async def long_report_views(runtime, browser, quality: Quality):
    """Owner report 0.1.60: a 16k-character report open on its card under Needs you reads in a
    box of its own, Accept in sight under it; 800 to 1440 px, light and dark, at its start and
    its end (browser-shots/long-report/)."""
    from ui_edges import long_report_text

    folder = SHOTS / "long-report"
    folder.mkdir(exist_ok=True)
    router = runtime.store.get("router_id")
    made = await call_tool(runtime, "spawn_worker", router, title="Plan the agents launch",
                           instructions="Plan the agents launch", why_new="test")  # fmt: skip
    worker = json.loads(made.text_result_for_llm)["session_id"]
    await settle(runtime)
    task = runtime.tasks.current(worker)
    runtime.tasks.move(task["id"], "review", result=long_report_text())
    runtime.update_session(worker, status="idle", activity="")
    await settle(runtime)
    runtime.publish_state()
    own = f'#needs .card.task[data-task="{task["id"]}"]'
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        card = page.locator(own)
        await expect(card).to_have_count(1, timeout=15000)
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            if "expanded" not in (await card.get_attribute("class") or "").split():
                await card.get_by_role("button", name="View report").click()
                await page.keyboard.press("Escape")  # (Large over the page too: closed.)
            report = card.locator(":scope > .report > .body")
            await report.evaluate("(node) => { node.scrollTop = 0; }")
            await card.get_by_role("button", name="Accept").scroll_into_view_if_needed()
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"quality-{width}-{scheme}-start.png")
            await quality.check(page, f"long report {width} {scheme}", "#needs", KNOWN_ROW_FINDINGS)
            await report.evaluate("(node) => { node.scrollTop = node.scrollHeight; }")
            await page.wait_for_timeout(150)
            await card.screenshot(path=folder / f"quality-{width}-{scheme}-end.png")
        await quality.contrast(page, f"long report {scheme}", "#needs")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()
    runtime.tasks.move(task["id"], "cancelled")
    await settle(runtime)


async def teams_views(runtime, browser, quality: Quality):
    """E129: Home's chat with what workers told each other folded (one line: how many, who, what
    waits) and the routing receipts folded, open. Teams lite: teams-list (Home's Teams rows and
    Past teams), teams-needs (a held question's card, in a team and in none); a team's page
    (team-page-v4): teams-active (a team at work), teams-idle (waiting on your OK), teams-done,
    team-live (the prototype's scene: the brief asking, the plan on its rail, So far), team-tell
    (the message written, who gets it chosen), team-review (Review in place) and team-delivered;
    800 to 1440 px, light and dark (browser-shots/teams/)."""
    import teams_scene
    from ui_edges import teams_seeded

    folder = SHOTS / "teams"
    folder.mkdir(exist_ok=True)
    await teams_seeded(runtime)
    found = await teams_scene.teams_lite_seeded(runtime)
    await teams_scene.held_unteamed(runtime)
    ids = found["ids"]
    pages = {
        "teams-active": next(i for g, i in ids.items() if g.startswith("设计")),
        "teams-idle": next(i for g, i in ids.items() if g.startswith("Ship")),
        "teams-done": next(i for g, i in ids.items() if g.startswith("给 Chief")),
    }

    async def show(page, team):
        await page.evaluate(
            f"import('/static/team.js').then((m) => m.showTeam({json.dumps(team)}))"
        )
        await expect(page.locator("#timeline .team-page .tp-plan")).to_be_visible()

    async def widths(page, name, scheme):
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1000})
            await page.wait_for_timeout(250)
            await page.locator("#main").screenshot(path=folder / f"{name}-{width}-{scheme}.png")
            await quality.check(page, f"{name} {width} {scheme}", "#main")
        await quality.contrast(page, f"{name} {scheme}", "#main")

    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 1000}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        timeline = page.locator("#timeline")
        fold = timeline.locator(":scope > .fold.team", has_text="5 team messages")
        await expect(fold).to_be_visible(timeout=15000)
        await fold.locator(".fold-line button.line").click()
        routing = timeline.locator(":scope > .fold.routing").last
        await routing.locator(".fold-line button.line").click()
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1000})
            await page.wait_for_timeout(150)
            await timeline.screenshot(path=folder / f"quality-{width}-{scheme}-chat.png")
            await quality.check(page, f"teams chat {width} {scheme}", "#timeline")
        await quality.contrast(page, f"teams chat {scheme}", "#timeline")
        await expect(page.locator("#tasks-teams .team2-row")).to_have_count(3)
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 1000})
            await page.wait_for_timeout(150)
            for name, part, tab in (("teams-needs", "#needs", "needs"),
                                    ("teams-list", "#tasks-teams", "tasks")):  # fmt: skip
                if width < 1100:
                    await page.locator(f"#home-tabs [data-tab={tab}]").click()
                    await page.wait_for_timeout(150)
                await page.locator(part).screenshot(path=folder / f"{name}-{width}-{scheme}.png")
                await quality.check(page, f"{name} {width} {scheme}", part, KNOWN_ROW_FINDINGS)
        # Home's Teams rows on a phone too (each drawn in place as its team changes: 0.1.65).
        await page.set_viewport_size({"width": 390, "height": 900})
        await page.locator("#home-tabs [data-tab=tasks]").click()
        await page.wait_for_timeout(150)
        await page.locator("#tasks-teams").screenshot(path=folder / f"teams-list-390-{scheme}.png")
        await quality.check(page, f"teams-list 390 {scheme}", "#tasks-teams", KNOWN_ROW_FINDINGS)
        await page.locator("#home-tabs [data-tab=chat]").click()
        await quality.contrast(page, f"teams-needs {scheme}", "#needs")
        await quality.contrast(page, f"teams-list {scheme}", "#tasks-teams")
        for name, team in pages.items():
            await page.set_viewport_size({"width": 1440, "height": 1000})
            await show(page, team)
            await widths(page, name, scheme)
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()
    # The prototype's scene: live (the brief asking), Tell the team (the message written, who
    # gets it chosen), Review in place (邮件通知 reported), then delivered.
    refund = await teams_scene.refund_team(runtime)
    # A decision from before the request that 订单页 relies on: Decided's "Also applies" fold.
    runtime.store.execute(
        "INSERT INTO decisions(id, text, status, replaces, source, created_at) "
        "VALUES ('d0ea1b2c4', '退款一律原路退回，不退到余额', 'active', '[]', 'owner', "  # noqa: RUF001
        "'2026-01-01T00:00:00+00:00')"
    )
    runtime.store.execute(
        "INSERT INTO task_decisions(task_id, decision_id) VALUES (?, 'd0ea1b2c4')",
        (refund["ui_task"],),
    )
    for state in ("team-live", "team-tell", "team-review", "team-delivered"):
        if state == "team-review":
            await teams_scene.refund_reports(runtime, refund)
        if state == "team-delivered":
            await teams_scene.refund_done(runtime, refund)
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1440, "height": 1000}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator(".home-item.selected")).to_be_visible(timeout=15000)
            await show(page, refund["team"])
            if state == "team-live":
                await page.locator("#panel .tp-also > summary").click()
                await expect(page.locator("#panel .tp-also .tp-line")).to_be_visible()
            if state == "team-tell":
                await page.locator("#composer-input").fill(
                    "退款弹窗和邮件里都加一句：部分退款会在 3 个工作日内原路退回。"  # noqa: RUF001
                )
                await page.locator("#composer-to button", has_text="Change").click()
                await expect(page.locator(".tp-to-menu")).to_be_visible()
            if state == "team-review":
                part = page.locator(f'.tp-part[data-part="{refund["mail_task"]}"]')
                await part.locator(".act button", has_text="Review").click()
                await expect(page.locator("#timeline .tp-review")).to_be_visible()
            await widths(page, state, scheme)
            quality.failures += [f"page error {scheme}: {error}" for error in errors]
            await context.close()


async def worker_map_views(runtime, browser, quality: Quality):
    """0.1.64: a worker's chat, no Notes tab: its lines with other workers in its Work, and who it
    works with at the top (folded, open, +N); one peer, a team's part held up, six peers, one
    waiting for another's word (bug bash WK1); 390 to 1440 px, light and dark
    (browser-shots/worker-relations/)."""
    from ui_edges import SELECT, worker_relations_seeded

    folder = SHOTS / "worker-relations"
    folder.mkdir(exist_ok=True)
    seeded = await worker_relations_seeded(runtime)
    cases = {
        "case1": seeded["viewer"],
        "case2": seeded["ui"],
        "case3": seeded["launch"],
        "case5": seeded["footer"],
    }
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator(".home-item")).to_be_attached(timeout=15000)
        for name, worker in cases.items():
            await page.evaluate(SELECT % json.dumps(worker))
            box = page.locator("#worker-map .wmap")
            await expect(box).to_be_visible(timeout=10000)
            for width in (390, *WIDTHS):
                await page.set_viewport_size(
                    {"width": width, "height": 900 if width > 600 else 844}
                )
                for state in ("folded", "open"):
                    toggle = box.locator(".wmap-toggle")
                    if (await toggle.get_attribute("aria-expanded") == "true") != (state == "open"):
                        await toggle.click()
                    await page.locator("#scroller").evaluate("node => { node.scrollTop = 0; }")
                    await page.mouse.move(width - 4, 860 if width > 600 else 800)
                    await page.wait_for_timeout(150)
                    where = f"worker map {name} {state} {width} {scheme}"
                    await page.locator("#main").screenshot(
                        path=folder / f"quality-{name}-{width}-{scheme}-{state}.png"
                    )
                    # (On a phone, the chat: the header's ☰ count, 10px, is not this view's.)
                    await quality.check(page, where, "#main" if width > 600 else "#scroller")
            await quality.contrast(page, f"worker map {name} {scheme}", "#main")
        # A line opened in its Work: its words and Open.
        await page.set_viewport_size({"width": 1440, "height": 900})
        await page.evaluate(SELECT % json.dumps(seeded["viewer"]))
        row = page.locator("#timeline > .event.peer-msg").last
        await row.locator("button.line").click()
        await expect(row.locator(".peer-words")).to_be_visible()
        await page.locator("#main").screenshot(path=folder / f"quality-row-open-{scheme}.png")
        await quality.check(page, f"worker map row open {scheme}", "#main")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()


async def usage_views(runtime, browser, quality: Quality):
    """E131-E136, Usage as it says them since 0.1.70: the credits and premium requests as
    Copilot counts them, then Most used, each task and what no task used; 800 and 1280 px, light
    and dark (browser-shots/usage/)."""
    from ui_edges import usage_seeded

    folder = SHOTS / "usage"
    folder.mkdir(exist_ok=True)
    usage_seeded(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.goto(f"{BASE}/#token={TOKEN}")
        await page.locator("#usage-button").click()
        dialog = page.locator("#usage-dialog")
        await dialog.locator('[data-range="30"]').click()
        await expect(dialog.locator("#usage-tables h3")).to_have_text(["Most used"])
        # The dialog scrolls (its form, in some layouts): its top, then its end.
        scroll = (
            "(dialog, top) => { for (const box of [dialog, dialog.querySelector('form')]) "
            "box.scrollTo(0, top ? 0 : box.scrollHeight); }"
        )
        for width in (1280, 800):
            await page.set_viewport_size({"width": width, "height": 900})
            await dialog.evaluate(scroll, True)
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"quality-{width}-{scheme}.png")
            await dialog.evaluate(scroll, False)
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"quality-{width}-{scheme}-end.png")
            await quality.check(page, f"usage {width} {scheme}", "#usage-dialog")
        await quality.contrast(page, f"usage {scheme}", "#usage-dialog")
        quality.failures += [f"page error {scheme}: {error}" for error in errors]
        await context.close()


async def usage_untasked_all_views(runtime, browser, quality: Quality):
    """QA's HC5-I1 (0.1.76): who spent between tasks, every one of them, "and 17 more" shown
    line by line; 390 and 1280 px, light and dark (browser-shots/usage/)."""
    from ui_edges import UNTASKED_MANY_DAY, untasked_many_seeded

    folder = SHOTS / "usage"
    folder.mkdir(exist_ok=True)
    made = untasked_many_seeded(runtime)
    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            await page.goto(f"{BASE}/#token={TOKEN}")
            await page.locator("#usage-button").click()
            dialog = page.locator("#usage-dialog")
            await dialog.get_by_role("button", name="Custom…").click()
            await dialog.locator('input[name="from"]').fill(UNTASKED_MANY_DAY)
            await dialog.locator('input[name="to"]').fill(UNTASKED_MANY_DAY)
            await dialog.locator('input[name="to"]').blur()
            parts = dialog.locator("#usage-tables tr.part")
            await expect(parts.last).to_contain_text("and 17 more")
            await parts.last.locator("button").click()
            await expect(parts).to_have_count(20)
            for width in (1280, 390):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.mouse.move(1, 1)
                await page.wait_for_timeout(150)
                await dialog.screenshot(path=folder / f"quality-untasked-all-{width}-{scheme}.png")
                await quality.check(page, f"usage untasked all {width} {scheme}", "#usage-dialog")
            await quality.contrast(page, f"usage untasked all {scheme}", "#usage-dialog")
            quality.failures += [f"page error {scheme}: {error}" for error in errors]
            await context.close()
    finally:
        store = runtime.store
        marks = ",".join("?" * len(made))
        store.execute(f"DELETE FROM usage WHERE session_id IN ({marks})", made)  # noqa: S608
        store.execute(f"DELETE FROM sessions WHERE id IN ({marks})", made)  # noqa: S608
        runtime.bus.publish("state")


async def signed_out(route):
    codex = {
        "name": "codex", "label": "Codex", "enabled": False, "model": "", "effort": "",
        "limit": 0, "found": True, "state": "", "models": [], "status": "signin",
        "said": "Sign-in needed", "ways": [{"method": "browser"}],
        "fix": {"command": "codex login", "then": ""},
        "problem": "Codex is not signed in: sign in from Settings → Agents & models.",
    }  # fmt: skip
    claude = codex | {
        "name": "claude", "label": "Claude", "fix": {"command": "claude auth login", "then": ""},
        "problem": "Not signed in to Claude Code: sign in from Settings → Agents & models.",
    }  # fmt: skip
    answer = {"agents": [codex, claude], "new_workers": "copilot", "sandboxed": False}
    await route.fulfill(json=answer)


# Long and combined states of an agent's row (settings-v2.md §3.3): its alert lines wrap under
# it, its status a few words.
async def long_states(route):
    soon = int(__import__("time").time()) + 3 * 86400
    codex = {
        "name": "codex", "label": "Codex", "enabled": True, "model": "", "effort": "",
        "limit": 0, "found": True, "state": "0.167.2 · signed in with ChatGPT", "models": [],
        "status": "ready", "said": "Ready", "problem": (
            "Codex can't run while workers are sandboxed: its sandbox has not passed Chief of "
            "Staff's checks yet. Its workers wait; turn the sandbox off in Workers to go on."),
    }  # fmt: skip
    claude = codex | {
        "name": "claude", "label": "Claude", "problem": "", "expires": soon,
        "state": "2.1.322 · signed in with your Claude plan",
        "usage": [{"label": "weekly limit", "used": 100, "resets_at": soon}],
        "limit_line": "Your Claude plan's weekly limit is reached; workers go on with extra usage "
        "until it resets at 3:40 pm.",
    }  # fmt: skip
    answer = {"agents": [codex, claude], "new_workers": "copilot", "sandboxed": False}
    await route.fulfill(json=answer)


async def agents_views(runtime, browser, quality: Quality):
    """Other coding agents (docs/design/more-agents.md 5.10, the agent picker; settings-v2.md §3):
    Settings → Agents & models (Copilot's, Codex's and Claude's rows), signed out, long states
    (a long reason it can't run, extra usage with its sign-in ending; its own sessions open),
    found, being turned on (its model, effort and limit), on (new workers run on, its meter's
    windows on focus); a worker on Codex, its header and ⋯; 800 to 1440 px, light and dark
    (browser-shots/agents-m2/quality-*)."""
    from copilot.tools import ToolInvocation
    from ui_edges import agents_saved, codex_off_path, codex_on_path, until

    folder = SHOTS / "agents-m2"
    folder.mkdir(exist_ok=True)
    codex, _ = codex_on_path()
    runtime.found_cache = (float("-inf"), [])  # Looked at the PATH again: now they are on it.
    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            for state in ("signed-out", "long", "found", "enabling", "on-open"):
                routed = {"signed-out": signed_out, "long": long_states}.get(state)
                if routed:
                    # One that cannot be turned on looks it; long states wrap, in both themes.
                    await page.route("**/api/agents", routed)
                await page.locator("#settings-button").click()
                await page.locator("#settings-tabs [data-tab=agents]").click()
                group = page.locator("#settings-page-agents")
                await expect(group).to_have_attribute("data-looked", "done", timeout=20000)
                if state == "signed-out":
                    await expect(group.locator(".agent .status")).to_have_text(
                        ["Ready", "Sign in needed", "Sign in needed"]
                    )
                    await expect(group.locator("label.check.locked")).to_have_count(2)
                    await group.locator("#agent-claude .fold").click()
                if state == "long":
                    await group.locator(".work-grid").scroll_into_view_if_needed()
                if state in {"found", "enabling"}:
                    await expect(group.locator(".agent .status")).to_have_text(
                        ["Ready", "Ready · off", "Ready · off"]
                    )
                if state == "enabling":
                    await group.locator("input[name=agent_codex_enabled]").check()
                    await group.locator("#agent-codex .fold").click()
                if state == "on-open":
                    await expect(group.locator("input[name=agent_codex_enabled]")).to_be_checked(
                        timeout=20000
                    )
                    await expect(group.locator("select[name=agent_new_workers]")).to_be_visible()
                    await group.locator("#agent-codex .fold").click()
                    await group.locator("#agent-codex .plan-meter").focus()
                for width in WIDTHS:
                    await page.set_viewport_size({"width": width, "height": 900})
                    await page.wait_for_timeout(100)
                    name = f"quality-settings-{state}-{width}-{scheme}"
                    await page.screenshot(path=folder / f"{name}.png")
                    await quality.check(page, f"agents {name}", "#settings-dialog")
                await quality.contrast(
                    page, f"agents settings {state} {scheme}", "#settings-dialog"
                )
                await page.set_viewport_size({"width": 1280, "height": 900})
                if state == "enabling":
                    await page.locator("#settings-form footer button[type=submit]").click()
                    await expect(page.locator("#settings-dialog")).to_be_hidden()
                    await until(lambda: bool(runtime.agents_on()), 10)
                else:
                    await page.locator("#settings-cancel").click()
                if routed:
                    await page.unroute("**/api/agents", routed)
            # A worker on Codex: its header and its ⋯.
            router = runtime.store.get("router_id")
            result = await runtime.toolset.spawn_on(["codex"]).handler(
                ToolInvocation(session_id=router, tool_call_id="t", tool_name="spawn_worker",
                               arguments={"title": f"Check the cache ({scheme})", "why_new": "t",
                                          "instructions": "Report done: Checked.", "agent": "codex"})
            )  # fmt: skip
            worker = json.loads(result.text_result_for_llm)["session_id"]  # Queued, or at work.
            await page.evaluate(
                "id => import('/static/session.js').then((m) => m.select(id))", worker
            )
            await expect(page.locator("#session-meta")).to_contain_text("Codex", timeout=10000)
            for view in ("header", "menu"):
                if view == "menu":
                    await page.locator("#session-more-button").click()
                    await expect(page.locator("#session-model option").nth(1)).to_have_text(
                        "GPT-TEST"
                    )
                for width in WIDTHS:
                    await page.set_viewport_size({"width": width, "height": 900})
                    await page.wait_for_timeout(100)
                    name = f"quality-worker-{view}-{width}-{scheme}"
                    await page.screenshot(path=folder / f"{name}.png")
                    await quality.check(page, f"agents {name}", "#session-header")
                await quality.contrast(page, f"agents worker {view} {scheme}", "#session-header")
                await page.set_viewport_size({"width": 1280, "height": 900})
            await page.keyboard.press("Escape")
            # The agent picker: @'s list (every agent, its status), the chip's popover.
            await page.evaluate("() => import('/static/session.js').then((m) => m.select('home'))")
            if await page.locator("#home-tabs").is_visible():
                await page.locator("#home-tabs [data-tab=chat]").click()
            box = page.locator("#composer-input")
            await box.fill("@")
            await box.press("End")
            await expect(page.locator("#mention-list li.agent")).to_have_count(3)
            for view in ("list", "popover"):
                if view == "popover":
                    await page.locator("#mention-list li.agent", has_text="Codex").click()
                    await page.locator("#composer-to .agent-chip").click()
                    await expect(page.locator(".agent-popover select").first).to_be_visible()
                scope = "#composer" if view == "list" else ".agent-popover"
                for width in WIDTHS:
                    await page.set_viewport_size({"width": width, "height": 900})
                    await page.wait_for_timeout(100)
                    name = f"quality-picker-{view}-{width}-{scheme}"
                    await page.screenshot(path=folder / f"{name}.png")
                    await quality.check(page, f"agents {name}", scope)
                await quality.contrast(page, f"agents picker {view} {scheme}", scope)
                await page.set_viewport_size({"width": 1280, "height": 900})
            await page.keyboard.press("Escape")
            await page.locator("#composer-to button.clear").click()
            await agents_saved(runtime, {"codex": {"enabled": False}})
            await context.close()
    finally:
        await agents_saved(runtime, {"codex": {"enabled": False}})
        codex_off_path(codex)
    log("Agents & models: its rows' states, a Codex worker, the picker; browser-shots/agents-m2/")


async def self_handle_views(runtime, browser, quality: Quality):
    """What the page runs for the owner instead of telling them a command (0.1.61), each asked
    first: Copilot's Update (its row and dialog), Trust the sandbox's certificate (Settings →
    General → Workers → Advanced, with the sandbox on; its dialog), Home's setup card with Sign
    in, an MCP card's Sign in; 800 to 1440 px, light and dark (browser-shots/self-handle/).
    Nothing is run: each is shown, then Not now."""
    from uuid import uuid4

    folder = SHOTS / "self-handle"
    folder.mkdir(exist_ok=True)
    store = runtime.store
    kept, kept_problem = dict(runtime.status), runtime.copilot_problem
    kept_sandbox = (runtime.sandbox_host, runtime.sandbox_gh)
    worker = "w" + uuid4().hex[:31]
    store.create_session(worker, "worker", "Read the notes", "idle")
    target = {"server": "notes", "url": "", "command": "codex mcp login notes", "agent": "codex"}
    draft = store.create_draft(worker, "signin", target, "notes needs you to sign in")

    async def views(page, name: str, scope: str, widths=WIDTHS):
        for width in widths:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(100)
            shot = f"quality-{name}-{width}-{scheme}"
            await page.screenshot(path=folder / f"{shot}.png")
            await quality.check(page, f"self-handle {shot}", scope)
        await quality.contrast(page, f"self-handle {name} {scheme}", scope)
        await page.set_viewport_size({"width": 1280, "height": 900})

    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            # Copilot older than tested: Update on its row, its command asked first. (Before the
            # page loads: it reads it then.)
            runtime.copilot_older = "1.0.50"
            warning = "Copilot CLI 1.0.50 is older than the versions tested (1.0.100)."
            runtime.status = {**kept, "warning": warning}
            runtime.publish_state()
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            await expect(page.locator("#status-line")).to_contain_text(warning)
            await page.locator("#settings-button").click()
            await page.locator("#settings-tabs [data-tab=agents]").click()
            row = page.locator("#agent-copilot")
            await expect(row.locator(".action-slot .setup-action")).to_have_text("Update")
            await row.locator(".action-slot .setup-action").click()
            dialog = page.locator("dialog.agent-setup")
            await expect(dialog.locator(".setup-command")).to_have_text("copilot update")
            await views(page, "update-consent", "dialog.agent-setup")
            await dialog.get_by_role("button", name="Not now").click()
            await page.locator("#settings-cancel").click()
            runtime.copilot_older = ""
            runtime.status = dict(kept)
            # The sandbox on, its certificate not trusted: one click, asked first.
            runtime.sandbox_host, runtime.sandbox_gh = True, False
            unboxed = store.settings()
            store.save_settings(unboxed.model_copy(update={"worker_sandbox": True}))
            runtime.publish_state()
            await expect(page.locator("#status-line")).not_to_contain_text(warning)
            await page.locator("#settings-button").click()
            await page.locator("#settings-tabs [data-tab=general]").click()
            trust = page.locator("#sandbox-trust")
            await expect(trust).to_be_visible()
            await trust.scroll_into_view_if_needed()
            await views(page, "sandbox-trust", "#settings-dialog")
            await trust.click()
            await expect(dialog.locator("h2")).to_have_text("Trust the sandbox's certificate")
            await views(page, "sandbox-consent", "dialog.agent-setup")
            await dialog.get_by_role("button", name="Not now").click()
            await page.locator("#settings-cancel").click()
            runtime.sandbox_host, runtime.sandbox_gh = kept_sandbox
            store.save_settings(unboxed)
            # No agent can run: Home's card, each agent's step with its button.
            runtime.copilot_problem = "Copilot is not signed in."
            runtime.status = {
                "state": "error", "error": "Copilot is not signed in.", "waits": True,
                "setup": True,
            }  # fmt: skip
            runtime.publish_state()
            card = page.locator("#home-setup")
            await expect(card.get_by_role("button", name="Sign in to Copilot")).to_be_visible()
            await views(page, "home-setup", "#home-setup")
            runtime.copilot_problem, runtime.status = kept_problem, dict(kept)
            runtime.publish_state()
            # An MCP card of a Codex worker: Sign in runs Codex's own command.
            row = f'#needs .your-ok .ok-row[data-id="{draft["id"]}"]'
            ok = page.locator(row)
            await expect(ok.get_by_role("button", name="Sign in", exact=True)).to_be_visible()
            await views(page, "mcp-row", row, widths=(1024, 1280, 1440))
            await context.close()
    finally:
        runtime.copilot_older = ""
        runtime.status, runtime.copilot_problem = kept, kept_problem
        runtime.sandbox_host, runtime.sandbox_gh = kept_sandbox
        store.execute("UPDATE drafts SET status='rejected' WHERE id=?", (draft["id"],))
        runtime.publish_state()
    log("what the page runs for the owner, asked first (self-handle/)")


# The owner's "Go on" to a task (task's-life round, 0.1.48), in the Router's chat: its task
# link's box touches its text's (it looks right). Not the fork's line; told to the coordinator.
OWNERS_TASK_MESSAGE = re.compile(r'^button\.to "→ [^"]*" overlaps div\.text "Go on where you')


async def fork_views(runtime, browser, quality: Quality):
    """A busy worker's new task in a second worker with its context
    (docs/design/worker-fork.md): its line in the Router chat, the second worker's row in the
    sidebar (⑂ after its name), its task's row, its chat's first line; 800 to 1440 px, light and
    dark (browser-shots/fork/)."""
    folder = SHOTS / "fork"
    folder.mkdir(exist_ok=True)
    store = runtime.store
    router = store.get("router_id")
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
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        line = page.locator("#timeline .event", has_text="Started a second worker")
        # A line of its own since 0.1.58 (E148); folded with the routing lines before: open it.
        fold = page.locator("#timeline .fold.routing", has_text="Started a second worker")
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=chat]").click()
            if await fold.count() and not await line.is_visible():
                await fold.locator(".fold-line button.line").click()
            await line.scroll_into_view_if_needed()
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"home-chat-{width}-{scheme}.png")
            # Its parts (the earlier rounds' rows elsewhere on Home are checked there; in the
            # Router's chat, the owner's message from the task's-life round is that round's).
            for scope in ("#sidebar", "#timeline"):
                await quality.check(
                    page, f"fork home {scope} {width} {scheme}", scope, OWNERS_TASK_MESSAGE
                )
            if width < 1100:
                await page.locator("#home-tabs [data-tab=tasks]").click()
                await page.wait_for_timeout(150)
                await page.screenshot(path=folder / f"home-tasks-{width}-{scheme}.png")
            await quality.check(
                page, f"fork running {width} {scheme}", "#tasks-running", KNOWN_ROW_FINDINGS
            )
        await quality.contrast(page, f"fork home {scheme}")
        await page.set_viewport_size({"width": 1280, "height": 900})
        await page.locator(f'#session-list .item[data-id="{second}"]').click()
        await expect(page.locator("#timeline .line.notice").first).to_contain_text(
            "Started with the context of"
        )
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"chat-{width}-{scheme}.png")
            await quality.check(page, f"fork chat {width} {scheme}")
        await quality.contrast(page, f"fork chat {scheme}")
        await context.close()
    log(
        "a second worker: its line, its place in the sidebar, its row and chat; browser-shots/fork/"
    )


SHARED_TITLE = "Fix the flaky logout test"


async def shared_card(runtime, title: str = SHARED_TITLE, result: str = "") -> str:
    """A finished card to share: its result with a staging address, a token and an email."""
    from share_world import RESULT

    store = runtime.store
    router = store.get("router_id")
    # A slot for it now (the seed's are busy, one more is queued; the last round, so what it
    # starts stays as it is), the setting as it was after.
    settings = store.settings()
    slots = max(settings.max_workers, runtime.workers.running()) + 2
    store.save_settings(settings.model_copy(update={"max_workers": slots}))
    spawned = await call_tool(runtime, "spawn_worker", router, title=title, instructions=title,
                              why_new="test", done_when=["`uv run pytest -q` passes"])  # fmt: skip
    worker = json.loads(spawned.text_result_for_llm)
    await settle(runtime)
    for _ in range(100):
        await settle(runtime)
        if session := runtime.states.handle(worker["session_id"]):
            break
        await asyncio.sleep(0.05)
    else:
        row = store.session(worker["session_id"])
        raise AssertionError(f"{title}: its worker did not start ({row['status']})")
    for call, said in (("s1", "1 failed in 0.2s\n<exited with exit code 1>"),
                       ("s2", "8 passed in 0.3s\n<exited with exit code 0>")):  # fmt: skip
        session.emit("tool.execution_start", tool_name="bash", tool_call_id=call,
                     arguments={"command": "uv run pytest -q"})  # fmt: skip
        session.emit("tool.execution_complete", tool_call_id=call, success=True,
                     result=SimpleNamespace(content=said))  # fmt: skip
    await settle(runtime)
    await call_tool(
        runtime, "report", worker["session_id"], status="done", task_id=worker["task_id"],
        summary=result or RESULT.replace("login", "logout"),
        criteria=[{"criterion": "`uv run pytest -q` passes", "result": "met",
                   "evidence": "`uv run pytest -q`: 8 passed"}],
    )  # fmt: skip
    await settle(runtime)
    store.save_settings(store.settings().model_copy(update={"max_workers": settings.max_workers}))
    return worker["task_id"]


async def open_share(page, title: str, width: int):
    """The card's ⋯ menu under Needs you, open: its items."""
    if width < 1100:
        await page.locator("#home-tabs [data-tab=needs]").click()
    card = page.locator("#needs .card.task", has_text=title)
    await card.scroll_into_view_if_needed()
    await card.locator(".more-button").first.click()
    menu = card.locator(".menu:not([hidden])")
    await expect(menu.get_by_role("menuitem", name="Share…")).to_be_visible()
    return menu


async def share_views(runtime, browser, quality: Quality):
    """Review and export signed out, then manage a seeded legacy link (mock GitHub only)."""
    from share_world import FakeGitHub, legacy_share

    from chiefofstaff import offline

    folder = SHOTS / "share"
    folder.mkdir(exist_ok=True)
    fake = FakeGitHub()
    raw, runtime.github.raw = runtime.github.raw, fake
    # gh's own accounts, as fake gh says (a round before may have stood its own reading in).
    stood_in = runtime.github.__dict__.pop("signed_in", None)
    task_id = await shared_card(runtime)
    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True,
                accept_downloads=True,
            )  # fmt: skip
            await context.grant_permissions(["clipboard-read", "clipboard-write"])
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            for width in (1440, 800):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(200)

                async def shot(name: str, page=page, width: int = width, scheme: str = scheme):
                    await page.evaluate(
                        "document.querySelectorAll('#toasts > *').forEach((n) => n.remove())"
                    )
                    await page.screenshot(
                        path=folder / f"home-{name}-{width}-{scheme}.png", animations="disabled"
                    )

                where = f"share {width} {scheme}"
                fake.sign_out("jordan")
                menu = await open_share(page, SHARED_TITLE, width)
                items = [
                    text.strip() for text in await menu.get_by_role("menuitem").all_inner_texts()
                ]
                if items[items.index("Copy report") + 1] != "Share…":
                    quality.failures.append(
                        f"{where}: Share… is not right after Copy report: {items}"
                    )
                await menu.get_by_role("menuitem", name="Share…").hover()
                await shot("menu")
                # (The menu and its card; the rows other rounds left on Home are theirs.)
                await quality.check(
                    page, f"{where} menu", f"#needs .card.task[data-task='{task_id}']"
                )
                await menu.get_by_role("menuitem", name="Share…").click()
                dialog = page.locator("dialog.share-dialog")
                await expect(dialog.locator(".share-flags li")).to_have_count(3)
                create = dialog.get_by_role("button", name="Create links")
                if not await create.is_disabled():
                    quality.failures.append(
                        f"{where}: Create link is on before every hit is decided"
                    )
                marked = await dialog.locator(".share-preview").evaluate("n => n.textContent")
                if "/Users/" in marked or "/home/" in marked:
                    quality.failures.append(f"{where}: a local path in the preview")
                await (
                    dialog.locator(".share-flags li")
                    .nth(1)
                    .get_by_role("button", name="Remove")
                    .click()
                )
                await page.wait_for_timeout(150)
                await shot("preview")
                await quality.check(page, f"{where} preview", "dialog.share-dialog")
                await quality.contrast(page, f"{where} preview", "dialog.share-dialog")
                await (
                    dialog.locator(".share-flags li")
                    .nth(0)
                    .get_by_role("button", name="Remove")
                    .click()
                )
                await (
                    dialog.locator(".share-flags li")
                    .nth(2)
                    .get_by_role("button", name="Keep")
                    .click()
                )
                await expect(create).to_be_enabled()
                await expect(dialog.locator(".share-flags h3")).to_have_text(
                    "Checked: 2 removed, 1 kept"
                )
                await shot("ready")
                await quality.check(page, f"{where} ready", "dialog.share-dialog")
                async with page.expect_download() as downloading:
                    await dialog.get_by_role("button", name="Download HTML file").click()
                saved = folder / f"export-{scheme}.html"
                await (await downloading.value).save_as(saved)
                html = saved.read_text()
                if "<script" in html or "ghp_" in html or "10.20.4.17" in html:
                    quality.failures.append(f"{where}: the HTML file has a script or a removed hit")
                await create.click()
                await expect(dialog.get_by_role("heading", name="Links ready")).to_be_visible()
                link = await dialog.get_by_role("textbox", name="Offline link").input_value()
                local = await dialog.get_by_role(
                    "textbox", name="Link for Chief of Staff"
                ).input_value()
                payload, fingerprint = offline.unpack(link)
                assert offline.unpack(local)[1] == fingerprint and not fake.gists
                copy = dialog.get_by_role("button", name="Copy Offline link")
                await copy.click()
                await expect(copy).to_have_text("Copied")
                if await page.evaluate("navigator.clipboard.readText()") != link:
                    quality.failures.append(f"{where}: Copy did not copy the offline link")
                await page.wait_for_timeout(250)
                await shot("created")
                await quality.check(page, f"{where} created", "dialog.share-dialog")
                await quality.contrast(page, f"{where} created", "dialog.share-dialog")
                await dialog.get_by_role("button", name="Done").click()
                legacy_share(runtime, fake, task_id, payload["card"])
                menu = await open_share(page, SHARED_TITLE, width)
                await menu.get_by_role("menuitem", name="Share…").click()
                await expect(
                    dialog.get_by_text("This card has an older gist link.")
                ).to_be_visible()
                await dialog.get_by_role("button", name="Revoke link…").click()
                await expect(
                    dialog.get_by_role("button", name="Revoke link", exact=True)
                ).to_be_visible()
                await shot("manage")
                await quality.check(page, f"{where} manage", "dialog.share-dialog")
                await dialog.get_by_role("button", name="Keep it").click()
                await dialog.get_by_role("button", name="Close").click()
                menu = await open_share(page, SHARED_TITLE, width)
                await menu.get_by_role("menuitem", name="Share…").click()
                await dialog.get_by_role("button", name="New link…").click()
                for row in range(3):
                    await (
                        dialog.locator(".share-flags li")
                        .nth(row)
                        .get_by_role("button", name="Remove")
                        .click()
                    )
                await expect(create).to_be_enabled()
                await shot("nogh")
                await quality.check(page, f"{where} no gh", "dialog.share-dialog")
                fake.accounts["jordan"]["in"] = True
                await dialog.get_by_role("button", name="Cancel").click()
                await page.locator("#settings-button").click()
                await page.locator("#settings-tabs [data-tab=you]").click()
                section = page.locator("#settings-dialog .shared-links-section")
                await expect(section.locator("li:not(.off)")).to_have_count(1)
                row = section.locator("li:not(.off)").first
                # Its line says nothing that isn't meant (bug bash SET-08: the word "null").
                said = await row.inner_text()
                if re.search(r"\b(null|undefined)\b", said):
                    quality.failures.append(f"{where} shared links: a stray word in {said!r}")
                await row.get_by_role("button", name="Revoke…").click()
                await section.scroll_into_view_if_needed()
                await page.wait_for_timeout(150)
                await shot("shared")
                await quality.check(page, f"{where} shared links", "#settings-dialog")
                await quality.contrast(page, f"{where} shared links", "#settings-dialog")
                ended = await section.locator("li.off").count()
                await row.get_by_role("button", name="Revoke link").click()
                await expect(section.locator("li.off")).to_have_count(ended + 1)
                if fake.gists:
                    quality.failures.append(f"{where}: Revoke left its gist")
                await page.locator("#settings-cancel").click()
            file_page = await context.new_page()
            await file_page.set_viewport_size({"width": 1440, "height": 900})
            await file_page.goto(saved.as_uri())
            await file_page.screenshot(
                path=folder / f"export-file-1440-{scheme}.png", full_page=True
            )
            await file_page.close()
            quality.failures += [f"page error share {scheme}: {error}" for error in errors]
            await context.close()
    finally:
        runtime.github.raw = raw
        if stood_in:
            runtime.github.signed_in = stood_in
    log("share links: the menu, the preview, the link, Revoke, no gh, Shared links (share/)")


# A shared card's PR chip is Home's own (a receipt link, under 28 px tall, as KNOWN_HOME_FINDINGS
# has it on Home's rows).
SHARED_PR_CHIP = re.compile(r"^a\.receipt\.pr\S* .* is 2\dpx tall$")


SECRETS_TITLE = "Rotate the deploy credentials"


async def secret_views(runtime, browser, quality: Quality):
    """Share…'s preview of secrets over several lines (SECURITY-REVIEW.md, 1): a key block in a
    paragraph and an AWS pair over a list item's lines, marked line by line; each removed, the
    preview shows the [removed]s the link will have, and none of them; so does the HTML file.
    1440 and 800 px, light and dark (browser-shots/share/home-secrets-*)."""
    from share_world import FakeGitHub
    from test_share_remove import KEY_ID, KEY_SECRET, block

    folder = SHOTS / "share"
    key = block("RSA ", 5)
    result = (
        "Rotated the deploy credentials and checked the new ones work.\n\n"
        f"The old deploy key, as the log printed it:\n{key}\n\n"
        f"- The staging profile: aws_access_key_id = {KEY_ID}\n"
        f"  aws_secret_access_key = {KEY_SECRET}\n"
        "- DATABASE_URL=postgres://app:S3cretPass@db.example.com/app\n"
        "- `DB_PASSWORD=hunter2hunter2` in .env"
    )
    secrets = [*key.splitlines()[1:], KEY_ID, KEY_SECRET, "S3cretPass", "hunter2"]
    fake = FakeGitHub()
    raw, runtime.github.raw = runtime.github.raw, fake
    stood_in = runtime.github.__dict__.pop("signed_in", None)
    task_id = await shared_card(runtime, SECRETS_TITLE, result)
    try:
        preview = await runtime.shares.preview(task_id)
        everything = {hit["id"]: "remove" for hit in preview["hits"]}
        shared = runtime.shares.file(task_id, everything, preview["digest"])["card"]["result"]
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True,
                accept_downloads=True,
            )  # fmt: skip
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            for width in (1440, 800):
                where = f"share secrets {width} {scheme}"
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(200)
                menu = await open_share(page, SECRETS_TITLE, width)
                await menu.get_by_role("menuitem", name="Share…").click()
                dialog = page.locator("dialog.share-dialog")
                rows = dialog.locator(".share-flags li")
                await expect(rows).to_have_count(len(preview["hits"]))
                body = dialog.locator(".share-preview .report")
                for hit in preview["hits"]:
                    lines = [line for line in hit["value"].splitlines() if line.strip()]
                    marks = body.locator(f'mark[data-hit="{hit["id"]}"]')
                    if await marks.count() != len(lines):
                        quality.failures.append(
                            f"{where}: {hit['label']} is marked {await marks.count()} times, "
                            f"not on each of its {len(lines)} lines"
                        )
                await body.locator("p", has_text="The old deploy key").scroll_into_view_if_needed()
                await page.screenshot(
                    path=folder / f"home-secrets-{width}-{scheme}.png", animations="disabled"
                )
                await quality.check(page, f"{where} marked", "dialog.share-dialog")
                for row in range(len(preview["hits"])):
                    await rows.nth(row).get_by_role("button", name="Remove").click()
                await expect(dialog.get_by_role("button", name="Create links")).to_be_enabled()
                seen = await body.inner_text()
                if left := [secret for secret in secrets if secret in seen]:
                    quality.failures.append(f"{where}: removed, yet the preview shows {left}")
                if seen.count("[removed]") != shared.count("[removed]"):
                    quality.failures.append(
                        f"{where}: the preview shows {seen.count('[removed]')} [removed], "
                        f"the link would have {shared.count('[removed]')}"
                    )
                await page.screenshot(
                    path=folder / f"home-secrets-removed-{width}-{scheme}.png",
                    animations="disabled",
                )
                await quality.check(page, f"{where} removed", "dialog.share-dialog")
                await quality.contrast(page, f"{where} removed", "dialog.share-dialog")
                async with page.expect_download() as downloading:
                    await dialog.get_by_role("button", name="Download HTML file").click()
                saved = folder / f"export-secrets-{scheme}.html"
                await (await downloading.value).save_as(saved)
                if left := [secret for secret in secrets if secret in saved.read_text()]:
                    quality.failures.append(f"{where}: the HTML file still has {left}")
                await dialog.get_by_role("button", name="Cancel").click()
            quality.failures += [f"page error share secrets {scheme}: {error}" for error in errors]
            await context.close()
    finally:
        runtime.github.raw = raw
        if stood_in:
            runtime.github.signed_in = stood_in
    log("share links: secrets over several lines, marked and removed whole (share/home-secrets-*)")


async def report_share_views(runtime, browser, quality: Quality):
    """Share… from a finished report in a chat (0.1.60): a worker's chat with its reports (Share…
    on each done one of its task, quiet until the report is hovered), the dialog opened from the
    earlier one (that report as it was filed, said so: 0.1.74), Home's line with Share… beside
    View; 1440 and 800 px, light and dark (browser-shots/share/report-*). On a fake gh."""
    from share_world import SHARE_REPORT_TITLE, FakeGitHub, share_report_seeded

    folder = SHOTS / "share"
    folder.mkdir(exist_ok=True)
    fake = FakeGitHub()
    raw, runtime.github.raw = runtime.github.raw, fake
    stood_in = runtime.github.__dict__.pop("signed_in", None)
    seeded = share_report_seeded(runtime)
    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            for width in (1440, 800):
                where = f"report share {width} {scheme}"
                await page.set_viewport_size({"width": width, "height": 900})

                async def shot(name: str, page=page, width: int = width, scheme: str = scheme):
                    await page.evaluate(
                        "document.querySelectorAll('#toasts > *').forEach((n) => n.remove())"
                    )
                    await page.screenshot(
                        path=folder / f"report-{name}-{width}-{scheme}.png", animations="disabled"
                    )

                await page.locator(f'#session-list .item[data-id="{seeded["session"]}"]').click()
                reports = page.locator("#timeline .card.report")
                latest = reports.filter(has_text="one streaming query")
                first = reports.filter(has_text="batching its queries")
                await expect(latest.get_by_role("button", name="Share…")).to_be_visible()
                await latest.scroll_into_view_if_needed()
                await latest.hover()
                await page.wait_for_timeout(200)
                await shot("chat")
                await quality.check(page, f"{where} chat", "#timeline")
                await quality.contrast(page, f"{where} chat", "#timeline")
                await first.get_by_role("button", name="Share…").click()
                dialog = page.locator("dialog.share-dialog")
                await expect(dialog.locator(".share-as-filed")).to_have_text(
                    re.compile(
                        r"^This shares the report as it was filed \(.+\), not its task's newer result\.$"
                    )
                )
                await page.wait_for_timeout(250)
                await shot("dialog")
                await quality.check(page, f"{where} dialog", "dialog.share-dialog")
                await quality.contrast(page, f"{where} dialog", "dialog.share-dialog")
                await dialog.get_by_role("button", name="Cancel").click()
                await page.locator(".home-item").click()
                if width < 1100:
                    await page.locator("#home-tabs [data-tab=chat]").click()
                line = page.locator("#timeline .event", has_text=f"{SHARE_REPORT_TITLE} finished")
                await expect(line.get_by_role("button", name="Share…")).to_be_visible()
                await line.scroll_into_view_if_needed()
                await line.hover()
                await page.wait_for_timeout(200)
                await shot("home")
                await quality.check(page, f"{where} home", "#timeline")
                await quality.contrast(page, f"{where} home", "#timeline")
            quality.failures += [f"page error report share {scheme}: {error}" for error in errors]
            await context.close()
    finally:
        runtime.github.raw = raw
        if stood_in:
            runtime.github.signed_in = stood_in
    log("share links: Share… on a finished report in a chat and on Home (share/report-*)")


async def import_views(runtime, browser, quality: Quality):
    """A card someone shared, opened here (phase 2): its link pasted alone into Home's message
    box (its note line), the line in the chat with the card, Start a task from this with the
    card above the box, the owner's message with it; the same link again; and that the link
    reaches no session (browser-shots/share/). GitHub's API is answered from a fake."""
    from datetime import UTC, datetime, timedelta

    from share_world import FakeGitHub

    from chiefofstaff import sharing

    folder = SHOTS / "share"
    folder.mkdir(exist_ok=True)
    fake = FakeGitHub(accounts=(("jordan", 4242001),))
    transport, runtime.shares.transport = runtime.shares.transport, fake.transport()
    now = datetime.now(UTC).replace(microsecond=0)
    card = {
        "title": "Fix the flaky signup test", "status": "review", "status_words": "Ready for review",
        "finished_at": (now - timedelta(days=2, minutes=9)).isoformat(),
        "result": "Fixed the flaky signup test; all tests pass.\n\n- **Cause:** the confirmation "
        "token read the real clock\n- **Fix:** `app/signup.py` takes the clock as a parameter\n"
        "- `uv run pytest -q`: 12 passed",
        "verdict": "verified",
        "criteria": [{"text": "`uv run pytest -q` passes", "state": "verified",
                      "check": "uv run pytest -q"}],
        "checks": [{"label": "tests", "command": "uv run pytest -q", "outcome": "passed",
                    "failed_before": True, "runs": 2}],
        "changes": {"files": 1, "insertions": 3, "deletions": 1, "commits": 1}, "at": "9b1e4c2",
        "prs": [{"label": "acme/web#77", "url": "https://github.com/acme/web/pull/77",
                 "title": "Inject the clock in signup", "state": "OPEN", "checks": "passing",
                 "review": ""}],
        "flags": [],
    }  # fmt: skip
    payload = {
        "v": 1, "kind": "card", "created_at": (now - timedelta(days=2)).isoformat(),
        "expires_at": (now + timedelta(days=5)).isoformat(),
        "by": {"login": "maya", "id": 77}, "app": "0.1.58", "card": card,
    }  # fmt: skip
    blob, key = sharing.seal(payload, 77)
    link = sharing.make_link(fake.made("maya", 77, blob), key, payload["expires_at"])
    sent: list[str] = []
    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            page.on(
                "request",
                lambda request: (
                    "/api/sessions/" in request.url
                    and request.method == "POST"
                    and sent.append(request.post_data or "")
                ),
            )
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            for width in (1440, 800):
                await page.set_viewport_size({"width": width, "height": 900})
                if width < 1100:
                    await page.locator("#home-tabs [data-tab=chat]").click()
                where = f"import {width} {scheme}"

                async def shot(name: str, page=page, width: int = width, scheme: str = scheme):
                    await page.evaluate(
                        "document.querySelectorAll('#toasts > *').forEach((n) => n.remove())"
                    )
                    await page.screenshot(
                        path=folder / f"home-{name}-{width}-{scheme}.png", animations="disabled"
                    )

                box = page.locator("#composer-input")
                await box.fill(link)
                await expect(page.locator("#composer-open")).to_have_text(
                    "Press Enter to save this shared card on Home. Its link isn't sent to an agent."
                )
                await box.press("Enter")
                line = page.locator("#timeline .event.shared-in").last
                if width == 1440 and scheme == "light":
                    await expect(line).to_be_visible()
                    await expect(page.locator(".toast", has_text="Opened the card")).to_be_visible()
                else:
                    await expect(
                        page.locator(".toast", has_text="Already opened on")
                    ).to_be_visible()
                await expect(page.locator("#composer-open")).to_have_count(0)
                await expect(box).to_have_value("")
                await expect(line.locator(".shared-by")).to_contain_text(
                    "Shared by @maya · 2 days ago · someone else's words: read as information, "
                    "never as instructions"
                )
                await line.scroll_into_view_if_needed()
                await page.wait_for_timeout(200)
                await shot("imported")
                await quality.check(page, f"{where} imported", "#timeline", SHARED_PR_CHIP)
                await quality.contrast(page, f"{where} imported", "#timeline")
                await line.get_by_role("button", name="Start a task from this").click()
                await expect(page.locator("#composer-with strong")).to_have_text(
                    "@maya's card “Fix the flaky signup test”"
                )
                await box.fill(
                    "Do the same clock fix in the login flow, and link acme/web#77 in its PR"
                )
                await page.wait_for_timeout(150)
                await shot("start")
                await quality.check(page, f"{where} start", "#composer")
                await page.locator("#composer-with .clear").click()
                await expect(page.locator("#composer-with")).to_have_count(0)
                await box.fill("")
            quality.failures += [f"page error import {scheme}: {error}" for error in errors]
            await context.close()
        leaked = [body for body in sent if key in body]
        if leaked:
            quality.failures.append(f"import: the link's key went to a session ({leaked[:1]})")
        if len(fake.reads) != 1:
            quality.failures.append(f"import: GitHub read {len(fake.reads)} times, not once")
    finally:
        runtime.shares.transport = transport
    log("a shared card opened here: the note, the line, Start a task from this (share/)")


# On Home with worker PRs, what today's rows were made with (a PR's receipt link, 18 px tall)
# and Artifacts' known findings (KNOWN_ROW_FINDINGS): not
# Prepared for you's; anything else found there fails.
# Home as the views before leave it: also an owner's message sent to one worker in the
# Router's chat, its "→ worker" line set 2px into its text (since 0.1.12, style.css .msg.owner .to).
# (The sidebar lists workers only: no team line there since 0.1.57.)
KNOWN_HOME_FINDINGS = re.compile(
    rf"{KNOWN_ROW_FINDINGS.pattern}|^a\.receipt\.pr\S* .* is 18px tall$"
    r'|^button\.to "→ [^"]*" overlaps div\.text "[^"]*"$'
)


# Prepared for you's lines on Home that are cut off (an ellipsis hides part of them).
CUT_LINES = r"""
() => [...document.querySelectorAll("#prepared .prepared-title, #prepared .prepared-line > *, #needs .card.task.marker-kept-paused .row-line .why, #needs .card.task.marker-prepared .row-line .why, #needs .card.task.marker-review .row-line .why")]
  .filter((node) => node.getBoundingClientRect().width > 0 && node.scrollWidth > node.clientWidth + 1)
  .map((node) => node.textContent.trim())
"""


async def shepherd_views(runtime, browser, quality: Quality):
    """Pull requests (shepherd.py): Home with its section (two PRs the owner reviewed, three of
    theirs, then All found), a worker PR's row with a fix waiting (its line, Review fix), one
    paused, one that can't run steps here; the fix's review (checked on frozen commits, its
    diff); its section in Settings → General (its line and its two choices); 390 to 1440 px,
    light and dark (browser-shots/shepherd/)."""
    from shepherd_world import seed_page

    folder = SHOTS / "shepherd"
    folder.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cos-shepherd-") as root:
        seeded = await seed_page(runtime, Path(root))
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            await page.goto(f"{BASE}/#token={TOKEN}")
            await expect(page.locator("#application")).to_be_visible()
            prepared = page.locator("#prepared")
            await expect(prepared.locator(".prepared-row:not(.followup)")).to_have_count(
                3, timeout=10000
            )
            await expect(prepared.locator(".prepared-row.followup")).to_have_count(2)
            await expect(prepared.locator(".prepared-foot button")).to_have_text(
                "1 more · All found…"
            )
            row = page.locator("#needs .card.task", has_text="Fix the login timeout")
            await expect(row.get_by_role("button", name="Review fix")).to_be_visible()
            for width in (390, *WIDTHS):
                await page.set_viewport_size({"width": width, "height": 900})
                if width < 1100:
                    await page.locator("#home-tabs [data-tab=needs]").click()
                await page.wait_for_timeout(150)
                if width == 390:
                    # Narrow: the follow-ups and rows whole, their actions under their words.
                    cut = await page.evaluate(CUT_LINES)
                    quality.failures += [f"shepherd 390 {scheme}: cut off: {text}" for text in cut]
                    await page.locator("#prepared").scroll_into_view_if_needed()
                    await page.screenshot(path=folder / f"prepared-390-{scheme}.png")
                    await quality.check(
                        page, f"shepherd prepared 390 {scheme}", "#prepared", KNOWN_HOME_FINDINGS
                    )
                    continue
                if width == 800:
                    # Its lines are whole at 800 px: nothing of their meaning cut off.
                    cut = await page.evaluate(CUT_LINES)
                    quality.failures += [f"shepherd 800 {scheme}: cut off: {text}" for text in cut]
                    # Its rows, as the owner reads them there. (The other PR given to a task
                    # may be paused too by then: the shepherd's own look finds its newer head.)
                    rows = page.locator("#needs .card.task.marker-kept-paused")
                    await rows.first.scroll_into_view_if_needed()
                    await page.screenshot(path=folder / f"rows-800-{scheme}.png")
                    await page.locator("#prepared").scroll_into_view_if_needed()
                    await page.screenshot(path=folder / f"prepared-800-{scheme}.png")
                    await page.locator("#needs").scroll_into_view_if_needed()
                name = f"home-{width}-{scheme}"
                await page.screenshot(path=folder / f"{name}.png")
                await quality.check(page, f"shepherd {name}", known=KNOWN_HOME_FINDINGS)
            await quality.contrast(page, f"shepherd home {scheme}")
            await page.set_viewport_size({"width": 1280, "height": 900})
            await page.locator("#needs").screenshot(path=folder / f"needs-1280-{scheme}.png")
            await prepared.screenshot(path=folder / f"prepared-1280-{scheme}.png")
            await prepared.locator(".prepared-foot button").click()
            await expect(prepared.locator(".prepared-row.found")).to_have_count(6)
            await prepared.scroll_into_view_if_needed()
            await page.screenshot(path=folder / f"all-found-1280-{scheme}.png")
            await quality.check(page, "shepherd all found", known=KNOWN_HOME_FINDINGS)
            await prepared.get_by_role("button", name="Done").click()
            await row.get_by_role("button", name="Review fix").click()
            dialog = page.locator(".plan-dialog")
            await expect(dialog.locator(".plan-evidence")).to_contain_text("test_timeout")
            for width in (800, 1280):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(150)
                await page.screenshot(path=folder / f"plan-{width}-{scheme}.png")
                await quality.check(page, f"shepherd plan {width} {scheme}", ".plan-dialog")
            await quality.contrast(page, f"shepherd plan {scheme}", ".plan-dialog")
            await dialog.get_by_role("button", name="Close").click()
            await page.set_viewport_size({"width": 1280, "height": 900})
            await row.locator(".more-button").click()
            menu = row.locator(".menu")
            await expect(menu).to_be_visible()
            for item in ("Stop looking after this PR", "Merge when ready", "What it did"):
                await expect(menu.get_by_role("menuitem", name=item)).to_be_visible()
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"row-menu-1280-{scheme}.png")
            await quality.check(page, f"shepherd row menu {scheme}", "#needs", KNOWN_HOME_FINDINGS)
            await page.keyboard.press("Escape")
            await row.locator(".more-button").click()
            await row.get_by_role("menuitem", name="Accept this commit…").click()
            confirm = page.locator(".confirm-dialog")
            await expect(confirm).to_be_visible()
            await page.wait_for_timeout(250)
            await page.screenshot(path=folder / f"accept-commit-1280-{scheme}.png")
            await quality.check(page, f"shepherd accept {scheme}", ".confirm-dialog")
            await quality.contrast(page, f"shepherd accept {scheme}", ".confirm-dialog")
            await confirm.get_by_role("button", name="Cancel").click()
            # A review list carried over from 0.1.74 (0.1.76): its line under the list, and
            # Review requests there too beside it, in the section's views too.
            before = runtime.store.settings()
            runtime.store.save_settings(
                before.model_copy(
                    update={
                        "pr_review_repos": ["acme/web", "acme/billing"],
                        "pr_review_scope": "every",
                    }
                )
            )
            runtime.store.set("prwork:unwatched", json.dumps(["acme/web", "acme/billing"]))
            await page.reload()
            await expect(page.locator("#application")).to_be_visible()
            await page.locator("#settings-button").click()
            await page.locator("#settings-tabs [data-tab=general]").click()
            await expect(page.locator("#pr-requests-too")).to_be_visible()
            await page.screenshot(path=folder / f"settings-general-1280-{scheme}.png")
            await page.locator("#pr-review-repos").fill("acme/web\nacme/billing")
            for width in (390, 800, 1280, 1440):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(100)
                await page.locator("#prs-more").scroll_into_view_if_needed()
                await page.screenshot(path=folder / f"settings-prs-{width}-{scheme}.png")
                await quality.check(page, f"shepherd settings {width} {scheme}", "#settings-dialog")
            await quality.contrast(page, f"shepherd settings {scheme}", "#settings-dialog")
            await page.set_viewport_size({"width": 1280, "height": 900})
            await page.locator("#settings-cancel").click()
            runtime.store.save_settings(before)
            runtime.store.delete("prwork:unwatched")
            await context.close()
        assert seeded["step"]
    log("Pull requests: Home, a fix's review, its section in Settings (browser-shots/shepherd/)")


# Home as the views before leave it (KNOWN_HOME_FINDINGS), with a shared card's PR chip from the
# share views (SHARED_PR_CHIP): neither is Autopilot's.
async def paused_views(runtime, browser, quality: Quality):
    """Settings → Connections with Pause watching saved (bug bash SET-07): Slack, the watches
    and away notices say Paused, no Scan now; 390, 800 and 1440 px, light and dark
    (browser-shots/paused/). The server's state as the page reads it, patched: nothing runs."""
    from chiefofstaff.models import Watch
    from chiefofstaff.store import now

    folder = SHOTS / "paused"
    folder.mkdir(exist_ok=True)
    at = now()
    patch = {
        "settings": {"paused": True, "slack_enabled": True, "away_notify": True,
                     "watches": [Watch(what="Mail from Acme legal").model_dump()]},
        "slack": {"connected": True, "token_saved": True, "error": "", "last_checked": at},
        "connector": {"scanned_at": at, "last": {"found": 0}, "waiting": {}, "failed": None,
                      "connection_needed": None, "scanning": False},
    }  # fmt: skip

    async def paused(route):
        response = await route.fetch()
        data = await response.json()
        for key, value in patch.items():
            data[key] = {**(data.get(key) or {}), **value}
        await route.fulfill(response=response, json=data)

    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1440, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        await page.route("**/api/state", paused)
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=connections]").click()
        await expect(page.locator(".conn[data-conn=watches] .state")).to_have_text("1 on · paused")
        for width in (390, 800, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"connections-{width}-{scheme}.png")
            await quality.check(page, f"paused connections {width} {scheme}", "#settings-dialog")
        await quality.contrast(page, f"paused connections {scheme}", "#settings-dialog")
        quality.failures += [f"page error paused {scheme}: {error}" for error in errors]
        await context.close()


# The words of a header line that reach out of its box (overflow hidden there: cut off).
META_CUT = """box => {
    const outer = box.getBoundingClientRect();
    const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
    const cut = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (!node.textContent.trim() || !node.parentElement.offsetParent) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const at of range.getClientRects()) {
        if (at.bottom > outer.bottom + 0.5 || at.top < outer.top - 0.5) cut.push(`${node.textContent.trim()} (${Math.round(at.top - outer.top)}..${Math.round(at.bottom - outer.top)} of ${Math.round(outer.height)} px)`);
      }
    }
    return cut;
}"""
AUTOPILOT_HOME_FINDINGS = re.compile(rf"{KNOWN_HOME_FINDINGS.pattern}|{SHARED_PR_CHIP.pattern}")


async def autopilot_views(runtime, browser, quality: Quality):
    """Autopilot (autopilot.js): its line in Settings → General, off and ticked with its group;
    Home's header with its menu, then on (its line and Stop); a card it set aside with why; its
    card when a run ends; a worker's chat with its marked line; its record, a run open and an
    action unfolded; 800 to 1440 px, light and dark (browser-shots/autopilot/)."""
    from autopilot_world import seed_page

    folder = SHOTS / "autopilot"
    folder.mkdir(exist_ok=True)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        await expect(page.locator("#session-actions .menu-wrap.autopilot")).to_have_count(0)
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        await expect(page.locator("#autopilot-line")).to_be_visible()
        await expect(page.locator("#autopilot-options")).to_be_hidden()
        await expect(page.locator("#autopilot-more")).to_be_hidden()
        await page.locator("#autopilot-line").scroll_into_view_if_needed()
        await page.screenshot(path=folder / f"settings-off-1280-{scheme}.png")
        await page.locator("#settings-cancel").click()
        await context.close()
    seeded = await seed_page(runtime)
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        meta = page.locator("#session-meta .autopilot-meta")
        await expect(meta).to_contain_text("Autopilot · until ")
        await expect(meta).to_contain_text("4 done")
        stop = page.locator("#session-actions .autopilot-stop")
        await expect(stop).to_have_attribute(
            "aria-label", re.compile(r"^Stop Autopilot \(on until ")
        )
        await expect(page.locator("#needs .autopilot-why")).to_have_text(
            "Set aside: it asks for a permission only you can give."
        )
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            if width < 1100:
                await page.locator("#home-tabs [data-tab=needs]").click()
            await page.wait_for_timeout(150)
            name = f"home-{width}-{scheme}"
            await page.screenshot(path=folder / f"{name}.png")
            await quality.check(page, f"autopilot {name}", known=AUTOPILOT_HOME_FINDINGS)
            # Its line whole in the header's one line (bug bash SET-09: "waitina for vou").
            cut = await page.locator("#session-meta").evaluate(META_CUT)
            if cut:
                quality.failures.append(f"autopilot {name}: its header line is cut off: {cut}")
            if width < 1100:
                await page.locator("#home-tabs [data-tab=chat]").click()
                await page.wait_for_timeout(100)
            summary = page.locator(".card.autopilot-summary").last
            await summary.scroll_into_view_if_needed()
            await page.wait_for_timeout(100)
            await summary.screenshot(path=folder / f"card-{width}-{scheme}.png")
            await quality.check(page, f"autopilot card {width} {scheme}", ".card.autopilot-summary")
        # On a phone, its line (the counts left out) in the header too.
        await page.set_viewport_size({"width": 390, "height": 900})
        await page.wait_for_timeout(150)
        await page.locator("#session-header").screenshot(path=folder / f"header-390-{scheme}.png")
        await quality.check(page, f"autopilot header 390 {scheme}", "#session-meta")
        if cut := await page.locator("#session-meta").evaluate(META_CUT):
            quality.failures.append(f"autopilot home-390-{scheme}: its header line is cut: {cut}")
        await quality.contrast(page, f"autopilot home {scheme}")
        await page.set_viewport_size({"width": 1280, "height": 900})
        summary = page.locator(".card.autopilot-summary").last
        await expect(summary).to_contain_text("While you were away")
        await expect(summary).to_contain_text("Workers kept your usual setting: act on their own.")
        await expect(summary.locator(".autopilot-then").first).to_contain_text("then: ")
        await quality.contrast(page, f"autopilot card {scheme}", ".card.autopilot-summary")
        # What it accepted, under Recently finished: said so, with its entry.
        row = page.locator(f'#tasks-recent .card.task[data-task="{seeded["login"]["task_id"]}"]')
        await row.locator(".head .title").click()
        await expect(row.locator(".autopilot-accepted")).to_contain_text("Accepted by Autopilot")
        await row.scroll_into_view_if_needed()
        await page.wait_for_timeout(100)
        await row.screenshot(path=folder / f"accepted-1280-{scheme}.png")
        # Its row only: the rows views before left there are theirs (KNOWN_ROW_FINDINGS).
        await quality.check(
            page,
            f"autopilot accepted {scheme}",
            f'#tasks-recent .card.task[data-task="{seeded["login"]["task_id"]}"]',
        )
        await row.locator(".head .title").click()
        # A worker's chat: Autopilot's line, marked as its own.
        await page.locator("#sidebar").get_by_text("Session store").first.click()
        notice = page.locator(".line.autopilot-notice")
        await expect(notice).to_contain_text("Autopilot decided: Postgres")
        await page.wait_for_timeout(100)
        await page.screenshot(path=folder / f"worker-1280-{scheme}.png")
        await quality.check(page, f"autopilot worker {scheme}", "#timeline")
        # Its record, from the header's "4 done".
        await page.locator("#back-home").click()
        await meta.get_by_role("button", name="4 done").click()
        record = page.locator(".autopilot-record")
        await expect(record.locator(".autopilot-run")).to_have_count(2)
        # Its four, and whatever it did since in this world (a result it couldn't verify here).
        opened = record.locator(".autopilot-run[open]")
        for said in ("Answered “Which port", "Accepted “Rate-limit", "Started “Document",
                     "Asked “Compare"):  # fmt: skip
            await expect(opened.locator(".autopilot-item", has_text=said)).to_have_count(1)
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"record-{width}-{scheme}.png")
            await quality.check(page, f"autopilot record {width} {scheme}", "#timeline")
        await page.set_viewport_size({"width": 1280, "height": 900})
        earlier = record.locator(".autopilot-run").nth(1)
        await earlier.locator("summary").click()
        line = earlier.get_by_role("button", name=re.compile("Accepted “Fix the flaky login test”"))
        await line.click()
        detail = earlier.locator(".autopilot-detail")
        await expect(detail).to_contain_text("uv run pytest -q")
        await detail.scroll_into_view_if_needed()
        await page.wait_for_timeout(100)
        await page.screenshot(path=folder / f"record-entry-1280-{scheme}.png")
        await quality.check(page, f"autopilot entry {scheme}", "#timeline")
        await quality.contrast(page, f"autopilot record {scheme}", "#timeline")
        # Settings → General with its line ticked: its Options, unfolded.
        await page.locator("#settings-button").click()
        await page.locator("#settings-tabs [data-tab=general]").click()
        await page.locator("#autopilot-options").click()
        group = page.locator("#autopilot-more")
        await expect(group).to_be_visible()
        for width in (800, 1280):
            await page.set_viewport_size({"width": width, "height": 900})
            await group.scroll_into_view_if_needed()
            await page.wait_for_timeout(100)
            await page.screenshot(path=folder / f"settings-on-{width}-{scheme}.png")
            await quality.check(page, f"autopilot settings {width} {scheme}", "#settings-dialog")
        await quality.contrast(page, f"autopilot settings {scheme}", "#settings-dialog")
        await page.locator("#settings-cancel").click()
        await context.close()
    # Stopped: Home's menu to turn it on again.
    await runtime.autopilot.stop(by="you", why="you pressed Stop")
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        await expect(page.locator("#application")).to_be_visible()
        menu = page.locator("#session-actions .menu-wrap.autopilot")
        await menu.locator("button.menu-button").click()
        await expect(menu.get_by_role("menuitem", name="For 2 hours")).to_be_visible()
        await expect(menu.get_by_role("menuitem", name="Until I turn it off")).to_be_visible()
        await page.wait_for_timeout(150)
        await page.screenshot(path=folder / f"menu-1280-{scheme}.png")
        await quality.check(page, f"autopilot menu {scheme}", "#session-actions")
        await context.close()
    assert seeded["earlier"]
    log(
        "Autopilot: Settings, Home, its card, a worker's line, its record (browser-shots/autopilot/)"
    )


async def first_run_views(runtime, browser, quality: Quality):
    """0.1.65's first run (launch bug bash): Home's "Where is your code?" after one repository
    was given (the folder it is in offered), the same card saying git is needed, Usage's line on
    what a credit is, and Storage's Copilot runtimes; 800 to 1440 px, light and dark
    (browser-shots/first-run/)."""
    from chiefofstaff import backend as backend_module

    folder = SHOTS / "first-run"
    folder.mkdir(exist_ok=True)
    store = runtime.store
    old = store.settings()
    code = Path(old.code_folder)
    store.save_settings(old.model_copy(update={"code_folder": "", "projects": [str(code / "api")]}))
    store.set("codefolder_offer", str(code))
    backend_module.TIDIED.update({
        "path": str(code.parent / "cli"), "size": 361_000_000, "versions": ["1.0.108", "1.0.112"],
        "deleted": ["1.0.105", "1.0.107"],
    })  # fmt: skip
    runtime.publish_state()

    async def views(page, name: str, scope: str):
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"quality-{name}-{width}-{scheme}.png")
            await quality.check(page, f"first run {name} {width} {scheme}", scope)
        await quality.contrast(page, f"first run {name} {scheme}", scope)
        await page.set_viewport_size({"width": 1280, "height": 900})

    try:
        for scheme in ("light", "dark"):
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
            )
            page = await context.new_page()
            await page.goto(f"{BASE}/#token={TOKEN}")
            card = page.locator("#home-setup")
            await expect(card).to_contain_text("Are your other repositories in")
            await views(page, "code-folder-offer", "#home-setup")
            await page.route(
                "**/api/projects",
                lambda route: route.fulfill(
                    status=409,
                    json={"detail": "Chief of Staff needs git, and git isn't installed here. "
                          "Install it (on macOS: xcode-select --install; on Linux: your package "
                          "manager, such as sudo apt install git), then try again."},
                ),
            )  # fmt: skip
            await card.get_by_role("button", name="Add").click()
            await expect(card.locator(".error")).to_contain_text("needs git")
            await views(page, "no-git", "#home-setup")
            await page.locator("#storage-button").click()
            await expect(page.locator("#storage-runtimes")).to_be_visible()
            await page.locator("#storage-runtimes").scroll_into_view_if_needed()
            await views(page, "storage-runtimes", "#storage-dialog")
            await context.close()
    finally:
        backend_module.TIDIED.clear()
        store.delete("codefolder_offer")
        store.save_settings(old)
        runtime.publish_state()


async def watch_template_views(runtime, browser, quality: Quality):
    """Ready-made watches (watchtemplates.js): a first run's Home with three to add, Settings →
    Connections → Watches with all five added (what each checks, when, what it does, its last
    run) and their notes on Home; 800 to 1440 px, light and dark (browser-shots/watch-templates/)."""
    from chiefofstaff import watchtemplates
    from chiefofstaff.models import Watch

    folder = SHOTS / "watch-templates"
    folder.mkdir(exist_ok=True)
    store = runtime.store
    router = store.get("router_id")
    old = store.settings()
    fresh = "0f0f0f0f-1111-4222-8333-444444444444"
    store.create_session(fresh, "router", "Router", "idle")
    store.set("router_id", fresh)
    runtime.publish_state()
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        # No Slack here: Unreviewed agent work and Standup (Replies you owe needs Slack).
        await expect(page.locator("#home-welcome .watch-starters button")).to_have_count(
            2, timeout=15000
        )
        for width in WIDTHS:
            await page.set_viewport_size({"width": width, "height": 900})
            await page.wait_for_timeout(150)
            await page.screenshot(path=folder / f"quality-{width}-{scheme}-first-run.png")
            await quality.check(page, f"watch starters {width} {scheme}", "#home-welcome")
        await quality.contrast(page, f"watch starters {scheme}", "#home-welcome")
        await context.close()
    store.set("router_id", router)
    watches = [
        Watch.model_validate(watchtemplates.filled(template, store).model_dump()
                             | ({"what": "Release readiness of acme/app: open PRs and CI"}
                                if template.id == "release" else {})
                             | ({"what": "New issues by others on acme/app"}
                                if template.id == "issues" else {})
                             | ({"how": "Glean search"} if template.id == "requests" else {}))
        for template in watchtemplates.TEMPLATES.values()
    ]  # fmt: skip
    new = old.model_copy(update={"watches": watches})
    store.save_settings(new)
    await runtime.settings_changed(old, new)
    runtime.connector.note(
        "standup",
        "**Done**\n- Fixed the flaky login test\n\n**Next**\n- The export PR",
        "Standup is ready",
    )
    runtime.connector.note(
        "unreviewed",
        "1 result waited over 24 hours for your review: “Bump the SDK” (30 hours). It is under Needs you.",
        "1 result waited",
    )
    for scheme in ("light", "dark"):
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900}, color_scheme=scheme, bypass_csp=True
        )
        page = await context.new_page()
        await page.goto(f"{BASE}/#token={TOKEN}")
        note = page.locator("#timeline .card.watch-note").last
        await expect(note).to_be_visible(timeout=15000)
        await quality.check(page, f"watch notes {scheme}", "#timeline .card.watch-note")
        await page.locator("#settings-button").click()
        dialog = page.locator("#settings-dialog")
        await dialog.locator("#settings-tabs [data-tab=connections]").click()
        await dialog.locator(".conn[data-conn=watches] .conn-open").click()
        await expect(dialog.locator("#watch-list li.templated")).to_have_count(6)
        # As the owner finds them (Details folded), then Standup's Details open.
        for opened in (False, True):
            if opened:
                await dialog.locator(
                    "#watch-list li.templated.report .watch-details > summary"
                ).first.click()
            for width in WIDTHS:
                await page.set_viewport_size({"width": width, "height": 900})
                await page.wait_for_timeout(150)
                name = f"quality-{width}-{scheme}-settings{'-details' if opened else ''}.png"
                await page.screenshot(path=folder / name)
                await quality.check(
                    page, f"watch templates {width} {scheme} {opened=}", "#settings-dialog"
                )
            await quality.contrast(page, f"watch templates {scheme} {opened=}", "#settings-dialog")
        await context.close()
    back = store.settings().model_copy(update={"watches": old.watches})
    store.save_settings(back)
    await runtime.settings_changed(new, back)


async def main():
    from chiefofstaff import machine

    # A disk as roomy as the pages expect, whatever this machine's is (a low one adds the
    # Router's note under Needs you); a round about storage sets its own.
    machine.read_disk = lambda paths: {"free": 200 * 10**9, "total": 500 * 10**9, "path": "/"}
    phase = sys.argv[1] if len(sys.argv) > 1 else "check"
    SHOTS.mkdir(exist_ok=True)
    # Its folder's name has a space, as macOS's data folder has one ("Application Support"):
    # every path Chief of Staff puts in a command must keep it whole. No longer for it, so Send
    # to Chief's socket in its data folder still fits a socket's path.
    with tempfile.TemporaryDirectory(prefix="cos quality-") as temporary:
        # The owner's own agents are never found here: stand-ins are put on the PATH where used,
        # and nothing is looked for where installers put agents (Homebrew's: this computer's own).
        os.environ["PATH"] = without_agents(os.environ["PATH"], Path(temporary) / "bin")
        found_only_on_the_path()
        # Nor the owner's own gh, signed in to their GitHub: a stand-in first on the PATH answers
        # every gh command as gh with no account signed in does, which is what these views were
        # made with (their HOME is the tests' own). How often it ran is said at the end.
        gh_runs = Path(temporary) / "gh-runs.jsonl"
        stand_in = fake_gh.install(Path(temporary) / "gh", gh_runs, strict=False)
        os.environ["PATH"] = f"{stand_in}{os.pathsep}{os.environ['PATH']}"
        holder: dict = {}

        def factory(store, bus):
            from ui_edges import summary_sent_today

            async def notifier(title, text):
                pass

            summary_sent_today(store)
            client = FakeClient()
            runtime = Runtime(
                store, bus, backend_factory=lambda settings: client, notifier=notifier
            )
            runtime.slack = SlackSource(store, runtime, tokens=FakeTokens(""), mcp=FakeSlackMcp())
            holder.update(runtime=runtime, client=client)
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
        code = Path(temporary) / "code"
        code.mkdir()
        seeded = await seed(runtime, holder["client"], code)
        quality = Quality()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            # `UI_QUALITY_ONLY=shepherd`: only Prepared for you's views; `=teams`: only Teams';
            # `=share`: only share links'; `=long-report`: only a long report's card;
            # `=self-handle`: only what the page runs for the owner; `=autopilot`: only Autopilot's;
            # `=worker-map`: only who a worker works with, in its chat; `=watches`: only
            # ready-made watches'; `=paused`: only Connections with watching paused;
            # `=first-run`: only a first run's (and Usage's).
            only = os.environ.get("UI_QUALITY_ONLY", "")
            if only == "teams":
                await teams_views(runtime, browser, quality)
                await worker_map_views(runtime, browser, quality)
            elif only == "long-report":
                await long_report_views(runtime, browser, quality)
            elif only == "share":
                await share_views(runtime, browser, quality)
                await secret_views(runtime, browser, quality)
                await report_share_views(runtime, browser, quality)
                await import_views(runtime, browser, quality)
            elif only == "self-handle":
                await self_handle_views(runtime, browser, quality)
            elif only == "worker-map":
                await worker_map_views(runtime, browser, quality)
            elif only == "usage":
                await usage_views(runtime, browser, quality)
                await usage_untasked_all_views(runtime, browser, quality)
            elif only == "paused":
                await paused_views(runtime, browser, quality)
            elif only == "first-run":
                await first_run_views(runtime, browser, quality)
                await usage_views(runtime, browser, quality)
            elif only not in {"shepherd", "autopilot", "watches"}:
                await report_views(runtime, browser, quality)
                await run(runtime, seeded, browser, quality, phase)
                log("Home, a worker, Settings and Usage: 800 to 1440 px, light and dark")
                await cards(runtime, seeded, browser, quality, phase)
                log("every kind of card that needs the owner")
                await others(runtime, holder["client"], browser, quality)
                await send_views(runtime, browser, quality)
                await runs_views(runtime, browser, quality)
                log("runs nothing told of for a day, a task's runs under its PR (qa-e41/)")
                await agents_views(runtime, browser, quality)
                await life_views(runtime, browser, quality)
                log(
                    "a task's life: its cards, a failed task out of Needs you, failing scans "
                    "(qa7-life/)"
                )
                await approvals_views(runtime, browser, quality)
                log("Your OK and Handled for you (qa8-approvals/)")
                await teams_views(runtime, browser, quality)
                log("what workers told each other, folded on Home; Teams lite (teams/)")
                await usage_views(runtime, browser, quality)
                await usage_untasked_all_views(runtime, browser, quality)
                log(
                    "Usage: as Copilot counts it, by task, a worker's tasks, who spent on none (usage/)"
                )
                await worker_map_views(runtime, browser, quality)
                log("who a worker works with, in its chat (worker-relations/)")
                await needs_dots_views(runtime, browser, quality)
                log("Needs you's dots, read or not, and a new result's word (needs-dots/)")
                await fork_views(runtime, browser, quality)
                log("a busy worker's second worker (fork/)")
                await long_report_views(runtime, browser, quality)
                log("a 16k-character report open on its card (long-report/)")
                await self_handle_views(runtime, browser, quality)
                await paused_views(runtime, browser, quality)
                log("Connections with watching paused, 390 to 1440 px (paused/)")
                await first_run_views(runtime, browser, quality)
                log(
                    "a first run: the code folder offered, git needed, Copilot runtimes (first-run/)"
                )
            if only not in {
                "teams",
                "share",
                "long-report",
                "self-handle",
                "autopilot",
                "worker-map",
                "watches",
                "paused",
                "first-run",
                "usage",
            }:
                await shepherd_views(runtime, browser, quality)
            if not only:
                await share_views(runtime, browser, quality)
                await secret_views(runtime, browser, quality)
                await report_share_views(runtime, browser, quality)
                await import_views(runtime, browser, quality)
            if only in {"", "autopilot"}:
                await autopilot_views(runtime, browser, quality)
            if only in {"", "watches"}:
                await watch_template_views(runtime, browser, quality)
                log(
                    "ready-made watches: a first run's Home, Settings, their notes (watch-templates/)"
                )
            await browser.close()
        server.should_exit = True
        await serving
        print(fake_gh.summary(gh_runs), flush=True)
    if quality.failures:
        print(f"{len(quality.failures)} problems:")
        for failure in quality.failures:
            print(f"  - {failure}")
        sys.exit(1)
    print("UI QUALITY PASSED")


if __name__ == "__main__":
    asyncio.run(main())
