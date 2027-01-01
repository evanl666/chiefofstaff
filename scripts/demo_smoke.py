"""Browser test of the demo: Home through a whole scenario, with no accounts.

    uv run --with playwright python scripts/demo_smoke.py
    DEMO_SMOKE_OTHER_SESSIONS=off uv run --with playwright python scripts/demo_smoke.py

Starts `chiefofstaff --demo`, then drives the UI like an owner: watches tasks start and wait
on each other, answers a worker's question, approves a Slack reply, checks the receipts on the
finished work, copies a report, follows up on a task and focuses for a while. Screenshots go to
browser-shots/ (light and dark).
"""

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import fake_gh  # noqa: E402

SHOTS = ROOT / "browser-shots"
PORT = int(os.environ.get("DEMO_SMOKE_PORT", "8797"))
# Where the owner's other Copilot sessions stand (the sidebar): on by default; "off" runs the
# demo with the setting off, as it was before it existed.
OTHERS = os.environ.get("DEMO_SMOKE_OTHER_SESSIONS", "on") != "off"
# The off run's screenshots end in "-off", beside the on run's.
OFF = "" if OTHERS else "-off"


def log(text: str):
    print(f"  {text}", flush=True)


async def start() -> tuple[subprocess.Popen, str]:
    # Its data folder has a space in its path, as macOS's has ("Application Support").
    root = Path(tempfile.mkdtemp(prefix="cos-demo-"))
    data = root / "Application Support" / "data"
    # The demo reads GitHub through a scripted one of its own; anything else that runs `gh` runs
    # a stand-in first on its PATH, as gh with no account signed in: never the owner's own.
    stand_in = fake_gh.install(root / "gh", root / "gh-runs.jsonl", strict=False)
    process = subprocess.Popen(
        [sys.executable, "-m", "chiefofstaff", "--demo", "--no-browser", "--port", str(PORT),
         "--data-dir", str(data)],
        cwd=ROOT,
        env={**os.environ, "PATH": f"{stand_in}{os.pathsep}{os.environ['PATH']}"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )  # fmt: skip
    process.root = root  # type: ignore[attr-defined]
    for _ in range(200):
        line = await asyncio.to_thread(process.stdout.readline)
        if match := re.search(r"(http://127\.0\.0\.1:\d+/#token=\S+)", line):
            # The server's log, shown if the test fails.
            process.output = []  # type: ignore[attr-defined]
            threading.Thread(
                target=lambda: process.output.extend(process.stdout), daemon=True
            ).start()
            return process, match.group(1)
    process.kill()
    shutil.rmtree(root, ignore_errors=True)
    raise RuntimeError("The demo did not start.")


async def run(scheme: str):
    process, url = await start()
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context(
                viewport={"width": 1280, "height": 860}, color_scheme=scheme
            )
            await context.grant_permissions(["clipboard-read", "clipboard-write"])
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            if not OTHERS:
                base, token = url.split("/#token=")
                answer = await page.request.post(
                    f"{base}/api/settings",
                    data={"other_sessions": False},
                    headers={"X-Chief-Key": token, "Origin": base},
                )
                assert answer.ok, await answer.text()
            await page.goto(url)

            # Home: the chat with the Router, and beside it Needs you and the task board.
            await expect(page.locator("#conversation")).to_be_visible()
            await expect(page.locator("#panel")).to_be_visible()
            await expect(page.locator("#session-list .item", has_text="Chat")).to_have_count(0)
            board = page.locator("#tasks-running .card.task, #tasks-monitoring .card.task")
            await expect(board).to_have_count(3, timeout=20000)
            # The task that waits for another, as the Router's chat records it (its card says
            # so only until that one is done, seven seconds in, which a slow machine may pass);
            # what it waits for is on hover.
            waiting = page.locator(
                "#timeline .event", has_text="Queued “Rate-limit login attempts”"
            ).locator(".what")
            await expect(waiting).to_have_attribute(
                "title", re.compile(r"· after “Fix the flaky login test”")
            )
            started = page.locator(
                "#timeline .event", has_text="Started “Fix the flaky login test”"
            )
            # A run of the Router's routing receipts is one line in the chat (E129): open, a
            # line each.
            fold = page.locator(
                "#timeline > .fold.routing",
                has=page.locator(".event", has_text="Started “Fix the flaky login test”"),
            )
            if await fold.count():
                await fold.locator(".fold-line button.line").click()
            await expect(started).to_be_visible()
            log("three tasks on the board as they start, routing lines in the chat; one waits")
            dots = page.locator("#session-list .item .dot")
            assert all([await dot.get_attribute("title") for dot in await dots.all()]), "dot help"
            await page.screenshot(path=SHOTS / f"demo-{scheme}-1-running{OFF}.png")

            # A half-typed note survives updates of its card as the worker moves on.
            # Its result may come meanwhile (then it is under Needs you): the note goes along.
            research = page.locator("#panel .card.task", has_text="Compare feature-flag services")
            await research.locator(".more-button").click()
            await research.get_by_role("menuitem", name="Add a note…").click()
            await research.locator("textarea").press_sequentially("Include pricing")
            state = "n => n.className + (n.querySelector('.activity')?.textContent || '')"
            before = await research.evaluate(state)
            # The Watchdog steps in once the worker has been quiet for its 12 s from its step's
            # end (since 0.1.58, E140: its session's events count, not only its chat), a few
            # seconds later than from the step's start: up to 30 s.
            for _ in range(120):
                if await research.evaluate(state) != before:
                    break
                await asyncio.sleep(0.25)
            else:
                raise AssertionError("the card never changed; the check proves nothing")
            await expect(research.locator("textarea")).to_have_value("Include pricing")
            await expect(research.locator("textarea")).to_be_focused()
            await research.get_by_role("button", name="Cancel", exact=True).click()
            now = await research.evaluate(state)
            log(f"a half-typed note survived an update of its card ({now[:60]})")

            question = page.locator("#needs .card.decision")
            await expect(question).to_be_visible(timeout=30000)
            await expect(question.locator(".option.recommended")).to_contain_text("Per account")
            await expect(question).to_contain_text("lets anyone lock a user out")
            await expect(page.locator(".home-item .badge")).to_be_visible()
            await expect(page.locator("#sidebar .badge")).to_have_count(1)
            await page.screenshot(path=SHOTS / f"demo-{scheme}-2-question{OFF}.png")
            await question.locator(".option", has_text="Per account").click()
            await expect(question).to_have_count(0)
            await expect(page.locator(".toast", has_text="Decided.")).to_be_visible()
            log("decided from a card with the options, their effects and a recommendation")

            slack = page.locator("#needs .card.draft.slack")
            await expect(slack).to_be_visible(timeout=60000)
            await expect(slack).to_contain_text("Maya Chen")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-3-approve{OFF}.png")
            await slack.get_by_role("button", name="Send", exact=True).click()
            await expect(slack).to_have_count(0)
            await expect(page.locator(".toast", has_text="Sent on Slack.")).to_be_visible()
            log("approved a Slack reply drafted in the owner's voice")

            # A review drafted for a teammate's PR: the PR in a line, each comment with its
            # code; one comment left out, the rest posted.
            review = page.locator("#needs .card.pr-review")
            await expect(review).to_be_visible(timeout=60000)
            await expect(review.locator(".pr-line")).to_contain_text("by @maya")
            await review.get_by_role("button", name="Review…").click()
            view = page.locator(".review-dialog")
            rows = view.locator(".review-comment")
            await expect(rows).to_have_count(3)
            await expect(rows.first.locator(".file")).to_have_text("CompanyNameNormalizer.scala:48")
            wide = await view.evaluate(
                "v => [...v.querySelectorAll('*')].some((n) => !n.closest('pre') && "
                "n.getBoundingClientRect().right > v.getBoundingClientRect().right + 1)"
            )
            assert not wide, "nothing runs past the review view"
            await page.screenshot(path=SHOTS / f"demo-{scheme}-3-review{OFF}.png")
            await rows.last.get_by_role("button", name="✕ Remove").click()
            await view.locator("footer button.send").click()
            await expect(view).to_have_count(0)
            await expect(review).to_have_count(0)
            await expect(page.locator(".toast", has_text="Posted on GitHub.")).to_be_visible()
            log("reviewed the review: one line comment left out, the rest posted")

            # Results, each a row under Needs you to accept: those that changed code, and a
            # report that only informs too (QA E1); a row shows its card in place.
            review = page.locator("#needs .card.task.review")
            await expect(review).to_have_count(3, timeout=60000)
            fix = review.filter(has_text="Fix the flaky login test")
            limited = review.filter(has_text="Rate-limit")
            research = review.filter(has_text="Compare feature-flag services")
            await expect(research.get_by_role("button", name="Accept")).to_be_visible()
            await expect(research.get_by_role("button", name="Request changes")).to_be_visible()
            for row in (fix, limited):
                await row.locator(".row-line").click()
                await expect(row).to_have_class(re.compile(r"\bunfolded\b"))
            await expect(fix.locator(".receipt.pass", has_text="tests")).to_be_visible()
            await expect(limited.locator(".outcome")).to_contain_text("per account")
            await expect(fix.locator(".receipt.verdict")).to_have_text("✓ Verified")
            await expect(fix.locator(".receipt", has_text="✗→✓ tests")).to_be_visible()
            await expect(limited.locator(".receipt.verdict")).to_have_text("Partly verified · 1/2")
            await expect(limited.locator(".criteria li.warn")).to_contain_text("sixth attempt")
            # Compact until opened: the whole report, with its commit.
            await expect(fix.locator(".report")).to_be_hidden()
            await fix.get_by_role("button", name="Show report").click()
            # Large over the page too; a click beside it closes that, the card's stays open.
            wide = page.locator(".card-dialog")
            await expect(wide.locator(".report .receipt", has_text="commit")).to_be_visible()
            await page.screenshot(path=SHOTS / f"demo-{scheme}-4-report{OFF}.png")
            await page.mouse.click(4, 4)
            await expect(wide).to_have_count(0)
            await expect(fix.locator(".report .receipt", has_text="commit")).to_be_visible(
                timeout=10000
            )
            # The chat says it finished in one line, pointing at this card.
            await expect(
                page.locator("#timeline .event.done", has_text="Fix the flaky login test")
            ).to_contain_text("finished")
            log("results wait for review: compact, verified criteria apart from claimed ones")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-4-review{OFF}.png")

            await fix.locator(".actions .more-button").click()
            await fix.get_by_role("menuitem", name="Copy report").click()
            await expect(page.locator(".toast", has_text="Report copied")).to_be_visible()
            copied = await page.evaluate("navigator.clipboard.readText()")
            assert copied.startswith("## Fix the flaky login test"), repr(copied[:300])
            assert "**Observed**" in copied, repr(copied)
            log("copied the task report")

            await fix.locator(".actions .more-button").click()
            await fix.get_by_role("menuitem", name="Create PR").click()
            await expect(fix.locator(".error")).to_contain_text("has no GitHub remote")
            log("Create PR explains why the demo project cannot have one")

            await fix.locator("button.receipt.changes").click()
            changes = page.locator(".diff-dialog")
            await expect(changes.locator(".diff-file summary")).to_contain_text("app/login.py")
            await changes.locator(".diff-line.add").first.click()
            await changes.locator(".diff-compose textarea").fill("Call the clock parameter now.")
            await changes.get_by_role("button", name="Comment").click()
            await expect(changes.locator("footer")).to_contain_text("1 comment")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-5-changes{OFF}.png")
            await changes.get_by_role("button", name="Send to the worker").click()
            await expect(changes).to_have_count(0)
            await expect(fix).to_contain_text("Review comments on your changes", timeout=30000)
            log("commented on lines of the diff; the worker got the comments")

            await research.get_by_role("button", name="Follow up", exact=True).click()
            await research.locator("textarea").fill("Add pricing for 50 seats")
            await research.get_by_role("button", name="Send").click()
            # Its own toast: the diff's "Comments sent to the worker." may still be up.
            sent = page.locator(".toast", has_text=re.compile(r"^Sent to the worker\.$"))
            await expect(sent).to_be_visible()
            # Back with its worker's answer: its card was a result to accept before, so in review
            # it proves nothing. Accept below waits for that answer, the board settled meanwhile
            # (a card drawn again under the mouse holds off a click a moment).
            await expect(
                page.locator("#panel .card.task.review", has_text="Done: Add pricing for 50 seats")
            ).to_be_visible(timeout=30000)
            log("followed up on a finished task; it came back for review")

            await fix.get_by_role("button", name="Accept").click()
            # The Accept's own answer: the count of cards changes as the follow-up's card goes,
            # accepted or not.
            await expect(page.locator(".toast", has_text="Accepted.")).to_be_visible()
            log("accepted a result")

            # Its result accepted, its worker has nothing open: folded away with the others.
            idle = page.locator("#session-list details.idle-workers")
            await expect(idle.locator(".item", has_text="Fix the flaky login")).to_have_count(1)
            await idle.locator("summary").click()
            await page.locator("#session-list .item", has_text="Fix the flaky login").click()
            work = page.locator("#timeline details.steps")
            await expect(work.locator(".said").first).to_contain_text("Passing the clock in")
            folded = work.locator(".narration", has_text="Reproducing the flaky test first.")
            await expect(folded).to_have_count(1)
            narrated = page.locator("#timeline > .msg.agent", has_text="Reproducing the flaky")
            await expect(narrated).to_have_count(0)
            log("what a worker says on the way is folded into its steps, not shown as answers")
            await page.locator("#back-home").click()

            await page.fill(
                "#composer-input", "Change of plan: limit login attempts per IP address only"
            )
            await page.press("#composer-input", "Enter")
            limited = page.locator("#panel .card.task.review", has_text="per IP address only")
            await expect(limited).to_be_visible(timeout=30000)
            await expect(page.locator("#timeline")).to_contain_text(
                "works to the new decision", timeout=10000
            )
            log("changed a decision: the affected result was redone, and its worker confirmed")

            # Settings → General → More: the switch for where other Copilot sessions stand, on by
            # default.
            await page.click("#settings-button")
            await page.click("#settings-tabs [data-tab=general]")
            await page.click("#general-more > summary")
            await page.locator("#others-line").scroll_into_view_if_needed()
            switch = page.locator("#settings-form input[name=other_sessions]")
            line = page.locator("#settings-form label.check").filter(
                has=page.locator("input[name=other_sessions]")
            )
            await expect(line).to_have_text("In the sidebar, show where my other sessions stand")
            assert await switch.is_checked() is OTHERS
            await page.locator("#settings-dialog").screenshot(
                path=SHOTS / f"demo-{scheme}-5-settings-general{OFF}.png"
            )
            await page.click("#settings-cancel")
            log("Settings → General → More: one switch line for other Copilot sessions")

            # Settings → Agents & models: the demo's Codex and Claude, scripted and ready, never
            # looked for on this computer (QA U7: "Not installed").
            await page.click("#settings-button")
            await page.click("#settings-tabs [data-tab=agents]")
            agents_page = page.locator("#settings-page-agents")
            for name in ("codex", "claude"):
                await expect(page.locator(f"#agent-{name}-status")).to_have_text(
                    "Ready", timeout=10000
                )
                await page.locator(f"#agent-{name} .agent-line .fold").click()
                await expect(page.locator(f"#agent-{name} .about")).to_contain_text(
                    "Scripted for the demo"
                )
            await expect(agents_page).not_to_contain_text("Not installed")
            await expect(agents_page).not_to_contain_text("Can't run here")
            await page.click("#settings-cancel")
            log("Settings → Agents & models: the demo's Codex and Claude, ready and scripted")

            # Share a result without uploading anything; paste it on Home explicitly.
            finished = "Compare feature-flag services finished"
            line = page.locator("#timeline .event", has_text=finished).first
            await line.get_by_role("button", name="Share…").click()
            share = page.locator("dialog.share-dialog")
            await expect(share).to_contain_text("Nothing is uploaded")
            await expect(share).not_to_contain_text("secret gist of @")
            for keep in await share.get_by_role("button", name="Keep").all():
                await keep.click()
            await share.get_by_role("button", name="Create links").click()
            await expect(share).to_contain_text("Nothing was uploaded")
            await expect(share).not_to_contain_text("deletes the gist")
            link = await share.get_by_role("textbox", name="Offline link").input_value()
            await share.get_by_role("button", name="Done", exact=True).click()
            await page.fill("#composer-input", link)
            await page.press("#composer-input", "Enter")
            await expect(page.locator("#timeline")).to_contain_text(
                "Saved a shared card: Compare feature-flag services", timeout=10000
            )
            log("shared a result: an offline link saved on Home")

            # Long past the Slack reply, the watcher that follows Maya's DM reads it cleanly
            # (QA U3: "Slack: could not convert string to float" for the rest of the demo).
            await expect(page.locator("#status-line")).not_to_contain_text("Slack:")

            # Learn now: "Learning…" at once in the open dialog, then how it went.
            await page.click("#settings-button")
            await page.click("#settings-tabs [data-tab=you]")
            await expect(page.locator("#learn-status")).to_contain_text("new to learn from")
            learn = page.locator("#learn-now")
            await learn.click()
            await expect(learn).to_have_text("Learning…")
            await expect(learn).to_be_disabled()
            await expect(page.locator("#settings-dialog")).to_be_visible()
            await expect(learn).to_have_text("Learn now", timeout=60000)
            await expect(page.locator("#learn-state")).not_to_be_empty()
            await expect(page.locator("#learn-last-run")).to_be_visible()
            await page.click("#settings-cancel")
            # Chief of Staff's own learning worker is not one of the owner's.
            for place in ("#session-list", "#tasks", "#closed-list"):
                await expect(page.locator(place)).not_to_contain_text("Learn how you work")
            # On Your OK (E123): a line each; Details opens the whole card (keep, reword, untick).
            line = page.locator("#needs .your-ok .ok-row[data-lesson]").first
            await expect(line).to_be_visible(timeout=30000)
            await line.locator(".more-button").click()
            await line.get_by_role("menuitem", name="Details").click()
            lessons = page.locator("#needs .card.lessons")
            await expect(lessons).to_be_visible(timeout=30000)
            await expect(lessons).to_contain_text("because you said")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-5-lessons{OFF}.png")
            rows = lessons.locator("li")
            texts = await rows.evaluate_all(
                "rs => rs.map((r) => (r.querySelector('textarea, input[type=text]') || {}).value"
                " || '')"
            )
            dropped = rows.nth(
                next(i for i, text in enumerate(texts) if text.startswith("Rate-limit"))
            )
            await dropped.locator("input[type=checkbox]").uncheck()
            await lessons.get_by_role("button", name="Keep ticked").click()
            await expect(lessons).to_have_count(0)
            await page.click("#settings-button")
            await expect(page.locator("#settings-tabs [data-tab=you]")).to_have_attribute(
                "aria-selected", "true"
            )
            await expect(page.locator("#lessons")).to_contain_text("pricing for a team of 50")
            await expect(page.locator("#lessons")).not_to_contain_text("Rate-limit")
            await expect(page.locator("#agreement")).to_contain_text("recommendations you took")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-5-learned{OFF}.png")
            await page.click("#settings-cancel")
            log("learned from the owner's feedback; the owner kept one lesson of two")

            await page.locator("#session-actions .menu-button", has_text="Focus").click()
            await page.get_by_role("menuitem", name="For 1 hour").click()
            await expect(page.locator("#session-meta")).to_contain_text("Focusing until")
            await page.click("#session-actions .focus-on")
            await expect(page.locator("#focus-summary")).to_contain_text("While you focused")
            log("focused, then got one summary")

            # A session open in the owner's terminal: shown read-only, never taken over. With
            # the setting on, the group starts unfolded and says where each stands: this one
            # asks the owner something, the other finished.
            group = page.locator("#external")
            asking = page.locator("#external-list .item", has_text="Profile the slow orders")
            closed = page.locator("#external-list .item", has_text="Write the API changelog")
            if OTHERS:
                await expect(group).to_have_attribute("open", "")
                await expect(asking.locator(".dot")).to_have_class("dot waiting", timeout=15000)
                await expect(closed.locator(".dot")).to_have_class("dot done")
                await expect(asking).to_have_attribute("aria-label", re.compile("asks you, for"))
                await page.locator("#sidebar").screenshot(
                    path=SHOTS / f"demo-{scheme}-6-others{OFF}.png"
                )
                log("other Copilot sessions: one asks you, one finished")
            else:
                assert await group.get_attribute("open") is None, "folded, as before"
                await page.locator("#external summary").click()
            await asking.click()
            await expect(page.locator("#panel")).to_be_hidden()
            await expect(page.locator("#back-home")).to_be_visible()
            await expect(page.locator(".external-history")).to_contain_text("ten times faster")
            working = page.locator(".external-history .working-line")
            if OTHERS:
                await expect(page.locator("#session-meta")).to_contain_text("Asks you since")
                await expect(page.locator(".external-history > :last-child")).to_have_text(
                    "Asks you: Batch the order-line queries in app/orders.py now?"
                )
                await expect(working).to_be_hidden()  # The question in its place.
            else:
                await expect(page.locator("#session-meta")).to_contain_text("Open in a terminal")
                await expect(working).to_have_text("Working in a terminal…")
            await expect(page.locator("#composer-note")).to_contain_text("exit it there (/exit)")
            await expect(page.locator("#composer-input")).to_be_hidden()
            await page.screenshot(path=SHOTS / f"demo-{scheme}-6-terminal{OFF}.png")
            log("opened a session that is open in a terminal, read-only")

            # An older session of the owner's: a message continues it here.
            await closed.click()
            await expect(page.locator("#session-meta")).to_contain_text(
                "Finished at" if OTHERS else "Not managed yet"
            )
            history = page.locator(".external-history")
            await expect(history).to_contain_text("CHANGELOG.md, not committed yet")
            await expect(history.locator(".steps .said")).to_contain_text("Reading the recent")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-6-other-session{OFF}.png")
            await page.fill("#composer-input", "Commit it")
            await page.press("#composer-input", "Enter")
            continued = page.locator("#session-list .item", has_text="Write the API changelog")
            await expect(continued).to_be_visible(timeout=15000)
            await expect(page.locator("#timeline")).to_contain_text("Draft a changelog entry")
            await expect(page.locator("#timeline .msg.owner", has_text="Commit it")).to_be_visible()
            await expect(page.locator("#timeline")).to_contain_text(
                "Done: Commit it", timeout=20000
            )
            log("messaged an older Copilot session: it continues here, with its conversation")

            await page.locator(".home-item").click()
            await expect(page.locator("#timeline")).to_contain_text("Started three tasks")
            await page.screenshot(path=SHOTS / f"demo-{scheme}-7-chat{OFF}.png")
            assert not errors, errors
            await browser.close()
    except BaseException:
        print("--- demo server log (last 60 lines)")
        print("".join(process.output[-60:]), flush=True)
        raise
    finally:
        process.terminate()
        process.wait(timeout=30)
        log(fake_gh.summary(process.root / "gh-runs.jsonl"))  # type: ignore[attr-defined]
        shutil.rmtree(process.root, ignore_errors=True)  # type: ignore[attr-defined]


async def main():
    SHOTS.mkdir(exist_ok=True)
    for scheme in ("light", "dark"):
        print(f"{scheme}:", flush=True)
        await run(scheme)
    print("DEMO BROWSER TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
