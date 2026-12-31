"""The processes a command line a test runs leaves (tests/policy_oracle.py), each of them found,
however it was started, and ended: none outlives its test.

Each line has a file of its own, locked, open at a descriptor that all it starts inherits: a
fork copies it and an exec keeps it, in a process group or session of its own too, and with an
environment cleared or unreadable (macOS shows no one /bin/bash's or /bin/zsh's). While any of
them runs, the file stays locked: that is asked of the system at once, not of a list read while
another is forked. Who holds it is then looked up, and ended, until no one does. What closed the
descriptor is found by the line's mark (MARK) in its environment, where that can be read, and
is an error where only its process group tells of it. (What closed it, left the group and
shows no environment is not found: no line here does all three.)

Nothing else is ever ended: a process is, by its number, only while it is still the one looked
at (the time it started) and has the line's file or mark; never by what its command line says.

Run as a program, it is the guard (guarded): it ends the lines' processes when the tests' own
process ends before it could (killed, or ended by a time limit)."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

MARK = "ORACLE_MARK"
HELD = ".held-"  # A line's file: this and its mark.
FIRST = 100  # Its descriptor, or the next free one: past those shells and lines use.
MAC = sys.platform == "darwin"


@functools.cache
def _system() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _about(pid: int, what: int, argument: int, size: int) -> bytes:
    """What macOS says of a process (proc_pidinfo); empty of one that ended."""
    found = ctypes.create_string_buffer(size)
    got = _system().proc_pidinfo(pid, what, ctypes.c_uint64(argument), found, size)
    return found.raw[: max(0, got)]


def processes() -> list[int]:
    """This account's processes, the newest first where the system says (one that forks and
    ends, over and over, is looked at before it is gone)."""
    if MAC:
        size = 4 * 65536
        found = (ctypes.c_int * 65536)()
        got = _system().proc_listpids(4, os.geteuid(), found, size)  # (4: by user.)
        pids = [pid for pid in found[: max(0, got) // 4] if pid]
    else:
        names = [entry.name for entry in os.scandir("/proc") if entry.name.isdigit()]
        pids = sorted(map(int, names), reverse=True)
    if os.getpid() not in pids:  # (A look that failed is no sign that nothing is left.)
        raise RuntimeError(f"the system did not list its processes: {len(pids)} of them")
    return pids


def started(pid: int) -> int | None:
    """When a process started, as finely as the system says; None when it has ended."""
    if MAC:
        found = _about(pid, 3, 0, 136)  # (PROC_PIDTBSDINFO; nothing for a zombie.)
        if len(found) < 136 or struct.unpack_from("I", found, 4)[0] == 5:
            return None
        seconds, micro = struct.unpack_from("QQ", found, 120)
        return seconds * 1_000_000 + micro
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()
    except OSError:
        return None
    return None if fields[0] in "ZX" else int(fields[19])


def held(pid: int) -> list[str]:
    """The marks of the lines whose files a process has as what a line starts has them: open to
    write, from FIRST up, and kept by an exec (the tests' own copy, or one in a process they
    are just starting, is not; nor is a reader's)."""
    found = []
    if MAC:
        listed = _about(pid, 1, 0, 8 * 4096)  # (PROC_PIDLISTFDS: numbers and kinds.)
        for number, kind in struct.iter_unpack("iI", listed[: len(listed) // 8 * 8]):
            if number < FIRST or kind != 1:  # (1: a file.)
                continue
            info = ctypes.create_string_buffer(2048)
            got = _system().proc_pidfdinfo(pid, number, 2, info, 2048)  # (With its path.)
            if got < 1024:
                continue
            flags, status = struct.unpack_from("II", info.raw, 0)
            name = info.raw[got - 1024 : got].split(b"\0", 1)[0].rpartition(b"/")[2]
            if name.startswith(HELD.encode()) and flags & 3 == 3 and not status & 2:
                found.append(os.fsdecode(name)[len(HELD) :])
        return found
    with contextlib.suppress(OSError):
        for entry in os.scandir(f"/proc/{pid}/fd"):
            if int(entry.name) < FIRST:
                continue
            with contextlib.suppress(OSError, ValueError, IndexError):
                name = Path(entry.path).readlink().name
                if not name.startswith(HELD):
                    continue
                flags = Path(f"/proc/{pid}/fdinfo/{entry.name}").read_text().split("flags:")[1]
                if int(flags.split()[0], 8) & (os.O_ACCMODE | os.O_CLOEXEC) == os.O_RDWR:
                    found.append(name[len(HELD) :])
    return found


def environment(pid: int) -> list[bytes]:
    """A process's environment as it was started with; empty where the system won't say (macOS,
    of its own programs)."""
    if not MAC:
        with contextlib.suppress(OSError):
            return Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        return []
    name = (ctypes.c_int * 3)(1, 49, pid)  # (KERN_PROCARGS2: its arguments, then this.)
    size = ctypes.c_size_t(0)
    if _system().sysctl(name, 3, None, ctypes.byref(size), None, 0) or size.value < 4:
        return []
    size = ctypes.c_size_t(size.value + 4096)
    found = ctypes.create_string_buffer(size.value)
    if _system().sysctl(name, 3, found, ctypes.byref(size), None, 0) or size.value < 4:
        return []
    count = struct.unpack_from("i", found.raw)[0]
    _program, _, rest = found.raw[4 : size.value].partition(b"\0")
    return rest.lstrip(b"\0").split(b"\0")[count:]


def named(pid: int) -> list[str]:
    """The mark in a process's environment, where that can be read."""
    start = f"{MARK}=".encode()
    return [item[len(start) :].decode(errors="replace")
            for item in environment(pid) if item.startswith(start)]  # fmt: skip


def marked(prefix: str) -> dict[int, str]:
    """The processes running with a mark that starts with `prefix`: each one's mark."""
    own = os.getpid()
    return {
        pid: mark
        for pid in processes()
        if pid != own
        for mark in held(pid) + named(pid)
        if mark.startswith(prefix) and started(pid) is not None
    }


def end_process(pid: int, ours: Callable[[int], bool]) -> None:
    """A process ended, if it is one of a line's (`ours`) and still the one that was found so."""
    began = started(pid)
    if began is None or pid == os.getpid() or not ours(pid) or started(pid) != began:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


def end_marked(prefix: str, finished: set[str] | None = None) -> None:
    """Every process running with a mark that starts with `prefix` (of those `finished`, when
    told) ended, and gone (or raises)."""

    def ours(pid: int) -> bool:
        return any(
            mark.startswith(prefix) and (finished is None or mark in finished)
            for mark in held(pid) + named(pid)
        )

    deadline = time.monotonic() + 60
    while left := [pid for pid in marked(prefix) if ours(pid)]:
        if time.monotonic() > deadline:
            raise RuntimeError(f"processes lines left would not end: {sorted(left)}")
        for pid in left:
            end_process(pid, ours)
        time.sleep(0.01)


class Line:
    """What one line started: in `folder`, the file its processes hold; `group`, its process
    group (once it runs)."""

    def __init__(self, folder: Path, mark: str):
        self.path = folder / f"{HELD}{mark}"
        self.mark = mark
        self.group = 0
        self.begun = False

    def start(self, command: list[str], **options) -> subprocess.Popen:
        """The line's first process, in a session and process group of its own, with the
        line's file (locked) for it and all it starts to inherit."""
        import fcntl

        self.path.touch(0o600)
        self.begun = True
        low = os.open(self.path, os.O_RDWR)
        try:
            fcntl.flock(low, fcntl.LOCK_EX | fcntl.LOCK_NB)
            file = fcntl.fcntl(low, fcntl.F_DUPFD_CLOEXEC, FIRST)
        finally:
            os.close(low)
        try:
            process = subprocess.Popen(command, start_new_session=True, pass_fds=(file,), **options)
        finally:
            os.close(file)
        self.group = process.pid
        return process

    def held(self) -> bool:
        """Whether any process still has the line's file."""
        import fcntl

        look = os.open(self.path, os.O_RDWR)
        try:
            fcntl.flock(look, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(look)
        return False

    def grouped(self) -> list[int]:
        """The processes of its process group that have not ended."""
        if not self.group:
            return []
        with contextlib.suppress(PermissionError):  # (macOS, of a group all of whose ended.)
            try:
                os.killpg(self.group, 0)
            except ProcessLookupError:
                return []
        found = []
        for pid in processes():
            with contextlib.suppress(OSError):
                if os.getpgid(pid) == self.group and started(pid) is not None:
                    found.append(pid)
        return found

    def ours(self, pid: int) -> bool:
        """Whether a process is one the line started: it has its file, or its mark."""
        return self.mark in held(pid) or self.mark in named(pid)

    def left(self) -> bool:
        """Whether anything the line started still runs."""
        return self.held() or bool(self.grouped())

    def end(self, seconds: float = 60) -> None:
        """All that the line started ended, and gone (or raises)."""
        deadline = time.monotonic() + seconds
        while self.left():
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"processes of a line would not end: {marked(self.mark)}, "
                    f"its group's {self.grouped()}"
                )
            for pid in processes():
                end_process(pid, self.ours)
            time.sleep(0.002)


_guard: subprocess.Popen | None = None
_guarded = 0
_guarding = threading.Lock()


@contextlib.contextmanager
def guarded() -> Iterator[Callable[[Path], None]]:
    """While lines run, a guard beside the tests (one, however many run): told each line's file
    as it starts and again once it has ended, it ends what is left of the others when the
    tests' process is gone, which it knows by the end of its input."""
    global _guard, _guarded
    with _guarding:
        if not _guarded:
            _guard = subprocess.Popen(
                [sys.executable, "-I", "-S", __file__],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        _guarded += 1
        guard = _guard
    assert guard is not None and guard.stdin is not None
    told = guard.stdin

    def tell(path: Path) -> None:
        with _guarding:
            told.write(os.fsencode(path) + b"\0")
            told.flush()

    try:
        yield tell
    finally:
        with _guarding:
            _guarded -= 1
            if not _guarded:
                _guard = None
                told.close()
                guard.wait()


@contextlib.contextmanager
def running(folder: Path, mark: str, among: bool = False) -> Iterator[Line]:
    """A line that runs: whatever ends this block (an error, a time limit), all that the line
    started is ended, and gone (or raises). One `among` many leaves the look for what closed
    the line's file (every process's environment read) to who runs them (end_marked)."""
    line = Line(folder, mark)
    with guarded() as tell:
        tell(line.path)
        try:
            yield line
        finally:
            if line.begun:
                line.end()
                if not among:
                    end_marked(mark, {mark})
                line.path.unlink()
            tell(line.path)


def guard(told: bytes) -> None:
    """The lines told once are those that had not ended: what is left of each is ended."""
    left: set[bytes] = set()
    for path in told.split(b"\0"):
        left ^= {path} if path else set()
    for path in map(Path, map(os.fsdecode, left)):
        with contextlib.suppress(FileNotFoundError, RuntimeError):
            Line(path.parent, path.name.removeprefix(HELD)).end()


if __name__ == "__main__":
    guard(sys.stdin.buffer.read())
