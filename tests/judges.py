"""Autopilot's judge in the tests: a model's word is scripted here, and the rest is as it runs."""

import asyncio
from contextlib import asynccontextmanager, suppress

from conftest import call_tool
from test_autopilot_answers import judging

SURE = {"park": False, "asks_permission": False, "reversible": True, "sure": True}
DOUBT = {"park": True, "asks_permission": True, "reversible": False, "sure": True,
         "reason": "It may not be theirs to say."}  # fmt: skip


@asynccontextmanager
async def judge(harness, **says):
    """The judge, answering all it is asked with `says`; yields what it was asked, each time."""
    runtime, seen = harness.runtime, []

    async def answer():
        while True:
            if session := judging(harness):
                fake = harness.session(session)
                seen.append(fake.sent[-1])
                await call_tool(runtime, "propose_answer", session, **says)
                fake.emit("session.idle")
            await asyncio.sleep(0.01)

    task = asyncio.ensure_future(answer())
    try:
        yield seen
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
