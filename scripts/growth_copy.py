"""Reviewed acquisition and onboarding copy for the static product site."""

# Product copy uses natural punctuation and readable paragraph lines.
# ruff: noqa: E501, RUF001

FIRST_TASK = """
<p class="eyebrow">YOUR FIRST REAL TASK</p><h1>One small bug.<br>A result you can check.</h1>
<p class="lead">Give Chief something useful in a repository you know. Keep the first assignment small enough to review.</p>
<h2>Start with the agent you already have</h2><p><a href="@/install/">Install Chief and sign in to one supported agent</a>. Copilot CLI, Codex CLI or Claude Code is enough on macOS or Linux; you do not need three subscriptions. Model usage uses your agent's plan.</p>
<h2>Choose one real problem</h2><p>Pick a failing test or a small, reproducible bug in your own project. Commit or otherwise save your existing work. Choose the folder containing your repositories in Chief, and name the repository in your request. Chief gives repository workers their own worktrees.</p>
<blockquote>In [repository], fix [specific bug]. Reproduce it before changing the code. Add a regression test, make it fail on the original code and pass with the fix. Run the relevant existing checks. Return the exact commands, exit codes, diff and commit. Keep the change local; do not publish or open a PR.</blockquote>
<p>Replace the brackets with a real repository and bug. A bounded fix gives you a clearer first result than “build my whole app.”</p>
<h2>Review the result, then give it a follow-up</h2><ol><li>Answer a decision card if the fix needs your product judgement.</li><li>Open the result in <em>Needs you</em>. Inspect the diff and check which acceptance criteria are verified, claimed or failed.</li><li>Read the command and its scope. A passing test is evidence for that check, not proof of every requirement.</li><li>Ask a follow-up about the same fix. It should return to the worker that knows the context.</li></ol>
<figure><img src="@/assets/tour-receipts-782.webp" width="782" height="982" loading="lazy" alt="Chief result card with checks, changed files and commit"><figcaption>Real UI, scripted demo. Your task will have its own results.</figcaption></figure>
<h2>Prefer a public practice repository first?</h2><p><a href="@/downloads/chief-first-task.zip" download>Download the first-task exercise</a>. Extract it and follow README.txt to initialize a local Git repository. An empty shopping cart wrongly costs shipping; one of three standard-library tests starts red. Paste PROMPT.txt into Chief. This is a deliberately buggy training example, not a customer project. A real agent run consumes your plan.</p>
<h2>If you get stuck</h2><p>Check the selected agent is installed and signed in, the code folder contains your repository, and the terminal running Chief is still open. Share your OS, Chief version, agent and the error with credentials removed in a <a href="https://github.com/evanl666/chiefofstaff/issues">GitHub issue</a>. Never post the private launch URL, tokens or private code.</p>
<p>A controlled trial on Chief 0.1.73 used real Copilot calls through the Router and worker: one failing test became three passes, the tests stayed unchanged, and the fix was committed in its own worktree. <a href="@/downloads/first-task-run.json">Read the sanitized trial record</a>. This is an exercise result, not a customer success metric.</p>
<h2>Keep the useful part next week</h2><p>For your next real task, return to the same worker for a related follow-up, or try <a href="@/guides/pr-follow-up/">following a PR through CI and review</a>. If Chief did not save you effort, report the specific point where it got in the way.</p>
<p><a href="https://github.com/evanl666/chiefofstaff/issues/new?template=first-task.yml">Share optional first-task feedback</a>. The form is public and needs a GitHub account; using Chief does not. You can separately opt in to a one-week follow-up in that issue.</p>
"""

