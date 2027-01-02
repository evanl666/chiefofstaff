"""Reviewed copy for the guides that answer a question people search for, in English and Chinese.

Every command and every claim about another tool was checked on its own documentation or by
running it on the date in CHECKED. Check them again before changing that date.
"""

# Reviewed bilingual HTML copy retains natural punctuation and readable paragraph lines.
# ruff: noqa: E501, RUF001

# ISO date for metadata and the sitemap; readers see the same date on the page.
CHECKED = "2027-01-02"

MULTIPLE_CLAUDE = """
<p class="eyebrow">PARALLEL CLAUDE CODE</p><h1>How to run multiple Claude Code agents in parallel</h1>
<p class="lead">For parts of one job, ask Claude for subagents. For separate tasks, run
<code>claude --worktree name</code> once per task, each in its own terminal. Add a tool on top when tasks
depend on each other, or when you want other agents in the mix.</p>
<p class="checked">Commands and features checked against Claude Code's documentation on 2 January 2027.</p>
<h2 id="ways">Five ways that come with Claude Code</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Ways to run Claude Code in parallel"><table><thead><tr><th>Way</th><th>How to start</th><th>Good for</th><th>Know first</th></tr></thead><tbody>
<tr><td>Subagents</td><td>Ask: “use subagents to…”</td><td>Research, reviews and other parts of one job</td><td>Each reports back to one conversation</td></tr>
<tr><td>Sessions in worktrees</td><td><code>claude --worktree fix-login</code></td><td>Separate tasks that change code</td><td>You watch each terminal and merge each branch</td></tr>
<tr><td>Agent view</td><td><code>claude agents</code></td><td>Seeing many background sessions on one screen</td><td>A research preview</td></tr>
<tr><td>Agent teams</td><td><code>CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1</code></td><td>Work where agents need to discuss</td><td>Experimental, off by default, uses many more tokens</td></tr>
<tr><td><code>/batch</code></td><td><code>/batch</code> and the change you want</td><td>One change across many files</td><td>Splits it into 5–30 subagents, each in a worktree</td></tr>
</tbody></table></div>
<p>In all five, every worker is a Claude session. Anthropic keeps
<a href="https://code.claude.com/docs/en/agents">its own comparison</a> of them.</p>
<h2 id="worktrees">Run separate tasks without file conflicts</h2>
<p>Two agents in one folder overwrite each other's edits. A git worktree gives each one a folder and
a branch of its own, from the same repository:</p>
<pre><code># terminal 1
claude --worktree fix-login

# terminal 2
claude --worktree add-rate-limit</code></pre>
<ul><li>Claude Code puts them in <code>.claude/worktrees/</code>, on branches named
<code>worktree-fix-login</code> and <code>worktree-add-rate-limit</code>. Add that folder to <code>.gitignore</code>.</li>
<li><code>.env</code> is not in a new worktree. List it in <code>.worktreeinclude</code> and Claude Code copies it in.</li>
<li>Each worktree needs its own dependencies, so the first task in one starts with an install.</li></ul>
<p>The <a href="@/guides/git-worktrees-for-coding-agents/">git worktree guide</a> covers ports, cleanup and doing this by hand for any agent.</p>
<h2 id="how-many">How many at once?</h2>
<p>Start with two or three. Every session uses your plan on its own, so more sessions reach the limit sooner.
Your reading time runs out too: each finished branch still needs a review.</p>
<p>Good candidates touch different files and have a clear finish. Keep one agent on work that edits the same
few files, or where step two depends on step one.</p>
<h2 id="dependencies">When parallel sessions get hard to follow</h2>
<ul><li><strong>One task needs another's result.</strong> You wait, then carry the context across by hand.</li>
<li><strong>Two agents ask you the same thing.</strong> You answer twice, maybe differently.</li>
<li><strong>“Done, all tests pass.”</strong> You scroll back to see whether they ran.</li>
<li><strong>CI fails an hour later.</strong> You look for the session that made the change.</li></ul>
<h2 id="with-chief">Do it from one message with Chief of Staff</h2>
<p>Chief is a free, open-source app on your computer. You describe the work once. It starts a Claude Code session for
each part, each in its own git worktree, and keeps them on one page in your browser.</p>
<blockquote>Fix the flaky login test, then add rate limiting. Separately, update the docs for the new config file.</blockquote>
<p>The docs and the login fix start together. Rate limiting waits for the fix, and hears what changed. Questions
reach you as cards, and each result shows the commands that ran, their exit codes and the diff.</p>
<figure>{team_shot}<figcaption>The real app with a scripted demo: one request, its parts and what the workers told each other.</figcaption></figure>
<p>Claude Code alone is enough. You can add Codex or Copilot CLI later; see
<a href="@/guides/claude-code-and-codex-together/">using Claude Code and Codex together</a>. Try it with scripted agents first, with no sign-in:</p>
<pre><code>npx chiefofstaff --demo</code></pre>
<p><a class="button" href="@/install/">Install Chief →</a></p>
<h2 id="stay">When Claude Code alone is the better choice</h2>
<p>Stay with the built-in ways if you only use Claude, your tasks don't depend on each other, and you like working in
the terminal. Chief is early software for one person, on macOS and Linux, and it is one more thing to keep running.</p>
<h2 id="questions">Common questions</h2>
<h3>Do I need tmux?</h3><p>No. Any terminal tabs work. tmux only keeps sessions open and side by side.</p>
<h3>Can Claude Code sessions talk to each other?</h3><p>Yes. Agent teams do, and Claude Code also has
<a href="https://code.claude.com/docs/en/cross-session-messaging">messaging between sessions</a>. In Chief, workers
message each other whichever of the three agents they run on.</p>
<h3>Is it faster?</h3><p>For independent tasks, usually. For one small bug, a single session is quicker.</p>
<h2>Sources</h2><ul><li><a href="https://code.claude.com/docs/en/agents">Claude Code: run agents in parallel</a></li>
<li><a href="https://code.claude.com/docs/en/worktrees">Claude Code: worktrees</a></li>
<li><a href="https://code.claude.com/docs/en/agent-teams">Claude Code: agent teams</a></li></ul>
"""

