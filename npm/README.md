<p align="center">
  <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/captain.svg" width="280" alt="The captain, Chief of Staff's duck">
</p>

<h1 align="center">Chief of Staff</h1>

<p align="center"><b>Run Claude Code, Codex and Copilot CLI as one team of coding agents, on your machine.</b><br>
Parallel workers in their own git worktrees, one decision card per question, results with receipts.</p>

```bash
npx chiefofstaff --demo   # scripted agents: no sign-in, nothing leaves your machine
npx chiefofstaff          # with Claude Code, Codex CLI or Copilot CLI signed in
```

The browser opens by itself on a local page.

<p align="center">
  <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.gif" width="900" alt="One request becomes a team on Copilot, Codex and Claude; one worker tells another what it changed; one decision card comes to you; the result is accepted on its receipts">
  <br>
  <sub>The real app in demo mode, 21 seconds.</sub>
</p>

## What you stop doing

| Before | With Chief of Staff |
| --- | --- |
| Watching five terminal tabs to see which agent is stuck | One chat. Every task shows its live step; stalled ones get nudged |
| Copying context from one agent to another | Workers tell each other what changed |
| Answering the same question for three agents | One card; your answer reaches every worker that asked |
| Trusting "all tests pass" | Receipts: the commands it ran and their exit codes, its commits, its diff |
| Re-checking every PR for red CI and new comments | The fix or the replies, prepared in the same worker, waiting for your OK |
| Losing the afternoon when an agent hits its limit | New work starts on the next agent you have |

It also picks up the agent sessions you already have open in a terminal, follows Slack threads and
PRs, and asks before anything risky (pushing to `main`, publishing, deleting someone else's work).

## What this package does

Chief of Staff is a Python app, [published on PyPI](https://pypi.org/project/chiefofstaff/). This
npm package is a small launcher with no dependencies: it runs `uvx chiefofstaff@latest` with your
arguments, so `npx chiefofstaff` always starts the newest release. The first time, npx asks before
it gets this package.

- **uv already installed?** It uses yours.
- **No uv?** On first run it then asks too, before downloading [uv](https://docs.astral.sh/uv/) 0.14.0
  (about 17 MB, from GitHub), checks it against a pinned SHA-256, and keeps it in its own cache
  folder (`~/Library/Caches/chiefofstaff` on macOS, `~/.cache/chiefofstaff` on Linux). Nothing is
  added to your PATH or shell profile. uv brings Python 3.11+ itself if you don't have it.
- **In a script or an agent's shell** (no terminal to ask in), it doesn't download anything unless
  `CHIEFOFSTAFF_YES=1` is set.

| Variable | Effect |
| --- | --- |
| `CHIEFOFSTAFF_VERSION=0.1.81` | Run that release instead of the newest |
| `CHIEFOFSTAFF_YES=1` | Download uv without asking, when it's missing |

## Requirements

- macOS or Linux (Windows is experimental, on Copilot only), git, Node 18+.
- For real work, **one** coding agent signed in: [Claude Code](https://docs.claude.com/en/docs/claude-code),
  the [Codex CLI](https://developers.openai.com/codex/cli) or the
  [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli). The demo needs none.

## Privacy

No telemetry, no account, no server. Its data stays in a folder on your computer; your code and
prompts go only to the coding agents you already use. The launcher itself only reaches PyPI
(through uv) and, when uv is missing, GitHub for uv's download.

## Links

[Website](https://chiefofstaff-agent.com/) · [Get started](https://chiefofstaff-agent.com/install/) ·
[GitHub](https://github.com/evanl666/chiefofstaff) · [Guide](https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md) ·
[Security](https://github.com/evanl666/chiefofstaff/blob/main/SECURITY.md) · MIT license