ZH_INSTALL = """
<p class="eyebrow">开始使用</p><h1>安装 Chief of Staff</h1>
<p class="lead">一条命令先看演示，再一条命令用上你自己的 Claude Code、Codex 或 Copilot。在你的电脑上运行，无需注册，也不用部署服务器。</p>
<h2 id="demo">1. 看脚本演示</h2><p>有 Node 18+ 的话，运行：</p>
<pre><code>npx chiefofstaff --demo</code></pre><p>已<a href="https://docs.astral.sh/uv/getting-started/installation/">安装 uv</a> 也可以运行 <code>uvx chiefofstaff@latest --demo</code>。第一次运行时，npx 会先问你要不要下载启动器；没有 uv 的话，启动器会再问一次，然后把 uv（约 17 MB）下载到它自己的缓存文件夹；之后 uv 会把应用（没有 Python 的话还有 Python）放在 uv 自己的文件夹里，约 200 MB，不改你的 PATH。</p><p>浏览器打开真实界面，里面是脚本生成的任务、决策和结果。无需登录 agent，也不调用真实模型。演示数据不代表你的真实工作已经完成。</p>
<h2 id="real-work">2. 开始真实工作</h2><p>需要 macOS 或 Linux、git，以及一个可用的 coding agent。Windows 为实验性支持，目前仅支持 Copilot。有 Node 18+，最快的方式是：</p>
<pre><code>npx chiefofstaff</code></pre><p>想装成常用命令，用 uv：</p>
<pre><code>uv tool install chiefofstaff
chiefofstaff</code></pre><p>已使用 pipx 和 Python 3.11+？运行 <code>pipx install chiefofstaff</code>，再运行 <code>chiefofstaff</code>。<code>uvx chiefofstaff@latest</code> 不安装，直接运行最新版。</p>
<h2>3. 登录任意一个 agent</h2><p>macOS、Linux 上，Copilot CLI、Codex CLI、Claude Code 任意一个即可运行 Router 和 worker。无需同时购买三份订阅。Chief 免费、MIT 开源；模型费用和限额计入你自己的 agent 方案。</p>
<ul><li>Codex：<a href="https://developers.openai.com/codex/cli">官方安装说明</a>，然后 <code>codex login</code>。</li><li>Claude Code：<a href="https://code.claude.com/docs/en/quickstart">官方安装说明</a>，然后 <code>claude auth login</code>。</li><li>Copilot CLI：<a href="https://docs.github.com/en/copilot/how-tos/copilot-cli">官方安装说明</a>，然后 <code>copilot login</code>。</li></ul>
<h2>4. 在自己的项目里完成一个小任务</h2><p>终端会打印私有访问链接并打开浏览器，不要把这个链接发给别人或放进截图。设置包含仓库的代码文件夹，给 Chief 一个有明确验收条件的小 bug。</p>
<p><a class="button" href="@/zh/first-task/">完成第一个真实任务 →</a></p><p>想先练习？<a href="@/downloads/chief-first-task.zip" download>下载练习 ZIP</a>，解压后读 START-zh.txt。里面有故意失败的测试；它是练习，不是客户案例。</p>
<h2>常见卡点</h2><details><summary>找不到 uv、Python 或 git？</summary><p>按 <a href="https://docs.astral.sh/uv/getting-started/installation/">uv 官方说明</a>安装，重开终端后检查 <code>uv --version</code>、<code>git --version</code>。uv 可管理所需 Python；不要忽略安装时的报错。</p></details>
<details><summary>已安装 agent，但 Chief 还不能用？</summary><p>在终端确认对应 CLI 已登录，在 Chief 的设置中检查所选 agent 和命令路径。先让一个 agent 可用，再考虑混用。</p></details>
<details><summary>浏览器没打开，或者关闭后任务停了吗？</summary><p>打开终端打印的私有链接。关闭浏览器不会停止 Chief；终端按 Ctrl+C 才会停止。重启后可继续会话。远程接收 Slack、PR 更新时，Chief 要保持运行并联网。</p></details>
<details><summary>怎样更新？</summary><p>用侧栏的 Update and restart，或对未固定版本的 uv 安装运行 <code>uv tool upgrade chiefofstaff</code>。uvx 命令保留 <code>@latest</code>，避免误用旧缓存。</p></details>
<h2>隐私与可选连接</h2><p>Chief 数据留在本机，没有 Chief 云端或遥测；提示和代码仍会发送给你选的 agent。GitHub PR 工作需要 <code>gh auth login</code>；Slack 连接是可选的，<a href="@/guides/slack/">配置指南为英文</a>。回复别人和 PR review 等你批准，其他 GitHub 操作按 worker 权限和仓库规则执行。</p>
<p>卸载：<code>uv tool uninstall chiefofstaff</code> 只移除工具，不会删除保存的数据。更多排错和清理方式见<a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md#troubleshooting">完整指南（英文）</a>。</p>
"""