WORKTREES = """
<p class="eyebrow">ONE FOLDER PER AGENT</p><h1>Git worktrees for AI coding agents</h1>
<p class="lead">A git worktree is a second folder for the same repository, on its own branch. Give each coding agent one
and they can all work at once without touching each other's files.</p>
<p class="checked">Commands run with git 2.50 on 2 January 2027.</p>
<h2 id="commands">The commands you need</h2>
<pre><code># a new folder next to your repository, on a new branch
git worktree add ../app-login -b fix-login
cd ../app-login

# start any agent in it
claude        # or: codex, copilot

# see them all, and remove one when its branch is merged
git worktree list
git worktree remove ../app-login</code></pre>
<p>Claude Code and Codex can make the worktree for you: <code>claude --worktree fix-login</code> and
<code>codex --worktree</code>.</p>
<h2 id="missing">What a new worktree doesn't have</h2>
<p>It has the files git tracks, and nothing else. Three things surprise people:</p>
<ul><li><strong><code>.env</code> and other ignored files.</strong> Copy them: <code>cp .env ../app-login/</code>.
Claude Code copies the ones listed in <code>.worktreeinclude</code>.</li>
<li><strong>Dependencies.</strong> Run your install again in the new folder. Package managers with a shared store, such as pnpm and uv, make this quick.</li>
<li><strong>A free port.</strong> Two dev servers can't both use port 3000. Give each worktree its own, for example
<code>PORT=3001 npm run dev</code> if your app reads <code>PORT</code>.</li></ul>
<h2 id="not-protected">What worktrees don't separate</h2>
<p>Only the files are separate. Agents still share your local database, Docker containers, caches and anything outside
the repository. Two agents that run migrations on one database will break each other's tests. Give each a database of
its own, or keep that work on one agent.</p>
<p>Worktrees don't prevent merge conflicts either. They move them to the end, when the branches meet. Split work so
each agent changes different files, and merge small branches often.</p>
<h2 id="errors">Errors you may meet</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Git worktree errors"><table><thead><tr><th>What happens</th><th>Why, and what to do</th></tr></thead><tbody>
<tr><td>“is already used by worktree at …”</td><td>A branch can be open in one worktree at a time. Make a new branch with <code>-b</code>.</td></tr>
<tr><td><code>git worktree remove</code> refuses</td><td>There are changed or untracked files. Commit what you need, then add <code>--force</code> to drop the rest.</td></tr>
<tr><td>Your <code>.env</code> is gone</td><td>Removing a worktree also deletes ignored files in it, without asking. Copy out what you want first.</td></tr>
<tr><td>You deleted the folder by hand</td><td>Run <code>git worktree prune</code> so git forgets it.</td></tr>
</tbody></table></div>
<p>Removing a worktree keeps its branch. Delete that separately with <code>git branch -d fix-login</code>.</p>
<h2 id="with-chief">Let Chief of Staff handle the worktrees</h2>
<p>Chief is a free, open-source app on your computer that runs Claude Code, Codex and Copilot CLI sessions from one message.
Each one that works on a repository gets a worktree:</p>
<ul><li>On a new branch from the latest default branch, so your own checkout stays as it is.</li>
<li>With <code>.env</code> files copied in, or whatever your <code>.worktreeinclude</code> lists.</li>
<li>Removed after the work is closed, if nothing in it is uncommitted. Branches stay.</li></ul>
<p>It installs no dependencies itself; the agent does that as part of its task. Databases and ports stay shared, as above.</p>
<pre><code>npx chiefofstaff --demo</code></pre>
<p><a class="button" href="@/install/">Install Chief →</a></p>
<h2>Keep reading</h2><ul><li><a href="@/guides/run-multiple-claude-code-agents/">Run multiple Claude Code agents in parallel</a></li>
<li><a href="@/guides/claude-code-and-codex-together/">Use Claude Code and Codex together</a></li>
<li><a href="@/compare/">Tools that manage worktrees for you, compared</a></li></ul>
<h2>Sources</h2><ul><li><a href="https://git-scm.com/docs/git-worktree">Git: git-worktree</a></li>
<li><a href="https://code.claude.com/docs/en/worktrees">Claude Code: worktrees</a></li></ul>
"""

