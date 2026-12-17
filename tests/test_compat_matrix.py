"""The compatibility workflow's versions (scripts/compat_matrix.py, .github/workflows/compat.yml):
each agent's oldest supported, newest tested and latest published (Copilot's fallback runtime
too), on ubuntu, the latest on macOS too; and its summary of which passed."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import compat_matrix

from chiefofstaff import backend, backend_claude, backend_codex


def test_the_bounds_are_the_apps_own():
    """Read from the source as the workflow reads them (no install), they are what the app
    runs with: a bound moved in a backend moves the matrix."""
    assert compat_matrix.bounds("copilot") == {
        "oldest supported": backend.OLDEST_CLI,
        "newest tested": backend.TESTED_CLI,
        "fallback runtime": backend.FALLBACK_CLI,
    }
    assert compat_matrix.bounds("codex") == {
        "oldest supported": backend_codex.OLDEST_CODEX,
        "newest tested": backend_codex.NEWEST_TESTED_CODEX,
    }
    assert compat_matrix.bounds("claude") == {
        "oldest supported": backend_claude.OLDEST_CLAUDE,
        "newest tested": backend_claude.NEWEST_TESTED_CLAUDE,
    }


def test_each_version_once_on_ubuntu_and_the_latest_on_macos_too():
    found = compat_matrix.entries("codex", "0.178.0")
    assert [(e["version"], e["label"], e["os"]) for e in found] == [
        (backend_codex.OLDEST_CODEX, "oldest supported", "ubuntu-latest"),
        (backend_codex.NEWEST_TESTED_CODEX, "newest tested", "ubuntu-latest"),
        ("0.178.0", "latest published", "ubuntu-latest"),
        ("0.178.0", "latest published", "macos-latest"),
    ]
    assert found[2]["package"] == "@openai/codex@0.178.0" and not found[2]["fallback"]
    assert found[2]["name"] == "Codex 0.178.0 (latest published, ubuntu-latest)"
    assert "test_a_codex_worker_reaches_no_other_workers_thread" in found[2]["tests"]


def test_the_newest_tested_when_it_is_the_latest_is_tested_once_as_both():
    found = compat_matrix.entries("claude", backend_claude.NEWEST_TESTED_CLAUDE)
    assert [(e["label"], e["os"]) for e in found] == [
        ("oldest supported", "ubuntu-latest"),
        ("newest tested, latest published", "ubuntu-latest"),
        ("newest tested, latest published", "macos-latest"),
    ]


def test_copilots_fallback_runtime_is_set_up_as_the_app_sets_it_up():
    """Never npm's: the probe sets it up as Chief of Staff does (compat_probe.py --fallback),
    even where npm's latest has its version."""
    found = compat_matrix.entries("copilot", backend.FALLBACK_CLI)
    fallback = [e for e in found if e["fallback"]]
    assert [(e["label"], e["package"], e["os"]) for e in fallback] == [
        ("fallback runtime", "", "ubuntu-latest")
    ]
    assert [e["label"] for e in found if not e["fallback"]] == [
        "oldest supported",
        "newest tested",
        "latest published",
        "latest published",
    ]


def test_a_bound_that_is_no_version_stops_the_plan(tmp_path):
    for name in ("backend.py", "backend_codex.py", "backend_claude.py"):
        (tmp_path / name).write_text('OLDEST_CODEX = "latest"\n')
    with pytest.raises(SystemExit, match="OLDEST_CODEX is not set to a version"):
        compat_matrix.bounds("codex", tmp_path)


def test_the_summary_lists_every_version_planned_and_what_became_of_it(tmp_path, monkeypatch):
    planned = compat_matrix.entries("codex", "0.178.0")
    monkeypatch.setenv("AGENTS", json.dumps(planned))
    monkeypatch.setenv("COPILOT", "[]")
    monkeypatch.setenv("PLAN", "success")
    for n, (entry, outcome) in enumerate(
        zip(planned[:3], ["success", "failure", "success"], strict=True)
    ):
        said = tmp_path / f"said{n}.txt"
        said.write_text(f"codex-cli {entry['version']}\n")
        monkeypatch.setenv("ENTRY", json.dumps(entry))
        monkeypatch.setenv("OUTCOME", outcome)
        (tmp_path / "results" / str(n)).mkdir(parents=True)
        (tmp_path / "results" / str(n) / "result.json").write_text(
            json.dumps(compat_matrix.result(said))
        )
    text, code = compat_matrix.summary(tmp_path / "results")
    assert code == 0
    assert text.startswith("## Versions tested: 2 of 4 passed\n")
    rows = text.splitlines()[4:]
    assert rows[0].endswith("| ✅ passed | codex-cli 0.167.0 |"), rows
    assert rows[1].endswith("| ❌ failed | codex-cli 0.173.0 |"), rows
    assert rows[3].endswith("| ⚪ not run |  |"), "no result: not run"


def test_a_plan_that_failed_fails_the_summary(monkeypatch, tmp_path):
    monkeypatch.setenv("PLAN", "failure")
    text, code = compat_matrix.summary(tmp_path)
    assert code == 1 and "could not be planned" in text