ZH_FIRST_TASK = """
<p class="eyebrow">第一个真实任务</p><h1>修一个小 bug。<br>拿到能检查的结果。</h1>
<p class="lead">在熟悉的仓库里选一个小问题，亲自看看 Chief 能否替你省下交代、盯进度和核实结果的时间。</p>
<h2>先准备好一个 agent</h2><p><a href="@/zh/install/">安装 Chief</a>，登录 Copilot CLI、Codex CLI 或 Claude Code 中的一个。实际运行使用你的 agent 方案；不需要三个都装。</p>
<h2>给它一件有边界的真事</h2><p>先保存自己现有的修改，选择包含项目仓库的代码文件夹。找一个能复现的 bug 或失败测试，替换下面方括号里的内容：</p>
<blockquote>在 [仓库名] 修复 [具体 bug]。先复现问题，加回归测试，展示它在原代码上失败、修复后通过，再运行相关现有检查。返回实际命令、退出码、diff 和 commit。修改留在本地，不发布，也不开 PR。</blockquote>
<p>仓库 worker 会使用自己的 worktree。第一次先交一个你能审查的小修复。</p>
<h2>看结果，而不只看一句“完成了”</h2><ol><li>需要你决定产品行为时，在决策卡上回答。</li><li>在 Needs you 打开结果，查看 diff、命令及验收条件。</li><li>区分已验证、仅声称和失败。通过一个测试只证明那项检查通过，仍要看覆盖范围。</li><li>接着问同一个修复的后续问题，检查是否回到有上下文的 worker。</li></ol>
<figure><img src="@/assets/tour-receipts-782.webp" width="782" height="982" loading="lazy" alt="结果卡展示检查状态、代码改动和 commit"><figcaption>真实界面，脚本演示；你的任务会产生自己的执行结果。</figcaption></figure>
<h2>不想先用私人仓库？</h2><p><a href="@/downloads/chief-first-task.zip" download>下载练习 ZIP</a>，解压后读 START-zh.txt，按说明初始化本地 Git 仓库。空购物车被错误收取运费，三个标准库测试中有一个故意失败。把 PROMPT.txt 的要求交给 Chief。无需 GitHub 账号；实际 agent 运行会使用你的方案。这是训练样例，不能算真实用户的生产任务。</p>
<h2>卡住时怎么反馈</h2><p>先检查 CLI 登录、所选代码文件夹和运行 Chief 的终端。仍有问题可在 <a href="https://github.com/evanl666/chiefofstaff/issues">GitHub issue</a> 提供 OS、Chief 版本、agent 和去掉敏感内容的错误。不要发送 token、私有访问链接或私人代码。</p>
<p>在 Chief 0.1.73 的受控练习中，真实 Copilot 调用经过 Router 和 worker，把 1 个失败测试修到 3 个通过；测试文件未改，修复提交在独立 worktree。<a href="@/downloads/first-task-run.json">查看脱敏实测摘要</a>。这是练习验证，不是客户增长数据。</p>
<h2>下一次，把跟进也交给它</h2><p>对相关工作继续问同一个 worker，或试试<a href="@/zh/guides/pr-follow-up/">跟进 PR 和 CI</a>。一周后回想：它帮你完成了什么，哪个步骤仍需要你反复操心？</p>
<p><a href="https://github.com/evanl666/chiefofstaff/issues/new?template=first-task.yml">自愿反馈首次体验</a>：表单是公开的，需要 GitHub 账号；使用 Chief 本身不需要。可单独勾选是否同意一周后在该 issue 回访。</p>
"""

