<p align="center">
  <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/captain.svg" width="360" alt="The captain, Chief of Staff's duck, in its five moods: idle, working, needs you, watching, done">
</p>

<h1 align="center">Chief of Staff</h1>

<h3 align="center">Your engineering chief of staff.<br>The more it works for you, the more it works like you.</h3>

<p align="center">
  <b>Run Claude Code, Codex and Copilot CLI in parallel, from one page.</b> Say what you need once:
  each part gets an agent and a git worktree of its own, the agents tell each other what changed,
  and Chief follows every piece of work through to done. Only the decisions come to you.
</p>

<p align="center">
  <a href="https://pypi.org/project/chiefofstaff/"><img src="https://img.shields.io/pypi/v/chiefofstaff" alt="PyPI"></a>
  <a href="https://pypi.org/project/chiefofstaff/"><img src="https://img.shields.io/pypi/pyversions/chiefofstaff" alt="Python"></a>
  <a href="https://www.npmjs.com/package/chiefofstaff"><img src="https://img.shields.io/npm/v/chiefofstaff?label=npx" alt="npm"></a>
  <a href="https://github.com/evanl666/chiefofstaff/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/runs-on%20your%20machine-2ea44f" alt="Runs on your machine">
  <img src="https://img.shields.io/badge/telemetry-none-2ea44f" alt="Telemetry: none">
</p>

<p align="center"><b>English</b> · <a href="https://github.com/evanl666/chiefofstaff/blob/main/README.zh-CN.md">简体中文</a></p>

<p align="center"><a href="https://chiefofstaff-agent.com/">Website</a> · <a href="https://chiefofstaff-agent.com/install/">Get started</a> · <a href="https://chiefofstaff-agent.com/guides/">Guides</a> · <a href="https://chiefofstaff-agent.com/compare/">Compare</a> · <a href="mailto:liut9012@outlook.com">Contact</a></p>

<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.png">
    <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.gif" width="900" alt="One request becomes a team on Copilot, Codex and Claude; one worker tells another what it changed; one decision card comes to you; the result is accepted on its receipts">
  </picture>
  <br>
  <sub>The real app in demo mode, 21 seconds. <a href="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.mp4">Full quality (MP4)</a></sub>
</p>

<p align="center">
  <b>A Python package that runs on your machine.</b> Its data stays in a folder on your computer:
  no server, no account, no telemetry. Your code and prompts go only to the coding agents you
  already use.
</p>

<p align="center">
  <b>Receipts, not claims</b> · <b>One question, one card</b> · <b>The floor is enforced, not requested</b> · <b>Local, no telemetry</b>
</p>

## Try it in 10 seconds

```bash
npx chiefofstaff --demo   # scripted agents: no sign-in, nothing leaves your machine
npx chiefofstaff          # with Copilot CLI, Codex CLI or Claude Code signed in
```

The first time, `npx` asks before it gets the small launcher; without uv, the launcher then asks
before fetching it (about 17 MB, into a cache folder of its own). Have uv?
`uvx chiefofstaff@latest --demo` is the same app; `pipx run chiefofstaff --demo` works too. The
browser opens by itself.

## What it does

1. **Learns to work like you, and from its own mistakes.** It learns how you write from your
   Slack messages, PR reviews and commits, and turns what you keep asking for into habits. When a
   worker fixes a failing test, it proposes a check and proves it on both versions (fails on the
   mistake, passes on the fix) before you turn it on.
2. **A team whose agents talk to each other.** One request becomes parts, each on its own agent
   and git worktree. Workers tell and ask each other directly, wait on each other's results and
   share your decisions; a live team page shows the plan. Or run one task on two agents and
   compare.
3. **Sees it through to done.** It keeps your PRs moving: when CI fails or a reviewer comments,
   the same worker prepares the fix or the replies for your OK. Threads and PRs it follows go
   straight to their worker, check-backs watch long runs, and the Watchdog nudges stalled work.
4. **Reach it from anywhere.** React 🤖 to a Slack message and the thread becomes your
   conversation with it: it says it's on it, asks you with numbered options, and posts the outcome
   there. Only your own reaction and replies count. Send work from any app with a hotkey; when
   you're away, what needs you comes to you (a Slack DM, say).
