"""Live test of 0.1.65's page fixes against real Copilot (the launch bug bash).

P1  D5: on Home, at the end of the chat, a Router answer taller than the window's "near the end"
    (20 short lines) comes into view: the chat is at its end once it is there.
P2  D7: a worker the Router started, opened from the sidebar; the browser's Back goes Home (not
    out of Chief of Staff), Forward to the worker's chat again.

Uses your signed-in Copilot CLI (a Copilot home of its own, made from your config) and consumes a
few premium requests (LIVE_PAGE_MODEL: claude-haiku-5.5 by default); about 3 minutes. The
Copilot sessions it creates are deleted at the end. Set TMPDIR to a scratch folder of yours;
LIVE_PAGE_PORT moves its ports (the app's, and the stand-in Slack's 50 above it).

    LIVE_PAGE_PORT=18830 uv run --with playwright python scripts/live_page.py [P1] [P2]
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect

sys.path.insert(0, str(Path(__file__).parent))
import live_e2e
import live_parity  # noqa: F401  (it sets its own port: this one is set after)

live_e2e.PORT = int(os.environ.get("LIVE_PAGE_PORT", "18830"))
live_e2e.SLACK_PORT = live_e2e.PORT + 50
live_e2e.BASE = f"http://127.0.0.1:{live_e2e.PORT}"
from live_e2e import App, cleanup, data_dir, log, transcript  # noqa: E402
from live_parity import setup  # noqa: E402

MODEL = os.environ.get("LIVE_PAGE_MODEL", "claude-haiku-5.5")
TIPS = (
    "Answer yourself, start no worker: give me 20 tips for good code reviews, one short line "
    "each, numbered."
)
WORKER = (
    "Start one worker titled “Say ready”: it replies with the single word ready and reports "
    "done. Nothing else."
)
TO_END = (
    "() => { const box = document.querySelector('#scroller');"
    " return box.scrollHeight - box.scrollTop - box.clientHeight; }"
)


class Run:
    def __init__(self, app: App, page):
        self.app = app
        self.page = page
        self.results: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = ""):
        self.results.append((name, ok, detail))
        log(f"{'PASS' if ok else 'FAIL'} {name}{f': {detail}' if detail else ''}")

    async def send(self, text: str):
        box = self.page.locator("#composer-input")
        await box.fill(text)
        await box.press("Enter")


async def p1_a_long_answer_at_the_end_comes_into_view(run: Run, router: str):
    page = run.page
    await run.send(TIPS)
    asked = page.locator("#timeline .msg.owner", has_text="20 tips for good code reviews")
    # Its turn over (the answer came before it): Handled.
    await expect(asked).to_have_attribute("data-delivery", "processed", timeout=240000)
    answer = page.locator("#timeline .msg.agent").last
    await page.wait_for_timeout(500)
    height = (await answer.bounding_box())["height"]
    left = await page.evaluate(TO_END)
    view = await page.locator("#scroller").bounding_box()
    shown = await answer.bounding_box()
    below = shown["y"] + shown["height"] - (view["y"] + view["height"])
    run.check(
        "P1 a long answer at the chat's end: the chat is at its end, the answer's end in view",
        height > 160 and left <= 2 and below <= 1,
        f"answer {height:.0f} px tall, {left:.0f} px left below",
    )


async def p2_back_from_a_worker_goes_home(run: Run, router: str):
    page = run.page
    await run.send(WORKER)
    item = page.locator("#session-list .item[data-id]").first
    await expect(item).to_be_visible(timeout=240000)
    worker = await item.get_attribute("data-id")
    await item.click()
    selected = page.locator(f'#session-list .item.selected[data-id="{worker}"]')
    await expect(selected).to_be_visible()
    await page.go_back()
    home = page.locator(".home-item.selected")
    await expect(home).to_be_visible(timeout=10000)
    in_app = page.url.startswith(live_e2e.BASE)
    await page.go_forward()
    await expect(selected).to_be_visible(timeout=10000)
    await page.go_back()
    await expect(home).to_be_visible(timeout=10000)
    run.check("P2 Back from a worker's chat goes Home; Forward to it again", in_app, page.url)


async def main():
    wanted = {name.upper() for name in sys.argv[1:]}
    with tempfile.TemporaryDirectory(prefix="cos-page-") as temporary:
        root = Path(temporary).resolve()
        home, _, _ = setup(root)
        data = data_dir(root)
        data.parent.mkdir(parents=True, exist_ok=True)
        app = App(data, root / "log", {"COPILOT_HOME": str(home)})
        await app.start()
        run = None
        try:
            await app.post("/api/settings", {
                "model": MODEL, "mac_notifications": False, "digest_time": ""})  # fmt: skip
            router = (await app.get("/api/state"))["router_id"]
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                # Short: the answer is taller than what is left of the chat's view.
                page = await browser.new_page(viewport={"width": 1280, "height": 700})
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"{live_e2e.BASE}/#token={app.launch_token}")
                await expect(page.locator("#application")).to_be_visible()
                await expect(page.locator("#composer-input")).to_be_enabled()
                run = Run(app, page)
                if not wanted or "P1" in wanted:
                    await p1_a_long_answer_at_the_end_comes_into_view(run, router)
                if not wanted or "P2" in wanted:
                    await p2_back_from_a_worker_goes_home(run, router)
                run.check("no page errors", not errors, "; ".join(errors)[:200])
                await browser.close()
        except BaseException:
            router = (await app.get("/api/state"))["router_id"]
            print(transcript(await app.get(f"/api/sessions/{router}/messages")))
            raise
        finally:
            await app.stop()
            await cleanup(data)
    results = run.results if run else []
    print("\n================ PAGE ================")
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  ({detail})")
    failed = [item for item in results if not item[1]]
    print(f"{len(results) - len(failed)}/{len(results)} as expected")
    if failed or not results:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
