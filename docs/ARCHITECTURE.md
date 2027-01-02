# Architecture

Chief of Staff is one Python process (FastAPI and asyncio) that drives sessions of the owner's
coding agents (GitHub Copilot CLI, Codex CLI, Claude Code) and coordinates them. This page is the
map; the code is written to be read next to it. What each part enforces is in
[SECURITY.md](../SECURITY.md); what the owner sees is in the [Reference](reference.md).

```
 browser ── REST (actions) ──► web.py ──► Runtime ◄── sources/ (Slack, GitHub watchers)
    ▲                                       │  ▲        connector (watches, away notices)
    └── SSE /api/events ◄── Bus ◄── changes ┘  │        periodic round (Watchdog, digest, PRs…)
                                               │ session events, tool calls, permission asks
                         ┌─────────────────────┼──────────────────────┐
                 backend.py (Copilot)   backend_codex.py      backend_claude.py
                 Copilot SDK, one CLI   one `codex app-server` Agent SDK, one CLI
                 JSON-RPC over stdio    JSON-RPC over stdio    process per session
                         └──────── Router · workers · Slack · Watchdog · helpers ┘
                                      SQLite store (store.py): what survives a restart
```

## Sessions and roles

Every session is a real session of its agent. Roles differ only in their options
(`Runtime.options`): system prompt (`prompts.py`), tools (`tools.py`), permission callbacks,
sandbox and model.

| Session | Does | Tools |
| --- | --- | --- |
| **Router** | Turns the owner's requests into tasks, routes reports and events, keeps decisions, says what needs the owner | Chief of Staff's own only (`spawn_worker`, `message_session`, `list_sessions`, `record_decision`, `add_watch`…); no shell, files or web |
| **Worker** | One task at a time in its own folder; later tasks on the same subject | Everything its agent offers there, plus `report`, `ask_session`, `tell_session`, `follow_thread`, drafts |
| **Slack session** | Reads Slack conversations and drafts replies in the owner's voice | Slack read tools, `draft_slack_reply`, `withdraw_draft` |
| **Watchdog** | Reviews a worker a cheap check flagged | `assess_worker` |
| **Helpers** | Learner, checker, profile, Autopilot's judge, *Watch for you* (connector), messenger | Each only what its job needs |

Each role can run on any agent that is on (`agents.py`, Settings → *Who does the work*). When its
agent can't run it, it moves to the next one that can and comes back later (`Runtime.place_role`,
`roles_check`); a worker never switches agent mid-task by itself.

## Agent backends

The runtime depends on the `AgentBackend` and `AgentSession` protocols (`backend.py`), not on any
agent's SDK. Each adapter shows its agent the way Copilot shows itself: sessions, events, tool
calls, permission requests, resume, abort.