DECISIONS = """
<p class="eyebrow">ONE DECISION, ACROSS THE TEAM</p><h1>Two agents ask.<br>You answer once.</h1>
<p class="lead">The API and the page both need the same product call. Chief carries your answer to both workers.</p>
<div class="proof-strip" aria-label="Controlled live scenario result"><span><strong>2</strong> workers</span><span><strong>1</strong> decision card</span><span><strong>1</strong> answer to both</span></div>
<h2>The assignment</h2><blockquote>Work on invoice totals in parallel: one worker handles the API, another the page. Before either implements rounding, ask whether totals should use cents or whole units. Both parts must follow the same answer.</blockquote>
<p>This is a reproducible controlled scenario, not a customer testimonial. The illustration below is the real app with scripted data. The source-linked test and live scenario make the behaviour inspectable.</p>
<figure>{team_shot}<figcaption>Real UI, scripted demo. Not a screenshot of the model run.</figcaption></figure>
<h2>What happens</h2><ol><li>The Router starts two workers for one request.</li><li>Both ask the same rounding choice. Chief presents one decision card listing the askers.</li><li>You answer “Cents.” Each worker receives the decision for its task.</li><li>Each writes the selected rounding into its own rounding.txt and returns a result.</li></ol>
<h2>Try the workflow</h2><p>Use <a href="@/install/">one signed-in agent</a> first; a mixed Copilot/Codex/Claude team is optional. Paste the assignment above and ask for two workers. Open the card before answering and check that both askers are listed; afterward, inspect each worker's output.</p>
<h2>Inspect the evidence</h2><p>The repository's <a href="https://github.com/evanl666/chiefofstaff/blob/main/tests/test_decisions.py">decision regression tests</a> check one card, delivery to both tasks, and changed decisions. The <a href="https://github.com/evanl666/chiefofstaff/blob/main/scripts/live_decisions.py">D7/D9 live scenario</a> uses real Copilot model calls. It checks that both files contain “Cents,” one decision is in force, and no duplicate pending card remains. This narrow exercise does not prove every possible paraphrase will be merged correctly.</p>
<p><strong>Checked on Chief 0.1.73, December 15, 2026 (Pacific): all three checks passed.</strong> Both workers used real Copilot model calls; this was not a mixed-agent benchmark. <a href="@/downloads/shared-decision-run.json">Read the sanitized run record</a>, including source commit, configured model, outputs and limitations.</p>
<pre><code>uv run --locked --extra dev --with playwright python scripts/live_decisions.py D9</code></pre><p>For maintainers: run from a source checkout with Copilot signed in. This consumes the agent plan and creates temporary test sessions.</p>
<h2>What if I change my mind?</h2><p>Changing a recorded decision notifies affected workers. They confirm what changes; completed work that depended on the old answer can reopen. Different decisions should remain separate. Sharing applies within one request; across requests, Chief can suggest related cards for you to merge.</p>
<p><a class="button" href="@/first-task/">Give Chief a real task →</a></p>
"""

ZH_DECISIONS = """
<p class="eyebrow">一次拍板，团队收到</p><h1>两个 agent 问。<br>你只答一次。</h1>
<p class="lead">API 和页面都需要同一个产品决定。Chief 把你的一次回答传给相关 worker。</p>
<div class="proof-strip" aria-label="受控实测结果"><span><strong>2</strong> 个 worker</span><span><strong>1</strong> 张决策卡</span><span><strong>1</strong> 次回答，双方收到</span></div>
<h2>交代一件事</h2><blockquote>并行做发票金额：一个 worker 处理 API，一个处理页面。实现前都先问我：金额保留到分，还是取整？两边必须遵守同一个决定。</blockquote>
<p>这是可复现的受控场景，不是客户证言。配图使用真实应用的脚本演示数据，不冒充模型实测截图。</p>
<figure>{team_shot}<figcaption>真实界面，脚本演示。</figcaption></figure>
<h2>你实际会看到什么</h2><ol><li>Router 为同一个请求启动两个 worker。</li><li>双方问同一个金额选择，一张决策卡列出相关提问者。</li><li>你选“保留到分”，两个任务都收到这个决定。</li><li>检查各自返回的结果，确认采用同样的选择。</li></ol>
<h2>自己试一次</h2><p><a href="@/zh/install/">先登录一个 agent</a> 即可，不需要混用三种。把上面的请求交给 Chief，要求两个 worker。回答前看卡片上的提问者，回答后看两边输出。共享范围是同一个请求；跨请求的相关卡片由你确认是否合并。不同选择应该保持独立。</p>
<h2>依据在哪里？</h2><p><a href="https://github.com/evanl666/chiefofstaff/blob/main/tests/test_decisions.py">回归测试</a>覆盖同一张卡、答案分发和修改决定；<a href="https://github.com/evanl666/chiefofstaff/blob/main/scripts/live_decisions.py">D7/D9 实测脚本</a>使用真实 Copilot 模型，检查两个 worker 各自的 rounding.txt 都写入 Cents、只有一个生效决定、没有重复待答卡。这是一个具体场景的验证，不能证明所有近义问题都能正确合并。</p>
<p><strong>2026 年 12 月 15 日（太平洋时间），Chief 0.1.73 的这三项检查全部通过。</strong>两名 worker 都使用真实 Copilot 模型调用，不是混合 agent 基准。<a href="@/downloads/shared-decision-run.json">查看脱敏实测摘要</a>，含源码 commit、配置模型、结果和验证边界。</p>
<h2>后来改主意呢？</h2><p>修改已记录的决定后，受影响 worker 会收到更新并确认调整。依赖旧决定的已完成工作也可能重新打开。</p>
<p><a class="button" href="@/zh/first-task/">交给它第一个真实任务 →</a></p>
"""

