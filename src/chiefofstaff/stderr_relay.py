"""Chief of Staff's standard error on macOS, less macOS's malloc notice (backend.MALLOC_NOTICE).

    python -I -S stderr_relay.py     (Chief of Staff starts it: start)

Once macOS reports memory pressure to a process (critical, or over its limit: a busy Mac), its
allocator loads its stack logging, and from then on the child of each fork() writes "python(PID)
MallocStackLogging: can't turn off malloc stack logging because it was not enabled." on the
standard error it inherited, before it sets up its own and starts its program. `stderr=PIPE`
can't catch it, nor does any variable cause it: each command Chief of Staff ran (ps, git, gh,
Copilot, a worker's supervisor, a check) put a line in its terminal, every few seconds.

So, on macOS, Chief of Staff's standard error is a pipe to this small program, which copies what
comes on it to where that standard error went (the terminal, a log file) as it comes, less those
lines: what Chief of Staff, and the children that share its standard error, write there otherwise
is as it was. It runs in a session of its own (Ctrl+C is Chief of Staff's alone) and ends once
every writer is gone, so what Chief of Staff says last, however it ends (a crash's traceback too),
is copied first. Should it end before, Chief of Staff writes where its standard error went again.
"""

from __future__ import annotations

import atexit
import os
import re
import sys
import threading
from contextlib import suppress

NOTICE = re.compile(
    rb"[^\n]{1,200}?\(\d+\) MallocStackLogging: can't turn off malloc stack logging because it "
    rb"was not enabled\.?\r?\n"
)
# One read takes all a pipe holds: a notice, written at once, is never read in two parts.
CHUNK = 1 << 20
# The lowest descriptor Chief of Staff keeps its own ends at: never one of the relay's standard
# ones, whatever standard stream is closed.
LOW = 10


def without_notices(data: bytes, at_line_start: bool = True) -> bytes:
    """`data` less its whole lines that are the notice; its first one, when it goes on with a line
    begun before it (`at_line_start` false), is kept whatever it says."""
    lines = data.splitlines(keepends=True)
    return b"".join(
        line
        for index, line in enumerate(lines)
        if (index == 0 and not at_line_start) or not NOTICE.fullmatch(line)
    )


def relay(source: int = 0, target: int = 1) -> None:
    """`source` copied to `target` less the notice, until every writer has closed it. Once
    `target` can't be written (its terminal closed), the rest is still read to its end: no writer
    is stopped by a pipe nobody reads."""
    at_line_start, writable = True, True
    while data := os.read(source, CHUNK):
        kept = memoryview(without_notices(data, at_line_start))
        at_line_start = data.endswith(b"\n")
        while writable and kept:
            try:
                kept = kept[os.write(target, kept) :]
            except OSError:
                writable = False


def own(descriptor: int) -> int:
    """A descriptor of Chief of Staff's own for what `descriptor` is (not inherited), at LOW or
    above: one of the relay's own descriptors (0 to 2) it never is."""
    if sys.platform == "win32":
        raise NotImplementedError("no relay on Windows")  # (start returns before.)
    import fcntl

    return fcntl.fcntl(descriptor, fcntl.F_DUPFD_CLOEXEC, LOW)


class Relay:
    """The relay Chief of Staff's standard error goes through (its pid), and where that standard
    error went before (a descriptor of its own, not inherited)."""

    def __init__(self, pid: int, terminal: int):
        self.pid = pid
        self.terminal = terminal
        self.lock = threading.Lock()
        self.restored = False
        self.ended = threading.Event()

    def restore(self) -> None:
        """Standard error straight to where it went again (once)."""
        with self.lock:
            if self.restored:
                return
            self.restored = True
            with suppress(ValueError, OSError):
                sys.stderr.flush()
            os.dup2(self.terminal, 2)

    def watch(self) -> None:
        with suppress(ChildProcessError):
            os.waitpid(self.pid, 0)
        self.ended.set()
        self.restore()  # It ended first (killed): what is said goes straight there again.

    def stop(self, wait: float = 2.0) -> None:
        """Before Chief of Staff exits, or starts again in its place: standard error as it was,
        and the relay given the time to copy what is left (it ends once it has)."""
        self.restore()
        self.ended.wait(wait)


RELAY: Relay | None = None


def start() -> Relay | None:
    """This process's standard error through the relay from now on (once); none where it can't
    be (a standard stream closed, no Python to run it), which leaves it as it was. The relay is
    spawned, not forked: no notice of its own start goes where standard error went."""
    global RELAY
    if RELAY is not None or sys.platform == "win32":
        return RELAY
    try:
        for standard in (0, 1, 2):
            os.fstat(standard)
    except OSError:
        return None
    terminal = own(2)
    pipe = os.pipe()
    read, write = own(pipe[0]), own(pipe[1])
    for descriptor in pipe:
        os.close(descriptor)
    try:
        pid = os.posix_spawn(
            sys.executable,
            # This file, run as a script (standard library only): it runs however the package
            # was found (installed, or on PYTHONPATH, which -I would not read).
            [sys.executable, "-I", "-S", __file__],
            {},  # It needs none of Chief of Staff's (nor its tokens).
            file_actions=[(os.POSIX_SPAWN_DUP2, read, 0), (os.POSIX_SPAWN_DUP2, terminal, 1),
                          (os.POSIX_SPAWN_DUP2, terminal, 2)],
            setsid=True,  # Ctrl+C, the terminal's signals: Chief of Staff's, not its relay's.
        )  # fmt: skip
    except (OSError, NotImplementedError):
        os.close(write)
        os.close(terminal)
        return None
    finally:
        os.close(read)
    with suppress(ValueError, OSError):
        sys.stderr.flush()
    os.dup2(write, 2)
    os.close(write)
    RELAY = Relay(pid, terminal)
    threading.Thread(target=RELAY.watch, name="stderr-relay", daemon=True).start()
    atexit.register(RELAY.stop)
    return RELAY


def stop() -> None:
    """The relay's stop, if it runs (Relay.stop)."""
    if RELAY is not None:
        RELAY.stop()


if __name__ == "__main__":
    relay()