CLAUDE_AND_CODEX = """
<p class="eyebrow">TWO AGENTS, ONE PROJECT</p><h1>How to use Claude Code and Codex together</h1>
<p class="lead">The quickest start is OpenAI's Codex plugin, which lets Claude Code ask Codex for a review. To have both write
code at once, give each its own git worktree. To have one pick up where the other stops, use a tool that connects them.</p>
<p class="checked">Commands and features checked on 2 January 2027.</p>
<h2 id="why">What two agents are good for</h2>
<ul><li><strong>A second opinion.</strong> One writes, the other reviews. It didn't write the code, so it has no reason to defend it.</li>
<li><strong>Two tries at a hard problem.</strong> Same task, two branches, keep the better one.</li>
<li><strong>More room on your plans.</strong> When one reaches its limit, new work can go to the other.</li></ul>
<h2 id="plugin">1. Call Codex from inside Claude Code</h2>
<p>OpenAI publishes a plugin for this. It needs Node 18.18 or later, and a ChatGPT plan or an OpenAI API key. In Claude Code:</p>
<pre><code>/plugin marketplace add openai/codex-plugin-cc
/plugin install codex@openai-codex
/reload-plugins
/codex:setup</code></pre>
<p>Then <code>/codex:review</code> reviews your changes, <code>/codex:adversarial-review</code> argues against them, and
<code>/codex:rescue</code> hands Codex a problem. This is the best choice if you live in Claude Code and want a reviewer.</p>
<h2 id="worktrees">2. Run them side by side</h2>
<p>Give each a worktree, so neither overwrites the other:</p>
<pre><code># terminal 1
claude --worktree fix-login

# terminal 2
git worktree add ../app-limit -b rate-limit
cd ../app-limit && codex</code></pre>
<p>For a review without a plugin, run <code>codex review --base main</code> in the branch Claude wrote.
Put shared instructions in <code>AGENTS.md</code>: Codex reads it, and
<a href="https://code.claude.com/docs/en/memory#agents-md">Claude Code can too</a>.</p>
<p>You are the link between them here. What Claude changed, Codex only knows if you say so.</p>
<h2 id="with-chief">3. Hand both the work in one message</h2>
<p>Chief of Staff is a free, open-source app on your computer that runs real Claude Code and Codex sessions, on your own plans.
Name the agents, or let it choose:</p>
<blockquote>Have Claude fix the login bug. When it's done, have Codex add rate limiting on top, then ask Claude to review it.</blockquote>
<ul><li>Codex starts when the fix is ready, and hears from Claude what changed.</li>
<li>“Do this with Codex and Claude” gives both the same task and compares the results.</li>
<li>When one plan is nearly used up, new work goes to the other. You set the point, or choose “only at the limit”.</li>
<li>Each result comes with the commands that ran, their exit codes and the diff.</li></ul>
<figure>{team_shot}<figcaption>The real app with a scripted demo: three agents on one request.</figcaption></figure>
<pre><code>npx chiefofstaff --demo</code></pre>
<p><a class="button" href="@/install/">Install Chief →</a></p>
<h2 id="choose">Which one to choose</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Ways to use Claude Code and Codex together"><table><thead><tr><th>You want</th><th>Use</th></tr></thead><tbody>
<tr><td>Codex to review what Claude wrote</td><td>The Codex plugin</td></tr>
<tr><td>Two separate tasks, now and then</td><td>Two terminals, two worktrees</td></tr>
<tr><td>One to build on the other's work, several tasks a day</td><td>Chief of Staff</td></tr>
<tr><td>A desktop app or a phone app</td><td>See <a href="@/compare/">the other tools</a></td></tr>
</tbody></table></div>
<h2 id="questions">Common questions</h2>
<h3>Do I need both subscriptions?</h3><p>Each agent uses its own sign-in, so yes, or an API key. Chief itself is free and works with just one agent.</p>
<h3>Can they edit the same files?</h3><p>On separate branches, yes, but you will have to merge. It goes better when the second one starts from the first one's finished work.</p>
<h2>Sources</h2><ul><li><a href="https://github.com/openai/codex-plugin-cc">OpenAI: Codex plugin for Claude Code</a></li>
<li><a href="https://developers.openai.com/codex/cli">OpenAI: Codex CLI</a></li>
<li><a href="https://code.claude.com/docs/en/worktrees">Claude Code: worktrees</a></li></ul>
"""