| Backend | How it runs | Notes |
| --- | --- | --- |
| Copilot (`backend.py`, `compat.py`) | One `copilot` CLI child process holds every session; the Copilot SDK speaks JSON-RPC 2.0 over its stdio | `compat.py` adapts to the owner's CLI version; Copilot sessions show in `copilot --resume` |
| Codex (`backend_codex.py`) | One `codex app-server` process; threads are sessions | Commands, edits and MCP calls ask Chief of Staff first (`approvalPolicy: untrusted`; Codex's own read-only commands excepted) |
| Claude Code (`backend_claude.py`, `claude_tools.py`) | Anthropic's Agent SDK for Python, one CLI process per session, always the owner's installed `claude` | The SDK is installed on demand (`claude_setup.py`) |
| Scripted (`scripted.py`) | No model: scripts | Runs `--demo` (`demo.py`) and the contract tests |

Other agents' processes run under a supervisor (`agentrun.py`) that is started isolated and
records each process, so a restart ends exactly what this instance started. On macOS, Chief of
Staff's own stderr goes through a small relay (`stderr_relay.py`) that drops the malloc notice
macOS has each command it starts write there once the Mac is short of memory. Nothing of Codex or
Claude is imported, stored or started until the owner turns it on. `tests/test_backend_contract.py`
checks what the runtime relies on (event order, tools, permission requests, resume, abort,
steering) against every adapter.

## Tasks, workers and teams

- **Tasks** (`tasks.py`, `task_actions.py`): a task has a status (`queued → running ⇄ waiting →
  review → done`, or `failed`/`cancelled`), a result, acceptance criteria and dependencies
  (`task_deps`). A **run** is one attempt; usage, commands and evidence are kept per run.
- **Workers** (`workers.py`, `workspaces.py`, `forks.py`): a worker is a conversation and a
  folder: a git worktree per repository it changes, on a `chief/<task>` branch. A queue caps how
  many run at once and waits while memory or disk is low (`machine.py`, `storage.py`). A busy
  worker's new task can start on a fork of its session.
- **Teams** (`peers.py`, `teams.py`, `teams_lite.py`): parts of one request that work together
  pass information straight to each other (`tell_session`, `ask_session`); the Router gets a copy
  that rides along with its next turn. A team's page is derived from the request and its tasks.

## Decisions and the ledger

Every ask of the owner (a decision card, a question, a blocked report, a note of the Router's)
is filed under its subject, the one choice it is about (`ledger.py`). Sameness is decided by
code, with no model call: from what each ask names (`named.py`: a command, a file, a PR, a
version, a day…) and its topic words. Every path that joins asks or reuses an answer goes through
it, and when unsure the asks stay two. Asks within one request or worker join; across
requests they are offered for *Merge*. Any answer settles the subject: every worker that asked
gets it, once. Decisions are kept with the tasks that rely on them (`decisions.py`,
`task_decisions`); changing one tells those tasks and reopens finished work that relied on it.
Cards for the owner live in `asks.py` and `drafts.py`; `digest.needs` is the one definition of
what *Needs you* lists, shared by Home, the Router, summaries and Autopilot.

## Messages and delivery

Sessions never talk directly: a session calls a tool and the runtime delivers the message.

- **Envelopes** (`envelope.py`): every message is wrapped as
  `<message from="worker:7494427b" type="report" task="t3f9a2b1">…</message>`. Only the runtime
  writes the attributes; the body is escaped, so text can't pose as the owner or the Router.
  External content is marked `trust="untrusted"`.
- **Outbox** (`delivery.py`): a message is stored first (its exact prompt), then sent with
  everything after the session's `sent:` mark as one message. A `sending:` marker brackets each
  send, so after a crash the session's history shows whether it arrived and nothing is sent twice.
  A turn that fails before it acts (its model gave no answer) gets what it took up again with its
  next send, once per failure; what was sent while it ran stays with its agent (Copilot runs it
  next; another agent's adapter gives it back, and it goes again at once). A message steered into
  a turn joins it, steps already run included: such a turn is asked to finish, not resent. A
  worker's retry waits for a turn its agent ran meanwhile (and says so), is dropped for a task
  reported or ended since, and is held for the next message once the worker is stopped. A message
  nobody sends again (the owner's answer to a card) is kept if its send fails: tried again
  shortly, else it goes with the session's next message.
- **Modes**: the owner's messages steer a working session within its turn; events for the Router
  are batched into one turn; the rest is queued until the session is idle.
- **Delivery states**: queued, sent, received (the conversation shows it), processed. A message
  the conversation never shows is sent again, the same text, up to twice; then the owner is told.

```
tool call / event / owner message
        │
        ▼
  store (messages, prompt) ──► sending: marker ──► agent session
        ▲                                          │ user.message echo
        └──────── restart: compare with history ◄──┘ → received / resend
```

**Restart-safe redelivery.** On start, interrupted sends are checked against each session's
history; a session that was mid-turn continues with a note quoting what it had received and gets
what it had not. Drafts whose sending was interrupted are looked up in Slack or GitHub before
anything is sent again. **Router rotation:** past `CHIEFOFSTAFF_ROUTER_CONTEXT` tokens on Copilot,
a fresh session takes over, with a handover written from the records (no model turn); `alias:`
keys keep one Router across sessions. Other agents compact their own threads.

## Events

`events.py` handles each session event: activity for the Watchdog, steps for the timeline,
commands and exit codes for receipts, usage, turn ends (free the slot, flush held messages,
start queued work) and errors (a failed task, the Router told). Events from a session the
runtime let go of are ignored.

## Receipts

`receipts.py` keeps what Chief of Staff observed next to each report: commands with exit codes
(a test run's outcome read from its runner's summary), each task's own diff (between snapshots of
its checkouts taken when it was taken up and when it reported), its commits, PR checks, and each
acceptance criterion as *verified*, *claimed* or *failed*. `✗→✓` needs a real change of code
between the failing and the passing run. A report that claims what nothing backs is flagged.

## The floor and the policy

`policy.py` holds pure permission rules; every command and MCP call of every worker, on every
agent, goes through them before the worker's mode is looked at.

- **The floor** (always, in any mode, on every agent; in full in SECURITY.md's
  [boundaries](../SECURITY.md#boundaries)) lets ordinary GitHub work as the owner run at once (PRs,
  issues, labels, forks, CI, a private repository, `gh api` writes of those kinds, and merging any
  PR, `--admin` too; with *Ask first*, some of it waits: below). What needs the owner waits for
  their OK on a card, once (or, for the kinds of `policy.TASK_KINDS` on a repository the line
  names, for the rest of its task: `approvals.py`), such as editing a PR its tasks didn't open
  (but the title and description of one the owner opened in a repository of their own:
  `Events.owners_prs`), approving a PR, a comment, reply or review posted as the owner (some forms
  of it are refused instead), anything public for the first time, deleting or rewriting a
  repository, release, tag or branch that isn't its own, a push to `main`/`master` of a repository
  it didn't create, publishing a package or an image, deleting the home folder, and account and
  security settings. The known ways of printing or handing
  on the owner's credentials are refused,
  with no card. All of it holds as the floor reads a line, a
  best-effort check on text: a line it
  can't read (`cant_read` notes why, and the rest is read on)
  runs where it names nothing the floor holds, and waits on a card, or is refused for a credential,
  where it does (`unread_held`); and code fed to a shell in a way it
  doesn't see, the home folder by
  other names, or what a script or another program does may run
  ([Known limits](../SECURITY.md#known-limits)).
- **Ask first** (a setting): risky commands (writes outside its folders, `sudo` and its kin, a
  force push beyond its own, and GitHub writes such as a merge, closing another's PR, issue changes
  or `gh api` writes) ask the owner, in the ways SECURITY.md lists (other ways are
  [Known limits](../SECURITY.md#known-limits)).
- **The OS sandbox** (a setting; always for sessions that read untrusted content, where the agent
  has one Chief of Staff checked): writes only to the worker's folders, no SSH keys, no GitHub
  token on Copilot (on Claude the keychain, where gh keeps its login, stays reachable on macOS, and
  a command that prints a token is refused as the floor reads a line:
  [SECURITY.md](../SECURITY.md#boundaries)), network limited to GitHub for Slack readers. Folder
  settings a worker writes (hooks, MCP servers) don't load without the owner's word
  (`settings_guard.py`).

Workers act on GitHub as the owner, checked by the floor and, where it's on, *Ask first* (above).
Chief of Staff itself sends as the owner only what the owner approved or chose to have go out by
itself: Slack replies (`drafts.py`; Autopilot's while it is on, `autopilot/replies.py`), drafted reviews, and what *Pull requests* publishes
(`publish.py`, journaled in `control.py`). One resolver decides for all PR work (`prwork.pr_mode`,
`publication`): a PR's fix, edits and replies go together, on the owner's one OK or, where they
chose Automatic, by themselves: a fix only once its frozen runs show it works test by test
(`integrity.py`, `publish.checked`), its replies after it, never on a PR where someone without
write access wrote (`Shepherd.outsiders`); with `prwork.py` for the PRs beyond a worker's own.

## Connectors

- **Slack** (`sources/slack.py`): a watcher reads new DMs, mentions and followed threads with
  the owner's user token, without a model, and wakes the Router only for news. Sessions read
  Slack through Chief of Staff's own tools, which call Slack (its MCP server; its Web API for
  conversations) with the token Chief of Staff keeps in the keychain: no agent gets it. A delegate
  reaction hands a message over; `conversations.py` makes that thread the owner's conversation
  with Chief of Staff (ack, questions settled through each card's own path, the outcome), read
  every 12 seconds while active.
- **GitHub** (`sources/github.py`): `gh` reads every PR a task follows (CI, reviews, merge state),
  and the review requests in the repositories chosen for reviews, for `prwork.py` (one worker per
  PR, never through the Router). News goes straight to the worker that made or follows the PR
  (`subscriptions`), not to the Router.
- **Watches** (`connector.py`): *Watch for you*, a sandboxed helper, runs the owner's watches on
  a schedule with its agent's own tools and hands findings to the Router as untrusted events. It
  collects the owner's own words for learning (`habits.py`), and, through a separate messenger,
  tells the owner what needs them when they are away and applies their coded answers.
- **Send to Chief** (`cli.py`, `send.py`, `sendsocket.py`): `chiefofstaff send` writes to a
  socket only the owner's user can reach; the item reaches the Router as the owner's note.

External events have stable keys (`triggers`), so nothing is handled twice.

## Learning

`habits.py` reads only the owner's own words (Slack, PR reviews, commits, their own Copilot
sessions, the Router chat) into a versioned writing style and habits. `learning.py` keeps feedback
and lessons. `checks.py` turns a failing test a worker fixed into a proposed check, proven in a
sandbox to fail on the old code and pass on the fix, then run when a worker in that repository
reports done.

## Autopilot

`autopilot/` is off until its Settings line is ticked; then a run is on for a set time.

- `answers.py`, `basis.py`, `judge.py`: code decides first; a judge session with one tool,
  `propose_answer`, proposes an answer only from the owner's own authenticated words (cited by id
  and exact quote). Code accepts it only when it asks no permission, settles nothing irreversible
  and is still pending; otherwise the item waits for the owner.
- `followups.py`: a worker that stopped before its task was done is told to go on, past three
  gates: no step of the owner's found in its words (`risky.py`), the judge sure of it, and the
  message's own "stop and ask first". `choices.py` reads whether a question's choices only ask that,
  and whether what one goes on to is in the task as given. `steps.py` learns the next steps the owner usually gives.
- `replies.py`: a drafted Slack reply sent for the owner two minutes later through their own *Send*.
  An allow-list decides what it may say, `addressed.py` reads from the owner's own message whom it is
  for, `consent.py` holds it where someone waits for the owner's yes or no, and the judge reads every
  reply; checked again as it is posted. What the owner writes to the Router takes back
  every reply that waits; `hearing.py` holds what waits for a worker while the Router reads it.
- `verify.py`, `results.py`: before accepting a result, Chief of Staff runs its checks itself, on
  a private copy of the exact commit, offline.
- `logbook.py`: every action in an append-only, hash-chained record; `origin.py` marks every turn
  Autopilot continued, so nothing it started goes out as the owner.

## State and concurrency

What must survive a restart is in SQLite (`store.py`, WAL): sessions, messages (timeline and
outbox), tasks, runs, commands, drafts, triggers, subscriptions, usage, settings, and a key-value
table of marks. What belongs to the running process is in `SessionState` (`state.py`).
Coroutines interleave at every `await`, so locks are taken in a fixed order: rotation, a
session's lifecycle lock, its sending lock, then the worker slot lock.

## The page

`static/` is plain HTML, CSS and ES modules, with no build step. `state.js` loads a snapshot
(`/api/state`, cut by `pagestate.py`) and applies SSE events; `board.js` (pure, tested with node)
places each task under *Needs you*, *Running*, *Monitoring* or *Recently finished*; `inbox.js`
renders Home, `session.js` the chats, `settings.js` Settings. Writes are REST calls authenticated
by the launch key; cards are reconciled by key, so a half-typed reply survives updates. After
redaction, `offline.py` encodes a bounded snapshot in a URL fragment. `/s/` serves the
table-capable viewer; the data URL embeds it only for tables, otherwise the smaller original
viewer. Home accepts the exact bytes of either container and imports only after consent. Neither
viewer has API or storage access. `shares.py` still opens and revokes older AES-GCM gist links;
`site/s/` remains their viewer.
