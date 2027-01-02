# Security

Chief of Staff runs AI coding agents on your machine with your accounts. This page says what
keeps them in bounds and how firmly: some boundaries are enforced by the operating system, some
by Chief of Staff's own checks, and some only by the agents' instructions. Read it before you
connect Slack or GitHub, or leave workers acting on their own. Each boundary's mechanism,
and exactly where it stops, is in [Reference → Security details](docs/reference.md#security-details).

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this
repository. Please don't open a public issue. You will get an answer within a week.

You can also contact the maintainer privately at
[liut9012@outlook.com](mailto:liut9012@outlook.com).

## Threat model

What is at stake:

- your code, your repositories and your GitHub account (through `git` and `gh`);
- Slack: reading your messages, and speaking as you;
- services agents sign in to through MCP servers;
- your machine: files, credentials, network.

The main threat is **instructions hidden in content an agent reads**: a Slack message, a pull
request comment, a web page, a file in a repository. The second is an agent that simply makes a
mistake. Chief of Staff is built for one owner on their own computer; it is not a multi-user
service.

## Who enforces what

- **The OS sandbox** (Settings → General → Workers → *Advanced*, off by default; macOS and Linux)
  confines a worker's commands: where they write, what they read, which hosts they reach. It is
  the boundary for files and the network. Sessions that read Slack are always sandboxed on Copilot
  and Claude Code.
- **Chief of Staff** checks every command, edit and MCP call of every worker before the agent
  runs it. **The floor** (below) holds always, in any mode, on every agent: what needs you waits
  on a card for your OK, once. *Ask first* adds checks on risky commands when you choose it (*Ask
  before changing things*). These checks read commands as text: a line they can't read runs where
  it names nothing they hold for you, waits for your OK where it does, and is refused where it
  names printing your credentials (since 0.1.83). Code fed to a shell in a way they don't see may
  run whatever the line names (see *Known limits*), and a script's or a program's own work isn't
  read: they are guardrails, not isolation.
- **The model** follows instructions: treat outside content as data, stay on task, confirm risky
  requests. That holds only as far as the model follows them.

Without *Ask first* and the sandbox (the defaults), workers run like your own sessions of their
agent, with your access, except for what the floor refuses. Details: [the floor and Ask
first](docs/reference.md#the-floor-and-ask-first), [the
sandbox](docs/reference.md#the-sandbox-in-detail), [your checkouts and
git](docs/reference.md#your-checkouts-and-git).

## Boundaries

| Boundary | Enforced by | Holds when |
|---|---|---|
| **The floor:** ordinary GitHub work as you runs at once (PRs, issues, labels, a private repository and anything of one its tasks created, forks, CI (runs, workflows and caches, all of it), releases in a private repository, `gh api` writes of those kinds, and merging any PR, `--auto` and `--admin` too). Editing a PR its tasks didn't open (since 0.1.83 but the title and description of one you opened yourself in a repository of your own, by GitHub's word; its base, reviewers and labels, another person's PR and a repository that isn't yours still wait), approving a PR, a comment, reply or review posted as you by any route (the card marks the words it will post, written out in a gh command of its own or read from a file it names plainly, the OK holding for the words shown: words from standard input or an editor, given gh through a pipe, a redirection, a function, an alias or another program, in a line with any other command than a `cd … &&` before it, or holding what the shell expands are refused), deleting a comment its tasks didn't post (since 0.1.81: by gh api, GraphQL or `--delete-last`; one they posted, as the gh that posted it printed it, runs), anything public for the first time, deleting or rewriting (a repository, release, tag, a branch that isn't its own, but a branch or tag deleted in a repository its tasks created, closing another's PR with its branch, a push to `main`/`master` of a repository it didn't create, and any push to a default branch or force push in a line that may point a remote elsewhere in a way the floor doesn't read, or whose own words may point git elsewhere first: `PATH`, `HOME` or `GIT_…` set, an upstream set, git beyond its ordinary work; what a test, build or other program before it writes is not read), publishing a package or an image as you (`npm publish`, `docker push` and the like; a dry run runs), deleting your home folder (`rm -rf ~` and the like, by the names the shell and macOS find it by since 0.1.83: `~USER` in any case, a relative name, `$PWD` or `$OLDPWD`, the directory stack, a variable the line sets, a volume's path; a name made as the line runs otherwise, such as by a link it makes, may run: see *Known limits*), and account and security settings wait for your OK: one card, *Allow once* or *Don't allow*, or a bare yes in that worker's chat (the whole message; never an answer to one of its questions), for that exact command once; or, on a card for some kinds only, *Allow for this task* (since 0.1.83: see *Known limits*). The known ways of printing or handing on your credentials (`gh auth token`, gh's and git's credential helpers, the keychain, the files that keep them where a line names them, a folder that holds one read whole by the tools it knows, the environment, though not variables named whole, `env \| grep '^PATH='`, nor a token only tested for being set) are refused, with no card: a best-effort check on text, since a worker runs as your account and can read what you can (a path a line makes as it runs, or a program that finds the file itself, isn't caught); a line it can't read (a command's name the line makes that it can't work out, code fed to a shell in the ways *Known limits* lists, a gh or git it can't be sure of, one too long or too complex, and the like) runs at once where it names nothing the floor holds, as a script does, and waits for your OK on a card showing it where it names the action itself, such as `gh repo delete`, `npm publish`, a push to `main` or `rm -rf ~`, as code or as text a shell may run (since 0.1.83; refused before); one that names printing your credentials (`gh auth token`) is refused, with no card. A bare word such as push, token or gh, a message, a file's name or what a search looks for doesn't count; what the line does without naming it, in a script or a file, through another program or on another machine, may run: see *Known limits*), and a function's body or alias's value a line defines is read as the commands it runs, as is a trap's code (`trap '…' EXIT`, wherever the shell may be as it exits) | **Chief of Staff** (a check on each command, read in the folder its agent runs it in, and MCP call, before the worker's mode is looked at) | Always, on Copilot, Codex and Claude Code. A best-effort check on text: what a script or another program does is not read. Protect your default branch and important branches on GitHub (required reviews and checks): a merge it runs still goes through them, unless `--admin` overrides them for an account allowed to |
| A sandboxed worker's commands write only to its own folders (workspace, checkouts, temporary folders, its own package caches) and folders you add under *Also writable in the sandbox*. Toolchains and the caches builds need are read-only | **OS sandbox** | Sandbox is on. Workers on your own tasks share their package caches |
| A worker given your own checkout to read never writes there: edits and writing commands are refused, and it runs builds and tests in a copy of its own | **Chief of Staff** (permission check, before the sandbox) | Always, as far as a command line can be read |
| No worker command can change Chief of Staff's own code, environment or Python | **OS sandbox** | Sandbox is on |
| A worker can't change a repository's hooks or config, its submodules' config or your other worktrees, nor put files in their place; a replaced `.git` makes it wait for you | **OS sandbox**, plus Chief of Staff's checks around each turn | Sandbox is on |
| Settings a worker writes into its folder (hooks, MCP and language servers, custom agents, Codex's `.codex/`, Claude's settings) don't load for it until you approve them; a server whose code changed is off for it | **OS sandbox** and **Chief of Staff** (copies kept when it hands the folder out, compared before each start and turn) | Sandbox is on. Without it, see *Folder settings* below |
| Copilot workers never see your GitHub token or keychain (`git` and `gh` authenticate through Copilot's local proxy with stand-in values). On Claude the keychain stays reachable on macOS; a command that prints a token is refused, as the floor reads a line (see *Known limits*). No worker can read `~/.ssh` | **OS sandbox** + Copilot's credential proxy; Chief of Staff's never tier | Sandbox is on |
| Sessions that read Slack reach only GitHub's hosts, not localhost, and can't read your package caches or the credential files build tools use | **OS sandbox** | Always on Copilot and Claude Code; on Codex, see below |
| The Router, the Slack session, the Watchdog and the helpers that only read what they are given have no shell, file or web tools | **The agent's tool allowlist**, set and read back by Chief of Staff as each session opens | Always, on every agent |
| Your Slack token never reaches an agent; Slack is written only by Chief of Staff: a draft you approved, or in a thread you delegated by reaction (below) | **Chief of Staff** (agents' Slack write tools are refused; Slack reads are its own tools) | Always |
| A GitHub or Slack token in the environment you start Chief of Staff from (gh's `GH_TOKEN` and the like, `COPILOT_GITHUB_TOKEN`, a Slack token, or another variable holding a GitHub token of today's forms or a Slack token or webhook) is kept out of the environment of a worker's commands; the agents and your MCP servers still sign in with them | **Chief of Staff** (Codex's environment for commands; the script Copilot and Claude source before each command) | Always, on every agent. A command can still read them from its agent's own process (`ps eww` in a script) where no OS sandbox stops it (Copilot's and Claude's do). Not git's `GIT_CONFIG_…` variables, an old 40-character token under another name, or a token your shell's own startup files export (zsh's `~/.zshenv`, which Codex's commands read) |
| *Ask first*: a force push or a push to a default branch beyond the worker's own (its branches, its tasks' repositories), a recursive delete of home or root (the home folder by the names the floor reads waits on its card; by a name made as the line runs otherwise, it may run: see *Known limits*), `sudo` and its kin where the line runs them in the ways *Known limits* lists (`sh -c 'sudo …'`, `/usr/bin/sudo`, `SUDO`, `echo 'sudo …' \| sh`, `doas`, `su`, `pkexec`, `run0`, `dzdo`, `please`, `systemd-run`, `osascript` with administrator privileges; and code fed to a shell that it can't read, in the forms listed there, as it may run `sudo`: `cat s.sh \| sh`, `sh -c "$(…)"`, `\| sh -c sh`, `{ exec < s.sh; sh; }`, `bash < /DEV/fd/3`; `… \| base64 -d \| sh`; and a line it can't read at all, such as one too complex: refused before 0.1.83; other ways, an open class, such as what a launcher or runner it doesn't know starts, a script a shell runs from a file, xargs given code, or a shell it doesn't know, may run with no card: see *Known limits*), a download run in a shell (`curl \| sh`, `bash <(curl …)`), PR reviews and closes (but of a PR its tasks opened), issue changes (but closing one in a repository its tasks created), the words of gh's `pr` and `issue` commands read as the shell runs them, quoted or not, and `gh api` writes as written (its card showing the method and endpoint; a quoted `api` or an attached field: see *Known limits*) wait for your OK on a card; no `gh pr merge` (it waits on the PR's Ready to merge card); a file edit outside its folders waits on a card too, *Allow once* running that very write once | **Chief of Staff** (permission check) | *Ask first* is on for the worker (off by default; on for workers that read Slack) |
| A worker that reads Slack waits for your OK before a command that may reach the network (it names an address, or runs `curl`, `wget`, `nc`, `ssh`, `dig`, `ping`, `host` or `nslookup`, `scp` or `rsync` to a host, `open`, `osascript` or `xdg-open` (your browser, outside its sandbox), a command named by a variable or a command's output, a shell fed code by `<<<`, a pipe or `<(…)` that reaches the network or can't be read (in the forms *Ask first* reads: others, such as `\| xargs sh -c`, are known limits), git with a remote given by a variable, an address, `ext::`, its own `-c` or `git config`, or uses `/dev/tcp`; in the line itself, past the launchers and runners it knows (`env`, `sudo`, `xargs`, `timeout`, `caffeinate`, `flock`, `uv run`, `npx`, `mise exec`…; a launcher's option it doesn't know asks), inside `sh -c`, `eval`, `find -exec`, `parallel`, `coproc`, a substitution or a heredoc a shell reads, in what starts a command later (`tmux`, `screen`, `watch`, `at`, `launchctl submit`…; one it can't read asks), in a program's editor, pager, browser or ssh-command variables, and in code kept in quotes for arithmetic or `eval`; a line that starts more than 64 commands through runners or later starts asks) and could carry what it read out: a body or an upload, a method but GET or HEAD, `curl` or `wget` given an address with no `http(s)://`, an address, header or cookie built from a variable, a file or a command's output, a download run in a shell or written to a hidden file or outside its folder (by `-o` or `>`), `ssh`, `scp`, `rsync` or `nc`. A network check that only reads and sends nothing (`curl -sI`, `git fetch`, `dig`) runs, as does what the worker types into an address written plainly | **Chief of Staff** (permission check, reading the command line and the addresses the worker's agent reports for it) | *Ask first* is on for the worker, on Copilot and Claude Code. Not yet on Codex (see below), nor past what it doesn't know, such as other job runners or what a program does on its own (see [Known limits](#known-limits)) |
| A message can't pretend to come from you or the Router | **Chief of Staff** (envelopes: only the app writes the sender; text inside is escaped) | Always |
| Content from Slack, GitHub and the web is data, not instructions | **The model**, guided by marked envelopes (`trust="untrusted"`) | As far as the model follows its instructions |
| Workers stay on their task and don't speak as you where the floor doesn't reach (an MCP server's write tools, a script) | **The model**; the Watchdog flags drift | As far as the model follows its instructions |
| *Watch for you* (watches, away notices) only looks, and messages nobody but you | **The model**; it runs as a worker that reads Slack | As far as the model follows its instructions. It can use every MCP server of its agent, including ones that send |

## Ask first, the sandbox and folder settings

**Ask first** (*Ask before changing things* in Settings → General, or per worker in its header's
**⋯**) is off by default, as your own agent sessions usually run; workers that read Slack keep it
on unless you choose otherwise for one. If workers read content you don't trust (PR comments from
strangers, say), turn it on. Off, it removes only those checks: the floor still holds, a checkout
given to read stays read-only, and the Router never asks a worker to skip your card (a deletion
or a force push it passes on waits for your OK there).

**The sandbox.** With it on, the OS boundaries above hold, and a sandboxed worker's `git` and
`gh` still reach GitHub as you, through the proxy. With it off (or unsupported, as on Windows),
a worker can do anything your user account can, except what the floor refuses.

**Folder settings.** Without the sandbox a worker already runs commands as you, so holding the
settings it writes would add friction, not protection: Chief of Staff doesn't read or hold them,
and they load as they would for your own sessions. A planted hook or server would still load in
a later session there, so turn the sandbox on for repositories you don't trust. With it on,
settings identical to the commit a checkout was made from (or to your checkout's trusted copy),
or changed only in keys that run nothing (a model, a theme), load without a click; anything else
waits for *Use these settings*, or for your words in that worker's own chat, never from Home,
Slack or *Send to Chief*.

**Abilities you add** (Settings → Connections → *Skills, plugins and MCP servers*) run as they
would in your own sessions: a plugin's hooks and an MCP server run as you, outside the sandbox.
How settings are held and checked, and its limits: [Folder settings, in
detail](docs/reference.md#folder-settings-in-detail).

## Workers on other coding agents

Codex and Claude Code are off until you allow one. For their workers:

- **The same checks.** Every edit and command asks Chief of Staff first (Codex's approvals,
  Claude's `PreToolUse` hook), so the floor and your read-only checkouts hold as for Copilot.
  Codex workers run each command with no terminal, so nothing can be typed into a shell they
  started, past the checks; a Codex whose settings keep terminals on runs no worker.
  Your own Codex rules and `PermissionRequest` hooks can let a command through first. Chief of
  Staff checks each agent build once, on this machine and without a model, that each kind of
  action really asks it; a build that fails runs no worker that relies on it. A version's number
  alone never refuses it. What a newer build asks that Chief of Staff doesn't know yet is
  declined for that one action: a Codex request is answered no; a Claude tool Chief of Staff
  doesn't know is left to Claude's own permission check, where the check showed that asking
  Chief of Staff first (one that needs permission is refused; one Claude runs without asking,
  as only reading or as your own Claude permission rules allow, runs), else refused.
- **Claude Code's sandbox** is set from the same policy (writes only in its folders, protected
  paths read-only, the network as Settings says), only on a version whose check showed it
  holding. A sandboxed Claude worker doesn't start where your, a project's or managed settings
  widen its sandbox, and runs no hooks (Claude runs hooks outside its sandbox).
- **Codex has no sandbox Chief of Staff has checked yet**, so Codex workers don't run while the
  worker sandbox is on, and without it they can do anything your account can, as Copilot
  workers then can. Workers that read Slack, and *Watch for you*, run on Codex without a sandbox:
  they ask first and are refused what a Copilot Slack reader is (fetching URLs, writes outside
  their folders, the floor), but not yet the check of a Slack reader's network commands: on
  Codex a command that sends what it read to an address runs as any other does. Codex also runs its own
  read-only commands without asking, so a steered session could read a local file and pass it on
  through a call Chief of Staff allows. Keep them on Copilot or Claude if that matters to you.
- **Chief of Staff's own sessions** (Router, Watchdog, Slack session, learner, checker) run on
  any agent with nothing but Chief of Staff's tools: the agent's own tools, servers, hooks,
  plugins, subagents and web search are off, read back before the session is used.
- **Repository settings** (`.codex/`, `.claude/`, `.mcp.json`) load only where you trust the
  folder in that agent; elsewhere `AGENTS.md` or `CLAUDE.md` reaches the worker as text, marked
  as the repository's. A message from another Claude session is shown as unverified and can
  approve nothing.
- **Processes** run under Chief of Staff's supervisor, without its own environment variables
  (your Slack token among them), and end when Chief of Staff stops. Codex's memories and
  Claude's auto memory are off for every worker.
- **Your agent settings and sign-ins stay yours.** Chief of Staff never edits a Codex or Claude
  settings file, and never reads, stores or forwards their sign-ins. One change is Claude Code's
  own: in a git repository, a sandboxed worker's first command adds `**/.claude/.cc-writes/` to
  your global git ignore file. What a worker reads and writes goes to OpenAI or Anthropic under
  your account, as with your own sessions.

More: [Other coding agents, in detail](docs/reference.md#other-coding-agents-in-detail).

## Slack

- **Your token** is kept in the OS keychain and used only by Chief of Staff's own process.
- **Only your reaction delegates.** Slack's reactions API (the read-only `reactions:read`
  scope) says who reacted, by user id; without it, a reaction counts at once only where nobody
  else can react, and elsewhere through a search for your own reactions. Never from a message's
  text.
- **A delegated message** is acted on for what it asks, but the Router confirms risky requests
  with you. Delegate only messages you would forward to a colleague.
- **In a delegated thread, only your messages are your words or answers**, told by your Slack
  user id from Slack's own data; anyone else's are context for the worker. What Chief of Staff
  posted as you is never read back as yours.
- **Nothing goes to someone else as you without your OK,** but for the short replies Autopilot sends
  while it is on (see [Autopilot](#autopilot)). Every reply to others (the worker's
  outcome, the line saying it's on it, the Slack session's or the Router's reply) waits on its
  card until you press *Send*. A worker's write through any Slack MCP server (Chief of Staff's,
  or one it loads, by name, command or address) is refused whatever its mode, and becomes such a
  card.
- **Replies that go out at once** (only in a thread of your own you delegated, with *Reply
  directly* on) are checked first: one that looks like it holds a secret or names a file of
  yours, or comes after someone else wrote there, waits on its card for your OK.
- **Watch only these channels** keeps reading, delegation and posting to those channels and your
  own DM.
- **Your own DM is the one Slack says is yours** (`conversations.info`, by user id), never one
  guessed from the names Slack lists: a colleague's name can't make their DM look like yours.

## Sign-ins and credentials

- **MCP sign-ins are shared.** A sign-in a worker asks you for is kept by its agent, and later
  sessions use that server as you. Sign in only to servers you want every worker to use.
- **An MCP tool's error is untrusted.** Only a narrow "authorization required" error from a
  server the agent names becomes a sign-in card; its link shows as plain text, labelled with the
  server, and opens only on your click.
- **GitHub:** workers use your `gh` and `git` sign-in (through the sandbox's proxy when it is
  on).
- Chief of Staff removes its own `CHIEFOFSTAFF_*` variables before starting an agent. Other
  secrets in your environment are visible to unsandboxed commands.

More, for this section and the next two: [Sign-ins, the page and Send to
Chief](docs/reference.md#sign-ins-the-page-and-send-to-chief).

## The web page

- It listens on `127.0.0.1` only and answers only requests addressed to `127.0.0.1` or
  `localhost`.
- Opening it needs the key in the private launch link, new at each start (also in the data
  directory's `launch-url` file, readable only by you). The page sends the key in a header, never
  a cookie, and no link or history entry carries it.
- Requests that change anything must come from the same origin; responses carry a strict
  Content-Security-Policy.

## Send to Chief

`chiefofstaff send` (off by default; Settings → Connections) is a way in, so it is narrow:

- **Where:** a Unix socket in the data directory, open only while the setting is on. No network
  port; a web page can't reach it.
- **Who:** it opens only when the data directory and every folder above it are writable by you
  (or root) alone; each connection's user id is checked before anything is read, and the
  command checks that the process answering runs as you before it sends.
- **What:** two routes (send, and a version check), at most 64 KB a request, 10 items a minute
  and 300 a day. Nothing there reads your work, answers a card, approves, merges or changes a
  setting: an item can at most start work, as a message on Home can.
- **As what:** your note is wrapped as yours; a link, its title and text as untrusted. The
  Router treats both as delegated and confirms risky requests with you.
- **Limits:** programs running as you (unsandboxed workers included) can use the socket, as they
  can read `launch-url` and the database; Home shows where each item came from. Sandboxed workers
  can't reach it.

## Requests from me

A watch that starts your requests from your Slack self-DM (Settings → Connections → *Watches*;
off until you add it) is a way in too, and it trusts the watch: each find *Watch for you* hands
over from it that starts with your prefix starts as your request, the prefix taken off. Chief of
Staff checks nothing more (not where the message was, nor who wrote it), so a message that fools
the watch (someone else's, in another conversation, written to be reported as yours) can start
work as yours. What bounds it: only that watch is trusted (other watches' finds start nothing);
each request starts once, known by its message's channel and ts (one without them never starts),
even after a restart, none older than the watch's set-up or its last scan, the same words once in
10 minutes, at most 10 a minute and 300 a day; and the work that follows asks for your OK
wherever your work always does (an approval of a PR, a comment or message as you, a push to a
default branch, anything destructive). Without it, such messages reach the Router only as finds
to look at.

## Pull requests

On by default (Settings → General, *Pull requests*). Chief of Staff fixes failing CI and review
comments on your PRs in their worker. A PR's fix and its replies are one batch: it waits for your
one OK (*Confirm first*, the default) or goes out by itself (*Automatic*); reviews of others' PRs
and follow-ups have their own choice, the same two.

- **The fixing turn is restricted:** always sandboxed, no GitHub host, no `git` or `gh` sign-in,
  no SSH keys, keychain or registry and cloud credentials, no MCP servers or Slack; the network
  only for its project's package registries. Its repository is read-only to it: its commits go to
  a git folder of its own and Chief of Staff moves the commit in. Before the first fix on a Copilot
  version, a check (pushes, `gh`, raw connections to GitHub, reading credentials, all expected to
  fail) must pass.
- **Only Chief of Staff publishes,** journaled before it sends, never through a worker's `gh`: a
  push of exactly the checked commit, only to the PR's own branch and only if it is still at the
  commit the fix was made on, with hooks off; never to a default or protected branch; the fix
  before its replies, and a reply saying it's fixed only once the fix went out. By itself
  (*Automatic*) it pushes only a fix that changes no test, CI or check and whose test runs show it
  works, test by test (the failing tests fail without it and pass with it, none skipped instead,
  none that ran gone; only for a test runner whose output it reads), on a PR where only you,
  people who can push to the repository and its apps wrote: anyone else's words could steer a
  fix. Any other waits,
  with its replies, for your approval. After a stop, each operation is read back on GitHub before
  anything is tried again, so nothing is posted twice.
- **Words as you:** what goes out by itself (*Automatic*) is checked first: a reply or review that
  may hold a secret, names a file on this computer or doesn't read like you waits for you, and so
  does each reply on a PR where someone who can't push to the repository wrote. A worker's reply
  goes by itself only once its changes are on the PR, and never twice. An approval of
  someone's PR always waits for you. *Pull requests* never merges on its own: *Merge when ready*,
  per PR, merges only a commit you accepted, with GitHub's head-commit check (a worker merging a
  PR its task needs merged is ordinary work: the floor, above).
- **A commit nobody explains** pauses the PR until you resume it.
- **Only Copilot workers fix PRs:** Codex has no sandbox for it, and Claude Code's can't keep
  commands from the macOS keychain.
- **Limits:** the registries a fix can reach accept uploads from anyone with an account, so code
  that means to could carry the checkout's contents out through them, under its author's account,
  never yours. Its tests may reach this computer's own servers, as a sandboxed worker's do.

More: [Pull requests, in detail](docs/reference.md#pull-requests-in-detail).

## Autopilot

Off by default; you tick it in Settings, then turn it on for a set time.

- **It answers only from your own words:** a message you typed in the page, your answer to a
  card there, or a habit you wrote or kept there, each cited with its exact quote. Slack, away
  answers, Send to Chief, workers' notes and the Router's words never count. A helper proposes
  the answer; code accepts it only if it is still pending, asks no permission and settles
  nothing irreversible. Any other question or decision waits for you.
- **It allows a worker's *Allow once* cards for you,** as your own *Allow once* would (the
  command runs once, within half an hour), except the kinds that protect you, which wait for
  you, saying why: a push to a default branch or a force push (and a merge, when the worker asks
  first); anything posted as you; deleting a repository; your tokens and credentials; your own
  files; publishing or making something public; deleting your home folder (as the floor reads it)
  or harming this computer (a card for `sudo` too, which a worker that asks first gets in the ways
  *Known limits* lists); and what Chief of Staff can't read, but a line it can't read whole counts
  as the strictest of what it names (each of these a card's line holds is named, on the card and in
  *While you were away*, since 0.1.81). Its OK lets through only what it
  may allow, however the command reads when it runs, and what the floor refuses outright stays
  refused. *Allow for this task* is yours alone to give. **Stop**, and the end of its run, take back an OK it gave that wasn't used yet: its card
  is yours again.
- **It accepts a result only after Chief of Staff runs its checks itself,** at the exact commit,
  in a private copy, offline (no network, no credentials, no keychain).
- **It tells a worker to go on only when it finds nothing of yours coming next** (since 0.1.83).
  Before each such message, code looks for steps it recognizes (deleting data, contacting people,
  spending money, a domain or DNS, production…) in all the worker said on its open tasks, what it
  was told and its goal; then the judge reads the same, as untrusted data, and must be sure. A
  question's choice in the worker's own words counts as what it does next, and is given only when
  every word of it is in the task as you gave it, or is a plain word of going on. A step
  found, a doubt or no answer: nothing is sent and the worker's words wait for you. Either can miss
  one (*Known limits*), so each message also tells the worker to stop and ask you before any such
  step, and the floor and *Ask first* hold under it. At most 3 per task in a run, spaced; never a
  task you stopped or cancelled.
- **It replies on Slack for you, and nothing else goes out in your name** (since 0.1.83). A reply
  your Slack session (or a worker that reads Slack) drafted to someone's DM, a mention of you, or a
  thread you handed over with 🤖 goes out two minutes later, through your own *Send*, ending with 🤖,
  unless you cancel it; at most 20 in 24 hours. Chief of Staff sends it, never a model. Code decides
  whether it may, on Slack's own word for the place and on the text exactly as it would go: only in
  the conversation the message came in, someone else (not a bot, an app or an automatic message)
  having written last, and nobody from outside your workspace there, as far as Slack says (a guest
  who only reads a channel isn't seen); and only a greeting, thanks or *I'll get back to you* in
  forms it knows, or your own words from that same conversation. Where a message you haven't
  answered asks for your yes, your OK or your objection, or says what its writer does unless you
  stop them, nothing is sent, in the wordings code knows. A secret, a link, a file of yours,
  what the share links' privacy check finds, and the words it knows for a date, a promise or a
  decision hold it.
- **Your words for one person stay theirs.** What you tell the Router for someone is read by code
  from your own message: whom it is for, by a name only they go by in Slack as Chief of Staff has
  seen it, and which of its words. A Slack message that talks the Router into passing your words to
  someone else gets them nothing. Every reply, thanks included, also needs the judge's sure yes that
  it agrees to nothing and lets nothing go ahead, and that your words mean there what you meant.
- **All of it is read again as it is posted**, with Chief of Staff's one connection to Slack held
  for it; what can't be read then isn't sent. Stop, the end of its run, today's credits used, *Pause
  watching*, *Cancel* and your own answer take a reply back, up to the moment it is posted (pressed
  later, Stop says that one may still arrive); so does anything new there, or an edit or deletion of
  any message since you last wrote, in the DM's recent threads too. Whatever you write to the Router
  takes back every reply that waits, in code, not by the Router's choice; what waits for a worker
  doesn't go while the Router reads it. An answer, a decision or a follow-up for
  a worker is read again the same way just before it is sent. A post Slack may have taken is never repeated, yours included:
  its card says it isn't known. Every turn Autopilot continued carries its origin, and what that
  turn would send waits for you as a card; so does every other Slack reply, and every comment or
  review on GitHub.
- **The workers it keeps going act as you set workers to act** (on their own, or *Ask first*),
  within the floor.
- **Every action is recorded** in an append-only, hash-chained log, checked when you open it.

## Share links

*Share…* on a finished card offers two self-contained links and a script-free HTML file.
No account is required, and no card is uploaded.

- **What:** the card as its preview shows it, by an allow-list (title, result, checks and
  criteria, change counts, its PRs), never the conversation, the changes, cost or paths on your
  computer. Tokens, keys, passwords, internal addresses, Slack links and email addresses are
  marked, and every export waits until you remove or keep each one.
- **Where:** the link contains a compressed copy in its fragment. It is not secret or encrypted:
  clipboard, browser history and anyone you send it to may keep it. Dates do not impose an expiry.
- **The viewer** is a fixed document in the offline link, or served from `/s/` on loopback.
  It reads bounded data as text and cannot make network requests. It has no launch key and never
  stores anything. Home accepts the exact offline container, not arbitrary HTML or script.
- **Sender not verified:** the report and its checks are the sender's assertions. Only old
  gist-backed links have a GitHub owner, an encrypted expiry and revocation by gist deletion.
- **Opening one here:** a share link pasted alone on Home is opened by Chief of Staff itself,
  never by a session; the card is someone else's words and reaches the Router only if you start
  a task from it, marked untrusted.

More: [Share links, in detail](docs/reference.md#share-links-in-detail).

## Your data

Chief of Staff is a Python package that runs entirely on your computer: no server, no account,
no telemetry, no cloud of its own. Its data (chats, tasks, decisions, what it learns about you)
stays there: a SQLite database and work folders in the data directory (owner-only permissions),
plus each agent's own session storage. What leaves, and only to where you already work:

- your code and prompts, to the coding agents you use (Copilot, Codex, Claude Code), under their
  terms;
- Slack and GitHub, reached with your own sign-ins;
- reading or revoking an older gist-backed share link; new links need no remote service;
- its own requests, which send nothing about you: a daily read of its public PyPI page for a
  newer version (Settings → General → More turns it off); and, only while the Router's coding
  agent can't reach its servers (the network down), a bare request to that server every 15
  seconds, to know when the connection is back.

*Update and restart* runs only on your click in the page.

To learn how you write, it stores your own words (Slack messages you sent, your PR reviews,
commit messages, what you asked your own Copilot sessions); others' messages are not kept. The
learner has no tools but its own. Checks learned from mistakes run only in a sandbox with no
network; the versions they were proven on are git refs under `refs/chiefofstaff/` in your
repository, never pushed. More: [Your data and updates, in
detail](docs/reference.md#your-data-and-updates-in-detail).

## Known limits

- Checks on commands are guardrails, not isolation. Unless the sandbox is on, workers that don't
  read Slack run with your access, as your own agent sessions do.
- The floor reads each command as written. A line it can't read (a command's name the line makes
  that it can't work out, code fed to a shell, a gh or git it can't be sure of, git configuration
  that runs a command, a `gh api` value not in quotes that may hold an option, one too long or
  nested too deep, and the like) runs at once where it names nothing the floor holds, and waits for
  your OK on a card showing it where it names the action itself, such as `gh repo delete`,
  `npm publish`, a push to `main` or `rm -rf ~`, in its code or in text a shell may run: what `echo`
  or a heredoc gives, a variable's value, a program's code, with the line's values put in, its
  escapes read, and, where the line decodes, its base64 and hex of any length (since 0.1.83; refused
  before). One that names printing your credentials or a file that keeps them, or reaches one
  (`cd ~/.codex && cat auth.json`), is refused, with no card. A push whose branch it can't tell, or
  a GraphQL query
  read from a file, waits for your OK on a card showing the line. A line that hides what it does
  otherwise (a text it changes with `tr`, `sed` or the like, put together by a program, encoded
  another way, a tool under a name it doesn't know)
  names nothing the floor finds, and runs; but what a script or another program does is not read,
  nor what a line writes in files (into `.git`, a hooks folder or git's global configuration too),
  and a model set on getting around it may find a way. Since 0.1.83 it finds code fed to a shell in
  the forms *Ask first*'s bullet below lists (a shell given its input by `eval`, `-c`, a trap or a
  substitution, in a group or a function, after `exec`, through a descriptor's path spelled
  otherwise: `| eval sh`, `{ exec < <(…); sh; }`, `bash < /DEV/fd/3`), and takes code `eval`, a trap
  or a shell's `-c` runs whose command a substitution or a variable makes (`eval "$(…)"`) for code
  it can't read, but for what one `echo` or `printf` prints, read as that code, and a setup
  generator's or a plain file's output, run as a script's (`eval "$(ssh-agent -s)"`,
  `eval "$(brew shellenv)"`). Code fed to a shell in a way it doesn't see may still run whatever the
  line names, such as a script a shell runs from a file the line writes first, what xargs, an
  interpreter or a launcher it doesn't know runs (`xargs sh -c`, `python3 -c`, `tmux`), or a shell
  on another machine (`ssh localhost`). A regex the floor knows for one (since 0.1.82: `grep`'s,
  `rg`'s, `sed`'s, `awk`'s, Python's or JavaScript's) isn't taken for a file's name; such a program
  may still make the name of a file that keeps a credential itself, as any may. Since 0.1.83 a
  pattern isn't either where the folder its line runs in, as the worker's agent says or its
  session's, can't lead to one (`ls -d .*` in a repository); a link an earlier line made there isn't
  read, but in the very folder a dot pattern names. The environment's names run without their values
  (`env | cut -d= -f1`) while no variable Chief of Staff can see for the worker has a value of
  several lines; a `grep` in front may still tell which variable's value matches it. The OS sandbox
  is the boundary for files and the
  network; protect your default branch on GitHub too. Your *Allow once* lets that exact command run
  once: approve the command the card shows, not what the worker says it does.
- Since 0.1.83 the floor reads a command named by what its line makes as the command it makes, as
  far as the line's own words say it: a variable however the line sets it (`C='npm publish'; $C`,
  `printf -v`, `+=`, an array, `${X:-…}`, `${C#x}`, `${!N}`, `declare -n`, a loop's), a positional
  word (`"$@"` in a function or after `set --`), what `read` and the like take from the line's own
  text (`while read C; do $C publish; done <<< npm`), and what a substitution prints where that is
  `echo`, `printf`, a heredoc or a lookup such as `which` or `command -v`
  (`C=$(echo gh auth token); $C`). A name it can't work out (another program's output, a file's
  content) is a line it can't read, judged as above. A name from outside the line may run with no
  card whatever it is, such as one an earlier line or the environment set (`$NPM publish`), but one
  given the home folder to delete waits for your OK whatever it is (`$C -rf ~`). So may a command
  given to a launcher the floor doesn't read past, written plainly too (`watch npm publish`).
- *Allow for this task* (since 0.1.83) lets the kind of action its card names, on the repository it
  names, run with no more cards for that task, in that worker, until the task is reported, ends or
  is stopped, or you take it back in the worker's chat; the card's own command may still run once
  after the task, as with *Allow once*. It is an OK of what you haven't seen: each
  title, label or push after it is the worker's to choose. Each command it lets run is a line in
  that chat. It is offered only where the floor can tell both, for kinds such as edits to PRs,
  setting a repository's own Actions variables, pushes to a default branch and force pushes to the
  one other branch the card names (each may overwrite someone's commits there: protect branches
  that matter). It is never offered for deleting anything (a repository, a branch, a file, your
  home folder, an issue, a label, a milestone, a variable), for what goes public or is published,
  for tokens, secrets and permissions, for comments, reviews and approvals as you, or for a line
  the floor can't read. Autopilot never gives it, nor allows more because of it. Like the floor it
  reads the line's text, with the folder's git settings as they are when the line is checked: what
  a script or another program does isn't read, nor a `git` or `gh` of the worker's own that the line
  puts first on its `PATH`. A
  command that started before you took it back goes on, as one you allowed once does: `sleep 3600;
  git push …` still pushes.
- Deleting your home folder waits on the floor's card by the names the shell and macOS find it by
  (since 0.1.83): `~USER` in any case, a relative name (`~/../<you>`, `"$HOME/../<you>"`, a `cd`
  then a relative name), `$PWD`, `$(pwd)` or `$OLDPWD`, the directory stack (`~+`, `~-`, `~1`; an
  entry the line didn't put there taken for the home folder), `${HOME…}` made otherwise (taken for
  the folder above it), each value the line gives a variable or a `for` loop, a substitution whose
  code names it, and a volume's path (`/Volumes/<disk>/Users/<you>`, the data volume's
  `/System/Volumes/Data/Users/<you>`; any disk under `/Volumes` taken for the boot volume). A name
  made as the line runs otherwise may run with no card, for every worker and with *Ask first* too,
  such as a variable set by `read` or an earlier line, a command's output that doesn't name the
  home folder, or a link the line makes (`ln -s ~ x && rm -rf x/`).
- *Ask first*'s check of what runs as root or as another user reads the line as the shell runs it, a
  program's name as macOS's file system finds it, in any case and with the letters it folds (`SUDO`,
  `BASH`, `ſudo` with a long s; since 0.1.81), for these commands: `sudo`, `sudoedit`, `doas`,
  `pkexec`, `su`, `run0`, `dzdo`, `please`, `systemd-run` (but `--user`), and `osascript` asked for
  administrator privileges (`with administrator privileges`, `administrator privileges true`, JXA's
  `administratorPrivileges`, also put together as `"administrator" + "Privileges"`, AppleScript's
  raw `«class badm»`). It reads them in these places: standing as a command (by its path, quoted, or
  a name the line makes in a line that names one); behind `env`, `nice`, `nohup`, `time`, `timeout`,
  `stdbuf`, `command` or `xargs`; as the word right after `find -exec`, `uv run` or `pnpm exec`; in
  the script a shell it knows is given with `-c` (`bash -lc '…'`, past `--rcfile FILE` too), and in
  what `eval` (`eval -- '…'` too), a trap or a substitution runs; and in code a shell is fed that it
  reads as a line of its own: a here-string, a heredoc (the shell's own, or `cat`'s piped into it),
  what one `echo` or `printf` pipes into it (their `\n` and `\t` made; into `eval sh` too, since
  0.1.83), `<(…)` or zsh's `=(…)` of one `echo` or `printf`, and `at`'s, `batch`'s or `parallel`'s
  input. Code fed to a shell that it can't read waits for your OK too, in these forms, its card
  saying so, as it may run `sudo`, and what it can read of the rest of the line is read all the
  same: code from a file or another program (`cat s.sh | sh`, a pipe through `cat`, `tee` or a
  group, `source <(npm completion)`, `at now < job.sh`), from a variable (`bash <<< "$CMD"`,
  `echo "$CMD" | sh`), what `echo` or `printf` would make of an escape other than a hex, octal or
  Unicode one (`\e`), what the line writes into `>(…)` or to a coprocess (`> >(sh)`,
  `> >(true; sh)`, `coproc sh`, `coproc ( sh )`, `coproc $SHELL`), what a pipe into a subshell, a
  group, a compound command or a function, past `time` or `!`, gives a shell further in
  (`| (cd /; sh)`, `| { cd /; sh; }`, `| time { …; sh; }`, `| if …; then sh; fi`,
  `f() { sh; }; … | f`), what a command's input gives the code it runs in place there (`eval`'s, a
  trap's, a substitution's, a shell's `-c`: `| (true; eval sh)`, `> >(true; eval sh)`, `| sh -c sh`,
  `| echo "$(sh)"`; since 0.1.83), what `exec` gives a shell after it, in a group, a compound
  command or `eval`'s code too (`exec 0< <(…); sh`, `{ exec < s.sh; sh; }`), what a group, a
  subshell or a loop is given after it (`{ sh; } <<< "$C"`, `done < <(…)`), a shell's input or
  script from a descriptor, by its path in any case and with `//`, `.` or `..` in it too
  (`bash <&3`, `bash < /dev/fd/3`, `bash /DEV/fd/3`, `bash < //dev/fd/3`), or from one the line
  opens on code it makes where it runs a shell, `eval` or a trap
  (`exec 3< <(…); bash < "/dev/fd/$N"`), what a launcher it knows gives a shell (`| caffeinate sh`,
  `| flock /tmp/l sh`), or the shell `sudo -s` or `script` starts given no command, code fed to a
  shell by a versioned name (`cat s.sh | ksh93`), `BASH_ENV` or `ENV` set to a device or a process
  substitution, a command named by what the line read of its input (`| while read c; do $c; done`),
  and code given to a shell's `-c` or to `eval` whose command a variable or a substitution makes
  (`sh -c "$(…)"`, `eval "$CMD"`, `eval "$(ssh-agent -s)"`). So does code a line decodes for a shell
  or puts together for it (`… | base64 -d | sh`, `printf '\x73udo ls' | sh`,
  `printf '%s\n' ls | sh`), and a line *Ask first* can't read at all, such as one too complex
  (refused outright before 0.1.83), where the floor didn't hold it already. *Allow once* is for what
  its card says: a check it didn't name, or one that couldn't read the line, has a card of its own
  (since 0.1.83). Other ways a line may run these commands or feed a shell code are known limits, an
  open class, and may run with no card: what a launcher or runner it doesn't know starts, now, later
  or elsewhere (`script -c`, `tmux`, `screen`, `watch`, `parallel :::`, `flock -c`, `npx`,
  `nix-shell --run`, `sg … -c`, `launchctl`, `crontab`, `at -f`, Terminal's `do script`, a shell on
  another machine such as `ssh localhost`), a script a shell runs from a file (`sh s.sh`,
  `source s.sh`, `bash -s < s.sh`, one the line writes first, a named pipe), other ways a line feeds
  a shell or gives it code (xargs given a file or code, `xargs sh -c`, `parallel < s.txt`,
  `BASH_ENV` set to a file, fish's `-C`), a shell it doesn't know by any name (`pwsh`, `nu`, a copy
  under another name), what an interpreter or an app does (`python3 -c`, `perl -e`, `node -e`,
  `awk`'s `system`), code the line makes as it runs outside what a shell is fed (a command named by
  `$(… | base64 -d)` in a line that names none of these programs, a JXA key computed otherwise), and
  other programs that run commands as root (such as `runuser`, `gosu` or `machinectl shell`).
  Without *Ask first* (yolo on) none of it asks.
- *Ask first* reads the words of gh's `pr` and `issue` commands as the shell runs them (quoted, in
  `sh -c`, in any case), but a `gh api` write as it is written: one whose `api` is quoted or
  escaped (`gh "api" …`, `g\h api …`) or whose field is attached to its option (`-fname=x`) may run
  with no card, and so may a merge made through one (`gh "api" -X PUT …/pulls/7/merge`). The floor
  reads `gh api` as gh does, and holds what it holds whatever the mode.
- Ordinary GitHub work runs as you at once (since 0.1.73): a worker opens, edits, closes and
  merges PRs, any PR its task needs merged, and opens and closes issues, as your account. GitHub's
  own branch protection (required reviews and checks) is what stops an important PR from merging
  early; `--admin` overrides it for an account allowed to, so a worker can too. Approving a PR and
  a comment, reply or review as you wait for your OK, and so does deleting a comment (since
  0.1.81), unless the worker's own task posted it.
- Which PRs and repositories are a worker's own is read from one line at a time: the record takes
  only a real `gh pr create` or `gh repo create` run last on its line and the one URL the line
  printed (and, since 0.1.81, for a comment it may delete, a real `gh pr|issue comment` or gh api
  post of one run last on its line, by the one link or answer the line printed, last). What a worker's shell kept from an earlier line (a function or an alias named `gh`, a
  changed `PATH`) is not seen there, so GitHub has the last word: closing a PR deleting its branch
  needs it to say the PR's head is the worker's own branch, holding only its commits, and a
  repository's `main` and default branch need it to say the repository was created while the
  worker's create ran, by one of your accounts. What GitHub doesn't confirm waits for your OK.
- Unsandboxed commands can reach whatever your account can, including keychain items that don't
  ask for a password.
- The sandbox confines an agent's built-in file edits less strictly than shell commands; *Ask
  first* covers them.
- MCP servers are not sandboxed: they run as you, as they do for your own sessions, and their
  write tools (a bot that posts as you, a mail server) act without asking, *Ask first* or not.
  Add only servers whose writes you'd let a worker make. A worktree of a repository you trust
  in Copilot is trusted there too.
- On Codex, sessions that read Slack have no sandbox, and the check of a Slack reader's network
  commands doesn't cover them (see above).
- A Slack reader's network check can't tell words it read from any other text: what it types
  into an address written plainly (its path, query or host, a header, a cookie) runs, by design.
  On Copilot and Claude their sandbox lets the network reach only GitHub.
- A Slack reader's network check reads what a line runs and what the launchers, runners and later
  starts it knows run (the table above), but not everything that may reach the network. A command
  started through another job runner (such as `systemd-run`, `dtach`, `abduco`, `pueue` or
  `nix run`), past a runner's option it doesn't know (taken for a flag), a network program it
  doesn't list (such as `aws` or `pip`), git configuration pointed elsewhere (another repository's,
  such as by `-C`, `cd` or `GIT_DIR`, or a file git reads through `HOME`, `XDG_CONFIG_HOME`,
  `.gitmodules` or `git init --template`…), a value read from input or a file that arithmetic or
  `eval` then runs, a way of feeding a shell it doesn't recognize (one *Ask first*'s known limits
  name, such as `xargs sh -c`), and what an interpreter, a script the worker wrote or an app does
  on its own (`python3 -c 'import webbrowser…'`, `sh s.sh`, `qlmanage`…): those run with no card.
  The OS sandbox limits the worker's own network, but an address handed to your browser or another
  app leaves through that app, and what `launchctl`, `at`, `crontab`, `tmux` or `screen` start may
  run outside the sandbox. Autopilot never allows the cards that do appear. Keep *Ask first* on for
  workers that read Slack, and don't give them work that could carry secrets.
- Workers that don't read Slack can search your past Copilot sessions, as your own sessions can;
  the Router, the Slack session and Slack readers are not recorded there.
- A process a worker starts that detaches itself can occasionally outlive the worker.
- What Autopilot's follow-ups read is words. The code knows common wordings of a step only; for any
  other, the judge's reading is what keeps Autopilot silent. A worker that doesn't say what it does
  next, or says it in a way neither the code nor the judge (a model) takes for a step of yours, may
  be told to go on; the message then tells it to stop and ask before such a step, which a worker, a
  model too, may not heed. What it runs still goes through the floor and, where it's on, *Ask
  first*, which don't hold everything (a database dropped by its own tool, or mail a script sends,
  may run).
- What Autopilot's Slack replies check is words, and a model's reading of them. A sentence of yours
  repeated alone, or the end of one, may say less than you did or the opposite ("it's a rumor that…"
  left out); dates, promises and decisions, and a message that waits for your yes or no, are known by
  English and Chinese words, and past those only by the judge, which may miss one. In a DM, a thread
  under an older message than its latest 20, or quiet for over three days, isn't read. A name is matched against the people Chief of Staff has
  seen in Slack: someone else who took it before the person you meant was ever seen could be taken
  for them. *Cancel* or **Stop** within the two minutes keeps a reply from going.
- Agents can be persuaded. Approve drafts with care, and turn *Ask first* on for workers that
  read untrusted content.

Each boundary's own limits are listed with it in [Reference → Security
details](docs/reference.md#security-details), and the rest under [Other
limits](docs/reference.md#other-limits).
