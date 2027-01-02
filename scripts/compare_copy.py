"""Reviewed copy for the comparison pages.

House rules, so these pages stay worth trusting:
- Say on the page that Chief's maintainer wrote it, and when the facts were checked.
- State only what a project says on its own site, docs or repository, and link to it.
- Never say a tool lacks something because its docs don't mention it.
- Say when the other tool is the better choice.
"""

# Reviewed HTML copy retains natural punctuation and readable paragraph lines.
# S608 takes prose with the words “update” and “from” for a database query.
# ruff: noqa: E501, S608

# ISO date for metadata and the sitemap; readers see the same date on the page.
CHECKED = "2027-01-02"

DISCLOSURE = """<p class="checked">We make Chief of Staff, so read this as a vendor's page. Facts about other tools come from
their own sites and repositories, checked on 2 January 2027. Something out of date?
<a href="https://github.com/evanl666/chiefofstaff/issues/new">Tell us</a>.</p>"""

COMPARE = f"""
<p class="eyebrow">COMPARE</p><h1>Tools for running coding agents in parallel, compared</h1>
<p class="lead">They all let several agents work at once, usually in separate git worktrees. They differ in where they
run, which agents they take, and how much of the following-up they do for you.</p>
{DISCLOSURE}
<h2 id="table">At a glance</h2>
<div class="table-wrap wide" tabindex="0" role="region" aria-label="Tools compared"><table><thead><tr><th>Tool</th><th>What it is</th><th>Runs on</th><th>Agents</th><th>Licence</th></tr></thead><tbody>
<tr><td><strong><a href="@/">Chief of Staff</a></strong></td><td>Local app in your browser. One message in, decisions and results out.</td><td>macOS, Linux. Windows is experimental, Copilot only.</td><td>Claude Code, Codex, Copilot CLI</td><td>MIT</td></tr>
<tr><td><strong><a href="https://www.conductor.build/">Conductor</a></strong></td><td>Mac app with a workspace, diff and review for each task. Also has cloud workspaces and an iOS app.</td><td>macOS</td><td>Claude Code, Codex, Cursor, OpenCode and others</td><td>See its site</td></tr>
<tr><td><strong><a href="https://github.com/BloopAI/vibe-kanban">Vibe Kanban</a></strong></td><td>Agent workspaces with diffs and a preview browser. Being wound down. Its kanban board now needs a server you host.</td><td>Anywhere <code>npx</code> runs it</td><td>10+, including Claude Code, Codex and Copilot</td><td>Apache-2.0</td></tr>
<tr><td><strong><a href="https://github.com/smtg-ai/claude-squad">Claude Squad</a></strong></td><td>Terminal app that manages agents in tmux</td><td>Terminal with tmux</td><td>Claude Code, Codex, Gemini, Aider and other local agents</td><td>AGPL-3.0</td></tr>
<tr><td><strong><a href="https://github.com/manaflow-ai/cmux">cmux</a></strong></td><td>Native terminal with notifications and an in-app browser</td><td>macOS</td><td>Any CLI agent</td><td>GPL-3.0 or later for the app</td></tr>
<tr><td><strong><a href="https://emdash.com/classic">Emdash Classic</a></strong></td><td>Desktop app, one worktree per task, works over SSH. New development has moved to the cloud-based Emdash 2.0.</td><td>macOS, Windows, Linux</td><td>25+</td><td>Apache-2.0</td></tr>
<tr><td><strong><a href="https://code.claude.com/docs/en/agents">Claude Code itself</a></strong></td><td>Subagents, worktrees, agent view and agent teams</td><td>Wherever Claude Code runs</td><td>Claude</td><td>Included with Claude Code</td></tr>
</tbody></table></div>
<h2 id="pick">Which one fits you</h2>
<ul><li><strong>You only use Claude and like the terminal:</strong> start with Claude Code's own features. <a href="@/guides/run-multiple-claude-code-agents/">Here is how</a>.</li>
<li><strong>You want a polished Mac app:</strong> Conductor, or cmux if what you want is a better terminal.</li>
<li><strong>You work on Windows, or want the widest choice of agents:</strong> Emdash Classic.</li>
<li><strong>You live in tmux:</strong> Claude Squad.</li>
<li><strong>Your tasks depend on each other, and you'd rather answer questions than watch agents:</strong> Chief of Staff.</li></ul>
<h2 id="chief">What Chief does differently</h2>
<p>You start from the work, not from an agent or a workspace. One message becomes a plan. Independent parts start together,
the rest wait for the results they need, and agents tell each other what changed. You see three kinds of things: a question,
a draft to approve, or a result with the commands that ran and their exit codes.</p>
<p>What it doesn't have: a phone app, a cloud version, or team accounts. It is version 0.1, made for one person.</p>
<figure>{{team_shot}}<figcaption>The real app with a scripted demo.</figcaption></figure>
<pre><code>npx chiefofstaff --demo</code></pre>
<p>The demo is scripted and needs no sign-in. <a href="@/install/">Install Chief →</a></p>
<h2>One at a time</h2>
<div class="guide-list">
<a href="@/compare/conductor-alternative/"><h2>Conductor alternative</h2><p>For Linux, for Copilot CLI, or if the Meta news worried you.</p></a>
<a href="@/compare/vibe-kanban-alternative/"><h2>Vibe Kanban alternative</h2><p>What still works now that it is being wound down, and where to go next.</p></a>
<a href="@/compare/claude-squad-alternative/"><h2>Claude Squad alternative</h2><p>When tmux panes stop being enough.</p></a>
</div>
"""