5. **Only decisions reach you.** One question, one card, one answer, however many agents asked.
   Every result carries receipts, not claims: the commands it ran, their exit codes, the diff.
   Stepping away? Switch on *Autopilot*: it answers only from what you already said, and accepts
   a result only after re-running its checks itself, offline.
6. **What needs you waits for one click.** Workers do ordinary GitHub work as you at once (PRs,
   merging them too, CI, issues, a private repository; with *Ask before changing things*, some of
   it, such as a merge, waits for you); approving a PR, a comment or reply as you, pushing to
   `main` of a repository they didn't create, force-pushing or deleting someone else's branch,
   deleting a repository or release, going public, publishing a package, deleting your home folder
   and security settings wait on a card for your *Allow once* (or a bare yes in that worker's
   chat; some cards also have *Allow for this task*), as the floor reads a line: code fed to a shell in a way it doesn't see, or your home
   folder by some other names, may run (see [Known limits](SECURITY.md#known-limits)). Slack
   replies and PR reviews it drafts go out when you say so, but one: with Autopilot on, a short Slack reply to a DM or a mention of you goes
   out two minutes after it's drafted, ending with 🤖, unless you cancel it. The floor is enforced, not requested,
   on every agent, and refuses the known ways of printing your credentials, as it reads a line.
7. **Share a report offline.** Review what looks private, then copy a self-contained link or
   download an HTML file. Nothing is uploaded; anyone holding a copy can keep it.
8. **The basics.** Copilot CLI, Codex CLI and Claude Code, mixed per task on the plans you
   already have; when one hits its limit, new work starts on the next. It picks up sessions you
   started in a terminal. It runs on your machine, open source (MIT).

## What you stop doing

| Before | With Chief of Staff |
| --- | --- |
| Watching five terminal tabs to see which agent is stuck | One chat. Every task shows its live step; stalled ones get nudged |
| Copying context from one agent to another | Workers tell each other what changed |
| Answering the same question for three agents | One card; your answer reaches every worker that asked |
| Trusting "all tests pass" | Receipts: the commands it ran and their exit codes, its commits, its diff |
| Pasting a Slack ask into an agent, then the answer back | React 🤖: the thread is the conversation, and the outcome lands there |
| Re-checking every PR for red CI and new comments | The fix or the replies, prepared in the same worker, waiting for your OK |
| Writing every reply and review from scratch | Drafts in your voice, sent when you say so |
| Losing the afternoon when an agent hits its limit | New work starts on the next agent you have |

## How it works

<p align="center">
  <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/how-it-works.png" width="900" alt="What comes to you (your words, Slack, GitHub, watches, a hotkey) goes to the Router, which runs a team of workers on Copilot, Codex and Claude; only decisions, drafts, results with receipts and share links come back to you">
</p>

You talk to one session, the Router. It splits your request and starts a worker per part, each
in its own folder and git worktree, on the agent you name or the one Settings picks, and it keeps
your decisions. Every worker is a real session of its agent (Copilot's show up in
`copilot --resume`). Sessions never message each other unlabeled: Chief of Staff delivers each
message with who sent it, so a Slack message can't pass itself off as you.

## A look around

| | |
| --- | --- |
| <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-team.png" width="440" alt="A team's page: where the request stands, the plan, what the parts told each other, and what was decided"><br>**A team's page**: the plan, what the parts told each other, what you decided | <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-decision.png" width="300" alt="A decision card: the question, why it comes up, three options with what each means, and a recommendation"><br>**One decision card**: options, what each means, a recommendation |
| <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-receipts.png" width="300" alt="A result with receipts: verified, the failing test made to pass, one file changed, one commit"><br>**Receipts**: verified, the failing test made to pass, the diff, the commit | <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-slack.png" width="300" alt="A Slack reply drafted in your voice, with Send"><br>**In your voice**: a Slack reply drafted, sent on your OK |
| <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-team-talk.png" width="440" alt="Three tasks started on Copilot, Codex and Claude, and one worker telling another what it changed"><br>**Three agents, one request**: and a worker telling another what it changed | <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-share.png" width="440" alt="Two ways to copy a report: an offline link and a link for Chief of Staff"><br>**Share a report**: the link contains the report; nothing is uploaded |

## Safety and privacy

| On its own | Only with your OK | Never: no worker can, in any mode |
| --- | --- | --- |
| Works in its own folder and git worktree; your checkouts stay untouched | Sends a Slack reply or posts a PR review it drafted in your name (with Autopilot on, a short Slack reply to a DM or a mention of you goes out two minutes after it's drafted, ending with 🤖, unless you cancel it) | Print or hand on your credentials in the ways the floor knows (`gh auth token`, git's credential helpers, the files and keychain items that keep them, the environment): a check on its commands' text, since it runs as you and can read what you can; code fed to a shell in a way the floor doesn't see may run (see SECURITY.md's *Known limits*) |
| Runs tests and builds; pushes its own `chief/…` branches; opens and closes PRs and issues, edits issues and its own PRs; merges any PR its task needs merged (your branch protection still decides, unless `--admin` overrides it); starts, re-runs and cancels CI; makes a private repository (its `main` too) | Edits a PR it didn't open (but the title and description of your own PR in your own repository), approves a PR, posts a comment, reply or review as you (the card shows what it will say), pushes to `main` of a repository it didn't create, force-pushes or deletes someone else's branch, deletes a repository or release, makes something public, publishes a package or an image as you, deletes your home folder, changes security settings: one *Allow once* on its card, or your yes in its chat, as the floor reads a line (code fed to a shell in a way it doesn't see, or your home folder by some other names, may run: see SECURITY.md's *Known limits*) | Get your Slack token (no agent ever does) |
| Reads what you let it: your code, Slack, the tools your agents have; asks you instead of guessing | Turns on a check or profile it learned, or a habit you said fewer than three times; with *Ask before changing things*, more waits for you, in the ways [SECURITY.md](SECURITY.md#known-limits) lists (other ways are known limits there): another's force push, `sudo` and its kin, GitHub writes, writes outside its folders | Run a command line that names printing your credentials, one the floor can't read whole too (such a line waits on a card where it names another action the floor holds, like `npm publish`, and runs where it names none, as a script does; what a line does without naming it may run: see SECURITY.md's *Known limits*) |

Workers otherwise act on their own, like your own sessions of their agent; choose *Ask before
changing things* or turn on the OS sandbox (Settings → General) for more. The floor in the last
column holds either way, on every agent, as it reads a line (see
[Known limits](SECURITY.md#known-limits)). [SECURITY.md](SECURITY.md) says what the sandbox,
Chief of Staff and the model each enforce.

**Your data stays on your computer.** Chief of Staff is a Python package that runs entirely on
your machine: no server, no account, no telemetry, no cloud of its own. Its data (chats, tasks,
decisions, what it learns about you) is kept in a data folder there. What leaves, and only to
where you already work:

- your code and prompts, to the coding agents you use (Copilot, Codex, Claude Code), under their
  terms;
- Slack and GitHub, reached with your own sign-ins;
- older gist-backed share links still use GitHub; new share links make no upload;
- one daily look at PyPI for a newer version, which sends nothing about you (and can be turned
  off);
- while the network is down, a bare request to your coding agent's server every 15 seconds, to
  know when it's back.

## Where it fits

| | Great at | What is still on you |
| --- | --- | --- |
| A terminal coding agent | One task, deep, in your repository | Starting each session, watching it, carrying context, following up |
| A dashboard of parallel agents | Many sessions side by side in worktrees | Watching each one, answering each one, merging |
| An AI editor | Writing code with an agent beside you | Staying in the editor to drive it |
| A bot platform for a team | Jobs from Slack, Linear and GitHub for many people | Trusting results, who may ask what, approvals |
| **Chief of Staff** | The layer above your agents: runs them as a team and follows the work to done, for you | The decisions |

**Good to know.** It's early (0.1) and moving fast. It works for one owner, you; it isn't a
team's bot. It's not an IDE: a local page beside your editor and terminal. It runs three agents:
Copilot CLI, Codex CLI and Claude Code. Away from your desk it reaches you through Slack; there's
no phone app.

## Install

Chief of Staff is a Python package on PyPI, installed and run on your own computer. You need macOS
or Linux (Windows is experimental, on Copilot only), Python 3.11+, git,
[uv](https://docs.astral.sh/uv/getting-started/installation/) or pipx, and **one** coding agent:
the [Codex CLI](https://developers.openai.com/codex/cli), [Claude Code](https://docs.claude.com/en/docs/claude-code)
or the [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli). On macOS and
Linux, Codex or Claude Code alone can run the Router and workers. No Copilot install or
subscription is needed.

```bash
uv tool install chiefofstaff && chiefofstaff
```

Or, with Node 18+, `npx chiefofstaff` runs the newest release without installing anything else:
it uses your uv, or asks before fetching one, which brings its own Python.

Already signed in to your agent? Start working. Otherwise Home offers sign-in, or run just your
agent's command: `codex login`, `claude auth login` or `copilot login`. To install with pipx, use
`pipx install chiefofstaff`, or use `pip install chiefofstaff` in a virtual environment of its
own; then run `chiefofstaff`.

It opens in your browser through a private link printed in the terminal. Tell it where your code
lives (`~/workspace`, say) and type what you need. Optional: `gh auth login` for PRs and their
reviews, and a Slack user token in Settings ([how](docs/guide.md#slack)). Update with **Update and
restart** in the sidebar, or `uv tool upgrade chiefofstaff` for an unpinned uv install.
[Older pinned install stuck on the same version?](docs/guide.md#troubleshooting)

**Uninstall:** stop it, remove your Slack token in Settings if you saved one, run `uv tool
uninstall chiefofstaff` (or `pipx uninstall chiefofstaff`), then delete its data folder (the `Data:`
line at startup), `.chief/` in your code folder and the Copilot runtimes it downloaded
(`~/Library/Caches/github-copilot-sdk` on macOS, `~/.cache/github-copilot-sdk` on Linux). More in
the [FAQ](docs/guide.md#faq).

## Learn more

- [Guide](docs/guide.md): quickstart, concepts, daily use, agents, settings, troubleshooting
- [Reference](docs/reference.md): every behavior and setting in detail
- [Security](SECURITY.md) · [Architecture](docs/ARCHITECTURE.md) · [Changelog](CHANGELOG.md)

<details>
<summary><b>FAQ</b></summary>

**Does it replace Copilot, Codex or Claude Code?** No. It runs them, on your own sign-ins and
plans, and every worker stays a real session of its agent.

**What does it cost?** Nothing itself. Each agent's work counts against your plan with it: Home
shows the Copilot credits each task used, and Usage every agent's.

**Can it post or merge as me?** It merges, yes: a worker opens, edits and closes PRs and issues as
you, and merges any PR its task needs merged as your branch protection allows (one that needs your
approval waits for it; `--admin` overrides that where your account may); with *Ask before changing
things*, some of that, such as a merge, waits for you. Approving a PR, a comment, reply or review as
you, going public, pushing to `main` of a repository it didn't create, or deleting a repository, a
release or someone else's branch waits for your *Allow once* on its card, or a bare yes in its chat,
as the floor reads a line (see [Known limits](SECURITY.md#known-limits)). A Slack reply or a review
it drafts goes out when you OK it on its card, but one: while Autopilot is on, a short Slack reply to a DM, a mention of you or a
thread you handed over goes out two minutes after it's drafted, ending with 🤖, unless you cancel
it (only a greeting, thanks, that you'll get back to them, or your own words for that conversation;
at most 20 a day). Autopilot sends nothing else in your name. One
OK you give by gesture: reacting 🤖 to a Slack message lets it talk with you in that thread, as you
(it says it's on it, asks you there, and posts the outcome).

**Do I need all three agents?** No. One is enough, any of them. Add more in Settings → Agents &
models, and pick one for a task by typing `@codex` or `@claude`.

**Is it ready?** It is early (0.1) and moving fast: expect rough edges, and please
[open an issue](https://github.com/evanl666/chiefofstaff/issues) when you hit one.

</details>

## Contributing and license

Issues and ideas are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). MIT licensed. Chief of
Staff is an independent project, not made by or affiliated with GitHub, OpenAI or Anthropic;
product names belong to their owners.
