CHIEF OF STAFF: YOUR FIRST REAL TASK

The shop charges shipping for an empty cart. Three tests. One is red.
Give Chief the job and inspect the result and execution evidence it brings back.

This is a deliberately buggy training repository, not production checkout code.
It has no network calls, accounts, real orders, external packages or private data.
Unlike Chief's scripted demo, asking an agent to do this uses your real agent plan.

1. Extract chief-first-task.zip. Open a terminal in the extracted chief-first-task folder.

2. Make it a local Git repository. These commands set an identity for this one commit only:

   git init -b main
   git add .
   git -c user.name="Chief Trial" -c user.email="trial@example.invalid" commit -m "Add training exercise"

   No GitHub account or remote is needed. Do not upload your agent credentials.

3. Optional: see the deliberately failing test yourself:

   python3 -m unittest -v

   Expected before a fix: 3 tests run, 1 failure. This is the exercise, not an installation failure.
   Nothing needs to be installed for these standard-library tests.

4. Start Chief of Staff using one supported agent you have signed in to:

   uvx chiefofstaff@latest

   Chief needs macOS/Linux, Python 3.11+, git and uv or pipx. One signed-in Copilot CLI,
   Codex CLI or Claude Code is enough. Chief is free/MIT; model work uses your own plan.

5. Set Chief's code folder to the PARENT folder containing chief-first-task. It should find
   this repository there. Paste the task from PROMPT.txt into Chief's main chat.

6. Open the result: find the before/after checks, confirm all three tests passed, inspect
   the diff and make sure the acceptance tests were not changed. Accept or request changes.
   Do not accept a confident sentence alone. Passing tests are evidence, not a proof of no bugs.

The archive's checks have been verified with a known minimal fix and a controlled real
Chief 0.1.73 Router/Copilot worker trial. Sanitized record:
https://chiefofstaff-agent.com/downloads/first-task-run.json
One successful trial does not guarantee your own run; inspect your actual result.

Feedback to share, if you want: where setup got stuck, whether you got a usable first result,
and whether you would use it on a real task next week. Do not post secrets or private code.

Project: https://github.com/evanl666/chiefofstaff
License: MIT, see LICENSE.txt.