CONDUCTOR = f"""
<p class="eyebrow">COMPARE</p><h1>A Conductor alternative for Linux and macOS</h1>
<p class="lead">Conductor is a Mac app. If you are on Linux, use Copilot CLI, or would rather hand over the whole list in one
message, Chief of Staff is one option. On a Mac with Claude Code or Codex, Conductor may well suit you better.</p>
{DISCLOSURE}
<h2 id="news">Is Conductor shutting down?</h2>
<p>No. Conductor joined Meta on 4 November 2026 and planned to wind down. On 13 November it
<a href="https://www.conductor.build/changelog/0.94.2-conductor-is-back">reversed that</a>: “Conductor isn't shutting down.”
It has shipped new versions since. Articles written in between still say it is closing.</p>
<h2 id="table">Side by side</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Conductor and Chief of Staff compared"><table><thead><tr><th></th><th>Conductor</th><th>Chief of Staff</th></tr></thead><tbody>
<tr><td>Runs on</td><td>macOS. Its docs say “not available for Windows or Linux yet”.</td><td>macOS and Linux. Windows is experimental, Copilot only.</td></tr>
<tr><td>Form</td><td>Mac app, with an iOS app and a cloud option</td><td>Local app in your browser. No phone app, no cloud.</td></tr>
<tr><td>Agents</td><td>Claude Code, Codex, Cursor, OpenCode, Muse Code, Antigravity</td><td>Claude Code, Codex, GitHub Copilot CLI</td></tr>
<tr><td>Separate work</td><td>A workspace and branch for each task</td><td>A git worktree and branch for each task</td></tr>
<tr><td>Handing out work</td><td>You open workspaces, or a “Conductor” chat runs other agents for you (since 0.107)</td><td>You write one message. Chief plans it and starts the agents.</td></tr>
<tr><td>What you look at</td><td>Each workspace's chat, files, terminal and diff</td><td>Questions, drafts and results. Each result shows its commands, exit codes and diff.</td></tr>
<tr><td>Needs</td><td>GitHub and one agent</td><td>git and one agent. GitHub for pull requests.</td></tr>
<tr><td>Slack</td><td>Agents in its cloud workspaces can search, read and post</td><td>Your 🤖 reaction to a message starts the work, on your computer</td></tr>
<tr><td>Usage data</td><td>Its privacy notice lists app analytics: how and when you use it, and crash logs</td><td>No telemetry</td></tr>
<tr><td>Price</td><td>Free, says its FAQ, with a plan to charge for collaboration features at some point</td><td>Free and MIT, <a href="https://github.com/evanl666/chiefofstaff">on GitHub</a></td></tr>
</tbody></table></div>
<h2 id="conductor-better">Choose Conductor if</h2>
<ul><li>You are on a Mac and want a native app.</li><li>You use Cursor, OpenCode or another agent Chief doesn't run.</li>
<li>You want to follow along from an iPhone, or run agents in the cloud.</li>
<li>You like a terminal and an editor view next to each task.</li></ul>
<h2 id="chief-better">Choose Chief if</h2>
<ul><li>You are on Linux.</li><li>You use GitHub Copilot CLI, alone or with Claude Code and Codex.</li>
<li>You want MIT-licensed source and no telemetry.</li>
<li>You want results marked as verified or only claimed, based on the commands Chief saw run.</li>
<li>You want to hand over a Slack message with one reaction.</li></ul>
<h2 id="linux">On Linux or Windows today</h2>
<p>On Linux, Chief runs with any of its three agents. On Windows its support is experimental and Copilot only, so look at
<a href="https://emdash.com/classic">Emdash Classic</a> first: it runs on Windows, Linux and macOS. The
<a href="@/compare/">full comparison</a> has more.</p>
<h2 id="switch">Try it next to Conductor</h2>
<p>Nothing to migrate. Chief uses the Claude Code or Codex sign-in you already have, and works in its own worktrees, so your
checkouts and Conductor's workspaces stay as they are.</p>
<pre><code># scripted demo, no sign-in
npx chiefofstaff --demo

# real work
npx chiefofstaff</code></pre>
<p><a class="button" href="@/install/">Install Chief →</a></p>
<h2>Sources</h2><ul><li><a href="https://www.conductor.build/docs">Conductor docs</a> and <a href="https://www.conductor.build/docs/installation">installation</a></li>
<li><a href="https://www.conductor.build/changelog">Conductor changelog</a>, <a href="https://www.conductor.build/docs/faq">FAQ</a>,
<a href="https://www.conductor.build/privacy">privacy notice</a> and <a href="https://www.conductor.build/slack">Slack page</a></li></ul>
"""

