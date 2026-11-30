"""Live test of a worker's relations in its own chat (0.1.64) on the real Copilot: three workers of
one request tell, ask, answer and wait on each other; each one's chat shows it.

  W1  One request in three parts: a scout that tells a writer a token and answers its question,
      the writer that asks it which file to write, and a check that waits on the writer's result
      (it starts once the writer is done). One team of the three.
  W2  The writer's chat, while the check waits: no Notes tab; its lines with the scout in its
      Work ("Relay Scout told this worker: …", "Asked Relay Scout: …"); at its top, who it
      works with: "Relay Check waits on this worker" in amber, the two of them on the map, its
      line to the scout named for what passed last and how many messages did (the server's
      count: every message, both ways).
  W3  The scout's chat: the writer's question and its own answer ("Answered …") as lines; the
      map's line to the writer ends where the latest message went; the line's name shows that
      message in the chat, opened.
  W4  Never a worker's id where the owner reads (its intro notes name the others), one
      character per face, a team part's as on the team page; once the writer is done, the
      wait is over (no amber), and the check has the writer's result.
  W5  The Router reads the scout's session (read_session, asked for in the chat): its answer
      to the writer is a step there, as on v0.1.63, never a "reply" line (the record of it is
      the owner's to read only).
  W6  The scout's chat, the scout idle (done): its map follows the writer as it goes from
      running to waiting on the owner (done), with no reload.

Uses your signed-in Copilot CLI (a scratch COPILOT_HOME, as live_wide does), consumes premium
requests (LIVE_COPILOT_MODEL, claude-sonnet-5.5 by default) and takes about 15 minutes. Ports:
LIVE_RELATIONS_UI_PORT (21560) for the app, LIVE_RELATIONS_UI_SLACK_PORT (21561) for the fake
Slack. Set TMPDIR to a scratch folder of yours: its temporary folders go there.

    TMPDIR=<scratch> uv run --extra dev --with playwright python scripts/live_worker_relations.py
"""

import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import live_e2e
from fake_slack_mcp import Workspace, serve_in_thread
from live_e2e import SLACK_TOKEN, App, cleanup, git, log, transcript, wait_for
from live_parity import setup
from live_relations import lite_team, page_of
from live_wide import MODEL, Ctx, messages, now, say, settings, state, titled

PORT = int(os.environ.get("LIVE_RELATIONS_UI_PORT", "21560"))
SLACK_PORT = int(os.environ.get("LIVE_RELATIONS_UI_SLACK_PORT", "21561"))
SHOTS = Path(__file__).resolve().parent.parent / "browser-shots" / "live-worker-relations"
REQUEST = (
    "Three parts, no project, one worker each, all started now. 'Relay Scout': run "
    "`python3 -c \"import secrets; print(secrets.token_hex(4))\"` once, tell 'Relay Writer' the "
    "token with tell_session, then wait: when Relay Writer asks you which file name to use, "
    "answer with answer_session: relay.txt; then report done. 'Relay Writer' works with 'Relay "
    "Scout' at the same time: wait for the token from it; then ask Relay Scout with ask_session "
    "which file name to use, wait for its answer, run `sleep 150`, write the token to that file "
    "in your folder and report done with the token. 'Relay Check' must not start before Relay "
    "Writer is done (its task waits on the writer's result); then it reports done with the "
    "token it was given."
)
SELECT = "import('/static/session.js').then((m) => m.select(%s))"
FACES = """root => [...root.querySelectorAll(".avatar")].map((node) => node.textContent)"""


async def peers_of(ctx: Ctx, session_id: str) -> list[dict]:
    return (await ctx.app.get(f"/api/sessions/{session_id}/peers"))["peers"]


async def w1_three_parts(ctx: Ctx):
    since = now()
    await say(ctx, REQUEST)
    scout = await titled(ctx, since, "scout")
    writer = await titled(ctx, since, "writer")
    check = await titled(ctx, since, "check")
    assert len({scout["id"], writer["id"], check["id"]}) == 3, (scout, writer, check)
    found = await ctx.app.get(f"/api/tasks/{check['id']}")
    assert writer["id"] in found.get("after", []), found
    tasks = {scout["id"], writer["id"], check["id"]}

    async def formed():
        team = await lite_team(ctx, scout["id"])
        return team if team and {m["task"] for m in team["members"]} == tasks else None

    team = await wait_for("one team of the three parts", formed, 300, ctx.app)
    log(f"W1: {team['goal']!r}: {[m['name'] for m in team['members']]}")
    ctx.notes["relay"] = {"scout": scout, "writer": writer, "check": check, "team": team}
    log("W1 passed")