ZH_GUIDES = """
<p class="eyebrow">使用指南</p><h1>多个 coding agent，怎么用才顺手</h1>
<p class="lead">从并行跑 Claude Code，到让它和 Codex 接力，再到把第一件事交给 Chief。</p>
<div class="guide-list">
<a href="@/zh/install/"><span>01 / 从这里开始</span><h2>安装 Chief of Staff</h2><p>先看演示，登录一个 agent，交办第一件事。</p></a>
<a href="@/zh/guides/run-multiple-claude-code-agents/"><span>02 / 并行</span><h2>同时运行多个 Claude Code</h2><p>自带的五种方式、worktree 用法，以及各自适合什么。</p></a>
<a href="@/zh/guides/claude-code-and-codex-together/"><span>03 / 混用</span><h2>Claude Code 和 Codex 一起用</h2><p>一个写、一个审，或者一个接着另一个做。</p></a>
<a href="@/zh/first-task/"><span>04 / 上手</span><h2>完成第一个真实任务</h2><p>在自己的仓库修一个小 bug，检查结果再接受。</p></a>
<a href="@/zh/guides/shared-decisions/"><span>05 / 一次拍板</span><h2>同一个问题只答一次</h2><p>两个 worker 问同一件事，一张卡解决。</p></a>
<a href="@/zh/guides/pr-follow-up/"><span>06 / 跟到底</span><h2>PR 和 CI 回到原来的 worker</h2><p>检查失败、收到 review，由了解改动的 worker 接着处理。</p></a>
</div><h2>英文资料</h2><p><a href="@/guides/">全部英文指南</a>、<a href="@/compare/">同类工具对比</a>，
以及仓库里的<a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md">完整使用手册</a>。</p>
"""