VIBE_KANBAN = f"""
<p class="eyebrow">COMPARE</p><h1>Vibe Kanban is being wound down. Here are your options.</h1>
<p class="lead">Its local workspaces still work, as long as you update. The kanban board doesn't, unless you host the server yourself.
If you want a tool that is still being developed, Chief of Staff also starts with one <code>npx</code> command and runs Claude Code, Codex and Copilot CLI.</p>
{DISCLOSURE}
<h2 id="status">What still works</h2>
<ul><li>Its README says “Vibe Kanban is sunsetting”. The hosted cloud has shut down, and version 0.1.47 no longer connects to it.</li>
<li><strong>Works:</strong> local workspaces, agents, diffs, terminals and the preview browser.</li>
<li><strong>Needs your own server now:</strong> the kanban board, projects, issues, organizations and remote access.
Its <a href="https://github.com/BloopAI/vibe-kanban/blob/main/docs/self-hosting/overview.mdx">self-hosting guide</a> says how.</li></ul>
<p><strong>Staying? Update now.</strong> Version 0.1.48 fixes three critical security issues:</p>
<pre><code>npx vibe-kanban@latest</code></pre>
<h2 id="table">Side by side</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Vibe Kanban and Chief of Staff compared"><table><thead><tr><th></th><th>Vibe Kanban</th><th>Chief of Staff</th></tr></thead><tbody>
<tr><td>Status</td><td>Sunsetting, with fixes as recent as December 2026</td><td>In active development, early (0.1)</td></tr>
<tr><td>Start it</td><td><code>npx vibe-kanban</code></td><td><code>npx chiefofstaff</code></td></tr>
<tr><td>You work with</td><td>A workspace per task. The board needs a server you host.</td><td>One message. Chief makes the plan and starts an agent on each part.</td></tr>
<tr><td>Agents</td><td>10+, including Claude Code, Codex, Copilot, Gemini CLI</td><td>Claude Code, Codex, Copilot CLI</td></tr>
<tr><td>Review</td><td>Diffs with inline comments, and a preview browser</td><td>Diffs with line comments, plus the commands that ran and their exit codes</td></tr>
<tr><td>Licence</td><td>Apache-2.0</td><td>MIT</td></tr>
</tbody></table></div>
<h2 id="stay">Stay with Vibe Kanban if</h2>
<ul><li>Local workspaces are all you need, or you are happy to host the server for the board.</li><li>You use an agent Chief doesn't run, such as Gemini CLI.</li>
<li>You rely on its built-in preview browser.</li></ul>
<h2 id="chief-better">Move to Chief if</h2>
<ul><li>You want a tool that is still being developed.</li><li>You'd rather describe the work once than set up each workspace.</li>
<li>Your tasks build on each other, and you want the results passed along.</li></ul>
<h2 id="move">How to move</h2>
<ol><li>Merge or push the branches you care about from Vibe Kanban.</li>
<li>Run <code>npx chiefofstaff</code> and choose the folder that holds your repositories.</li>
<li>Paste your open cards in one message, for example: “Fix the login redirect. Add CSV export. When export works, document it.”</li></ol>
<p>There is no importer: issues and chat history stay in Vibe Kanban. Chief has no kanban board either. The
<a href="@/compare/">full comparison</a> lists the other tools.</p>
<p><a class="button" href="@/install/">Install Chief →</a></p>
<h2>Sources</h2><ul><li><a href="https://github.com/BloopAI/vibe-kanban">Vibe Kanban on GitHub</a> and its <a href="https://github.com/BloopAI/vibe-kanban/releases">release notes</a></li></ul>
"""

