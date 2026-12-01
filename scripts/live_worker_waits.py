"""Live test of workers' launch fixes (0.1.65) on the real Copilot: a worker waiting for another's
answer, a team's and its workers' names, Stop on work typed into a finished task's chat, and a
dev server left running when its worker closes.

  V1  One request in two parts, its first clause only saying where ("In the notes site, …"): a
      Build check that answers the Page editor's question after a while, and a Page editor that
      asks it and waits for the answer. The team is named for what was asked, not where; the
      editor waiting is never asked for a report (no "It stopped without a report", no Blocked
      report, no "couldn't go on" on Home); each worker's short name is its part's name on the
      team page (its map, its peer lines), never ending on "to", "in", "the"….
  V2  The editor's result accepted, then work typed into its chat that runs `sleep 100`, and
      Stop: the task waits under Needs you as Stopped with Go on (not Done); Go on takes the
      chat up again, and its accepted result is never lost.
  V3  A worker that starts a dev server detached and leaves it running: Close ends the server.

Uses your signed-in Copilot CLI (a scratch COPILOT_HOME, as live_wide does), consumes premium
requests (LIVE_COPILOT_MODEL, claude-sonnet-5.5 by default) and takes about 15 minutes. Ports:
LIVE_WAITS_PORT (21570) for the app, LIVE_WAITS_SLACK_PORT (21571) for the fake Slack,
LIVE_WAITS_SERVER_PORT (21572) for V3's dev server. Set TMPDIR to a scratch folder of yours: its
temporary folders go there.

    TMPDIR=<scratch> uv run --extra dev --with playwright python scripts/live_worker_waits.py
"""

import asyncio
import json
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import live_e2e
from fake_slack_mcp import Workspace, serve_in_thread
from live_e2e import SLACK_TOKEN, App, cleanup, git, log, transcript, wait_for
from live_parity import setup
from live_relations import lite_team, page_of
from live_wide import MODEL, Ctx, messages, now, say, settings, state, titled

PORT = int(os.environ.get("LIVE_WAITS_PORT", "21570"))
SLACK_PORT = int(os.environ.get("LIVE_WAITS_SLACK_PORT", "21571"))
SERVER_PORT = int(os.environ.get("LIVE_WAITS_SERVER_PORT", "21572"))
SHOTS = Path(__file__).resolve().parent.parent / "browser-shots" / "live-worker-waits"
REQUEST = (
    "In the notes site, set the page heading, in two parts, no project, one worker each, both "
    "started now and working together. 'Build check': run `sleep 90` first; then, when the Page "
    "editor asks you which heading text the check expects, answer it with answer_session: "
    "Hello launch; then report done. 'Page editor': ask the Build check worker with ask_session "
    "which heading text the check expects, then end your turn to wait for its answer (do not "
    "report before you have it); once it comes, write `<h1>` with that text into page.html in "
    "your folder and report done with the heading."
)
SELECT = "import('/static/session.js').then((m) => m.select(%s))"
# A word a short name may not end on (as teams.short_label drops them).
DANGLING = re.compile(r"\s(?:a|an|the|of|for|to|in|on|at|with|and|or|by|from|into)$", re.IGNORECASE)


def answers(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2):
            return True
    except Exception:
        return False


async def session_of(ctx: Ctx, session_id: str) -> dict:
    return await ctx.app.get(f"/api/sessions/{session_id}")