PR_FOLLOW_UP = """
<p class="eyebrow">THE WORK HAS A NEXT CHAPTER</p><h1>The PR is open.<br>Chief stays with it.</h1>
<p class="lead">A later CI failure or review comment goes back to the worker that already knows the change.</p>
<h2>Start with a PR you can inspect</h2><p>Install Chief with a signed-in coding agent and sign in to GitHub using <code>gh auth login</code>. Use a PR your account can read. Keep Chief running and connected; a closed laptop cannot monitor events.</p>
<blockquote>Follow [full PR URL]. Investigate failing checks and review comments as they arrive. Keep fixes in your own worktree, return the failing and passing commands and diff, and ask before publishing anything in my name.</blockquote>
<p>Replace the brackets with your actual PR URL. This page is a workflow guide, not a claim that a real remote CI failure was induced for this article.</p>
<h2>What Chief follows</h2><ol><li>A worker follows the PR thread and retains the task's context.</li><li>New check failures and review comments reach that worker as events.</li><li>The worker investigates and prepares the next fix or review reply.</li><li>You inspect the updated result and its <a href="@/guides/verified-agent-results/">execution evidence</a>, then approve the relevant action in Chief.</li></ol>
<h2>Know what runs on its own</h2><p>Ordinary GitHub work, including PR merges, can run automatically under worker permissions. Repository rules and required reviews still apply. Posting reviews and replies as you waits for approval (with Autopilot on, a short Slack reply to a DM or a mention of you goes out two minutes after it is drafted, marked 🤖, unless you cancel it); ask-before-changing mode adds approval prompts for GitHub writes. The <a href="https://github.com/evanl666/chiefofstaff/blob/main/SECURITY.md">security model</a> explains which actions run, wait or are refused.</p>
<h2>Long runs and interrupted work</h2><p>For a job without a followed thread, the worker can schedule a check-back. The Watchdog nudges stalled work. Neither mechanism guarantees that an external job will succeed; availability and provider limits still matter.</p>
<h2>Check it on a small PR first</h2><p>Confirm the PR appears in the task, leave Chief running, and check that a subsequent event returns to the same worker. Read its updated evidence before accepting. If nothing arrives, verify GitHub access and whether Chief stayed online, then report the version and a redacted example.</p>
<p>Implementation and reproducible coverage: <a href="https://github.com/evanl666/chiefofstaff/blob/main/tests/test_round11_pr.py">PR flow tests</a> and <a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md">daily-use guide</a>.</p>
<p><a class="button" href="@/first-task/">Start with one small fix →</a></p>
"""

