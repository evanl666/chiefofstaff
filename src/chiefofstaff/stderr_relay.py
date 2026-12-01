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
is as it was. Where its standard output goes to that same file (a terminal, `>> log 2>&1`), it
takes that pipe too, so that the two keep their order. It runs in a session of its own (Ctrl+C
is Chief of Staff's alone) and ends once every writer is gone, so what Chief of Staff says last,
however it ends (a crash's traceback too), is copied first. Should it end before, or find it
can't write there any more (a closed terminal), Chief of Staff writes there itself again.
"""

from __future__ import annotations

import atexit
import errno
import os
import re
import select
import sys
import threading
import time
from contextlib import suppress

NOTICE = re.compile(
    rb"[^\n]{1,200}?\(\d+\) MallocStackLogging: can't turn off malloc stack logging because it "
    rb"was not enabled\.?\r?\n"
)
# One read takes all a pipe holds: a notice, written at once, is never read in two parts.
CHUNK = 1 << 20
# Where nothing can be written any more: a terminal closed, a reader gone, no such descriptor.
GONE = {errno.EIO, errno.ENXIO, errno.EPIPE, errno.EBADF}
# The relay's descriptors as it starts (its stdin, stdout and stderr, and how it says it can't
# write any more), and the lowest one Chief of Staff keeps its own ends at: never one of those,
# whatever standard stream is closed.
SOURCE, TARGET, STATUS = 0, 1, 3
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


def relay(source: int = SOURCE, target: int = TARGET, status: int = STATUS) -> None:
    """`source` copied to `target` less the notice, until every writer has closed it. A write
    refused for now (EAGAIN: a terminal another program left non-blocking) waits until it can go;
    one that fails otherwise (a disk full for a while) loses its part only. Once `target` is gone
    (GONE), the relay says so on `status` (Chief of Staff writes there itself again: Relay.watch)
    and reads on to the end, so that no writer is stopped by a pipe nobody reads."""
    at_line_start, writable = True, True
    while data := os.read(source, CHUNK):
        kept = memoryview(without_notices(data, at_line_start))
        at_line_start = data.endswith(b"\n")
        while writable and kept:
            try:
                kept = kept[os.write(target, kept) :]
            except BlockingIOError:
                select.select([], [target], [], 1.0)
                time.sleep(0.005)  # (Never a busy loop, should it say it can take more anyway.)
            except OSError as error:
                if error.errno not in GONE:
                    break
                writable = False
                with suppress(OSError):
                    os.write(status, b"!")


def own(descriptor: int) -> int:
    """A descriptor of Chief of Staff's own for what `descriptor` is (not inherited), at LOW or
    above: one of the relay's own descriptors (0 to 3) it never is."""
    if sys.platform == "win32":
        raise NotImplementedError("no relay on Windows")  # (start returns before.)
    import fcntl

    return fcntl.fcntl(descriptor, fcntl.F_DUPFD_CLOEXEC, LOW)


class Relay:
    """The relay (its pid); where Chief of Staff's standard streams it took went before (its
    stderr's, and its stdout's when that is the same file), each a descriptor of its own; and
    where the relay says it can't write any more."""

    def __init__(self, pid: int, saved: dict[int, int], status: int):
        self.pid = pid
        self.saved = saved
        self.status = status
        self.lock = threading.Lock()
        self.restored = False
        self.ended = threading.Event()

    def restore(self) -> None:
        """Standard error (and output) straight to where they went again (once)."""
        with self.lock:
            if self.restored:
                return
            self.restored = True
            for stream in (sys.stdout, sys.stderr):
                with suppress(AttributeError, ValueError, OSError):
                    stream.flush()
            for standard, original in self.saved.items():
                os.dup2(original, standard)

    def watch(self) -> None:
        # Its word that it can't write there any more, or its end (killed, or done).
        with suppress(OSError):
            os.read(self.status, 1)
        self.restore()
        with suppress(ChildProcessError):
            os.waitpid(self.pid, 0)
        self.ended.set()

    def stop(self, wait: float = 2.0) -> None:
        """Before Chief of Staff exits, or starts again in its place: its standard streams as they
        were, and the relay given the time to copy what is left (it ends once it has)."""
        self.restore()
        self.ended.wait(wait)


RELAY: Relay | None = None


def start() -> Relay | None:
    """This process's standard error (and its stdout, where it is the same file) through the
    relay from now on (once); none where it can't be (no standard error, no Python to run it),
    which leaves them as they were. Its stdin it never needs: closed, or a terminal macOS revoked
    once its window closed (a detached `nohup chiefofstaff >> log 2>&1 &`'s), it starts all the
    same. The relay is spawned, not forked: no notice of its own start goes where standard error
    went."""
    global RELAY
    if RELAY is not None or sys.platform == "win32":
        return RELAY
    import fcntl

    try:
        fcntl.fcntl(2, fcntl.F_GETFD)
    except OSError:
        return None
    try:
        same = os.path.samestat(os.fstat(1), os.fstat(2))
    except OSError:
        same = False  # Stdout closed, or a revoked terminal: it stays as it is.
    taken = (1, 2) if same else (2,)
    saved = {standard: own(standard) for standard in taken}
    pipes = [os.pipe(), os.pipe()]
    (read, write), (status, told) = [(own(a), own(b)) for a, b in pipes]
    for descriptor in (end for pair in pipes for end in pair):
        os.close(descriptor)
    try:
        pid = os.posix_spawn(
            sys.executable,
            # This file, run as a script (standard library only): it runs however the package
            # was found (installed, or on PYTHONPATH, which -I would not read).
            [sys.executable, "-I", "-S", __file__],
            {},  # It needs none of Chief of Staff's (nor its tokens).
            file_actions=[(os.POSIX_SPAWN_DUP2, read, SOURCE),
                          (os.POSIX_SPAWN_DUP2, saved[2], TARGET),
                          (os.POSIX_SPAWN_DUP2, saved[2], 2),
                          (os.POSIX_SPAWN_DUP2, told, STATUS)],
            setsid=True,  # Ctrl+C, the terminal's signals: Chief of Staff's, not its relay's.
        )  # fmt: skip
    except (OSError, NotImplementedError):
        for descriptor in (write, status, *saved.values()):
            os.close(descriptor)
        return None
    finally:
        os.close(read)
        os.close(told)
    for stream in (sys.stdout, sys.stderr):
        with suppress(AttributeError, ValueError, OSError):
            stream.flush()
    for standard in taken:
        os.dup2(write, standard)
    os.close(write)
    RELAY = Relay(pid, saved, status)
    threading.Thread(target=RELAY.watch, name="stderr-relay", daemon=True).start()
    atexit.register(RELAY.stop)
    return RELAY


def stop() -> None:
    """The relay's stop, if it runs (Relay.stop)."""
    if RELAY is not None:
        RELAY.stop()


if __name__ == "__main__":
    relay()