async def w2_w3_w4_in_their_chats(ctx: Ctx):
    from playwright.async_api import async_playwright, expect

    found = ctx.notes["relay"]
    scout, writer, check = found["scout"], found["writer"], found["check"]

    async def asked_and_answered():
        mine = await messages(ctx, scout["session_id"])
        theirs = await messages(ctx, writer["session_id"])
        told = [m for m in theirs if m["kind"] == "inbound" and m["meta"].get("told_by")]
        asked = [m for m in theirs if m["kind"] == "ask"]
        replied = [m for m in mine if m["kind"] == "reply"]
        return (told, asked, replied) if told and asked and replied else None

    told, _, replied = await wait_for(
        "the scout told, the writer asked, the scout answered", asked_and_answered, 900, ctx.app
    )
    assert replied[0]["meta"]["target"] == writer["session_id"], replied
    assert not replied[0]["meta"].get("prompt"), replied  # A record, never sent.
    [pair] = [
        p for p in await peers_of(ctx, writer["session_id"]) if p["id"] == scout["session_id"]
    ]
    assert pair["count"] >= 3 and pair["kinds"].get("told:in") and pair["kinds"].get("asked:out")
    assert pair["kinds"].get("answered:in"), pair
    log(f"W2: the writer and the scout: {pair['count']} messages, {pair['kinds']}")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page, errors = await page_of(ctx, browser)
        await expect(page.locator(".home-item.selected")).to_be_attached(timeout=15000)

        # W2: the writer's chat while the check waits on it.
        async def waiting():
            task = await ctx.app.get(f"/api/tasks/{check['id']}")
            mine = await ctx.app.get(f"/api/tasks/{writer['id']}")
            if task["status"] == "queued" and mine["status"] in {"running", "queued", "waiting"}:
                return True
            assert task["status"] == "queued", ("the check started early", task["status"])
            return None

        await wait_for("the check still waiting on the writer", waiting, 60, ctx.app)
        await page.evaluate(SELECT % json.dumps(writer["session_id"]))
        await expect(page.locator("#worker-tabs [role=tab]")).to_have_text(
            ["Work", "Tools", "Reports"], timeout=15000
        )
        box = page.locator("#scroller > #worker-map .wmap")
        summary = box.locator(".wmap-sum.blocked")
        await expect(summary).to_have_text(re.compile(r"waits on this worker$"), timeout=30000)
        await expect(box.locator(".wmap-toggle")).to_have_attribute("aria-expanded", "true")
        await expect(box.locator("button.wmap-node")).to_have_count(2)
        label = box.locator(f'.wmap-label[data-peer="{scout["session_id"]}"]')
        # Named for what passed last (the scout's result, once it is done), and counted as the
        # server counts every message between them.
        await expect(label).to_have_text(re.compile(r"^(?:told|asked|answered|delivered) · \d+$"))
        shown = int((await label.inner_text()).rsplit("·", 1)[1])
        [now_pair] = [
            p for p in await peers_of(ctx, writer["session_id"]) if p["id"] == scout["session_id"]
        ]
        assert shown == now_pair["count"] >= pair["count"], (shown, now_pair, pair)
        rows = page.locator("#timeline > .event.peer-msg")
        await expect(rows.filter(has_text="told this worker:")).not_to_have_count(0)
        await expect(rows.filter(has_text=re.compile(r"^.*Asked .+:"))).not_to_have_count(0)
        await page.screenshot(path=SHOTS / "w2-writer.png")
        log("W2 passed")

        # W3: the scout's chat: the question, its own answer; a line's name opens the latest.
        await page.evaluate(SELECT % json.dumps(scout["session_id"]))
        box = page.locator("#worker-map .wmap")
        await expect(box).to_be_visible(timeout=15000)
        if await box.locator(".wmap-toggle").get_attribute("aria-expanded") == "false":
            await box.locator(".wmap-toggle").click()
        await expect(rows.filter(has_text="asked this worker:")).not_to_have_count(0)
        answered = rows.filter(has_text=re.compile(r"^.*Answered .+:"))
        await expect(answered).not_to_have_count(0)
        await box.locator(f'.wmap-label[data-peer="{writer["session_id"]}"]').click()
        await expect(page.locator("#timeline > .event.peer-msg.open")).to_have_count(
            1, timeout=10000
        )
        await page.screenshot(path=SHOTS / "w3-scout.png")
        log("W3 passed")

        # W6: the scout idle, its map follows the writer, running then done, with no reload.
        async def scout_idle():
            found = next(
                s for s in (await state(ctx))["sessions"] if s["id"] == scout["session_id"]
            )
            return found if found["status"] != "working" else None

        await wait_for("the scout idle, done", scout_idle, 300, ctx.app)
        node = box.locator(f'.wmap-node[data-peer="{writer["session_id"]}"] .wmap-state')
        await expect(node).to_have_text(re.compile(r"^running"), timeout=30000)
        await expect(node).to_have_text(re.compile(r"^(waiting on you|done)"), timeout=900000)
        await page.screenshot(path=SHOTS / "w6-scout-map.png")
        log("W6 passed")

        # W4: no id where the owner reads; one character a face; the wait over once done.
        for worker in (scout, writer, check):
            await page.evaluate(SELECT % json.dumps(worker["session_id"]))
            await page.wait_for_timeout(800)
            seen = await page.locator("#main").inner_text()
            assert not re.search(r"\bworker:[0-9a-f]{8}\b", seen), (worker["title"], seen[:400])
            faces = await page.locator("#main").evaluate(FACES)
            assert all(len(face) == 1 for face in faces), faces

        async def writer_done():
            task = await ctx.app.get(f"/api/tasks/{writer['id']}")
            return task if task["status"] in {"review", "done"} else None

        await wait_for("the writer done", writer_done, 900, ctx.app)
        await page.evaluate(SELECT % json.dumps(writer["session_id"]))
        await expect(page.locator("#worker-map .wmap-sum.blocked")).to_have_count(0, timeout=60000)
        await page.screenshot(path=SHOTS / "w4-done.png")

        async def checked():
            task = await ctx.app.get(f"/api/tasks/{check['id']}")
            return task if task["status"] in {"review", "done"} else None

        result = await wait_for("the check done", checked, 900, ctx.app)
        token = re.search(r"\b[0-9a-f]{8}\b", told[0]["text"])
        assert token and token.group(0) in (result.get("result") or ""), (told, result)
        await browser.close()
        assert not errors, errors
    log("W4 passed")


