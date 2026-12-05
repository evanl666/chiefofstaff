"""The owner's own agent CLI resuming a worker's conversation by hand (in a terminal), as its
command line shows it: what Chief of Staff does of it (Workers.refresh_elsewhere)."""

import asyncio
import time
from contextlib import suppress

from chiefofstaff import backend as backend_module


async def opened_by_hand(tmp_path, program: str, *arguments: str):
    """The owner's own CLI, resuming a conversation (as its command line shows it)."""
    command = tmp_path / "by-hand" / program
    command.parent.mkdir(exist_ok=True)
    command.write_text("#!/bin/sh\nsleep 60\nexit 0\n")
    command.chmod(0o755)
    return await asyncio.create_subprocess_exec(str(command), *arguments)


def shown_resuming(pid: int, program: str) -> bool:
    """Whether the processes show `pid` as the owner's `program` resuming a conversation, as
    Chief of Staff reads command lines (backend.resumed_elsewhere): a moment after it starts,
    `ps` can show it as `(sh)`, before /bin/sh runs the script."""
    with suppress(backend_module.ProcessesUnreadError):
        return pid in backend_module.resumed_elsewhere(program, set()).values()
    return False


async def seen_by_hand(runtime, worker: str, terminal, seconds: float = 10.0):
    """The owner's CLI (`terminal`) seen with the worker open by Chief of Staff's look
    (Workers.refresh_elsewhere): once the processes show its command line (a look before that
    reads it closed, and acts on it: what was held for it goes), looked at again until a look
    reads it (one under load may not read the processes, and decides nothing). What a test
    asserts then is Chief of Staff's, not how soon the OS shows a process started."""
    deadline = time.monotonic() + seconds
    program = runtime.agent(worker)
    while not await asyncio.to_thread(shown_resuming, terminal.pid, program):
        assert time.monotonic() < deadline, "its process never showed as its CLI"
        await asyncio.sleep(0.05)
    while True:
        await runtime.workers.refresh_elsewhere()
        if runtime.is_elsewhere(runtime.store.session(worker)) == terminal.pid:
            return
        assert time.monotonic() < deadline, "its terminal never seen open"
        await asyncio.sleep(0.05)


async def closed_by_hand(runtime, worker: str, seconds: float = 10.0):
    """The owner's CLI ended: Chief of Staff's look again until one reads it closed (one under
    load may not read the processes, and decides nothing: the last read stands)."""
    deadline = time.monotonic() + seconds
    while True:
        await runtime.workers.refresh_elsewhere()
        if not runtime.is_elsewhere(runtime.store.session(worker)):
            return
        assert time.monotonic() < deadline, "its terminal never seen closed"
        await asyncio.sleep(0.05)


def no_longer_open(harness) -> int:
    return sum(
        "is no longer open in a terminal" in text for _, text in harness.kinds(harness.router_id)
    )


async def resumed_by_hand_is_let_go_and_said_closed_once(harness, runtime, worker, terminal):
    """While the owner's terminal has it: let go of, and nothing said of it closing (however
    often Chief of Staff looks); once closed there, said once."""
    await seen_by_hand(runtime, worker, terminal)
    harness.store.set(f"refusedopen:{worker}", "1")  # A message was refused meanwhile.
    for _ in range(3):
        await runtime.workers.refresh_elsewhere()
    assert runtime.is_elsewhere(harness.store.session(worker))
    assert not runtime.states.is_live(worker), "let go of: never two writing to it"
    assert no_longer_open(harness) == 0
    terminal.kill()
    await terminal.wait()
    await closed_by_hand(runtime, worker)
    for _ in range(2):
        await runtime.workers.refresh_elsewhere()
    assert not runtime.is_elsewhere(harness.store.session(worker))
    assert no_longer_open(harness) == 1