ZH_MULTIPLE_CLAUDE = """
<p class="eyebrow">CLAUDE CODE 并行</p><h1>怎么同时运行多个 Claude Code agent</h1>
<p class="lead">同一件事的几个部分，让 Claude 用 subagent。几件互不相干的事，每件开一个终端，运行
<code>claude --worktree 名字</code>。任务之间有先后，或者想混用别的 agent，再加一个工具。</p>
<p class="checked">命令和功能于 2027 年 1 月 2 日对照 Claude Code 官方文档核对。</p>
<h2 id="ways">Claude Code 自带的五种方式</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Claude Code 并行方式"><table><thead><tr><th>方式</th><th>怎么开始</th><th>适合</th><th>先知道</th></tr></thead><tbody>
<tr><td>Subagent</td><td>直接说“用 subagent 来……”</td><td>调研、审查等一件事的几个部分</td><td>结果都回到同一个会话</td></tr>
<tr><td>多个 worktree 会话</td><td><code>claude --worktree fix-login</code></td><td>几件各自要改代码的事</td><td>终端要自己看，分支要自己合</td></tr>
<tr><td>Agent view</td><td><code>claude agents</code></td><td>在一个屏幕里看多个后台会话</td><td>目前是研究预览版</td></tr>
<tr><td>Agent teams</td><td><code>CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1</code></td><td>agent 之间需要讨论的工作</td><td>实验功能，默认关闭，token 用得多</td></tr>
<tr><td><code>/batch</code></td><td><code>/batch</code> 加上要做的改动</td><td>同一种改动铺到很多文件</td><td>拆成 5–30 个 subagent，各在一个 worktree</td></tr>
</tbody></table></div>
<p>这五种方式里，干活的都是 Claude。官方也有一份<a href="https://code.claude.com/docs/en/agents">对比（英文）</a>。</p>
<h2 id="worktrees">几件事同时做，文件不打架</h2>
<p>两个 agent 在同一个文件夹里会互相覆盖。git worktree 给每个 agent 一个独立文件夹和分支，仓库还是同一个：</p>
<pre><code># 终端 1
claude --worktree fix-login

# 终端 2
claude --worktree add-rate-limit</code></pre>
<ul><li>文件夹在 <code>.claude/worktrees/</code> 下，分支叫 <code>worktree-fix-login</code> 这样的名字。记得把这个目录加进 <code>.gitignore</code>。</li>
<li>新 worktree 里没有 <code>.env</code>。写进 <code>.worktreeinclude</code>，Claude Code 会帮你复制。</li>
<li>依赖要在每个 worktree 里各装一次。</li>
<li>端口和本地数据库仍然共用。两个开发服务器要用不同端口。</li></ul>
<h2 id="how-many">同时开几个合适？</h2>
<p>先从两三个开始。每个会话各自消耗额度，开得越多，越快碰到上限。每个分支最后也都要你来看。
改同几个文件的工作，或者第二步要等第一步的，交给一个 agent 更省事。</p>
<h2 id="with-chief">用 Chief of Staff，一段话交代完</h2>
<p>Chief 是在你电脑上运行的免费开源应用。你说一次要做什么，它给每一部分开一个 Claude Code 会话，各有自己的 worktree，全部放在浏览器的一个页面里。</p>
<blockquote>修好不稳定的登录测试，然后加限流。另外，更新新配置文件的文档。</blockquote>
<p>文档和登录修复同时开始。限流等修复完成再开始，并且知道前面改了什么。需要你决定的，以卡片送到你面前；每个结果都带着跑过的命令、退出码和 diff。</p>
<figure>{team_shot}<figcaption>真实应用，脚本演示：一个请求、几个部分，以及 worker 之间说了什么。</figcaption></figure>
<p>只有 Claude Code 也能用，以后可以再加 Codex 或 Copilot CLI。先看脚本演示，不用登录：</p>
<pre><code>npx chiefofstaff --demo</code></pre>
<p><a class="button" href="@/zh/install/">安装 Chief →</a></p>
<h2 id="stay">什么时候只用 Claude Code 更好</h2>
<p>只用 Claude、任务互不依赖、也习惯终端，用自带的方式就够了。Chief 还在早期，面向单个用户，支持 macOS 和 Linux，而且多一个要保持运行的应用。</p>
<h2 id="questions">常见问题</h2>
<h3>一定要用 tmux 吗？</h3><p>不用，普通终端标签就行。tmux 只是让会话一直开着、并排显示。</p>
<h3>多个 Claude Code 会话能互相沟通吗？</h3><p>能。Agent teams 可以，Claude Code 也有<a href="https://code.claude.com/docs/en/cross-session-messaging">会话间消息（英文）</a>。在 Chief 里，三种 agent 的 worker 之间都能直接沟通。</p>
<p>接着看：<a href="@/zh/guides/claude-code-and-codex-together/">Claude Code 和 Codex 一起用</a>。</p>
"""

