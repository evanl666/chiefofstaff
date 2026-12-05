"""Live test of a new user's first run (the 0.1.65 launch bug bash), on real Copilot, each
Chief of Staff in a terminal of its own (a pseudo-terminal: what it prints is what the user
sees, and Ctrl+C reaches its whole process group, Copilot's CLI too).

  F1  No coding agent ready: a scratch PATH without copilot, codex or claude, and a Copilot home
      of its own. The terminal says so in one calm line, no traceback; Home's card offers to
      set one up. Copilot then installed (put on the PATH) and still signed out: one more line.
      Ctrl+C: no traceback.
  F2  A fresh data folder on real Copilot (signed in by token). Nothing is learned or spent
      before the first request: no credit and no *Watch for you* session two minutes and more
      after the start. One repository given to *Where is your code?*: the folder it is in is
      offered; added, it is the code folder. The first request gets its result; Usage says what
      a credit is. An old Copilot runtime it downloaded is deleted (never another program's,
      the SDK's own default or the one before), and Storage counts them. Two minutes after the
      request, learning starts. Ctrl+C: no traceback anywhere in the terminal.
  F3  No git on the PATH: *Add* says Chief of Staff needs git, and how to get it; nothing in
      the terminal but that line.

HOME, the Copilot home, Codex's and Claude's are the run's own; the owner's are not read or
changed (scripts/owner_files.py check). Signs in with COPILOT_GITHUB_TOKEN, or the gh CLI's
token when that is not set. Uses a few premium requests (LIVE_FIRST_RUN_MODEL: claude-haiku-5.5
by default), downloads Copilot's runtime once into the run's HOME (about 100 MB) unless
LIVE_FIRST_RUN_HOME names one that has it, and takes about 12 minutes. Ports LIVE_FIRST_RUN_PORT
(21180) and the next two; screenshots in LIVE_FIRST_RUN_SHOTS (browser-shots/first-run).

    uv run --with playwright python scripts/live_first_run.py [F1 F2 F3]
"""

import asyncio
import fcntl
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

import httpx
from playwright.async_api import async_playwright, expect

from chiefofstaff.backend import FALLBACK_CLI, malloc_notice
from chiefofstaff.runtime import COPILOT_RUNTIMES

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("LIVE_FIRST_RUN_PORT", "21180"))
MODEL = os.environ.get("LIVE_FIRST_RUN_MODEL", "claude-haiku-5.5")
SHOTS = Path(os.environ.get("LIVE_FIRST_RUN_SHOTS") or ROOT / "browser-shots" / "first-run")
CALM = "Set one up on the page; Chief of Staff goes on by itself once one is ready."
GIT_MISSING = "Chief of Staff needs git, and git isn't installed here."
AGENTS = {"copilot", "codex", "claude", "git"}
COLOURS = re.compile(r"\x1b\[[0-9;]*m")
TERMINALS: list["Terminal"] = []


def log(text: str):
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


def scratch_path(folder: Path, hidden: set[str], shown: dict[str, str]) -> str:
    """A PATH of the system's folders, each mirrored without `hidden`, and `shown` (name: the
    program) in a folder of its own first. A stub `osascript` comes first: nothing here shows a
    desktop notification."""
    first = folder / "first"
    first.mkdir(parents=True, exist_ok=True)
    (first / "osascript").write_text("#!/bin/sh\nexit 0\n")
    (first / "osascript").chmod(0o755)
    for name, program in shown.items():
        (first / name).unlink(missing_ok=True)
        (first / name).symlink_to(program)
    folders = [str(first)]
    for index, each in enumerate(os.environ["PATH"].split(os.pathsep)):
        if not each or not Path(each).is_dir():
            continue
        mirror = folder / f"path-{index}"
        mirror.mkdir(exist_ok=True)
        for entry in Path(each).iterdir():
            if entry.name not in hidden and not (mirror / entry.name).exists():
                (mirror / entry.name).symlink_to(entry)
        folders.append(str(mirror))
    return os.pathsep.join(folders)


