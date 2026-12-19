"""The versions of each coding agent the compatibility workflow tests (compat.yml): for
Copilot, Codex and Claude Code, the oldest this release supports, the newest it was tested
with and the latest published, and for Copilot also the fallback runtime Chief of Staff runs where
the installed CLI speaks a protocol its SDK can't. Each on ubuntu; the latest also on macOS.

    python3 scripts/compat_matrix.py [--github-output FILE] [--latest copilot=1.0.128 ...]
    python3 scripts/compat_matrix.py --result SAID_VERSION_FILE   (ENTRY, OUTCOME: one job's)
    python3 scripts/compat_matrix.py --summary RESULTS_FOLDER     (AGENTS, COPILOT, PLAN: all)

The bounds are read from the source, where the app keeps them (backend.py, backend_codex.py,
backend_claude.py: nothing to install), and the latest from npm (`npm view <package> version`).
Writes the matrices as GitHub outputs (`agents`: Codex and Claude Code; `copilot`), each a JSON
list of entries {agent, name, label, version, package, os, fallback, tests}, and a Markdown table
of them to stdout. A version both the newest tested and the latest is tested once, as both.
Each job then writes its result (--result: its matrix entry, the outcome of its test, what the CLI
said its version is), and the last job sums them up (--summary), every version planned listed,
one that has no result as not run.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src" / "chiefofstaff"
LINUX, MACOS = "ubuntu-latest", "macos-latest"
OLDEST, TESTED, LATEST, FALLBACK = (
    "oldest supported",
    "newest tested",
    "latest published",
    "fallback runtime",
)
# Each agent: its npm package, where its bounds are, and (Codex, Claude Code) the contract tests
# that run the app's whole decision on its real CLI (tests/test_backend_contract.py).
AGENTS = {
    "copilot": {
        "name": "Copilot CLI",
        "package": "@github/copilot",
        "source": "backend.py",
        "bounds": {OLDEST: "OLDEST_CLI", TESTED: "TESTED_CLI", FALLBACK: "FALLBACK_CLI"},
        "tests": "",
    },
    "codex": {
        "name": "Codex",
        "package": "@openai/codex",
        "source": "backend_codex.py",
        "bounds": {OLDEST: "OLDEST_CODEX", TESTED: "NEWEST_TESTED_CODEX"},
        "tests": " ".join(
            [
                "test_codexs_check_of_a_tested_version_finds_nothing",
                "test_the_codex_on_this_computer_runs_chief_of_staff_asking_first",
                "test_a_codex_worker_reaches_no_other_workers_thread",
            ]
        ),
    },
    "claude": {
        "name": "Claude Code",
        "package": "@anthropic-ai/claude-code",
        "source": "backend_claude.py",
        "bounds": {OLDEST: "OLDEST_CLAUDE", TESTED: "NEWEST_TESTED_CLAUDE"},
        "tests": " ".join(
            [
                "test_claudes_check_of_a_tested_version_finds_nothing_under_a_data_folder_with_a_space",
                "test_the_claude_code_on_this_computer_runs_chief_of_staff_asking_first",
            ]
        ),
    },
}
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[\w.]+)?")


def bounds(agent: str, source: Path = SOURCE) -> dict[str, str]:
    """An agent's versions this release names, by which they are (OLDEST, TESTED, FALLBACK), as
    its backend module sets them (`NAME = "1.2.3"`)."""
    text = (source / AGENTS[agent]["source"]).read_text()
    found = {}
    for label, constant in AGENTS[agent]["bounds"].items():
        match = re.search(rf'^{constant} = "([^"]+)"$', text, re.MULTILINE)
        if not match or not VERSION.fullmatch(match.group(1)):
            raise SystemExit(f"{constant} is not set to a version in {AGENTS[agent]['source']}.")
        found[label] = match.group(1)
    return found


def published(package: str) -> str:
    """The version npm's `latest` tag names now."""
    said = subprocess.run(
        ["npm", "view", package, "version"], capture_output=True, text=True, timeout=120
    )
    version = said.stdout.strip()
    if said.returncode or not VERSION.fullmatch(version):
        raise SystemExit(f"npm could not say the latest {package}: {said.stderr.strip()[:300]}")
    return version