ZH_CLAUDE_AND_CODEX = """
<p class="eyebrow">两个 AGENT，一个项目</p><h1>Claude Code 和 Codex 怎么一起用</h1>
<p class="lead">最快的是装 OpenAI 官方的 Codex 插件，让 Claude Code 请 Codex 审代码。想让两个同时写，给它们各开一个
git worktree。想让一个接着另一个做，用能把它们连起来的工具。</p>
<p class="checked">命令和功能于 2027 年 1 月 2 日核对。</p>
<h2 id="why">为什么要用两个</h2>
<ul><li><strong>多一双眼睛。</strong>一个写，另一个审。代码不是它写的，它没必要替代码辩护。</li>
<li><strong>难题试两次。</strong>同一个任务，两个分支，留更好的那个。</li>
<li><strong>额度更宽裕。</strong>一个用完了，新任务交给另一个。</li></ul>
<h2 id="plugin">1. 在 Claude Code 里叫 Codex</h2>
<p>需要 Node 18.18 以上，以及 ChatGPT 订阅或 OpenAI API key。在 Claude Code 里依次输入：</p>
<pre><code>/plugin marketplace add openai/codex-plugin-cc
/plugin install codex@openai-codex
/reload-plugins
/codex:setup</code></pre>
<p>之后 <code>/codex:review</code> 审查改动，<code>/codex:adversarial-review</code> 专门挑毛病，<code>/codex:rescue</code> 把难题交给 Codex。平时都在 Claude Code 里、只想多个审查者，选这个。</p>
<h2 id="worktrees">2. 两个终端，各做各的</h2>
<pre><code># 终端 1
claude --worktree fix-login

# 终端 2
git worktree add ../app-limit -b rate-limit
cd ../app-limit && codex</code></pre>
<p>不装插件也能审：在 Claude 写的分支里运行 <code>codex review --base main</code>。
共同的要求写进 <code>AGENTS.md</code>，Codex 会读，<a href="https://code.claude.com/docs/en/memory#agents-md">Claude Code 也能读（英文）</a>。</p>
<p>这种方式里，中间人是你。Claude 改了什么，你不说，Codex 就不知道。</p>
<h2 id="with-chief">3. 一段话，交给两个 agent</h2>
<p>Chief of Staff 是在你电脑上运行的免费开源应用，用你自己的订阅运行真正的 Claude Code 和 Codex 会话。可以点名，也可以让它选：</p>
<blockquote>让 Claude 修登录 bug。修完让 Codex 在上面加限流，再请 Claude 审一遍。</blockquote>
<ul><li>修复完成后 Codex 才开始，并且会从 Claude 那里知道改了什么。</li>
<li>说“用 Codex 和 Claude 各做一遍”，同一个任务两边都做，再对比结果。</li>
<li>一边的额度快用完时，新任务转到另一边。这个可以关掉。</li>
<li>每个结果都带着跑过的命令、退出码和 diff。</li></ul>
<figure>{team_shot}<figcaption>真实应用，脚本演示：三个 agent 做同一个请求。</figcaption></figure>
<pre><code>npx chiefofstaff --demo</code></pre>
<p><a class="button" href="@/zh/install/">安装 Chief →</a></p>
<h2 id="choose">怎么选</h2>
<div class="table-wrap" tabindex="0" role="region" aria-label="Claude Code 和 Codex 一起用的方式"><table><thead><tr><th>你想要</th><th>用什么</th></tr></thead><tbody>
<tr><td>让 Codex 审 Claude 写的代码</td><td>Codex 插件</td></tr>
<tr><td>偶尔同时做两件事</td><td>两个终端，两个 worktree</td></tr>
<tr><td>一个接着另一个做，每天好几件</td><td>Chief of Staff</td></tr>
</tbody></table></div>
<h2 id="questions">常见问题</h2>
<h3>两个订阅都要有吗？</h3><p>两个 agent 各用自己的登录，所以都要有订阅或 API key。Chief 本身免费，只有一个 agent 也能用。</p>
<h3>能改同样的文件吗？</h3><p>在不同分支上可以，最后要合并。让第二个从第一个做完的地方开始，会顺利得多。</p>
<p>接着看：<a href="@/zh/guides/run-multiple-claude-code-agents/">同时运行多个 Claude Code agent</a>。</p>
"""