def token() -> str:
    if found := os.environ.get("COPILOT_GITHUB_TOKEN"):
        return found
    done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class Terminal:
    """Chief of Staff run in a pseudo-terminal of its own, as a user's terminal runs it: all it
    prints is kept (`text`); ctrl_c() presses Ctrl+C there."""

    def __init__(
        self, name: str, root: Path, port: int, path: str, home: Path, env: dict, kv: dict
    ):
        self.name, self.port = name, port
        self.data = root / "data"
        copilot_home = root / "copilot"
        for folder in (self.data.parent, copilot_home, root / "codex", root / "claude"):
            folder.mkdir(parents=True, exist_ok=True)
        self.seed(kv)
        self.env = {
            "HOME": str(home), "PATH": path, "TERM": "xterm-256color", "LANG": "en_US.UTF-8",
            "TMPDIR": str(root / "tmp"), "COPILOT_HOME": str(copilot_home),
            "CODEX_HOME": str(root / "codex"), "CLAUDE_CONFIG_DIR": str(root / "claude"),
            "CHIEFOFSTAFF_UPDATE_CHECK": "0", "CHIEFOFSTAFF_AGENT_DIRS": "", **env,
        }  # fmt: skip
        (root / "tmp").mkdir(exist_ok=True)
        self.output = bytearray()
        TERMINALS.append(self)
        self.process: subprocess.Popen | None = None
        self.master = -1
        self.reader: asyncio.Task | None = None

    def seed(self, kv: dict):
        """Desktop notifications off before the first start (the store made, nothing else but
        `kv`)."""
        code = (
            "import json, sys; from pathlib import Path; from chiefofstaff.store import Store; "
            "s = Store(Path(sys.argv[1])); t = s.settings(); s.save_settings(t.model_copy("
            "update={'mac_notifications': False, 'digest_time': ''})); "
            "[s.set(k, v) for k, v in json.loads(sys.argv[2]).items()]; s.close()"
        )
        subprocess.run([sys.executable, "-c", code, str(self.data), json.dumps(kv)], check=True)

    async def start(self):
        master, slave = os.openpty()

        def controlling():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        self.process = subprocess.Popen(
            [sys.executable, "-m", "chiefofstaff", "--no-browser", "--port", str(self.port),
             "--data-dir", str(self.data)],
            stdin=slave, stdout=slave, stderr=slave, env=self.env, preexec_fn=controlling,
            close_fds=True,
        )  # fmt: skip
        os.close(slave)
        self.master = master
        self.reader = asyncio.create_task(asyncio.to_thread(self.read))
        url = await self.until(lambda: re.search(r"#token=([\w-]+)", self.text), 90)
        self.http = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.port}",
            headers={"origin": f"http://127.0.0.1:{self.port}", "X-Chief-Key": url.group(1)},
            timeout=60,
        )
        self.url = f"http://127.0.0.1:{self.port}/#token={url.group(1)}"
        await self.until_answers()

    def read(self):
        while True:
            ready, _, _ = select.select([self.master], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(self.master, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    return
                self.output.extend(chunk)
            elif self.process and self.process.poll() is not None:
                return

    @property
    def text(self) -> str:
        """What it printed, without the colours a terminal shows (uvicorn's INFO)."""
        return COLOURS.sub("", self.output.decode(errors="replace").replace("\r\n", "\n"))

    def end(self):
        """Ended, should a scenario fail before its Ctrl+C; what its terminal showed is kept
        beside the screenshots (its token left out)."""
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        shown = re.sub(r"#token=[\w-]+", "#token=…", self.text)
        (SHOTS / f"{self.name.lower()}-terminal.txt").write_text(shown)

    async def until(self, check, seconds: float):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if found := check():
                return found
            await asyncio.sleep(0.5)
        raise AssertionError(f"{self.name}: timed out; the terminal:\n{self.text[-3000:]}")

    async def until_answers(self):
        for _ in range(200):
            try:
                if (await self.http.get("/api/health")).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.3)
        raise AssertionError(f"{self.name}: its page never answered")

    async def state(self) -> dict:
        return (await self.http.get("/api/state")).json()

    async def ctrl_c(self) -> int:
        """Ctrl+C in its terminal; its exit code once it has stopped."""
        os.write(self.master, b"\x03")
        assert self.process
        code = await asyncio.to_thread(self.process.wait, 90)
        if self.reader:
            await self.reader
        os.close(self.master)
        await self.http.aclose()
        return code

    def lines(self) -> list[str]:
        """What it printed but for its launch banner and the server's own INFO lines."""
        skip = ("Chief of Staff", "Private launch URL", "Data:", "Closing the browser", "INFO:",
                "^C", "Chief of Staff is still starting")  # fmt: skip
        # (macOS's malloc notice, which children of Copilot's print at times: harmless, and kept
        # out of the terminal by the stderr relay, a fix of its own.)
        return [line for line in self.text.splitlines() if line.strip() and
                not line.startswith(skip) and not malloc_notice(line)]  # fmt: skip


def calm(terminal: Terminal, expected: list[str]):
    said = terminal.lines()
    assert "Traceback" not in terminal.text, terminal.text[-3000:]
    assert said == expected, f"{terminal.name}: the terminal said {said}"


async def f1_no_agent(root: Path, home: Path, browser):
    path = scratch_path(root / "bin", AGENTS - {"git"}, {})
    terminal = Terminal("F1", root, PORT, path, home, {}, {})
    await terminal.start()
    state: dict = {}
    for _ in range(60):
        state = await terminal.state()
        if state["runtime"].get("waits"):
            break
        await asyncio.sleep(0.5)
    assert state["runtime"].get("setup"), state["runtime"]
    not_found = (
        "No coding agent is ready yet: Copilot CLI 'copilot' not found. Install it and sign in, "
        f"or fix the command in Settings. {CALM}"
    )
    calm(terminal, [not_found])
    page = await browser.new_page(viewport={"width": 1280, "height": 900})
    await page.goto(terminal.url)
    await expect(page.locator("#home-setup .label")).to_have_text("Set up a coding agent")
    await page.screenshot(path=SHOTS / "f1-no-agent.png")
    await page.close()
    log("F1: no agent ready: one calm line in the terminal, the setup card on Home")
    # Installed now (as Install on the card leaves it), not signed in yet.
    real = shutil.which("copilot")
    assert real, "the Copilot CLI is not installed here"
    (Path(path.split(os.pathsep)[0]) / "copilot").symlink_to(real)
    if node := shutil.which("node"):
        with_node = Path(path.split(os.pathsep)[0]) / "node"
        if not with_node.exists():
            with_node.symlink_to(node)
    await terminal.http.post("/api/runtime/reconnect")
    await terminal.until(lambda: "Copilot is not signed in." in terminal.text, 120)
    await asyncio.sleep(5)
    calm(terminal, [not_found, f"No coding agent is ready yet: Copilot is not signed in. {CALM}"])
    log("F1: installed, signed out: one more line")
    code = await terminal.ctrl_c()
    assert code == 0, code
    calm(terminal, [not_found, f"No coding agent is ready yet: Copilot is not signed in. {CALM}"])
    log("F1: Ctrl+C: no traceback")


def repository(folder: Path, failing: bool = False):
    folder.mkdir(parents=True)
    (folder / "calc.py").write_text("def add(a, b):\n    return a - b\n" if failing else "X = 1\n")
    if failing:
        (folder / "test_calc.py").write_text(
            "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
        )
    git = ["git", "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
    for command in (["git", "init", "-q", "-b", "main"], ["git", "add", "."],
                    [*git, "commit", "-qm", "init"]):  # fmt: skip
        subprocess.run(command, cwd=folder, check=True, capture_output=True)


def old_runtimes(home: Path) -> Path:
    """Older Copilot runtimes in the SDK's cache of this HOME: 1.0.107 one an earlier Chief of
    Staff downloaded (its store says so: Runtime.tidy_runtimes), 1.0.105 the SDK's own default
    (kept), 1.0.106 another program's (kept), 1.0.108 the one before its own (kept)."""
    root = home / "Library" / "Caches" / "github-copilot-sdk" / "cli"
    if sys.platform != "darwin":
        root = home / ".cache" / "github-copilot-sdk" / "cli"
    for version in ("1.0.105", "1.0.106", "1.0.107", "1.0.108"):
        bundle = root / version / "prebuilds" / "any"
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "copilot-runtime").write_bytes(b"\0" * 1_000_000)
    return root


async def f2_fresh(root: Path, home: Path, browser):
    code = home / "workspace"
    for name in ("acme-calc", "notes-site"):
        if not (code / name).exists():
            repository(code / name, failing=name == "acme-calc")
    cache = old_runtimes(home)
    path = scratch_path(root / "bin", AGENTS - {"git", "copilot"}, {})
    recorded = {COPILOT_RUNTIMES: json.dumps(["1.0.105", "1.0.107"])}
    env = {"COPILOT_GITHUB_TOKEN": token()}
    terminal = Terminal("F2", root, PORT + 1, path, home, env, recorded)
    await terminal.start()
    started = time.monotonic()
    state: dict = {}
    for _ in range(240):
        state = await terminal.state()
        if state["runtime"]["state"] == "ready":
            break
        await asyncio.sleep(0.5)
    assert state["runtime"]["state"] == "ready", state["runtime"]
    await terminal.http.post("/api/settings", json={"model": MODEL})
    page = await browser.new_page(viewport={"width": 1280, "height": 900})
    await page.goto(terminal.url)
    card = page.locator("#home-setup")
    await expect(card).to_contain_text("Where is your code?")
    await card.locator("input").fill(str(code / "acme-calc"))
    await card.get_by_role("button", name="Add").click()
    await expect(card).to_contain_text("Are your other repositories in ~/workspace too?")
    await expect(card.locator("input")).to_have_value("~/workspace")
    await card.screenshot(path=SHOTS / "f2-code-folder-offer.png")
    await card.get_by_role("button", name="Add").click()
    await expect(card).to_have_count(0)
    settings = (await terminal.state())["settings"]
    assert settings["code_folder"] == str(code.resolve()), settings
    log("F2: one repository given: its folder offered, then the code folder")

    # Two minutes and more after the start, before any request: nothing learned or spent.
    await asyncio.sleep(max(0, 150 - (time.monotonic() - started)))
    since = int(time.time()) - 3600
    usage = (await terminal.http.get(f"/api/usage?since={since}")).json()
    sessions = [row["title"] for row in (await terminal.state())["sessions"]]
    assert usage["total"]["calls"] == 0 and usage["total"]["credits"] == 0, usage["total"]
    assert not {"Watch for you", "Learn how you work"} & set(sessions), sessions
    log("F2: 150 s after the start, before any request: 0 credits, no learning")

    runtimes: dict = {}
    for _ in range(240):
        storage = (await terminal.http.get("/api/storage")).json()
        if runtimes := storage.get("runtimes"):
            break
        await asyncio.sleep(1)
    assert runtimes, "Copilot's runtime set up and tidied"
    assert runtimes["versions"] == ["1.0.105", "1.0.106", "1.0.108", FALLBACK_CLI], runtimes
    assert runtimes["deleted"] == ["1.0.107"], runtimes
    left = sorted(entry.name for entry in cache.iterdir() if not entry.name.startswith("."))
    assert left == ["1.0.105", "1.0.106", "1.0.108", FALLBACK_CLI], left
    await page.locator("#storage-button").click()
    await expect(page.locator("#storage-runtimes")).to_be_visible()
    await page.locator("#storage-runtimes").screenshot(path=SHOTS / "f2-storage-runtimes.png")
    await page.keyboard.press("Escape")
    log(
        f"F2: an old Copilot runtime it downloaded deleted, others kept; Storage counts "
        f"{runtimes['size'] // 10**6} MB"
    )

    asked = time.monotonic()
    box = page.locator("#composer-input")
    await box.fill("Fix the failing test in acme-calc")
    await box.press("Enter")
    task = page.locator("#needs .card.task")
    await expect(task.first).to_be_visible(timeout=600_000)
    await page.screenshot(path=SHOTS / "f2-first-result.png")
    log(f"F2: first result in {time.monotonic() - asked:.0f}s")
    await page.locator("#usage-button").click()
    # What a credit is: folded beside the range's total until asked (0.1.70).
    await page.get_by_role("button", name="What's a credit?").click()
    note = page.locator("#usage-credit-note")
    await expect(note).to_contain_text("Credits are the cost Copilot reports across model calls.")
    await expect(note).to_contain_text("Token-based plans use AI credits.")
    await page.locator("#usage-dialog").screenshot(path=SHOTS / "f2-usage.png")
    await page.keyboard.press("Escape")
    log("F2: Usage says what a credit is")

    # Learning, then: two minutes after the request.
    async def learning() -> bool:
        titles = [row["title"] for row in (await terminal.state())["sessions"]]
        titles += [row["title"] for row in (await terminal.state()).get("closed", [])]
        return any(title in ("Watch for you", "Learn how you work") for title in titles)

    for _ in range(300):
        if await learning():
            break
        await asyncio.sleep(1)
    assert await learning(), "learning starts after the first request"
    log(f"F2: learning started {time.monotonic() - asked:.0f}s after the first request")
    await page.close()
    code = await terminal.ctrl_c()
    assert code == 0, code
    calm(terminal, [])
    log("F2: Ctrl+C: nothing but the banner and the server's lines in the terminal")


async def f3_no_git(root: Path, home: Path, browser):
    code = home / "workspace"
    if not (code / "notes-site").exists():
        repository(code / "notes-site")
    path = scratch_path(root / "bin", AGENTS - {"copilot"}, {})
    terminal = Terminal("F3", root, PORT + 2, path, home, {"COPILOT_GITHUB_TOKEN": token()}, {})
    await terminal.start()
    for _ in range(240):
        if (await terminal.state())["runtime"]["state"] == "ready":
            break
        await asyncio.sleep(0.5)
    page = await browser.new_page(viewport={"width": 1280, "height": 900})
    await page.goto(terminal.url)
    card = page.locator("#home-setup")
    await card.locator("input").fill(str(code))
    await card.get_by_role("button", name="Add").click()
    await expect(card.locator(".error")).to_contain_text(GIT_MISSING)
    await card.screenshot(path=SHOTS / "f3-no-git.png")
    await page.close()
    code_ = await terminal.ctrl_c()
    assert code_ == 0, code_
    said = terminal.lines()
    assert "Traceback" not in terminal.text, terminal.text[-3000:]
    assert all(line.startswith(f"Request failed: {GIT_MISSING}") for line in said), said
    log("F3: no git: Add says git is needed and how to get it; one line in the terminal")


async def main():
    wanted = set(sys.argv[1:]) or {"F1", "F2", "F3"}
    SHOTS.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="cos-first-run-"))
    home = Path(os.environ.get("LIVE_FIRST_RUN_HOME") or root / "home")
    home.mkdir(parents=True, exist_ok=True)
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            for name, scenario in (("F1", f1_no_agent), ("F2", f2_fresh), ("F3", f3_no_git)):
                if name in wanted:
                    await scenario(root / name, home, browser)
            await browser.close()
    finally:
        for terminal in TERMINALS:
            terminal.end()
        if not os.environ.get("LIVE_FIRST_RUN_KEEP"):
            shutil.rmtree(root, ignore_errors=True)
    print("FIRST RUN SCENARIOS PASSED", json.dumps(sorted(wanted)))


if __name__ == "__main__":
    asyncio.run(main())
