"""Claude's sign-in is Claude's (more-agents.md 5.12.1): Chief of Staff never reads, stores or
forwards a credential of it. Its source names none, and its process, as it looks for Claude,
starts a worker and checks a version, opens no credentials file, asks the keychain for none of
Claude's, and starts no command that would."""

import ast
import asyncio
import sys
from pathlib import Path

import pytest
from conftest import fake_claude
from copilot.generated.rpc import PermissionDecisionApproveOnce

from chiefofstaff import backend_claude, claude_check

SOURCE = Path(backend_claude.__file__).parent
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Claude workers need macOS/Linux")


def test_chief_of_staffs_source_names_no_credential_of_claudes():
    """No source file names where Claude keeps its sign-in, nor the keychain's command that
    prints a password. The exceptions are policy.py's KEYCHAIN_SECRETS and CREDENTIAL_PLACES
    (each with the comment above it): the floor names those commands and places to refuse them
    to workers (a GitHub token gh keeps in the keychain; 0.1.73 RC3-3: Claude Code's and Codex's
    sign-in files however a line reaches them), and policy.py never runs `security` itself (the
    test below)."""
    for path in SOURCE.rglob("*.py"):
        text = path.read_text()
        if path == SOURCE / "policy.py":
            text = without_keychain_secrets(text)
        assert ".credentials.json" not in text, path
        assert "Claude Code-credentials" not in text, path
        assert "find-generic-password" not in text, path
        if "keyring" in text:
            # Its own keychain entry (the Slack token), under its own service only.
            assert path == SOURCE / "sources" / "slack.py", path
            assert '"chiefofstaff-" + digest' in text


def without_keychain_secrets(text: str) -> str:
    """policy.py without the definitions of KEYCHAIN_SECRETS (exactly those two commands) and of
    CREDENTIAL_PLACES (exactly those places), each with the comment just above it."""
    nodes = {
        node.targets[0].id: node
        for node in ast.parse(text).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    secrets, places = nodes["KEYCHAIN_SECRETS"], nodes["CREDENTIAL_PLACES"]
    assert isinstance(secrets.value, ast.Call) and secrets.value.args
    named = ast.literal_eval(secrets.value.args[0])
    assert named == {"find-generic-password", "find-internet-password"}, named
    assert ast.literal_eval(places.value) == (
        (".config", "gh"),
        (".config", "gh", "hosts.yml"),
        (".config", "gh", "hosts.yaml"),
        (".codex", "auth.json"),
        (".claude", ".credentials.json"),
    )
    lines = text.splitlines()
    for node in sorted((secrets, places), key=lambda node: -node.lineno):
        start = node.lineno - 1
        while start and lines[start - 1].lstrip().startswith("#"):
            start -= 1
        lines = lines[:start] + lines[node.end_lineno or node.lineno :]
    return "\n".join(lines)


# What starts a process, by module: none of policy.py's may be `security`.
PROCESS_CALLS = {
    "subprocess": {"run", "Popen", "call", "check_call", "check_output", "getoutput",
                   "getstatusoutput"},
    "os": {"system", "popen", "execl", "execle", "execlp", "execlpe", "execv", "execve",
           "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve",
           "spawnvp", "spawnvpe", "posix_spawn", "posix_spawnp", "startfile"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
}  # fmt: skip


def test_the_floor_never_runs_security():
    """policy.py names `security`'s password commands to refuse them (KEYCHAIN_SECRETS); it
    never runs `security`: each process it starts names its program as a word of its own
    (`["git", …]`), and none is `security`, nor any started through a shell."""
    tree = ast.parse((SOURCE / "policy.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module not in PROCESS_CALLS, f"line {node.lineno}: from {node.module}"
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.attr in PROCESS_CALLS.get(node.func.value.id, set())
        ):
            continue
        where = f"line {node.lineno}: {node.func.value.id}.{node.func.attr}"
        assert not any(k.arg == "shell" for k in node.keywords), where
        assert node.func.attr not in {"system", "popen", "getoutput", "getstatusoutput"}, where
        given = node.args[0] if node.args else None
        assert isinstance(given, ast.List | ast.Tuple) and given.elts, where
        program = given.elts[0]
        assert isinstance(program, ast.Constant) and isinstance(program.value, str), where
        assert Path(program.value).name != "security", where


# What Chief of Staff's own process does, as Python's audit hooks see it. A hook cannot be removed
# once added: it records only while a test watches.
WATCHING: list[list[tuple[str, str]]] = []


def audit(event: str, arguments: tuple):
    if not WATCHING:
        return
    if event == "open" and arguments:
        WATCHING[-1].append(("open", str(arguments[0])))
    elif event in {"subprocess.Popen", "os.posix_spawn", "os.exec", "os.spawn"}:
        WATCHING[-1].append((event, repr(arguments)))


sys.addaudithook(audit)


@pytest.fixture
def watched(monkeypatch):
    seen: list[tuple[str, str]] = []
    keychain: list[tuple] = []
    import keyring

    for name in ("get_password", "set_password", "delete_password", "get_credential"):
        monkeypatch.setattr(keyring, name, lambda *args, _name=name: keychain.append((_name, args)))
    WATCHING.append(seen)
    yield seen, keychain
    WATCHING.remove(seen)


async def test_looking_starting_a_worker_and_checking_touch_no_claude_credential(
    tmp_path, monkeypatch, watched
):
    seen, keychain = watched
    command = fake_claude(tmp_path / "fake", monkeypatch)
    monkeypatch.setattr(
        claude_check, "KEPT", (*claude_check.KEPT, "FAKE_CLAUDE_HOME")
    )  # The stand-in's own sessions folder.
    await backend_claude.look(command)
    agent = backend_claude.claude_backend(command, folder=tmp_path / "agent")
    await agent.start()
    try:
        session = await agent.create_session(
            session_id="c" * 32,
            name="t",
            working_directory=str(tmp_path),
            folders=[str(tmp_path)],
            on_permission_request=lambda request, context: PermissionDecisionApproveOnce(),
        )
        done = []
        session.on(lambda event: done.append(event.type.value))
        await session.send("Run the shell command `true`, then reply with just: ok")
        for _ in range(200):
            if "session.idle" in done:
                break
            await asyncio.sleep(0.05)
        found = await agent.check(tmp_path / "check")
        assert found["ran"] is True
    finally:
        await agent.stop()
    opened = [path for kind, path in seen if kind == "open"]
    assert opened, "the hook saw Chief of Staff's process open files"
    assert not [path for path in opened if path.endswith(".credentials.json")]
    started = [arguments for kind, arguments in seen if kind != "open"]
    assert started, "the hook saw Chief of Staff's process start commands"
    keys = ("Claude Code-credentials", "find-generic-password", "dump-keychain")
    assert not [a for a in started if any(key in a for key in keys)]
    assert keychain == [], "nothing asked of the keychain"