ZH_PR_FOLLOW_UP = """
<p class="eyebrow">事情做完，还有后来</p><h1>PR 开了。<br>Chief 接着跟。</h1>
<p class="lead">后来 CI 红了，或者 reviewer 留了意见，交回知道这次修改背景的 worker。</p>
<h2>先选一个你能查看的 PR</h2><p><a href="@/zh/install/">安装 Chief 并登录一个 agent</a>，用 <code>gh auth login</code> 登录有权限的 GitHub 账号。Chief 要保持运行并联网，电脑休眠时不能持续监控。</p>
<blockquote>跟进 [完整 PR 链接]。有失败检查和 review 意见时继续调查。修改放在自己的 worktree，返回失败与通过的命令及 diff；以我的名义发布内容前等我批准。</blockquote>
<p>替换为真实 PR 链接。这是一份操作指南，没有声称为本文在远端制造并修复了一次真实 CI 故障。</p>
<h2>完整流程</h2><ol><li>Worker 关注 PR，保留任务上下文。</li><li>新的失败检查和 review 意见作为事件回到它。</li><li>Worker 调查并准备修复或回复草稿。</li><li>你检查更新后的结果、代码与执行证据，再按卡片批准相应操作。</li></ol>
<h2>哪些会自动执行？</h2><p>普通 GitHub 工作（包括合并 PR）可按 worker 权限自动执行，仓库规则与必要 review 仍然适用。以你的名义发 review 和回复要等批准（开着 Autopilot 时，回复私信或 @你 的简短 Slack 消息起草两分钟后发出，带 🤖，可以取消）；先询问模式还会为 GitHub 写操作增加批准提示。完整的允许、询问与拒绝边界见<a href="https://github.com/evanl666/chiefofstaff/blob/main/SECURITY.md">安全说明</a>。</p>
<h2>长任务与卡住的工作</h2><p>没有可关注线程的长任务可以安排 check-back；Watchdog 会提醒停滞的 worker。它们不能保证外部任务成功，仍受网络和服务配额影响。</p>
<h2>先用一个小 PR 验证</h2><p>确认 PR 出现在对应任务里，保持 Chief 在线，检查后续事件是否回到同一个 worker。验收前看更新后的证据。如果没收到消息，先检查 GitHub 权限和运行状态，再提供去掉敏感内容的错误与版本。</p>
<p>可查看<a href="https://github.com/evanl666/chiefofstaff/blob/main/tests/test_round11_pr.py">PR 流程测试</a>与<a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md">完整指南（英文）</a>。</p><p><a class="button" href="@/zh/first-task/">从一个小修复开始 →</a></p>
"""

# path, title, description, body, language, short name, published, updated; paired URLs are
# declared by the renderer.
PAGES = (
    (
        "first-task/",
        "Your first real coding-agent task — Chief of Staff",
        "Fix one small bug with your existing agent. Review failing and passing checks, commands, diff and commit, then follow up with the same worker.",
        FIRST_TASK,
        "en",
        "First real task",
        "2026-12-16",
        "2027-01-01",
    ),
    (
        "zh/install/",
        "安装 Chief of Staff：演示、agent 登录与首次任务",
        "中文上手：uv 或 pipx 安装，登录 Copilot、Codex、Claude 中的任意一个，完成真实任务。包含费用、系统要求与常见排错。",
        ZH_INSTALL,
        "zh-CN",
        "安装",
        "2026-12-16",
        "2027-01-02",
    ),
    (
        "zh/first-task/",
        "用 Chief 完成第一个真实任务：修复、测试与验收",
        "在自己的仓库修一个小 bug，检查失败与通过的命令、diff 和 commit。也可先下载公开练习，使用一个已登录的 agent。",
        ZH_FIRST_TASK,
        "zh-CN",
        "第一个真实任务",
        "2026-12-16",
        "2027-01-01",
    ),
    (
        "guides/shared-decisions/",
        "Stop repeating decisions to coding agents — Chief of Staff",
        "Two workers need the same product choice. Reproduce Chief's shared decision workflow and inspect the tests behind one answer reaching both tasks.",
        DECISIONS,
        "en",
        "Shared decisions",
        "2026-12-16",
        "2027-01-01",
    ),
    (
        "zh/guides/shared-decisions/",
        "多个 coding agent，共享一次决定 — Chief of Staff",
        "两个 worker 问同一个选择，你只答一次。查看可复现流程、测试依据、共享范围，以及改主意后怎样调整。",
        ZH_DECISIONS,
        "zh-CN",
        "一次拍板",
        "2026-12-16",
        "2027-01-01",
    ),
    (
        "guides/pr-follow-up/",
        "Follow coding-agent PRs through CI and review — Chief of Staff",
        "Keep PR failures and review comments with the worker that knows the change. Setup, approval boundaries and a small-PR verification workflow.",
        PR_FOLLOW_UP,
        "en",
        "PR follow-up",
        "2026-12-16",
        "2027-01-01",
    ),
    (
        "zh/guides/pr-follow-up/",
        "让 Chief 跟进 PR、CI 和 review",
        "PR 后续失败检查与 review 意见回到原 worker。了解 GitHub 登录、保持在线、批准边界和首次验证步骤。",
        ZH_PR_FOLLOW_UP,
        "zh-CN",
        "跟进 PR 和 CI",
        "2026-12-16",
        "2027-01-01",
    ),
)
