import asyncio
import logging
import shutil
import sys
from contextlib import suppress

logger = logging.getLogger(__name__)

# How long a banner's notifier may take (seconds): ended then, and said as not shown. It takes
# a fraction of a second when macOS takes the banner; the owner's 0.1.75 log had osascript run
# past 5 s ten times in two days (r77-notify-timeout).
NOTIFY_SECONDS = 5.0


def applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


async def mac_notification(title: str, text: str) -> str:
    """A macOS banner, best effort: "" once macOS took it, else why not in a few words. The
    notifier runs at most NOTIFY_SECONDS and is ended then; nothing raises (but cancellation)
    and nothing is logged here: Runtime.notified says a streak of them once."""
    executable = shutil.which("osascript")
    if sys.platform != "darwin" or not executable:
        return ""
    body = " ".join(text.split())[:240]
    script = (
        f"display notification {applescript_string(body)} with title {applescript_string(title)}"
    )
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            "-e",
            script,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return f"osascript could not start: {exc.strerror or exc}"
    try:
        _, said = await asyncio.wait_for(process.communicate(), timeout=NOTIFY_SECONDS)
    except TimeoutError:
        await ended(process)
        return f"osascript didn't finish in {NOTIFY_SECONDS:g} s"
    except BaseException:
        with suppress(ProcessLookupError):
            process.kill()  # (Cancelled: it ends with its waiter.)
        raise
    if process.returncode:
        lines = said.decode(errors="replace").strip().splitlines()
        return (
            f"osascript failed: {lines[-1][:200]}"
            if lines
            else (f"osascript failed (exit {process.returncode})")
        )
    return ""


async def ended(process: asyncio.subprocess.Process):
    """A notifier past its time, ended and reaped."""
    with suppress(ProcessLookupError):
        process.kill()
    with suppress(Exception):
        await asyncio.wait_for(process.wait(), timeout=1)