CLAUDE_SQUAD = f"""
<p class="eyebrow">COMPARE</p><h1>A Claude Squad alternative that runs in your browser</h1>
<p class="lead">Claude Squad is a good fit if you live in the terminal and like to steer each agent yourself. Chief of Staff is for
when you'd rather describe the work once, and be asked only when something needs you.</p>
{DISCLOSURE}
<h2 id="table">Side by side</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Claude Squad and Chief of Staff compared"><table><thead><tr><th></th><th>Claude Squad</th><th>Chief of Staff</th></tr></thead><tbody>
<tr><td>Form</td><td>Terminal app, <code>cs</code></td><td>Local app in your browser</td></tr>
<tr><td>Needs</td><td>tmux and the GitHub CLI</td><td>git and one agent. The GitHub CLI for pull requests.</td></tr>
<tr><td>Agents</td><td>Claude Code, Codex, Gemini, Aider and other local agents</td><td>Claude Code, Codex, GitHub Copilot CLI</td></tr>
<tr><td>Separate work</td><td>A git workspace for each task</td><td>A git worktree for each task</td></tr>
<tr><td>Handing out work</td><td>You start a session for each task</td><td>One message. Chief plans it and starts the agents.</td></tr>
<tr><td>Results</td><td>Look at the session and its diff</td><td>A result card with the commands that ran, their exit codes and the diff</td></tr>
<tr><td>Licence</td><td>AGPL-3.0</td><td>MIT</td></tr>
</tbody></table></div>
<h2 id="squad-better">Choose Claude Squad if</h2>
<ul><li>You work over SSH in tmux and don't want a browser.</li><li>You use Gemini or Aider.</li>
<li>You want something small that stays out of the way.</li></ul>
<h2 id="chief-better">Choose Chief if</h2>
<ul><li>Some tasks have to wait for others, and you are tired of carrying context between panes.</li>
<li>You use GitHub Copilot CLI.</li><li>You want CI failures and review comments to go back to the agent that made the change.</li>
<li>You want to check what ran without scrolling through a session.</li></ul>
<p>You can keep both. Chief can also continue a Claude Code, Codex or Copilot session you started in a terminal, once you have closed it there.</p>
<pre><code># scripted demo, no sign-in
npx chiefofstaff --demo</code></pre>
<p><a class="button" href="@/install/">Install Chief →</a></p>
<p>Other tools are in the <a href="@/compare/">full comparison</a>. Only using Claude? See
<a href="@/guides/run-multiple-claude-code-agents/">the ways built into Claude Code</a>.</p>
<h2>Sources</h2><ul><li><a href="https://github.com/smtg-ai/claude-squad">Claude Squad on GitHub</a></li></ul>
"""

# Keyword arguments of marketing_site.Page. {team_shot} is filled in there, where images live.
PAGES = (
    {
        "path": "compare/",
        "title": "Tools to run coding agents in parallel, compared (2027)",
        "description": "Conductor, Vibe Kanban, Claude Squad, cmux, Emdash, Claude Code and Chief of Staff: where each runs, which agents it takes, its licence and who it suits.",
        "body": COMPARE,
        "name": "Compare",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "compare/conductor-alternative/",
        "title": "Conductor alternative for Linux and macOS: Chief of Staff",
        "description": "Conductor runs on macOS only. How Chief of Staff compares: open source, Linux, Copilot CLI. Also whether Conductor is shutting down, and when to choose it.",
        "body": CONDUCTOR,
        "name": "Conductor alternative",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "compare/vibe-kanban-alternative/",
        "title": "Vibe Kanban alternative: what to use as it winds down",
        "description": "What still works in Vibe Kanban, the security update to install if you stay, and how Chief of Staff compares for Claude Code, Codex and Copilot CLI.",
        "body": VIBE_KANBAN,
        "name": "Vibe Kanban alternative",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "compare/claude-squad-alternative/",
        "title": "Claude Squad alternative in your browser: Chief of Staff",
        "description": "Claude Squad runs agents in tmux. Chief of Staff plans the work from one message and shows questions and results in a browser. An honest side by side.",
        "body": CLAUDE_SQUAD,
        "name": "Claude Squad alternative",
        "published": CHECKED,
        "updated": CHECKED,
    },
)
