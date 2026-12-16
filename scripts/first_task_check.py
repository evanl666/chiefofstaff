"""Check the downloadable first-task lab, including before/after results in a git worktree.

    uv run python scripts/first_task_check.py --site _site

The known fix is applied only to a temporary checkout, not to the published exercise.
This validates the exercise, not an actual model's ability to solve it.
"""

import argparse
import pathlib
import subprocess
import sys
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
LAB_FILES = {
    "cart.py",
    "test_cart.py",
    "PROMPT.txt",
    "README.txt",
    "START-zh.txt",
    ".gitignore",
    "LICENSE.txt",
}
# Three tiny standard-library tests need no service; allow slow process starts on CI.
EXERCISE_TIMEOUT_SECONDS = 30


def run(
    folder: pathlib.Path, command: list[str], *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run a lab command without changing the user's Git identity or configuration."""
    return subprocess.run(
        command,
        cwd=folder,
        capture_output=True,
        text=True,
        check=check,
        timeout=EXERCISE_TIMEOUT_SECONDS,
    )


def check(site: pathlib.Path) -> None:
    """Verify the archive is complete, intentionally red, and fixable in a separate worktree."""
    scratch = ROOT / "browser-shots"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="first-task-check-") as directory:
        folder = pathlib.Path(directory)
        source = folder / "chief-first-task"
        source.mkdir()
        with zipfile.ZipFile(site / "downloads" / "chief-first-task.zip") as archive:
            expected = {"chief-first-task/" + name for name in LAB_FILES}
            assert set(archive.namelist()) == expected, "Unexpected or missing archive files"
            assert archive.testzip() is None
            for name in LAB_FILES:
                (source / name).write_bytes(archive.read("chief-first-task/" + name))
        run(source, ["git", "init", "-b", "main"])
        run(source, ["git", "add", "."])
        identity = ["git", "-c", "user.name=Chief Trial", "-c", "user.email=trial@example.invalid"]
        run(source, [*identity, "commit", "-m", "Add training exercise"])
        command = [sys.executable, "-m", "unittest", "-v"]
        before = run(source, command, check=False)
        assert before.returncode == 1 and "FAILED (failures=1)" in before.stderr
        assert "Ran 3 tests" in before.stderr
        original = (source / "cart.py").read_bytes()
        tests = (source / "test_cart.py").read_bytes()
        worker = folder / "worker"
        run(source, ["git", "worktree", "add", "-b", "trial/fix", str(worker)])
        cart = worker / "cart.py"
        needle = "    return sum(items) + SHIPPING_CENTS"
        text = cart.read_text()
        assert text.count(needle) == 1
        cart.write_text(text.replace(needle, "    if not items:\n        return 0\n" + needle))
        after = run(worker, command)
        assert "Ran 3 tests" in after.stderr and "OK" in after.stderr
        assert (worker / "test_cart.py").read_bytes() == tests
        assert run(worker, ["git", "diff", "--name-only"]).stdout.strip() == "cart.py"
        run(worker, [*identity, "commit", "-am", "Keep an empty cart free"])
        assert (source / "cart.py").read_bytes() == original, "Original checkout was changed"
        assert not run(source, ["git", "status", "--porcelain"]).stdout.strip()
    print("PASS: 7 archive files; 3 tests, 1 deliberate failure -> all pass; tests unchanged")
    print("PASS: known fix committed in a separate worktree; original checkout untouched")
    print(
        "This uses a known fix, not a model; separate live-trial evidence is published on the site"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=pathlib.Path, default=ROOT / "_site")
    check(parser.parse_args().site.resolve())
