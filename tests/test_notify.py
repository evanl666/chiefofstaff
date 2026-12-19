"""macOS notifications (notify.py): a notifier that hangs or fails is ended in time, said in one
line (never a traceback), once for a streak, and the owner hears once on Home that they aren't
showing (0.1.77, r77-notify-timeout: the owner's 0.1.75 log had "macOS notification failed" and
a traceback ten times, osascript killed after 5 s each time)."""

import logging
import os
import sys
from pathlib import Path

import pytest
from conftest import Harness, settle

from chiefofstaff import notify
from chiefofstaff.models import Settings

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a stand-in osascript (sh)")


def stand_in(tmp_path: Path, monkeypatch, body: str) -> Path:
    """osascript as this script, on a Mac (the test's own: none shows on the owner's screen)."""
    script = tmp_path / "osascript"
    script.write_text(f"#!/bin/sh\necho $$ > '{tmp_path / 'pid'}'\n{body}\n")
    script.chmod(0o755)
    monkeypatch.setattr(notify.sys, "platform", "darwin")
    monkeypatch.setattr(notify.shutil, "which", lambda name: str(script))
    return script


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_notifier_that_hangs_is_ended_and_said_in_a_line(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(notify, "NOTIFY_SECONDS", 0.5)
    stand_in(tmp_path, monkeypatch, "exec sleep 30")
    caplog.set_level(logging.DEBUG)
    why = await notify.mac_notification("Chief of Staff", "A task finished")
    assert why == "osascript didn't finish in 0.5 s", why
    assert not alive(int((tmp_path / "pid").read_text())), "the hung notifier is ended"
    assert not [record for record in caplog.records if record.exc_info], "no traceback"


async def test_a_notifier_that_fails_says_why_and_one_that_works_nothing(tmp_path, monkeypatch):
    stand_in(tmp_path, monkeypatch, "echo 'execution error: Not authorized (-1743)' >&2; exit 1")
    why = await notify.mac_notification("Chief of Staff", "A task finished")
    assert why == "osascript failed: execution error: Not authorized (-1743)", why
    stand_in(tmp_path, monkeypatch, "exit 0")
    assert await notify.mac_notification("Chief of Staff", "A task finished") == ""


async def test_notifications_that_dont_show_are_said_once_a_streak(tmp_path, caplog):
    harness = Harness(tmp_path / "data", Settings(mac_notifications=True))
    runtime = await harness.connect()
    outcomes: list[str] = []

    async def notifier(title, text):
        return outcomes.pop(0)

    runtime.notifier = notifier
    said_on_home = runtime.owner_notice
    noticed: list[str] = []

    def owner_notice(text, settings=""):
        noticed.append(text)
        said_on_home(text, settings)

    runtime.owner_notice = owner_notice
    caplog.set_level(logging.DEBUG)

    def warned() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]

    def told() -> list[str]:
        notes = [m for m in harness.store.messages(harness.router_id) if m["kind"] == "notice"]
        # (A note that opens whole on Home, with Open Settings on General: P77-1.)
        whole = {"note": True, "settings": "general"}
        return [m["text"] for m in notes if "Mac" in m["text"] and (m["meta"] or {}) == whole]

    try:
        for _ in range(4):
            outcomes.append("osascript didn't finish in 5 s")
            runtime.alert("A task finished", session_id="w1", needs_action=False)
            await settle(runtime)
        assert warned() == [
            "macOS notifications aren't showing (osascript didn't finish in 5 s); said once "
            "until one shows."
        ], warned()
        assert told() == [
            "Desktop notifications aren't showing on this Mac (the last 3 didn't get through). "
            "Everything is still here on the page; you can turn them off in Settings → General."
        ], told()
        assert not [r for r in caplog.records if r.exc_info], "no traceback"
        outcomes.append("")
        runtime.alert("Another task finished", session_id="w1", needs_action=False)
        await settle(runtime)
        assert "macOS notifications show again." in [r.getMessage() for r in caplog.records]
        caplog.clear()
        for _ in range(3):
            outcomes.append("osascript failed: execution error")
            runtime.alert("A task failed", session_id="w1", needs_action=False)
            await settle(runtime)
        assert len(warned()) == 1 and len(noticed) == 2, "a new streak is said again, once"
    finally:
        await runtime.stop()
