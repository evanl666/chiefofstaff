"""What a command line a test runs leaves running (tests/line_processes.py): all of it is found
and ended, whatever ends the test, and nothing that is not the line's ever is."""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

if sys.platform == "win32":
    pytest.skip("the lines run in bash and zsh", allow_module_level=True)

import line_processes as lines
import policy_oracle as oracle

LOOP = "while :; do sleep 1; done"
PYTHON = f"{sys.executable} -S -c"
# In a session of its own, with no environment, as a program of the system's own.
CLEARED = (
    f"{PYTHON} 'import os; os.setsid(); "
    f'os.execve("/bin/bash", ["bash", "--norc", "--noprofile", "-c", "{LOOP}"], {{}})\' &'
)
# Never the same process for long: each forks the next and ends, while the look goes on.
RELAY = (
    f"{PYTHON} 'import os, time; os.setsid()\n"
    "while True:\n time.sleep(0.002)\n if os.fork(): os._exit(0)' &"
)
# What closed all it was given to hold: its environment says whose it is.
CLOSED = f"{PYTHON} 'import os, time; os.setsid(); os.closerange(3, 4096); time.sleep(600)' &"


def wait(until) -> None:
    deadline = time.monotonic() + 60  # (A busy machine; it takes a moment.)
    while not until():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def there(group: int) -> bool:
    """Whether a process group has anyone, as the system says (and nothing else)."""
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # (macOS: all of it has ended, and waits to be reaped.)
        return False
    return True


@pytest.fixture
def ended():
    """The process groups a test names, ended after it (where what it tests did not)."""
    groups: list[int] = []
    yield groups
    for group in groups:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)


@pytest.mark.parametrize(
    ("line", "shell"),
    [
        (f"{LOOP} &", "bash"),
        (f"( {LOOP} & ); exit 0", "bash"),
        (f"{LOOP} & disown", "bash"),
        (f"{LOOP} &!", "zsh"),
        (LOOP, "bash"),
        (CLEARED, "bash"),
        (RELAY, "bash"),
        (CLOSED, "bash"),
    ],
)
def test_all_a_line_leaves_is_seen_and_ended(line, shell, tmp_path):
    """Each kept its output open: the end of that, read here, says all of them are gone."""
    if not (found := shutil.which(shell)):
        pytest.skip(f"no {shell} here")
    mark = f"left-{os.getpid()}-{time.monotonic_ns()}"
    with lines.running(tmp_path, mark) as run:
        process = run.start(
            [found, "-c", line],
            env={"PATH": os.environ["PATH"], lines.MARK: mark},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if line != LOOP:
            process.wait()
        time.sleep(0.3)
        output = process.stdout
        assert output is not None
        os.set_blocking(output.fileno(), False)
        assert output.read() is None, "nothing was left running: this tests nothing"
        if line != RELAY:  # (Which one it is when asked has ended by the time it is said.)
            wait(lambda: mark in lines.marked(mark).values())
    wait(lambda: output.read() == b"")
    output.close()
    process.wait()
    assert not lines.marked(mark)


def test_a_line_ends_when_its_run_is_interrupted(tmp_path, monkeypatch, ended):
    """A time limit's exception (pytest-timeout), or ^C, as the oracle waits for a line."""

    class Interrupted(subprocess.Popen):
        def wait(self, timeout=None):
            if timeout == 10:
                wait((box.folder("feat") / "group").read_text)
                ended.append(self.pid)
                raise KeyboardInterrupt
            return super().wait(timeout)

    box = oracle.Sandbox(tmp_path / "box")
    (box.folder("feat") / "group").write_text("")
    monkeypatch.setattr(subprocess, "Popen", Interrupted)
    with pytest.raises(KeyboardInterrupt):
        box.run(f"echo $$ > group; {LOOP}", "feat")
    assert not there(*ended)


@pytest.mark.parametrize("line", [LOOP, f"{LOOP} &"])
@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL])
def test_a_line_ends_when_the_tests_are_killed(line, how, tmp_path, ended):
    """`until git -C repo push origin main; do sleep 1; done` and `while :; do sleep 1; done &!`
    were found hours after their run, their parent gone: a run of the tests ended from outside,
    its line running, left exactly those."""
    (tmp_path / "group").write_text("")
    code = (
        "import sys; from pathlib import Path; sys.path[:0] = [sys.argv[1]]; "
        "import policy_oracle; box = policy_oracle.Sandbox(Path(sys.argv[2])); "
        "box.run(sys.argv[3], 'feat')"
    )
    group = tmp_path / "box" / "feat" / "group"
    run = subprocess.Popen(
        [sys.executable, "-c", code, str(Path(__file__).parent), str(tmp_path / "box"),
         f"echo $$ > group; {line}"],
    )  # fmt: skip
    try:
        wait(lambda: group.exists() and group.read_text().strip())
        ended.append(int(group.read_text()))
        time.sleep(0.2)
        assert there(*ended)
    finally:
        run.send_signal(how)
        run.wait()
    wait(lambda: not there(*ended))


def test_nothing_but_the_lines_own_is_ended(tmp_path):
    """Not a process whose command line says the line's mark, one that reads the line's file,
    another line's whose mark begins as this one's, nor one that got an ended one's number."""
    mark = f"own-{os.getpid()}-{time.monotonic_ns()}"
    sleep = "import time; time.sleep(600)"
    read = f"import os, sys; os.dup2(os.open(sys.argv[1], os.O_RDONLY), 150); print(1, flush=True); {sleep}"  # noqa: E501
    others: list[subprocess.Popen] = []
    try:
        with lines.running(tmp_path, f"{mark}0") as other, lines.running(tmp_path, mark) as run:
            run.start(["/bin/sh", "-c", LOOP], env={lines.MARK: mark, "PATH": os.defpath})
            others.append(subprocess.Popen([sys.executable, "-c", sleep, f"{lines.MARK}={mark}"]))
            reader = [sys.executable, "-c", read, str(run.path)]
            others.append(subprocess.Popen(reader, stdout=subprocess.PIPE))
            assert others[-1].stdout is not None
            others[-1].stdout.readline()
            others.append(other.start([sys.executable, "-c", sleep]))
            run.end()
            lines.end_marked(mark, {mark})
            assert not run.left()
            assert [process.poll() for process in others] == [None] * 3
            starts = iter([1, 2])
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(lines, "started", lambda _: next(starts))
                lines.end_process(others[0].pid, lambda _: True)
            assert others[0].poll() is None
    finally:
        for process in others:
            process.kill()
            process.wait()


def test_a_process_that_would_not_end_is_an_error(tmp_path, monkeypatch):
    """Never a silent pass: nor when the system lists no processes (`ps` that failed once read
    as none left)."""
    with lines.running(tmp_path, f"stays-{os.getpid()}-{time.monotonic_ns()}") as run:
        process = run.start(["/bin/sh", "-c", LOOP], env={"PATH": os.defpath})
        with monkeypatch.context() as patch:
            patch.setattr(lines.os, "kill", lambda *_: None)
            with pytest.raises(RuntimeError, match="would not end"):
                run.end(seconds=0.5)
        with monkeypatch.context() as patch:
            patch.setattr(lines.os, "getpid", lambda: 2**30)
            with pytest.raises(RuntimeError, match="did not list"):
                run.end(seconds=0.5)
        assert process.poll() is None
    process.wait()
    assert process.returncode == -signal.SIGKILL