def entries(agent: str, latest: str, source: Path = SOURCE) -> list[dict]:
    """The versions of an agent to test, each once per OS: its bounds and the latest on ubuntu,
    the latest on macOS too. The same version named twice (the newest tested is the latest) is
    tested once, both names given; the fallback runtime is set up as Chief of Staff sets it up,
    never from npm, so it is tested apart even when npm's has its version."""
    named: dict[tuple[str, bool], list[str]] = {}
    for label, version in [*bounds(agent, source).items(), (LATEST, latest)]:
        named.setdefault((version, label == FALLBACK), []).append(label)
    agent_name, package = AGENTS[agent]["name"], AGENTS[agent]["package"]
    found = []
    for (version, fallback), labels in named.items():
        label = ", ".join(labels)
        for os_name in [LINUX, MACOS] if LATEST in labels else [LINUX]:
            found.append(
                {
                    "agent": agent,
                    "name": f"{agent_name} {version} ({label}, {os_name})",
                    "label": label,
                    "version": version,
                    "package": "" if fallback else f"{package}@{version}",
                    "os": os_name,
                    "fallback": fallback,
                    "tests": AGENTS[agent]["tests"],
                }
            )
    return found


def table(found: list[dict]) -> str:
    lines = ["| Agent | Version | Which | Runner |", "|---|---|---|---|"]
    lines += [
        f"| {AGENTS[e['agent']]['name']} | {e['version']} | {e['label']} | {e['os']} |"
        for e in found
    ]
    return "\n".join(lines) + "\n"


# What a job's outcome says of its version.
OUTCOMES = {"success": "✅ passed", "failure": "❌ failed", "cancelled": "⚪ cancelled"}


def result(said_file: Path) -> dict:
    """One job's result, from its matrix entry (ENTRY), the outcome of its test (OUTCOME) and
    what the CLI said its version is (the first line of `said_file`, if it was installed)."""
    entry = json.loads(os.environ.get("ENTRY") or "{}")
    said = said_file.read_text().strip().splitlines() if said_file.exists() else []
    return {
        **{key: entry.get(key, "") for key in ("name", "agent", "label", "version", "os")},
        "said": (said[0] if said else "")[:200],
        "outcome": os.environ.get("OUTCOME") or "skipped",
    }


def summary(folder: Path) -> tuple[str, int]:
    """Which versions passed: each one planned (AGENTS, COPILOT), its job's result from the
    results under `folder` (one not there: not run); 1 when the plan itself failed (PLAN)."""
    if (os.environ.get("PLAN") or "success") != "success":
        return "## Versions tested\n\nThe versions to test could not be planned.\n", 1
    planned = json.loads(os.environ.get("COPILOT") or "[]") + json.loads(
        os.environ.get("AGENTS") or "[]"
    )
    found = {}
    for path in sorted(folder.rglob("result.json")) if folder.exists() else []:
        entry = json.loads(path.read_text())
        found[entry.get("name")] = entry
    lines = [
        "| Agent | Version | Which | Runner | Result | It said |",
        "|---|---|---|---|---|---|",
    ]
    passed = 0
    for entry in planned:
        got = found.get(entry["name"], {})
        outcome = got.get("outcome", "")
        passed += outcome == "success"
        said = (got.get("said") or "").replace("|", "/")
        lines.append(
            f"| {AGENTS[entry['agent']]['name']} | {entry['version']} | {entry['label']} | "
            f"{entry['os']} | {OUTCOMES.get(outcome, '⚪ not run')} | {said} |"
        )
    head = f"## Versions tested: {passed} of {len(planned)} passed\n\n"
    return head + "\n".join(lines) + "\n", 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--github-output", type=Path, help="append the matrices to this file")
    parser.add_argument(
        "--latest",
        action="append",
        default=[],
        metavar="AGENT=VERSION",
        help="the latest of an agent as given, not asked of npm",
    )
    parser.add_argument("--result", type=Path, metavar="SAID_VERSION_FILE",
                        help="print one job's result (ENTRY, OUTCOME) as JSON")  # fmt: skip
    parser.add_argument("--summary", type=Path, metavar="RESULTS_FOLDER",
                        help="print which versions passed (AGENTS, COPILOT, PLAN)")  # fmt: skip
    arguments = parser.parse_args()
    if arguments.result:
        sys.stdout.write(json.dumps(result(arguments.result)) + "\n")
        return 0
    if arguments.summary:
        text, code = summary(arguments.summary)
        sys.stdout.write(text)
        return code
    given = dict(pair.split("=", 1) for pair in arguments.latest)
    matrices: dict[str, list[dict]] = {"agents": [], "copilot": []}
    for agent in AGENTS:
        latest = given.get(agent) or published(AGENTS[agent]["package"])
        matrices["copilot" if agent == "copilot" else "agents"] += entries(agent, latest)
    if arguments.github_output:
        with arguments.github_output.open("a") as out:
            for key, found in matrices.items():
                out.write(f"{key}={json.dumps(found, separators=(',', ':'))}\n")
    sys.stdout.write("## Versions tested\n\n" + table(matrices["copilot"] + matrices["agents"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