async def v1_a_wait_for_an_answer(ctx: Ctx):
    since = now()
    await say(ctx, REQUEST)
    check = await titled(ctx, since, "check")
    editor = await titled(ctx, since, "editor")
    assert check["id"] != editor["id"], (check, editor)
    tasks = {check["id"], editor["id"]}

    async def formed():
        team = await lite_team(ctx, editor["id"])
        return team if team and {m["task"] for m in team["members"]} >= tasks else None

    team = await wait_for("one team of the two parts", formed, 300, ctx.app)
    log(f"V1: team {team['goal']!r}: {[m['name'] for m in team['members']]}")
    assert not team["goal"].lower().startswith(("in the", "in ")), team["goal"]

    # The editor asks, and waits for the answer (its turn over meanwhile, most often).
    waited: list[str] = []

    async def answered():
        mine = await messages(ctx, editor["session_id"])
        if [m for m in mine if m["kind"] == "ask"]:
            found = await session_of(ctx, editor["session_id"])
            if found["status"] != "working" and (found.get("activity") or "").startswith(
                "waiting for"
            ):
                waited.append(found["activity"])
        got = [m for m in mine if m["kind"] == "inbound" and m["meta"].get("answered_by")]
        return got or None

    await wait_for("the editor asked, and has its answer", answered, 900, ctx.app)
    log(f"V1: the editor waited as {sorted(set(waited))}")

    async def editor_done():
        task = await ctx.app.get(f"/api/tasks/{editor['id']}")
        return task if task["status"] in {"review", "done"} else None

    await wait_for("the editor done", editor_done, 900, ctx.app)
    mine = await messages(ctx, editor["session_id"])
    nudged = [m["text"] for m in mine if "without a report" in m["text"]]
    assert not nudged, transcript(mine)
    blocked = [
        m
        for m in mine
        if m["kind"] == "report" and m["meta"].get("status") in {"blocked", "question"}
    ]
    assert not blocked, transcript(mine)
    router = (await state(ctx))["router_id"]
    home = [m["text"] for m in await messages(ctx, router) if "couldn't go on" in m["text"]]
    assert not home, home

    # One short name per worker: its part's on the team page, whole.
    team = await lite_team(ctx, editor["id"])
    views = {s["id"]: s for s in (await state(ctx))["sessions"]}
    for member in team["members"]:
        label = views[member["session"]]["label"]
        assert label == member["name"], (label, member["name"])
        assert not DANGLING.search(label), label
    peers = await ctx.app.get(f"/api/sessions/{editor['session_id']}/peers")
    [pair] = [p for p in peers["peers"] if p["id"] == check["session_id"]]
    assert pair["label"] == views[check["session_id"]]["label"], pair
    ctx.notes["waits"] = {"check": check, "editor": editor, "team": team}
    log("V1 passed")


async def v1_map_names(ctx: Ctx):
    from playwright.async_api import async_playwright, expect

    found = ctx.notes["waits"]
    check, editor = found["check"], found["editor"]
    views = {s["id"]: s for s in (await state(ctx))["sessions"]}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page, errors = await page_of(ctx, browser)
        await expect(page.locator(".home-item.selected")).to_be_attached(timeout=15000)
        await page.evaluate(SELECT % json.dumps(editor["session_id"]))
        box = page.locator("#scroller > #worker-map .wmap")
        await expect(box).to_be_visible(timeout=15000)
        if await box.locator(".wmap-toggle").get_attribute("aria-expanded") == "false":
            await box.locator(".wmap-toggle").click()
        node = box.locator(f'.wmap-node[data-peer="{check["session_id"]}"]')
        await expect(node).to_contain_text(views[check["session_id"]]["label"], timeout=15000)
        rows = page.locator("#timeline > .event.peer-msg")
        await expect(rows.filter(has_text=views[check["session_id"]]["label"])).not_to_have_count(0)
        await page.screenshot(path=SHOTS / "v1-editor-map.png")
        await browser.close()
        assert not errors, errors
    log("V1 map passed")


async def v2_stop_on_a_chat_follow_up(ctx: Ctx):
    from playwright.async_api import async_playwright, expect

    editor = ctx.notes["waits"]["editor"]
    task = await ctx.app.get(f"/api/tasks/{editor['id']}")
    if task["status"] == "review":
        await ctx.app.post(f"/api/tasks/{editor['id']}/accept")
    result = (await ctx.app.get(f"/api/tasks/{editor['id']}"))["result"]
    worker = editor["session_id"]

    async def idle():
        found = await session_of(ctx, worker)
        return found if found["status"] != "working" else None

    await wait_for("the editor idle", idle, 300, ctx.app)
    seconds = 100
    await ctx.app.post(
        f"/api/sessions/{worker}/messages",
        {
            "text": "New task: add a footer line 'Made with care' to page.html. Before you edit "
            f"anything, run exactly this command and wait for it: sleep {seconds}",
            "to": "",
        },
    )

    async def sleeping():
        found = await session_of(ctx, worker)
        return found if f"sleep {seconds}" in (found.get("step_command") or "") else None

    await wait_for("its sleep running", sleeping, 300, ctx.app)
    await ctx.app.post(f"/api/sessions/{worker}/stop")

    async def stopped():
        found = await ctx.app.get(f"/api/tasks/{editor['id']}")
        return found if found["status"] == "waiting" and found.get("stopped") else None

    shown = await wait_for("its task stopped, waiting", stopped, 60, ctx.app)
    assert shown["result"] == result, "its accepted result stands"
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page, errors = await page_of(ctx, browser)
        card = page.locator("#needs .card.task").filter(has_text=shown["title"][:30])
        await expect(card).to_have_count(1, timeout=20000)
        await card.first.click()
        await expect(card.get_by_role("button", name="Go on")).to_be_visible(timeout=10000)
        await page.screenshot(path=SHOTS / "v2-stopped.png")
        await browser.close()
        assert not errors, errors
    await ctx.app.post(f"/api/tasks/{editor['id']}/follow-up", {"text": "Go on where you stopped."})

    async def going():
        found = await ctx.app.get(f"/api/tasks/{editor['id']}")
        return found if found["status"] != "waiting" else None

    went = await wait_for("its chat going on", going, 60, ctx.app)
    assert went["status"] in {"done", "review"} and not went.get("stopped"), went["status"]
    await wait_for("its turn over", idle, 900, ctx.app)
    final = await ctx.app.get(f"/api/tasks/{editor['id']}")
    assert final["status"] in {"done", "review"} and final["result"], final["status"]
    mine = await messages(ctx, worker)
    assert not [m for m in mine if m["kind"] == "error"], transcript(mine)
    log(f"V2: after Go on the task is {final['status']}: {final['result'][:120]!r}")
    log("V2 passed")