# Keyword arguments of marketing_site.Page. {team_shot} is filled in there, where images live.
PAGES = (
    {
        "path": "guides/run-multiple-claude-code-agents/",
        "title": "How to run multiple Claude Code agents in parallel",
        "description": "Five built-in ways to run several Claude Code agents at once, with commands: subagents, worktrees, agent view, agent teams and /batch. And when to add a tool.",
        "body": MULTIPLE_CLAUDE,
        "name": "Run multiple Claude Code agents",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "guides/git-worktrees-for-coding-agents/",
        "title": "Git worktrees for AI coding agents: a practical guide",
        "description": "Give Claude Code, Codex and Copilot a folder each. The git worktree commands, what happens to .env, dependencies and ports, and the errors you may meet.",
        "body": WORKTREES,
        "name": "Git worktrees for coding agents",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "guides/claude-code-and-codex-together/",
        "title": "How to use Claude Code and Codex together: 3 ways",
        "description": "Have Codex review what Claude wrote, run both side by side in git worktrees, or let one build on the other's work. Commands for each way, and how to choose.",
        "body": CLAUDE_AND_CODEX,
        "name": "Claude Code and Codex together",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "zh/guides/",
        "title": "Chief of Staff 使用指南：并行运行 Claude Code、Codex、Copilot",
        "description": "中文指南：同时运行多个 Claude Code，让 Claude Code 和 Codex 一起干活，安装 Chief，完成第一个任务，跟进 PR 和 CI。",
        "body": ZH_GUIDES,
        "lang": "zh-CN",
        "name": "使用指南",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "zh/guides/run-multiple-claude-code-agents/",
        "title": "怎么同时运行多个 Claude Code agent：五种并行方式",
        "description": "Claude Code 并行开发：subagent、worktree、agent view、agent teams、/batch 怎么用，各适合什么，同时开几个合适，以及任务有先后时怎么办。",
        "body": ZH_MULTIPLE_CLAUDE,
        "lang": "zh-CN",
        "name": "同时运行多个 Claude Code",
        "published": CHECKED,
        "updated": CHECKED,
    },
    {
        "path": "zh/guides/claude-code-and-codex-together/",
        "title": "Claude Code 和 Codex 怎么一起用：三种协作方式",
        "description": "让 Codex 审 Claude 写的代码，用 git worktree 各做各的，或者让一个接着另一个做。三种方式的命令，以及怎么选。",
        "body": ZH_CLAUDE_AND_CODEX,
        "lang": "zh-CN",
        "name": "Claude Code 和 Codex 一起用",
        "published": CHECKED,
        "updated": CHECKED,
    },
)
