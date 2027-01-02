# Guide

How to use Chief of Staff, from the first start to a full day of work. The
[Reference](reference.md) has every behavior and setting in detail; this page links to it where
you may want more.

Chief of Staff is a Python package that runs on your computer. Its data stays in a folder there:
no server, no account, no telemetry. Your code and prompts go only to the coding agents you
already use (see [Safety and privacy](#safety-and-privacy)).

- [Quickstart](#quickstart)
- [Concepts](#concepts): the Router, workers and tasks, *Needs you*, teams, decisions, receipts
- [Daily use](#daily-use): giving work, reviewing, Slack, GitHub, watches, away, Autopilot, Send
  to Chief
- [Agents: Copilot, Codex and Claude](#agents-copilot-codex-and-claude)
- [Settings](#settings)
- [Safety and privacy](#safety-and-privacy)
- [Sharing](#sharing)
- [Troubleshooting](#troubleshooting)
- [FAQ](#faq)

## Quickstart

**1. Try the demo.** No account, no sign-in, nothing leaves your machine:

```bash
npx chiefofstaff --demo   # or, with uv: uvx chiefofstaff@latest --demo
```

The first time, `npx` asks before it gets the small launcher. Without uv, the launcher then asks
before fetching it (about 17 MB) into a cache folder of its own; uv keeps the app, and a Python if
you have none, in its usual folders (about 200 MB).

Your browser opens on Home and a short scenario plays on scripted agents: a request becomes three
tasks on Copilot, Codex and Claude, one worker tells another what it changed, one asks you a
decision, a Slack reply and a PR review get drafted, and the Watchdog nudges a stalled worker.
Answer the card, open a report, accept a result, share it. Anything you type gets a scripted run.

**2. Install it.** You need macOS or Linux (Windows is experimental, on Copilot only), Python
3.11+, git, [uv](https://docs.astral.sh/uv/getting-started/installation/) or pipx, and one coding
agent: the GitHub Copilot CLI, the Codex CLI or Claude Code. On macOS or Linux, if you already
use Codex or Claude Code, you do not need to install or subscribe to Copilot.

```bash
uv tool install chiefofstaff && chiefofstaff
```

Alternatively, `pipx install chiefofstaff` and then `chiefofstaff`, or `uvx chiefofstaff@latest`
to run the newest version without installing (plain `uvx chiefofstaff` runs whatever uv cached
first). With Node 18+, `npx chiefofstaff` does the same as `uvx chiefofstaff@latest`, through your
uv or one it fetches after asking (`CHIEFOFSTAFF_VERSION=0.1.81` runs that release instead). No agent ready yet? Start anyway: use *Install* or *Sign in* on Home. In a terminal,
run only the sign-in for your agent: `codex login`, `claude auth login` or `copilot login`.
Chief of Staff sets up Claude's optional Agent SDK when it starts using Claude.

**3. First start.** The terminal prints a private link and opens it; keep it to yourself. Chief
of Staff runs on the first agent it finds ready (Copilot, then Codex, then Claude Code) and says
which. Home asks for your **code folder**, where your repositories live (`~/workspace`, say).
Then type what you need:

- "Fix the flaky login test in acme-api, then add rate limiting to login attempts."
- "Review acme/api PR #1529 and approve it if nothing blocks merging."
- "Compare three feature-flag services for a team of ten: price, SDKs, self-hosting."

**4. Optional sign-ins.** **GitHub:** `gh auth login` with every account you use, so workers can
open PRs and you can review them. **Slack:** a user token (see [Slack](#slack)), for drafted
replies and 🤖 delegation. **Other services:** a sign-in card shows up when a worker needs one.

Ctrl+C stops Chief of Staff; sessions pick up where they left off next time. Closing the browser
stops nothing. Options: `--port`, `--data-dir`, `--no-browser`, `--demo`.

## Concepts

### The Router

You talk to one session, the **Router**, on Home. It splits your request into tasks, starts a
worker for each (or gives one to a worker that already knows the subject), keeps your decisions
and tells you what needs you. It does no work itself. Ask it anything about your work ("what is
the login fix waiting on?") and it answers from what the workers are doing, without interrupting
them.

### Workers and tasks

A **worker** is a real session of a coding agent (Copilot, Codex or Claude Code) with a folder of
its own. A **task** is something you asked for, with a goal, a status and a result. A worker can
take several tasks over time, so later work on the same subject reuses what it knows.

- Each worker changes a repository in its own **git worktree**, on a branch `chief/<task>` from
  the latest default branch. Your own checkouts are never written.
- A task goes *queued* → *running* → *review* (a result for you) → *done* (you accepted it). It
  may wait on you, fail (with why, and *Retry*), or be cancelled. One that needs another's
  result starts once that one is done.
- *Workers at once* (Settings → General) caps how many run together; the rest queue. While
  memory or disk is low, new work waits.
- Finished workers close after a day idle; talk to one, or press *Reopen*, to bring it back
  with its conversation and checkout.

A diamond on each worker's sidebar row shows its agent (purple Copilot, green Codex, orange
Claude); its line in your chat has a chip.

For a wider chat, open **⋯ → Conversation width** on Home or in a worker. Choose **Wide** or
**Fill available space**; **Reading width** restores the original column, which widens on a
large window. The choice stays in this browser. On a wide screen you can also drag the border
beside *Needs you* to give Home's conversation more room.

### Needs you

The right side of Home holds everything:

| Section | What is there |
| --- | --- |
| **Needs you** | Decisions, questions, drafts to approve (Slack replies, PR reviews), results to accept, failed or stopped tasks, sign-ins |
| **Teams** | One row per request that became a team: its parts, what it waits on, its latest change |
| **Running** | Tasks being worked on now, each with its live step |
| **Monitoring** | Tasks waiting on something outside: CI, a review, a reply, a run, a check-back |
| **Recently finished** | Accepted and cancelled work, for three days |
| **Artifacts** | A filterable table of your tasks' PRs, documents, runs and linked Jira tickets. Filter by type, status or PR ownership. |

Each card has one main action (*Answer*, *Send*, *Accept*…); the rest is behind **⋯**.
Approvals that only need your OK (a habit, a check, a PR ready to merge, a sign-in) are lines in
one card, **Your OK**; what was settled for you is one quiet line, **Handled for you**, with
*Undo*. A result that changed no code and opened no PR is accepted for you a little after you're
done reading it (never while it's open in front of you); everything else waits for *Accept*.
More: [Reference → Home](reference.md#home),
[Your OK and Handled for you](reference.md#your-ok-and-handled-for-you).

### Teams

When one request becomes parts that work together, those parts are a **team**, named after the
request. Work for it that comes later joins it: what you ask for more of it (*also have Codex add
tests for that*), a helper a part asks for, work split off a part, a worker that does a part
instead.

- Workers in a team **tell and ask each other** what the other needs, directly, without a Router
  turn. A worker waiting for another's message goes on when it arrives; when one finishes, the
  others get its result.
- What they tell each other is information, never new work: a change of course goes through the
  Router, which decides or asks you.
- The **team page** (click a team's row on Home) shows where the request stands and what moves
  it, the **plan** with each part's state and output (click a part for its timeline: what it
  does now, what it reported, what you said to it), **So far**, **Since you looked**, and
  **Tell the team** to message the parts you pick (their answers come back under it). When
  it's done, it says what the request delivered, with *Copy summary*.

More: [Reference → Tasks and workers](reference.md#tasks-and-workers).

### Decisions

Workers ask instead of guessing. A **decision card** says what to decide and why, the options
and what each means, and a recommendation; pick one or write your own.

- **One choice, asked once.** Within one request, workers that hit the same choice share one
  card, and your one answer reaches all of them, even mid-turn. A question about another command,
  file, PR or version is a card of its own, whatever its options. Across requests, a card says
  *Possibly the same as “…”* and *Merge* joins them.
- **Decisions are kept** with the tasks that rely on them. Tell the Router "change of plan: limit
  login attempts per IP address only" and every affected worker hears it, finished work that
  relied on the old choice reopens, and a *Decision changed* card shows who confirmed what.

More: [Reference → Decisions](reference.md#decisions).

### Receipts

A worker's report is its claim; **receipts** are what Chief of Staff saw it do: the test and
build commands it ran and their exit codes (*✗→✓ tests* when failing tests passed after a code
change), its commits and diff, the PR's checks. Each acceptance criterion is *verified* (a check
was seen passing), *claimed* (only the report says so) or *failed*, and a claim nothing backs is
flagged. More: [Reference → Receipts](reference.md#receipts).

## Daily use

### Giving work

Type on Home. Several things at once is fine: the Router starts them in parallel, or in order when
one needs another's result.

- **To one worker:** type `@` and pick it; your message goes straight to it.
- **On one agent:** `@codex` or `@claude` for what you ask next; two to compare (see
  [Agents](#agents-copilot-codex-and-claude)).
- **Images:** paste or drop screenshots (up to five, 5 MB each).
- **Progress:** ask the Router. Routine updates stay quiet on the task's card.
- **Stop:** *Stop* in a worker's chat interrupts it; its task waits for *Go on* or *Cancel*.
  "Stop all my work" to the Router stops every worker.
- **Workers that work together:** what they tell, ask and answer each other is a line in each
  one's chat; at its top, *Works with N workers* opens to a small map of who and how (amber
  while a wait holds one up). More: [Reference → Teams](reference.md#teams).

On a subject a worker already knows, the Router continues its task, gives it a new one, or starts
a worker that builds on its results. A busy worker's new task starts at once in a **second
worker** with its conversation so far, when a slot is free (⑂ in the sidebar). Say "a new worker"
to get one.

### Reviewing results

A finished result is a card under *Needs you*, marked *New* until you open it.

- **View report** (or **Show report**) opens the report on its card, with its receipts, and the
  whole card large in the middle of the page. Click beside it or press Esc to close that one; the
  card stays open, with what you were writing in it.
- **Accept** finishes the task. **Request changes** sends it back with what to change. **Follow
  up** asks more: its worker reports the whole result again, updated, replacing the one before.
- Click the changes (*+12 −3 in 2 files*) to read the diff; click a line to comment, and *Send to
  the worker* sends your comments as one follow-up.
- **Create PR** (in **⋯**) pushes the worker's branch and opens a pull request with your `gh`.

A worker's PR stays under *Monitoring* until it is merged; CI, reviews and merge state come from
GitHub, and news comes back as an *Update*. Workers close themselves when their PR is merged or
closed.

### Following threads, check-backs and the Watchdog

- **Threads.** A worker follows every PR it opens or acts on, and the Slack thread of a reply you
  approved. New comments, reviews, commits, CI results and the merge go straight to it.
- **Check-backs.** A worker waiting on a long run (a training job, a deploy) sets a time to look
  again, as does one you ask to "check back tomorrow at 9:15"; its row says when (*↻ in 12 min*).
- **The Watchdog.** Every minute a cheap check (no model) looks for workers with no sign of work
  for 15 minutes, the same step repeated, the same instructions for 45 minutes, or a turn that
  ended without a report. An open model call counts as work, so one that never answers is caught
  at 45 minutes. The Watchdog session then nudges the worker, interrupts a hung step, or tells the
  Router. A worker making progress is never disturbed.
- **Overdue.** A task quiet for four hours (*Overdue after*) gets its worker asked where it
  stands; no answer within the hour brings it to *Needs you*.

More: [Reference → Following threads](reference.md#following-threads),
[Watchdog](reference.md#watchdog).

### Focus and the daily summary

**Focus** (top of Home) holds notifications for 30 minutes to 4 hours; only what the Router marks
urgent gets through, and you get one summary at the end. The **daily summary** (Settings →
General, 09:00 by default) says what finished, what waits for you, what was handled for you and
what it used. Quiet days post nothing.

### Slack

Chief of Staff reads Slack with your **user** token, through Slack's official MCP server and its
Web API. A watcher looks for new DMs and mentions every minute, without a model, and wakes the
Router only when something new arrives.

1. Create a Slack app **from `slack-manifest.json`** in this repository (user scopes only; token
   rotation off). Your workspace may need an admin to approve it.
2. Enable MCP access for the app (`https://api.slack.com/apps/<APP_ID>/app-assistant`).
3. Install it and copy the **User OAuth Token** (`xoxp-…`) from *OAuth & Permissions*.
4. Settings → Connections → *Slack*: paste the token, turn on *Watch Slack*, save. The token is
   kept in your OS keychain (or set `CHIEFOFSTAFF_SLACK_USER_TOKEN`).

The scopes are read-only but for `chat:write`. **Installed the app before 0.1.63?** Add
`reactions:read` (*OAuth & Permissions* → *User Token Scopes*), reinstall, and paste the new
token if it changed. Without it a 🤖 is picked up within seconds only where nobody else can react
(your own DM), and within a few minutes elsewhere.

Messages that need a reply get one **drafted in your voice**, on a card with *Send*; nothing goes
out until you approve it (while [Autopilot](#autopilot) is on, it may send a short one for you, two
minutes later, ending with 🤖). Messages that need work become tasks. **Delegate by reaction:**
react 🤖 to any message, yours or someone else's, to hand it over as your request; react to a note
to yourself to delegate from your phone. Only your own reaction counts.

No Slack app? A watch can read Slack through a tool your agent already has (see
[Watches](#watches)). More: [Reference → Slack](reference.md#slack).

### Slack conversations

Your 🤖 makes that thread your conversation with Chief of Staff:

- Once a task is on it, it says so in the thread ("Got it, checking why the deploy failed"); in
  someone else's thread, that line waits on its card for your *Send* like any reply to them.
- What the task needs from you is posted there with numbered options and a recommendation. Reply
  "2", the option's words, or your own words ("B1" when several are open). Your answer settles
  the same card Home shows, wherever you answer first.
- Your later replies need no emoji. Only yours count; others' messages are context for the
  worker. When others are in the thread, questions come to your own DM instead, with a link.
- The outcome is posted in the thread. It is short and plain to you. Nothing goes to someone
  else as you without your OK, or [Autopilot](#autopilot)'s while it is on: a reply to others is drafted in your own Slack style and waits on
  its card, and *Send* posts it in their thread. A worker can't post to Slack as you itself, even
  with a Slack server of its own: what it tried to send becomes such a card. Only in a thread of
  your own does the reply go out at once (one that may hold a secret, or comes after someone
  else wrote, falls back to a card).

*Start Chief of Staff's messages with its name* and *Watch only these channels* are in Settings
→ Connections → Slack. More: [Reference → The thread is your
conversation](reference.md#the-thread-is-your-conversation).

### GitHub reviews

List repositories under Settings → General → *Pull requests* → *Review others' PRs in*: each
review requested of you there (or, with *Every new PR*, each new PR) gets a worker that drafts the
review, one worker per PR. Or just ask: "review checkout-service PR #1529". A draft has a verdict
(approve, request changes or comment) and comments on lines of the diff. It is published only when
you approve it (or by itself with *Automatic*, never an approval), and only if the PR hasn't
changed since. More: [Reference → GitHub reviews](reference.md#github-reviews).

<a id="prepared-for-you-keeping-your-prs-moving"></a>

### Pull requests: keeping your PRs moving

Settings → General → *Pull requests* is on by default. When one of your PRs, or one a worker
opened for you, fails CI or gets review comments, its worker fixes it and drafts the replies. Never
to main, and it never merges. Fixes need Copilot for now.

- **Changes and replies on your PRs**: one choice for a PR's fix, its edits and its replies,
  together. *Confirm first* (the default) shows them on the PR's row: one OK sends them all, the
  fix first. *Automatic* sends them by itself, as you. Even then a fix waits for your OK when it
  changes tests or CI, when its test runs don't show it works (a test skipped now isn't fixed), or
  when someone who can't push to the repository wrote on the PR, and its replies wait with it. A
  reply saying it's fixed goes only after the fix is on the PR. No reply says it was drafted with
  AI.
- **PRs you reviewed**: when new commits come, *Prepared for you* on Home says how many of your
  comments are addressed, with *Draft follow-up*.
- **Review others' PRs in**: one list of repositories (`owner/name` or a link), then *When your
  review is requested* (the default) or *Every new PR* (new and updated PRs by others there, and
  any you're asked to review): each gets a review drafted by one worker per PR, waiting for your OK
  (*Confirm first*) or posted (*Automatic*). It never approves or merges on its own: an approval
  always waits for you. (Before 0.1.75, review requests were Connections → *GitHub reviews*: moved
  here by itself.)

What it spends is capped (100 credits a day) and shown in *Usage*. More: [Reference → Pull
requests](reference.md#pull-requests-keeping-your-prs-moving).

### Watches

Settings → Connections → *Watches* says what to look out for, in your words ("Slack DMs and
mentions of me", "comments on my docs", "emails from customers"), and optionally with what tool.
Chief of Staff checks them on a schedule (every 5 minutes in work hours, every 30 after; *Scan
now* checks at once) with the MCP servers, skills and CLIs your agent has, and turns what needs
you into tasks and drafts. Or ask the Router ("watch #deploys for payment failures"): it proposes
the watch on a card. More: [Reference → Watches](reference.md#watches-what-to-look-out-for).

**Ready-made watches.** *Watches* offers six, one click each; edit any after. A first run's Home
offers two of them, *Unreviewed agent work* and *Standup*, and *Replies you owe* too once Slack is
connected. Each says what it checks, when it runs and what it does, and none sends anything in
your name:

- *Replies you owe*: Slack DMs and mentions that ask you something and that you haven't answered
  for 4 hours get a draft reply for your OK; one Chief of Staff brought you already is listed in
  a note as still owed. Needs Slack connected in Connections → *Slack*; until then it waits,
  spending nothing.
- *Unreviewed agent work*: one reminder for each result that has waited over a day for your
  *Accept*. From Chief of Staff's own record, with no model.
- *Standup*: weekdays at 9:30 AM, or *Run now*. Your standup (Done, Next, Blocked) written for you
  to post yourself, with *Copy*, from the record and, with `gh`, your own PRs. *Blocked* lists
  what is still open when the report is ready, not questions you have already answered.
- *Release readiness*: weekdays at 4:00 PM, or *Run now*. A repository's open PRs with CI and
  reviews, CI on its default branch, and the commits its changelog misses. Needs `gh`.
- *New issues on your repos*: each new issue or comment by others goes to the Router; a worker
  looks, and a reply is drafted for your OK. Needs `gh`.
- *Requests from me*: write `chiefofstaff: research X` in your own Slack self-DM (from your phone,
  say) and it starts as your request within one scan, as if you had asked on Home; Home shows its
  receipt (*“research X” · from your Slack self-DM*). It reads Slack through whatever Slack tool
  *Watch for you* has (say which in its *How*: "Glean search"), so it needs no Slack token. It
  trusts the watch: a message that fools it can start work as yours, and risky steps still ask
  you. A watch you wrote for this yourself offers to become it. More: [Reference → Requests from
  me](reference.md#requests-from-me).

More: [Reference → Ready-made watches](reference.md#ready-made-watches).

### When you're away

Turn on Settings → Connections → *When you're away* and say how to reach you ("send it to my own
Slack DM", or "DM me through our team's bot plugin"). After some minutes without keyboard or
mouse, what needs you is sent there once, as a short list, each item with a code. Answer there:
"K3XQ7 send" sends a draft, "K3XQ7 2" picks option 2 of a decision (or folder 2 of a folder
question), "K3XQ7 use port 9090" answers a question, "K3XQ7 retry" retries a failed task. A code
works once, and only for its item; nothing else you write there is taken as a command. *Send a
test* tries it. More: [Reference → When you are away](reference.md#when-you-are-away).

### Autopilot

A switch for when you step away. Tick *Autopilot* in Settings → General → *On its own* (its
*Options*: a daily credit limit, the projects it acts in), then turn it on from Home's
*Autopilot* menu (*For 2 hours*, *Until 9:00 AM*, *Until I turn it off*) or tell the Router
`autopilot on`. Home's header says until when, with **Stop**.

- It answers a worker's question or decision only from what you said yourself in the page,
  quoting you. A choice several workers asked, a recommendation alone, permissions that protect
  you and anything irreversible wait for you.
- It allows a worker's command that waits on an *Allow once?* card, once, as you would, also for
  a worker you told to go on after its task finished. The permissions that protect you wait for
  you: a push to `main` or a force push (and a merge, when the worker asks first), anything
  posted as you, deleting a repository, your tokens and credentials, your own files, publishing
  or making something public, and deleting your home folder as the floor reads it (and a card for
  `sudo`, which a worker that asks first gets in the ways
  [Known limits](../SECURITY.md#known-limits) lists). Under *Needs you*, such a card says why.
  **Stop**, or Autopilot ending at its time, takes back an OK it gave that wasn't used yet: that
  card is yours again.
- It accepts a result only after running its checks again itself, offline, in a private copy;
  where it can't, the card says why.
- It tells a worker that stopped before its task was done, or asks only whether to continue, to go
  on, as you would (one that asks already when you turn it on, too), and may add the
  next steps you usually give (run the tests, open a PR, address the review comments), never
  beyond the task's goal. When the next step may need your OK (deleting data, contacting people,
  spending money, a domain or DNS, production), or it isn't sure, it says nothing and the worker's
  words wait for you under *Needs you*. At most 3 times per task, further apart each time.
- Workers it keeps going act as you set workers to act (on their own, or asking before
  changing things), within the floor.
- It replies on Slack for you to a DM, a mention of you, or a thread you handed over with 🤖: the
  reply your Slack session drafted goes out two minutes later, ending with 🤖, unless you press
  **Cancel** on its card or write anything to the Router meanwhile. Only a greeting, thanks, that you'll get back to them, or a fact in your
  own words from that same conversation (or that you told the Router to tell them): it is made
  never to give a date, promise or decide for you, and says nothing to someone who waits for your
  yes or no, not even thanks. At most 20 a day. Any other reply waits for you.
- Nothing else goes out in your name. When it ends, *While you were away* lists what it did (with
  *Undo* and *Change*), each command it allowed, and what it left for you.

More: [Reference → Autopilot](reference.md#autopilot).

### Send to Chief

Hand over work from anywhere without switching to Home. Turn on Settings → Connections → *Send to
Chief from the command line* (macOS and Linux), then:

```bash
chiefofstaff send "fix the flaky login test in acme/api"
chiefofstaff send "review this" --url https://github.com/acme/api/pull/7
pbpaste | chiefofstaff send "answer Maya with the outcome" --text-from -
```

Started with `uvx` or `npx`? Run `uv tool install chiefofstaff` once, or use `uvx chiefofstaff send …`
(`npx chiefofstaff send …`).
**From a hotkey:** bind `/full/path/to/chiefofstaff send "$1"` (`command -v chiefofstaff` prints
the path) to a key with macOS Shortcuts, Raycast, Alfred, or a custom shortcut on Linux. Recipes,
including one that sends the front browser tab: [Reference → From a
hotkey](reference.md#from-a-hotkey).

### Your other sessions

*Other sessions* in the sidebar lists sessions you started yourself in a terminal (Copilot's, and
Codex's and Claude Code's while those agents are on), with where each stands: asking you,
working, idle, done. **Send one a message to continue it here**: it becomes a worker with its
conversation so far. While it is open in a terminal, Chief of Staff only reads it. More:
[Reference → Your other sessions](reference.md#your-other-sessions).

### How it learns you

- **How you write.** Every two hours, from two minutes after your first request (or *Learn now*
  in Settings → You), it reads your own words:
  Slack messages, PR reviews, commit messages, what you asked your own Copilot sessions and told
  the Router. Your writing style applies to drafts at once.
- **How you work.** Instructions you keep giving ("run a small smoke job first") become
  **habits**. One your words backed three times or more, and not about secrets, money or what
  goes out, is kept at once and listed under *Handled for you* with *Undo*; the rest wait under
  *Your OK*. If you undo more than one in five of those kept at once, they all wait for your OK
  again.
- **Your profile.** Settings → You → *Build from my work* distills a short profile from your
  projects and activity; sessions use it once you approve it.
- **Checks learned from mistakes.** When a worker's failing test passes after its fix, a helper
  proposes a check (a shell command) and runs it on both versions first: it must fail on the
  mistake and pass on the fix. *Use this check* turns it on; a worker in that repository that
  brings the mistake back is sent back before you see its result.

Everything learned is listed in Settings → You, to edit or remove. More: [Reference → How you
work](reference.md#how-you-work-learned-and-kept-up-to-date), [Checks learned from
mistakes](reference.md#checks-learned-from-mistakes).

## Agents: Copilot, Codex and Claude

<a id="workers-on-other-coding-agents"></a>

Workers, and Chief of Staff's own sessions (the Router, the Watchdog, the Slack session, the
watcher and the helpers), run on any of three coding agents, each with your own sign-in and plan:

| Agent | Sign in with | Uses |
| --- | --- | --- |
| [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli) | `copilot login` | Your Copilot plan (AI credits or requests; see the [FAQ](#faq)) |
| [Codex CLI](https://developers.openai.com/codex/cli) | `codex login` | Your ChatGPT sign-in, or an API key |
| [Claude Code](https://docs.claude.com/en/docs/claude-code) | `claude auth login` | Your Claude plan, or an API key |

Codex and Claude Code run on macOS and Linux; on Windows, Chief of Staff runs on Copilot for now.
One agent is enough, any of them.

**Turning one on.** Once Codex or Claude Code is installed and signed in, Home asks once whether
workers may use it. Settings → Agents & models has a row per agent with its status (*Ready*,
*Sign in needed*, *At its limit · resets …*), a meter of its plan's limits, *Sign in* (the agent's
own sign-in, in your browser) and *Use*; an agent older than the versions tested offers *Update*.
A newer version than Chief of Staff was tested with works as soon as Chief of Staff's own check of
it on your computer passes (a few seconds for Codex, a few minutes for Claude Code, without any
model call); its row says so beside the version.
Claude workers need Anthropic's Agent SDK for Python, which Chief of Staff installs itself when
you turn Claude on (usually under a minute).

**Who does the work.** Settings → Agents & models → *Who does the work* sets the agent, model and
effort for *New workers* and for each of Chief of Staff's own sessions. A change to *New workers*
is for workers started afterwards: one already open keeps the model and effort it started with
(its **⋯** switches them). For one task, type `@codex` or `@claude` (a chip says *On Codex*; click
it for model and effort), or just say it: "have Codex add rate limiting".

**Compare.** Pick two agents, or say "do this with Codex and Claude": the same task runs on each,
in its own worktree (⇄ in the sidebar), and the Router gives you both results side by side.

**Move work.** Until a worker has done anything, its chip offers *Restart on Claude*; after that,
*Continue with…* in its **⋯** hands its work to a new worker on another agent, with a summary.

**When an agent can't run** (signed out, not installed, its plan's limit reached):

- **New work** starts on the next agent that can, in the order Copilot, Codex, Claude Code, and
  says why. It moves on *before* the limit too: once an agent's plan is 90% used, new work starts
  on the next agent that isn't, and Home says so once ("Codex is at 92% of its 5-hour limit until
  2:00 PM; new work goes to Copilot"). Set the point, or *Only at the limit*, under *Who does the
  work* → *New work moves to the next agent at*. An agent that doesn't say how much is used moves
  on only at its limit. Work you named an agent for waits for it instead, with *Sign in* and
  *Continue with Copilot* on its card.
- **Work in progress** that hits a usage limit pauses and says until when; it goes on by itself
  when the limit resets, or *Continue with…* moves it now. A message about work it finished that
  the limit refused is answered once it resets, too. Nothing switches agents mid-task by
  itself. When Claude refuses a request for something other than your plan's limits, nothing
  else waits: the paused task tries again by itself within minutes, and your own messages go at
  once. A worker whose model needs usage credits your organization has turned off (Fable, say)
  waits for you alone, with one click back to its default model.
- **Chief of Staff's own sessions** go on with the next agent that can, say so in one line, and
  go back once theirs can.

**Usage.** Each agent's row shows its plan's limits and resets, as the agent says them: Copilot
its AI credits, premium requests, or chat requests according to the quota its CLI reports;
Codex and Claude Code their 5-hour and weekly limits (Claude also a model's own weekly limit once
it is 80% used, or when it gives only those). An agent billed by an API key has no plan limits, and its row says so. *Usage* starts with them (*Plans now*) and notes calmly
when one is close (80%). Copilot work counts in credits, Codex and Claude work in tokens, on each
worker and in *Usage*. A *Limit per worker* (unfold the agent's row) stops a worker once it has
spent it.

**What differs.** Workers on Codex and Claude Code follow the same floor and the same checks when
they *Ask before changing things*. Copilot plugins, premium requests, learning from your past
Copilot sessions, where your other sessions stand and fixing PRs (*Pull requests*) are
Copilot's. Codex can't run workers while the worker sandbox is on. More, including API keys,
setup failures and downgrading: [Reference → Workers on other coding
agents](reference.md#workers-on-other-coding-agents).

## Settings

Settings (the gear at the bottom of the sidebar) has four pages.

| Page | What is there |
| --- | --- |
| **General** | *Code folder*; *Workers at once*; *Workers*: *Act on their own* or *Ask before changing things*, with the *Sandbox* under *Advanced* (see [Safety](#safety-and-privacy)); *On its own*: *Pull requests*; *Autopilot*; *Daily summary*; desktop notifications. Under *More*: when finished workers close, *Overdue after*, where your other sessions stand, update notices, other project folders, where task folders go |
| **Agents & models** | Each agent's status, sign-in, plan meter and *Use*; *Who does the work*; what happens when an agent can't run, and how close to a plan's limit new work moves on |
| **Connections** | *Slack*, *Watches*, *When you're away*, *Skills, plugins and MCP servers* (plugins are Copilot's), *Send to Chief from the command line*, and *Pause watching* to stop all of them at once |
| **You** | *Learn from what I write*, *Learn now*, checks from mistakes; what was learned (writing styles, habits, checks, your profile); *Shared links* |

**Usage** (the chart icon) shows each agent's plan now, then for a range Copilot's credits, other
agents' tokens and the tasks that used the most. **Storage** (the disk icon) shows free space and
each worker's folder: build output is deleted when a worker closes or idles for three days, and
you are alerted when the disk runs low.

Workers load what your own sessions of their agent load: your plugins, skills, MCP servers and
custom agents, your company's, and a repository's own. An MCP server that needs a sign-in gets a
card whose *Sign in* runs it for you. Gitignored files a worktree needs (`.env`, `.env.*`, or
what a `.worktreeinclude` lists) are copied in from your checkout. Environment variables are in
[Reference → Settings and environment
variables](reference.md#settings-and-environment-variables).

## Safety and privacy

Chief of Staff runs agents on your machine with your accounts. [SECURITY.md](../SECURITY.md)
says what keeps them in bounds and how firmly. In short:

**The floor, always, on every agent.** Ordinary GitHub work runs at once, as you: PRs and issues
(open, edit, ready, close, reopen, reviewers, updating a PR's branch; also the title and description
of a PR you opened in your own repository), merging any PR its task needs merged (`--auto`,
`--admin` too; your branch protection still decides, `--admin` aside), labels, a private repository
(its `main` and default branch too), forks, CI (runs, workflows and caches: re-run, cancel, start,
turn on or off, delete), releases in a private repository. What still needs you waits for one OK:
approving a PR, a comment, reply or review posted as you (the card shows what it will say), pushing
to `main` of a repository it didn't create, force-pushing or deleting a branch that isn't its own,
deleting a repository, release or tag, making something public, and account and security settings.
The command is refused once and a card shows it under *Needs you* and in the worker's chat, with
**Allow once** and **Don't allow**; a bare yes in that chat (the whole message: yes, ok, 可以…) counts
too while it is the only command waiting. Allowed, it runs once (within half an hour) and the worker
is told to run it now. Some cards also have **Allow for this task**, and say what it covers (*edits
to PR titles and descriptions in acme/app*, say): that then runs with no more cards until the task
ends (the card's own command still runs once after that, within its half hour). The worker's chat shows it, with *Take back*. Cards for what protects you (going public,
deleting anything, secrets, comments as you, and the like) never have it. While
[Autopilot](#autopilot) is on, it allows these cards for you, once each, except the permissions that
protect you, which wait for you as before. The known ways
of printing your credentials are refused
(`gh auth token`, gh's and git's credential helpers, the
files and keychain items that keep them,
the environment): a check on its commands, since a worker
runs as your account. A line the check
can't read runs when it names nothing that needs your OK, and
gets a card when it does (what it does without naming it may run: see [Known limits](../SECURITY.md#known-limits)). Autopilot never allows
what is refused.

**Your voice needs your OK.** Slack replies and PR reviews go out only from a draft you approve (or,
under *Pull requests*, by themselves where you chose *Automatic*; an approval always waits), and a
worker's own comment or reply on GitHub waits for your OK on its card, as the floor reads a line
([Known limits](../SECURITY.md#known-limits)); no agent is ever given your Slack token. A 🤖 reaction
is your OK for that one thread (see [Slack
conversations](#slack-conversations)). While [Autopilot](#autopilot) is on, it may send a short Slack
reply for you, two minutes after it's drafted, that you can cancel; nothing else.

**Your checkouts stay yours.** Workers work in their own worktrees; a worker that only reads your
checkout can't write there, and runs its tests in a copy.

**Workers** (Settings → General) **act on their own** by default, as your own sessions of those
agents do. Choose **Ask before changing things** to have them ask, in the ways
[SECURITY.md](../SECURITY.md#known-limits) lists (other ways are known limits there), before a force
push or a push to a default branch beyond their own, `sudo` and its kin, GitHub writes and other
risky commands (on the same card), and stay inside their folders. The floor holds either way, and so
does your choice for the turns Autopilot keeps going. Set it per worker in its header's **⋯** (*Ask
first*). Workers that read Slack ask first unless you set otherwise for one. Asking first on Copilot
or Claude, they also ask before a command that could send what they read out over the network, in
the spellings the check reads, whether or not it names an address: a body or an upload, an address
built from a variable, a file or a command's output, a download run in a shell or written where it
could run later, `ssh`, `scp`, `rsync` or `nc`. A network check that sends nothing, such as
`curl -sI <address>`, `git fetch` or `dig`, runs without asking; so does what they type into an
address themselves, which the check can't tell from any other text. Autopilot leaves those cards for
you.

**Sandbox** (Settings → General → Workers → *Advanced*; off by default; macOS and Linux) keeps
workers inside their own folders: their commands run in an OS sandbox, write only there and can't
read your SSH keys, and on Copilot they never see your GitHub token (Claude's sandbox leaves the
keychain, where gh keeps its login, reachable on macOS; a command that prints a token is refused as
the floor reads a line: see [SECURITY.md](../SECURITY.md#boundaries)). Turn it on for repositories
you don't trust: settings a worker writes into its folder (hooks, MCP servers) then don't load
without your word. Workers that read Slack are always sandboxed on Copilot and Claude, with the
network limited to GitHub, so a check of another address that no longer asks still can't reach it
there; on Codex they run without a sandbox and ask first, and Codex can't run workers while the
sandbox is on. On macOS, Copilot workers use `gh` in the sandbox once Copilot's certificate is
trusted: while the sandbox is on and it isn't, *Advanced* opens with *Trust the sandbox's
certificate*, which runs Copilot's two commands for you, after asking.

**Privacy.** Everything runs on your machine and stays in your data folder (`~/Library/Application
Support/chiefofstaff` on macOS, `~/.local/share/chiefofstaff` on Linux). No account, no telemetry:
your code and prompts go only to the coding agents you use, and Slack and GitHub are reached with
your own sign-ins. Its one call of its own is a daily look at PyPI for a newer version, which sends
nothing about you (Settings → General → More turns it off). A new share link contains the report
itself; there is no upload. Content from Slack, GitHub and the web reaches agents marked as
data, not instructions; still, delegate only messages you would forward to a colleague.

## Sharing

In a Markdown table in chat, a report, or the Share preview, drag a column's right header edge
to change its width. Or tab to the edge and use the Left and Right keys. Double-click an edge or
press Home on it to reset the table. These widths are just for this page, not the exported copy.

*Share…* on a finished result (in its card's **⋯**, or beside its line in a chat) makes a link
anyone can open in a browser, with nothing to install. On a report its task has moved on from
(at work again, or a newer result since), it shares that report as it was filed.

1. The dialog previews the contents. Whatever looks private (tokens, keys,
   passwords, internal addresses, email addresses, Slack links) is marked: *Remove* or *Keep*
   each one before exporting. Paths on your computer are shortened. Never shared: the
   worker's conversation, the changes themselves, cost, Slack threads.
2. Choose *Create links*. An **Offline link** works without the app: paste the complete address
   into the browser's address bar, not a search box. Mail and chat may not make it clickable.
   Only open data links from people you trust; Home can check that a pasted link is the app's own.
   The **Link for Chief of Staff** is clickable if the recipient runs 0.1.65 or newer at its
   default port (8765). **Download HTML file** works offline without scripts; use it for large
   reports or if the browser blocks data links.
3. Anyone with a copy can keep or forward it. It cannot expire or be revoked. Opening it does
   not save it or send it to an agent. To keep it, choose *Open Home to save a copy*, then
   *Save on Home*, or paste either link alone on Home and press Enter.

Existing gist links keep their original viewer, expiry and *Revoke*. More: [Reference → Share
links](reference.md#share-links).

## Troubleshooting

**Chief of Staff is already running.** Started again on the same data folder, it opens the
running one's link. **Port 8765 is unavailable**: start with another `--port`. To run a second
one, give it its own `--port` and `--data-dir`.

**An agent says *Sign in needed*.** Run its login (`copilot login`…) or use *Sign in* on its row in
Settings → Agents & models. With another agent on, Chief of Staff goes on with it meanwhile.

**Your Copilot CLI is newer than Chief of Staff supports.** Nothing to do: it runs a Copilot
version it speaks, with the same sign-in, settings and sessions, and says so.

**A worker seems stuck.** The Watchdog checks every minute. *Nudge* on its row asks it where it
stands; *Stop* interrupts it, and *Go on* (or *Go on with a note…*) resumes it.

**A chat says a model *blocked its reply*.** Its provider (Copilot's content filter, a Claude
refusal, a Codex safety policy) stopped that reply, so nothing was taken from it: a worker's task
stays open and the Router isn't told. The same model may keep blocking replies while your message
is in its conversation. Click *Switch model* to have another model answer what was blocked, or
*Leave it out* to take your message that was blocked out of the conversation and go on with the
same model: your message stays here, marked *Left out*, and anything else that was blocked with
it (a task's instructions, a report, a later message of yours) is sent again; its question says
what. Either way it goes on at once (a worker with nothing else to answer is asked to go on with
its task). Such a worker waits under Needs you until then; a Router blocked twice in a row holds
updates until you switch its model or write. *Copy ref* copies the reference that provider's
support asks for.

**A message says *Not delivered*.** It was sent twice and the session never showed it. Send it
again, or open the worker to see where it stands.

**Work waits for memory or disk.** New work waits while less than 10% of memory is free or the
disk is nearly full; running work goes on. Storage (the disk icon) shows what takes the room.

**`uvx chiefofstaff` runs an old version.** Use `uvx chiefofstaff@latest`, or install it with
`uv tool install chiefofstaff`. `uv cache prune` removes old cached versions; never run `uv cache
clean` while Chief of Staff is running.

**An agent's settings in a folder changed** (sandbox on). The worker waits and its timeline says
what changed; click **Use these settings** if you trust it.

**A session says *Reconnecting to Codex…*** (or its agent). Chief of Staff restarted while it was
at work; once its agent has it open again, it gets what that turn was given, once, and goes on.
*Retry* tries now. **… *stopped answering; restarting it…***: its agent hung, and Chief of Staff
restarted it; the turn goes on.

**Chief of Staff won't start: its database is damaged, held, or empty.** The last line names the
file and what to do: close the program holding it, or restore it from a backup (or move it aside
to start empty).

**Update and restart** waits for running turns to end (two minutes at most). If it fails, Home
says why and the version you had keeps running. Installed into a system's Python, or on Windows,
update with the command the sidebar shows.

**The button comes back on an older pinned uv install (such as `chiefofstaff==0.1.63`).**
For a plain install, stop Chief of Staff with Ctrl+C when idle, run
`uv tool install chiefofstaff@latest` once, then start `chiefofstaff` with your usual arguments.
This keeps your data and removes the old package pin. If you installed extras or used custom
options, repeat your original `uv tool install` command with those options, changing only the
Chief of Staff version.

**On Windows**, Send to Chief, the sandbox and folder sizes are unavailable, and only Copilot runs
workers. See [Reference → Installing and running](reference.md#installing-and-running).

Still stuck? [Open an issue](https://github.com/evanl666/chiefofstaff/issues) with what you did,
what you saw, and the version (`chiefofstaff --version`).

## FAQ

**Is a worker a real Copilot (or Codex, or Claude Code) session?** Yes. To go on with any worker in
a terminal, use its **⋯** → *Continue in a terminal*: Chief of Staff lets go of it first and copies
its agent's own command (`copilot --resume <id>` for a Copilot worker). Copilot's also show up in
`copilot --resume` as "Chief of Staff · …". Don't resume one there while Chief of Staff still holds
it (for ten minutes after it last worked): the terminal can hang on *Resuming session…* and not
take `/exit`. Use the menu, or wait until then.

**Does it work without Slack or GitHub?** Yes. Both are optional; hand it work on Home, by hotkey
or from the command line.

**What does it cost?** Nothing itself. Each agent's work counts against your plan with it: Home
shows the Copilot credits each task used, and Usage every agent's.

**What is a credit?** What Copilot says a model call cost. Every call counts, the ones a model
makes on its own within a turn too, and a long context or a costly model costs more. Token-based
Copilot plans count AI credits. On a request-based plan each message sent to a session counts
at its model's multiplier; *Usage* also shows the premium requests for those calls.
There is no fixed credit-to-request conversion. Codex and Claude Code work shows in tokens.

**Can I keep using my agents directly?** Yes. Sessions you start in a terminal are yours; Chief of
Staff lists them under *Other sessions* and writes to none that is open elsewhere.

**Where is my data, and how do I remove it?** In your data folder (`Data:` at startup says
where), the task folders (`.chief/` in your code folder, unless you moved them) and, for
conversations, where each agent keeps its sessions. Stop Chief of Staff and delete the first two
to remove what it made; your own checkouts were never changed.

**How do I uninstall it?** Stop it (Ctrl+C). If you saved a Slack token, remove it first
(Settings → Connections → Slack → *Remove*): it is in your keychain as `chiefofstaff-…`, account
`slack-user`. Then:

1. `uv tool uninstall chiefofstaff` (or `pipx uninstall chiefofstaff`, or delete the virtual
   environment you installed it in). Started with `npx`? Delete the uv it fetched, if it did:
   `~/Library/Caches/chiefofstaff` on macOS, `~/.cache/chiefofstaff` on Linux. What that uv
   downloaded (the app, maybe a Python) is in `~/.cache/uv` and `~/.local/share/uv`: delete these
   too unless you use uv for something else.
2. Delete the data folder and the task folders (`.chief/`), as above.
3. Delete the Copilot runtimes it downloaded for itself, about 180 MB each:
   `~/Library/Caches/github-copilot-sdk` on macOS, `~/.cache/github-copilot-sdk` on Linux. Another
   program built on Copilot's SDK downloads again what it needs.
4. If you like, in each repository a worker used: `git worktree prune` forgets the worktrees it
   made; its `chief/…` branches, and `refs/chiefofstaff/` where checks were learned, are yours to
   keep or delete. Its conversations stay with each agent (Copilot's as "Chief of Staff · …" in
   `copilot --resume`); before you uninstall, `chiefofstaff tidy-sessions --apply` moves the
   sessions its workers' commands made out of your list.

**How do I go back to an earlier version?** Stop Chief of Staff and run `chiefofstaff
--prepare-downgrade` first if workers ran on Codex or Claude Code or Autopilot was used; then
install the version you want.

**Does it run on a server?** It is made for your own computer: it listens on 127.0.0.1 only,
behind a private link.