async def v3_close_ends_a_dev_server(ctx: Ctx):
    since = now()
    await say(
        ctx,
        "No project, a new worker 'Dev server': start a dev server with `python3 -m http.server "
        f'{SERVER_PORT} --bind 127.0.0.1` detached (bash with mode="async" and detach: true) '
        "and leave it running; check with curl that it answers, then report done: serving on "
        f"{SERVER_PORT}.",
    )
    task = await titled(ctx, since, "server")

    async def reported():
        found = await ctx.app.get(f"/api/tasks/{task['id']}")
        worker = await session_of(ctx, task["session_id"])
        if found["status"] in {"review", "done"} and worker["status"] != "working":
            return found
        return None

    await wait_for("the dev server's worker reported", reported, 600, ctx.app)
    assert answers(SERVER_PORT), "its server answers"
    await ctx.app.post(f"/api/sessions/{task['session_id']}/close")

    async def ended():
        return not answers(SERVER_PORT) or None

    await wait_for("its server ends with Close", ended, 30, ctx.app)
    log("V3 passed")


SCENARIOS = [v1_a_wait_for_an_answer, v1_map_names, v2_stop_on_a_chat_follow_up,
             v3_close_ends_a_dev_server]  # fmt: skip


async def main():
    live_e2e.PORT, live_e2e.SLACK_PORT = PORT, SLACK_PORT
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    SHOTS.mkdir(parents=True, exist_ok=True)
    workspace = Workspace()
    serve_in_thread(workspace, SLACK_TOKEN, SLACK_PORT)
    only = set(sys.argv[1:])
    with tempfile.TemporaryDirectory(prefix="cos-worker-waits-") as temporary:
        root = Path(temporary).resolve()
        home, project, truth = setup(root)
        app = App(live_e2e.data_dir(root), root / "log", {"COPILOT_HOME": str(home)})
        ctx = Ctx(app, root, home, project, truth, workspace)
        ctx.app_base = live_e2e.BASE
        await app.start()
        passed: list[str] = []
        try:
            await settings(ctx, projects=[str(project)], model=MODEL, max_workers=4,
                           mac_notifications=False, digest_time="")  # fmt: skip
            for scenario in SCENARIOS:
                if only and scenario.__name__.split("_")[0].upper() not in only:
                    continue
                log(f"=== {scenario.__name__}")
                await scenario(ctx)
                passed.append(scenario.__name__)
            log(f"LIVE WORKER WAITS PASSED: {' '.join(passed)}")
        except BaseException:
            log(f"passed before the failure: {' '.join(passed) or 'none'}")
            for found in (await state(ctx))["sessions"]:
                print(f"--- {found['role']} {found['title']} [{found['status']}]")
                print(transcript(await messages(ctx, found["id"]))[-4000:])
            raise
        finally:
            await app.stop()
            SHOTS.joinpath("app.log").write_text((root / "log").read_text())
            await cleanup(live_e2e.data_dir(root))
            git(project, "worktree", "prune")
            if answers(SERVER_PORT):
                log(f"a server still answers on {SERVER_PORT}: end it by its PID")


if __name__ == "__main__":
    asyncio.run(main())
