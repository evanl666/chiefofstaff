"""Stops that end (0.1.80, r80-shutdown-hang): what a stop waits for, it waits for a few seconds at
most. The owner's Chief of Staff never exited on SIGTERM: the stop's cancel reached the Slack
watcher inside Slack's MCP client, which turned it into an error (mcp over anyio:
ClosedResourceError); the watcher took that for a failed poll and went on, and its stop waited for
it with no deadline. A part that doesn't end in time is said in the log and left behind; the rest
of the stop goes on."""

import asyncio
import logging
import os
from collections.abc import Awaitable, Iterable

logger = logging.getLogger(__name__)

# How long one part's stop (a source's, a job's) is waited for, at most (seconds).
STEP_SECONDS = float(os.environ.get("CHIEFOFSTAFF_STOP_STEP", "5"))
# Between the cancels a task that is still running is given again (one may be lost: above).
RECANCEL_SECONDS = 1.0


def cancelled_now() -> bool:
    """Whether the task running this was cancelled and has not taken that back: an error a
    library raises then is that cancel as it came out of it (anyio's task group turned a stop's
    cancel into ClosedResourceError inside Slack's MCP client)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


async def ended(tasks: Iterable[asyncio.Future], what: str, seconds: float) -> bool:
    """`tasks` cancelled and waited for, `seconds` at most: those still running cancelled again
    each RECANCEL_SECONDS meanwhile. Whether all ended; any that didn't are said in the log (as
    `what`) and left behind."""
    tasks = [task for task in tasks if task is not None]
    pending = {task for task in tasks if not task.done()}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, seconds)
    while pending:
        for task in pending:
            task.cancel()
        left = deadline - loop.time()
        if left <= 0:
            break
        _, pending = await asyncio.wait(pending, timeout=min(RECANCEL_SECONDS, left))
    for task in tasks:
        if task.done() and not task.cancelled():
            task.exception()  # (An error one ended with: not said again at exit.)
    if pending:
        logger.warning("Stopping: %s did not end within %g s; going on without it.", what, seconds)
        return False
    return True


async def within(work: Awaitable, what: str, seconds: float) -> bool:
    """`work` (a part's stop) waited for, `seconds` at most; past that cancelled, given
    RECANCEL_SECONDS more, and left behind if it goes on: said in the log either way. An error it
    ended with is said in the log too, and the stop goes on. Whether it ended in time."""
    task = asyncio.ensure_future(work)
    done, _ = await asyncio.wait({task}, timeout=max(0.0, seconds))
    in_time = bool(done)
    if not in_time:
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=RECANCEL_SECONDS)
        logger.warning(
            "Stopping: %s did not end within %g s; %s.",
            what, seconds, "cut short" if done else "going on without it",
        )  # fmt: skip
    if done and not task.cancelled() and (exc := task.exception()):
        logger.warning("Stopping: %s failed: %s", what, exc, exc_info=exc)
    return in_time


async def all_within(parts: Iterable[tuple[str, Awaitable]], seconds: float) -> None:
    """Each part's stop at once (`within`), each `seconds` at most."""
    await asyncio.gather(*(within(work, what, seconds) for what, work in parts))