async def w5_router_reads_the_scout(ctx: Ctx):
    """The Router's read_session of the scout, as its Copilot log has the tool's result."""
    scout = ctx.notes["relay"]["scout"]
    await say(ctx, "Use read_session on the Relay Scout worker now and tell me in one line what "
              "it did last.")  # fmt: skip

    def results() -> list[str]:
        found, calls = [], set()
        for events in (ctx.home / "session-state").glob("*/events.jsonl"):
            for line in events.read_text(errors="replace").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                data = event.get("data") or {}
                name = str(data.get("toolName") or "")
                if event.get("type") == "tool.execution_start" and name.endswith("read_session"):
                    if scout["session_id"][:8] in json.dumps(data.get("arguments") or {}):
                        calls.add(data.get("toolCallId"))
                elif (
                    event.get("type") == "tool.execution_complete"
                    and data.get("toolCallId") in calls
                ):
                    result = data.get("result") or {}
                    found.append(str(result.get("content") if isinstance(result, dict) else result))
        return found

    async def read():
        return results() or None

    [told, *_] = await wait_for("the Router's read_session of the scout", read, 300, ctx.app)
    assert "latest" in told and "reply:" not in told, told[:800]
    log(f"W5: read_session gave {told[:200]!r}…")
    log("W5 passed")


SCENARIOS = [w1_three_parts, w2_w3_w4_in_their_chats, w5_router_reads_the_scout]


async def main():
    live_e2e.PORT, live_e2e.SLACK_PORT = PORT, SLACK_PORT
    live_e2e.BASE = f"http://127.0.0.1:{PORT}"
    SHOTS.mkdir(parents=True, exist_ok=True)
    workspace = Workspace()
    serve_in_thread(workspace, SLACK_TOKEN, SLACK_PORT)
    with tempfile.TemporaryDirectory(prefix="cos-worker-relations-") as temporary:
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
                log(f"=== {scenario.__name__}")
                await scenario(ctx)
                passed.append(scenario.__name__)
            log(f"LIVE WORKER RELATIONS PASSED: {' '.join(passed)}")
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


if __name__ == "__main__":
    asyncio.run(main())
