"""Build the public product pages from reviewed copy, without a client-side renderer.

Links marked @/ are relative to the site root, including on project-hosted GitHub Pages.
The share viewer is built separately; its content and security policy stay independent.
"""

# Reviewed bilingual HTML copy retains natural punctuation and readable paragraph lines.
# ruff: noqa: E501, RUF001

import base64
import dataclasses
import datetime
import hashlib
import html
import json
import pathlib
import re
import shutil
import tomllib
import xml.etree.ElementTree as ET
import zipfile

import compare_copy
import growth_copy
import guide_copy

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE_URL = "https://chiefofstaff-agent.com/"
REPO_URL = "https://github.com/evanl666/chiefofstaff"
GUIDE_URL = f"{REPO_URL}/blob/main/docs/guide.md"
# The PNG originals stay published: earlier pages, shared links and search results point at them.
ASSETS = (
    "hero.png",
    "hero.mp4",
    "tour-team.png",
    "tour-receipts.png",
    "tour-slack.png",
    # Made from those by site_images.py.
    "hero-900.webp",
    "hero-1800.webp",
    "tour-team-900.webp",
    "tour-team-1800.webp",
    "tour-receipts-782.webp",
    "tour-slack-782.webp",
    "social-card.jpg",
    "social-card-zh.jpg",
)
# A browser shows a source line break as a space, which Chinese text doesn't have.
CHINESE_LINE_BREAK = re.compile(
    r"(?<=[\u3000-\u9fff\uff00-\uffef])\n(?=[\u3000-\u9fff\uff00-\uffef])"
)
# What link previews need to reserve the right space; site_images.py draws the card at this size.
SOCIAL_CARD_SIZE = (1200, 630)
# The team page, where several guides show it. 900 CSS pixels is the widest an article gets.
TEAM_SHOT = (
    '<img src="@/assets/tour-team-1800.webp" srcset="@/assets/tour-team-900.webp 900w, '
    '@/assets/tour-team-1800.webp 1800w" sizes="(max-width: 900px) 100vw, 850px" '
    'width="1800" height="1125" loading="lazy" alt="{alt}">'
)
TEAM_SHOT_ALT = {
    "en": "Chief of Staff's team page: the plan for one request, each agent's progress, and what they told each other",
    "zh-CN": "Chief of Staff 的团队页：一个请求的计划、每个 agent 的进度，以及它们之间的沟通",
}


@dataclasses.dataclass(frozen=True)
class Page:
    """One public page; path is empty for Home, otherwise a trailing-slash directory.

    name is its short name in breadcrumbs. published and updated are ISO dates for the sitemap
    and structured data: move updated only when the page's content really changes.
    """

    path: str
    title: str
    description: str
    body: str
    lang: str = "en"
    name: str = "Chief of Staff"
    published: str = "2026-12-15"
    updated: str = "2027-01-02"

    @property
    def is_article(self) -> bool:
        """Whether the page answers one question, rather than listing pages or the product."""
        return (
            self.path.count("/") > 1
            and ("guides/" in self.path or "compare/" in self.path)
            and (self.path != "zh/guides/")
        )


HOME = """
<section class="hero">
  <p class="eyebrow">CLAUDE CODE · CODEX · GITHUB COPILOT CLI</p>
  <h1>Run Claude&nbsp;Code, Codex and Copilot in parallel. <em>Step in when it matters.</em></h1>
  <p class="lead">Say what you need in one message. Chief puts an agent on each part, in its own git worktree,
  passes results between them, and brings you the questions and the finished work, with the tests that ran.</p>
  <pre class="command"><code>npx chiefofstaff --demo</code></pre>
  <p class="fine">See it with scripted agents, no sign-in · Needs Node 18+ or uv · macOS and Linux</p>
  <div class="actions"><a class="button" href="@/install/">Get started <span aria-hidden="true">→</span></a>
  <a class="text-link" href="#in-action">See it in action ↓</a></div>
</section>
<figure class="product-shot" id="in-action">
  <div class="window-label"><span class="status-dot"></span> One request, three agents, one page.</div>
  <video controls muted playsinline preload="metadata" poster="@/assets/hero-1800.webp" width="1800" height="1125"
    aria-label="Chief of Staff: scripted demo of three agents working together">
    <source src="@/assets/hero.mp4" type="video/mp4">
    <a href="@/assets/hero.mp4">Watch the scripted demo (MP4)</a>
  </video>
  <figcaption>The real app, scripted demo · 21 seconds · <a href="@/assets/hero.mp4">Open MP4</a></figcaption>
</figure>
<p class="definition">Chief of Staff is a free, open-source app that runs on your computer and opens in your browser.
It uses the Claude Code, Codex and Copilot sign-ins you already have. One of them is enough.</p>
<section class="section story" aria-labelledby="story-title">
  <p class="eyebrow">ONE REQUEST. THE WHOLE WAY THROUGH.</p>
  <h2 id="story-title">The bug. The next feature.<br>The Slack message in between.</h2>
  <p class="story-intro">You have a product to ship, a flaky test and three things competing for your attention.
  Here is what handing the work to Chief can look like.</p>
  <div class="story-grid">
    <article><span class="feature-number">YOU SET IT IN MOTION</span><h3>Say what you need. Once.</h3>
    <blockquote>“Fix login. Then add rate limiting. Have Claude compare feature-flag services.”</blockquote>
    <p>Chief turns it into a plan. The independent work starts together. The part that needs the fix waits for it.</p></article>
    <article><span class="feature-number">THE TEAM CONNECTS THE DOTS</span><h3>The handoff happens without you.</h3>
    <p>Copilot tells Codex what changed. Claude brings back the research. You can see the plan,
    the conversations and the results on one team page.</p></article>
    <article><span class="feature-number">YOUR JUDGEMENT GOES FURTHER</span><h3>One answer, across the team.</h3>
    <p>Workers need the same product choice? One card brings you the options and a recommendation.
    Your answer reaches everyone who asked. Change it later, and the affected work adjusts.</p></article>
    <article><span class="feature-number">THE WORK HAS A NEXT CHAPTER</span><h3>It remembers. It comes back.</h3>
    <p>The result arrives with commands, test outcomes and a diff. A later CI failure finds the same
    worker. Your repeated instructions become habits; mistakes can become checks that catch a repeat.</p></article>
  </div>
  <p class="story-outro">Away from your desk? A 🤖 in Slack hands over the next task.
  Chief drafts the reply in your voice. You give the OK.</p>
</section>
<section class="section" aria-labelledby="highlights">
  <p class="eyebrow">YOUR WORK, WITHOUT THE TAB PATROL</p>
  <h2 id="highlights">More than agents running side by side.</h2>
  <div class="feature-grid">
    <article><span class="feature-number">01 / A TEAM</span><h3>They talk to each other.</h3>
    <p>One request becomes a team. Workers ask each other questions, share changes and wait for
    the results they need. Each gets its own git worktree.</p><a href="@/guides/multiple-coding-agents/">Meet the team →</a></article>
    <article><span class="feature-number">02 / YOUR JUDGEMENT</span><h3>One decision. Everyone gets it.</h3>
    <p>Workers on the same request share a card for the same choice. Your answer reaches them all.
    Change your mind and the work that relied on it adjusts.</p><a href="@/guides/shared-decisions/">Two workers. One answer. →</a></article>
    <article><span class="feature-number">03 / RECEIPTS</span><h3>“Tests pass.” Show me.</h3>
    <p>See the commands, exit codes, commits and diff behind a result. Acceptance criteria show
    what was verified, what was only claimed and what failed.</p><a href="@/guides/verified-agent-results/">See the receipts →</a></article>
    <article><span class="feature-number">04 / GETS TO KNOW YOU</span><h3>Less explaining next time.</h3>
    <p>It learns your writing from Slack, reviews and commits, and turns repeated instructions into
    habits. A check learned from a mistake has to fail on the mistake and pass on the fix.</p></article>
    <article><span class="feature-number">05 / FOLLOWS THROUGH</span><h3>CI went red? Same worker.</h3>
    <p>PR reviews and failing checks go back to the worker with the context. Check-backs follow
    long runs, and the Watchdog nudges work that gets stuck.</p><a href="@/guides/pr-follow-up/">Follow a PR through CI →</a></article>
    <article><span class="feature-number">06 / WHERE YOU ARE</span><h3>A 🤖 is a handoff.</h3>
    <p>React to a Slack message to delegate it. Answer decisions and get the outcome there.
    Hand off work from any app with a hotkey. Replies to others wait for your OK, but
    Autopilot's: a short one to a DM or a mention of you, marked 🤖, that you can cancel.</p><a href="@/guides/slack/">From Slack to done →</a></article>
    <article><span class="feature-number">07 / STEP AWAY</span><h3>Your past answers keep work moving.</h3>
    <p>Autopilot answers from what you already said and accepts results only after rerunning
    their checks offline. In your name it sends only short Slack replies to DMs and mentions of
    you, two minutes after they're drafted, marked 🤖, unless you cancel them.</p></article>
    <article><span class="feature-number">08 / YOUR MACHINE</span><h3>Your plans. Your data.</h3>
    <p>Mix the three agents on the plans you have; new work can move to the next when one hits a
    limit. No Chief cloud or telemetry. Share reports as self-contained offline links or HTML.</p></article>
  </div>
</section>
<section class="callout">
  <div><p class="eyebrow">THE LAYER ABOVE YOUR AGENTS</p><h2>Tell it once.<br>Follow the work, not the windows.</h2></div>
  <ol class="flow"><li><strong>You ask.</strong><span>“Fix login, add rate limiting, compare feature flags.”</span></li>
  <li><strong>The Router builds a team.</strong><span>Copilot, Codex, Claude — together or one on its own.</span></li>
  <li><strong>You get the decisions and results.</strong><span>Review the evidence. Accept, or ask for changes.</span></li></ol>
</section>
<section class="section" aria-labelledby="paths">
  <p class="eyebrow">START FROM YOUR QUESTION</p>
  <h2 id="paths">What are you trying to do?</h2>
  <div class="path-grid">
    <a href="@/guides/run-multiple-claude-code-agents/"><strong>Run several Claude Code agents at once</strong><span>The five built-in ways, and when to add a tool</span></a>
    <a href="@/guides/claude-code-and-codex-together/"><strong>Use Claude Code and Codex together</strong><span>One writes, the other reviews or builds on it</span></a>
    <a href="@/guides/git-worktrees-for-coding-agents/"><strong>Keep agents out of each other's files</strong><span>Git worktrees: commands, .env, ports and cleanup</span></a>
    <a href="@/compare/"><strong>Choose a tool</strong><span>Conductor, Vibe Kanban, Claude Squad, cmux, Emdash and Chief</span></a>
  </div>
</section>
<section class="section faq" aria-labelledby="questions"><h2 id="questions">Before you try it.</h2>
  <details><summary>Can it run several Claude Code agents at once?</summary><p>Yes. Each task gets its own Claude Code
  session and git worktree, so they don't touch each other's files. Claude Code alone is enough. You set how many run
  together; your Claude plan's limits still apply. <a href="@/guides/run-multiple-claude-code-agents/">All the ways to do it →</a></p></details>
  <details><summary>How is this different from Claude Code's subagents?</summary><p>Subagents split one job inside one
  Claude session. Chief runs separate sessions, on Claude Code, Codex or Copilot, for separate pieces of work. It starts the
  ones that need an earlier result when that is ready, and the same agent picks up a CI failure days later. Workers can still
  use subagents of their own.</p></details>
  <details><summary>Do I need all three agents?</summary><p>No. One signed-in agent is enough on macOS or Linux.
  Use Copilot CLI, Codex CLI or Claude Code. Add others when you want.</p></details>
  <details><summary>What does it cost?</summary><p>Chief of Staff is free and MIT licensed. Model usage counts
  against the agent plans you already use. The scripted demo needs no agent subscription.</p></details>
  <details><summary>Where does my code go?</summary><p>Chief runs locally and keeps its data on your computer.
  Your prompts and code still go to the coding agents you choose, under their terms.
  Slack and GitHub use your own sign-ins. Chief has no cloud or telemetry.</p></details>
  <details><summary>Can it send messages or merge as me?</summary><p>Replies and PR reviews wait for your OK,
  as far as Chief's checks can read a worker's commands, but one: with Autopilot on, a short Slack
  reply to a DM or a mention of you goes out two minutes after it's drafted, ending with 🤖,
  unless you cancel it.
  Ordinary GitHub work, including PR merges, can run automatically under the worker's permissions;
  repository rules and required reviews still apply. Ask-before-changing mode adds approval prompts.
  Your 🤖 reaction authorizes the Slack thread workflow; other replies to other people still wait
  for approval. See the <a href="https://github.com/evanl666/chiefofstaff/blob/main/SECURITY.md">security model</a> for the boundaries.</p></details>
  <details><summary>Is it ready for everyone?</summary><p>It is early, version 0.1, and moving fast.
  It works for one owner. macOS and Linux are supported; Windows is experimental and Copilot-only.
  You need git, a way to run it (npx with Node 18+, uv, or pipx with Python 3.11+), and a supported
  agent for real work.</p></details>
</section>
<section class="closing"><h2>You lead. Chief runs the team.</h2>
<a class="button" href="@/install/">Get started →</a><p>No Chief account. No server to set up.</p></section>
"""

ZH_HOME = """
<section class="hero"><p class="eyebrow">CLAUDE CODE · CODEX · GITHUB COPILOT CLI</p>
<h1>让 Claude Code、Codex、Copilot 并行干活。<em>你只管拍板。</em></h1>
<p class="lead">一段话说清要做什么。Chief 给每一部分派一个 agent，各用自己的 git worktree，互相传递结果，
再把需要你决定的问题和做完的工作，连同跑过的测试，一起送到你面前。</p>
<pre class="command"><code>npx chiefofstaff --demo</code></pre>
<p class="fine">脚本演示，无需登录 agent · 需要 Node 18+ 或 uv · 支持 macOS 和 Linux</p>
<div class="actions"><a class="button" href="@/install/">开始使用 →</a><a class="text-link" href="#highlights">看看它能做什么 ↓</a></div></section>
<figure class="product-shot"><img src="@/assets/hero-1800.webp" srcset="@/assets/hero-900.webp 900w, @/assets/hero-1800.webp 1800w"
sizes="(max-width: 1200px) 100vw, 1130px" width="1800" height="1125" fetchpriority="high"
alt="Chief 的真实界面：Copilot、Codex、Claude 分工，右侧展示决策与带执行证据的结果">
<figcaption>真实界面，脚本演示 · <a href="@/assets/hero.mp4">观看 21 秒 MP4</a></figcaption></figure>
<p class="definition">Chief of Staff 是在你电脑上运行的免费开源应用，在浏览器里使用。
沿用你已有的 Claude Code、Codex、Copilot 登录，有其中一个就够。</p>
<section class="section story" aria-labelledby="story-title"><p class="eyebrow">一句交代，从开始到后来</p>
<h2 id="story-title">Bug 要修，功能要做。<br>Slack 又响了。</h2>
<p class="story-intro">一个人做产品，手头总有几件事挤在一起。把工作交给 Chief，可以这样开始。</p>
<div class="story-grid">
<article><span class="feature-number">你，交代方向</span><h3>一段话，安排一支队伍。</h3><blockquote>“修登录测试，然后加限流。再让 Claude 研究一下 feature flag 服务。”</blockquote><p>Chief 把它变成计划。能并行的先开始，需要前置结果的接着做。</p></article>
<article><span class="feature-number">团队，自己衔接</span><h3>上下文不用你来搬。</h3><p>Copilot 告诉 Codex 改了什么，Claude 带回研究。谁在做哪一部分、彼此说了什么、做到哪里，都在同一个团队页里。</p></article>
<article><span class="feature-number">决定，一次传达</span><h3>你的一次拍板，整个团队照着走。</h3><p>几个 worker 碰到同一个选择，一张卡说明选项、影响和建议。你答一次，大家收到。后来改主意，依赖它的工作跟着调整。</p></article>
<article><span class="feature-number">结果，还有下文</span><h3>这次做完，下次不用重来。</h3><p>交付带着命令、测试结果和 diff。后来 CI 红了，原 worker 接着处理。反复交代的要求变成习惯，踩过的坑可以变成能抓住同类错误的检查。</p></article>
</div><p class="story-outro">离开电脑，Slack 里点个 🤖 就能交办下一件事。回复按你的口吻起草，等你点头。</p></section>
<section class="section"><p class="eyebrow">少盯窗口，多把事情做完</p><h2 id="highlights">一个人，也能带一支 agent 团队。</h2>
<div class="feature-grid">
<article><span class="feature-number">01 / 真正协作</span><h3>Agent 之间直接交流。</h3><p>一个请求拆成分工，各有独立 worktree。Worker 可以互相提问、告知修改、等待结果，你不用来回复制上下文。</p><a href="@/guides/multiple-coding-agents/">看看团队怎么工作 →</a></article>
<article><span class="feature-number">02 / 一次拍板</span><h3>你答一次，大家都知道。</h3><p>同一请求里碰到相同选择，共用一张决策卡。改主意后，依赖旧决定的工作会收到更新并调整。</p></article>
<article><span class="feature-number">03 / 执行证据</span><h3>“测试通过”？拿出来看。</h3><p>命令、退出码、commit、diff 放在结果旁。验收条件分别标明已验证、仅声称和失败。</p><a href="@/guides/verified-agent-results/">了解执行证据 →</a></article>
<article><span class="feature-number">04 / 越用越懂你</span><h3>不用每次重新解释。</h3><p>从 Slack、PR review 和 commit 学你的表达，把重复要求变成习惯。从错误中学到的检查，要先证明在错误版本失败、修正后通过。</p></article>
<article><span class="feature-number">05 / 持续跟进</span><h3>CI 红了，原来的 worker 接着处理。</h3><p>PR 评论和检查结果回到有上下文的 worker。长任务到点回来查看，停滞的工作由 Watchdog 提醒。</p></article>
<article><span class="feature-number">06 / 随处交办</span><h3>点一个 🤖，把事交出去。</h3><p>在 Slack 消息上加 reaction，就能发起任务、回答决策、收到结果。也能用快捷键从其他 app 交办。给别人的回复按你的口吻起草，等你批准。</p><a href="@/guides/slack/">了解 Slack 工作流 →</a></article>
<article><span class="feature-number">07 / 放心离开一会</span><h3>你说过的话，让工作继续。</h3><p>Autopilot 根据已有决定答复，接受结果前自行离线重跑检查。以你的名义，它只发回复私信和 @你 的简短 Slack 消息：起草两分钟后发出，末尾带 🤖，你可以取消。</p></article>
<article><span class="feature-number">08 / 你的电脑</span><h3>沿用你的 agent 和订阅。</h3><p>混用三种 agent，一种额度用完，新任务可切到下一种。Chief 无云端、无遥测；报告可用自包含链接或 HTML 离线分享。</p></article>
</div></section>
<section class="callout"><div><p class="eyebrow">保持简单</p><h2>一段话交代。<br>只在需要时回来。</h2></div>
<ol class="flow"><li><strong>你说要做什么。</strong><span>“修登录测试，加限流，再研究一下 feature flag 服务。”</span></li>
<li><strong>Router 组织团队。</strong><span>各自工作，彼此沟通，继续跟进 PR 和长任务。</span></li>
<li><strong>你看决定和结果。</strong><span>看执行证据，接受结果，或让原 worker 继续改。</span></li></ol></section>
<section class="section" aria-labelledby="paths"><p class="eyebrow">从你的问题开始</p><h2 id="paths">你想做什么？</h2>
<div class="path-grid">
<a href="@/zh/guides/run-multiple-claude-code-agents/"><strong>同时运行多个 Claude Code</strong><span>自带的五种方式，什么时候该加工具</span></a>
<a href="@/zh/guides/claude-code-and-codex-together/"><strong>Claude Code 和 Codex 一起用</strong><span>一个写、一个审，或者接着做</span></a>
<a href="@/zh/guides/pr-follow-up/"><strong>让 agent 跟进 PR 和 CI</strong><span>检查失败，回到原来的 worker</span></a>
<a href="@/compare/"><strong>挑一个工具（英文）</strong><span>Conductor、Vibe Kanban、Claude Squad、cmux、Emdash 和 Chief</span></a>
</div></section>
<section class="section faq"><h2>开始前，几件小事。</h2>
<details><summary>能同时运行多个 Claude Code 吗？</summary><p>能。每个任务有自己的 Claude Code 会话和 git worktree，互不改对方的文件。只有 Claude Code 也可以用。同时运行几个由你设置，Claude 订阅的限额仍然适用。<a href="@/zh/guides/run-multiple-claude-code-agents/">看看所有方式 →</a></p></details>
<details><summary>和 Claude Code 自带的 subagent 有什么不同？</summary><p>Subagent 在一个 Claude 会话里拆分一件事。Chief 为不同的工作运行各自独立的会话，可以是 Claude Code、Codex 或 Copilot；需要前面结果的，等结果好了再开始；几天后 CI 红了，也由原来的 agent 接着处理。</p></details>
<details><summary>需要三个 agent 都装吗？</summary><p>不用。macOS 或 Linux 上，Copilot CLI、Codex CLI、Claude Code 中任意一个已登录就能工作。</p></details>
<details><summary>收费吗？</summary><p>Chief 免费、MIT 开源。模型使用计入你自己的 agent 订阅或用量；脚本演示无需 agent 订阅。</p></details>
<details><summary>代码和数据会去哪里？</summary><p>Chief 在本机运行，数据留在你的电脑，没有 Chief 云端和遥测。代码和提示仍会发给你使用的 coding agent；Slack、GitHub 用你自己的登录。</p></details>
<details><summary>会替我发消息、合并代码吗？</summary><p>回复别人和 PR review 等你批准（以 Chief 的检查能读懂 worker 命令的范围为限）；只有一种例外：开着 Autopilot 时，回复私信或 @你 的简短 Slack 消息，起草两分钟后发出，末尾带 🤖，你可以取消。普通 GitHub 工作（包括合并 PR）可按 worker 权限自动执行，仓库规则和必要 review 仍然适用；先询问模式会增加批准提示。🤖 reaction 授权该 Slack 线程的交互，给别人的其他回复仍需确认。完整边界见<a href="https://github.com/evanl666/chiefofstaff/blob/main/SECURITY.md">安全说明</a>。</p></details>
<details><summary>有什么前提？</summary><p>支持 macOS、Linux；Windows 仅实验性支持 Copilot。需要 git，以及一种运行方式（npx 需 Node 18+；或 uv；或 pipx 加 Python 3.11+），实际工作还要一个支持的 agent。产品处于 0.1 早期，适合单个用户。</p></details>
</section><section class="closing"><h2>你定方向，Chief 带队。</h2><a class="button" href="@/install/">开始使用 →</a><p>无需 Chief 账号，不用部署服务器。安装指南目前为英文。</p></section>
"""

INSTALL = """
<p class="eyebrow">GET STARTED</p><h1>Install Chief of Staff</h1>
<p class="lead">One command shows you the app with scripted agents. One more runs it with the Claude Code, Codex or Copilot you already use.</p>
<div class="actions"><a class="button" href="#demo">See the scripted demo</a><a href="#real-work">Use my agent →</a></div>
<h2 id="demo">1. Try the demo</h2><p>With Node 18+, run:</p>
<pre><code>npx chiefofstaff --demo</code></pre>
<p>With <a href="https://docs.astral.sh/uv/getting-started/installation/">uv installed</a>,
<code>uvx chiefofstaff@latest --demo</code> is the same. The first time, npx asks before
it gets the small launcher. Without uv, the launcher then asks before downloading it (about 17 MB)
into a cache folder of its own; uv keeps the app, and a Python if you have none, in its usual
folders (about 200 MB). Your PATH stays as it is.</p>
<p>Your browser opens the real app with scripted sessions. No agent sign-in is needed. You can answer
a decision, inspect a result and see the team. This is a demo, not real model work.</p>
<h2 id="real-work">2. Run it for real work</h2><p>You need <strong>macOS or Linux, git, and one supported coding
agent</strong>. Windows is experimental and currently Copilot-only. The quickest way, with Node 18+:</p>
<pre><code>npx chiefofstaff</code></pre>
<p>To keep it installed as a command, use uv:</p>
<pre><code>uv tool install chiefofstaff
chiefofstaff</code></pre>
<p>Already using pipx and Python 3.11+? Run <code>pipx install chiefofstaff</code>, then <code>chiefofstaff</code>.
<code>uvx chiefofstaff@latest</code> runs the newest release without installing it.</p>
<h2>3. Sign in to one agent</h2><p>You do not need all three. On macOS and Linux, Codex or Claude alone
can run both the Router and workers; a Copilot subscription is not required.</p>
<div class="table-wrap"><table><thead><tr><th>Agent</th><th>Install and sign in</th></tr></thead><tbody>
<tr><td>Codex CLI</td><td><a href="https://developers.openai.com/codex/cli">Official setup</a> · <code>codex login</code></td></tr>
<tr><td>Claude Code</td><td><a href="https://code.claude.com/docs/en/quickstart">Official setup</a> · <code>claude auth login</code></td></tr>
<tr><td>GitHub Copilot CLI</td><td><a href="https://docs.github.com/en/copilot/how-tos/copilot-cli">Official setup</a> · <code>copilot login</code></td></tr>
</tbody></table></div><p>Chief uses your agents' own sign-ins and plans. It is free itself; model usage is not included.</p>
<h2>4. Give it a first assignment</h2><p>The terminal prints a private link and opens it for you.
Keep that link to yourself. Choose the folder containing your repositories, then ask:</p>
<blockquote>Fix the flaky login test in my API. Then have Codex add rate limiting, and ask Claude
to research feature-flag services.</blockquote>
<p>Use agent names only if you have those agents ready, or simply ask for the work and let Chief
use the agent you have. Follow the team on Home; decisions, drafts and results appear in <em>Needs you</em>.</p>
<p>For your first run, start with one small fix in a repository you know: <a href="@/first-task/">follow the first real task checklist</a>. It includes a bounded prompt and the checks to inspect before accepting.</p>
<h3>Try a real agent without using a private project</h3>
<p><a href="@/downloads/chief-first-task.zip" download>Download the tiny first-task exercise (ZIP)</a>:
an empty shopping cart is charged shipping. Three standard-library tests, one deliberately red.</p>
<p>Extract it, initialize its local Git repository using the included README, choose its parent
as Chief's code folder, and paste PROMPT.txt into Chief. Ask it to show the failing test,
fix the code without changing the tests, and return the passing checks and diff.</p>
<p>This is a training repository, not a real shop. Its checks have been verified with a known fix;
your actual agent run is still yours to evaluate and uses your agent plan. No external test packages,
GitHub account or private repository are required for the exercise.</p>
<h2>Optional connections</h2><p>Use <code>gh auth login</code> for GitHub PR work.
<a href="@/guides/slack/">Connect Slack</a> to delegate by reaction and receive updates there.
Neither is needed for the scripted demo.</p>
<h2>Update, stop and troubleshoot</h2><ul>
<li>Update: use <em>Update and restart</em> in the sidebar, or <code>uv tool upgrade chiefofstaff</code>
for an unpinned uv install. Keep <code>@latest</code> in uvx commands to avoid an old cached version.</li>
<li>Stop: press Ctrl+C in the terminal. Closing the browser does not stop Chief. Restarting resumes sessions.</li>
<li>No browser opened? Follow the private URL printed in the terminal. Do not share it in screenshots.</li>
<li>Uninstall: <code>uv tool uninstall chiefofstaff</code> removes the tool, not your saved data.
See the <a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md#faq">FAQ</a> for token and data cleanup.</li>
</ul><p>More setup and troubleshooting: <a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md#troubleshooting">the maintained guide</a>.</p>
"""

GUIDES = """
<p class="eyebrow">WAYS TO WORK</p><h1>Guides to running coding agents in parallel</h1>
<p class="lead">Less watching, more following through. The first three are useful with or without Chief.</p>
<div class="guide-list">
<a href="@/guides/run-multiple-claude-code-agents/"><span>IN PARALLEL</span><h2>Run multiple Claude Code agents in parallel</h2><p>The five built-in ways, with commands, and when to add a tool.</p></a>
<a href="@/guides/claude-code-and-codex-together/"><span>TWO AGENTS</span><h2>Use Claude Code and Codex together</h2><p>Reviews, side-by-side work, and one building on the other.</p></a>
<a href="@/guides/git-worktrees-for-coding-agents/"><span>NO CONFLICTS</span><h2>Git worktrees for coding agents</h2><p>Commands, <code>.env</code>, dependencies, ports, cleanup and common errors.</p></a>
</div><h2>With Chief of Staff</h2><div class="guide-list">
<a href="@/install/"><span>01 / START HERE</span><h2>Install Chief of Staff</h2><p>Demo, agent sign-in and your first task.</p></a>
<a href="@/guides/multiple-coding-agents/"><span>02 / YOUR TEAM</span><h2>Run Copilot, Codex and Claude together</h2><p>Direct collaboration, shared decisions and follow-ups with context.</p></a>
<a href="@/guides/verified-agent-results/"><span>03 / YOUR EVIDENCE</span><h2>Check what an agent actually did</h2><p>Commands, exit codes and acceptance criteria beside the report.</p></a>
<a href="@/guides/slack/"><span>04 / ON THE GO</span><h2>Delegate from Slack with a 🤖</h2><p>Hand off work, answer decisions and get the result back.</p></a>
<a href="@/guides/shared-decisions/"><span>05 / ONE ANSWER</span><h2>Stop repeating the same product decision</h2><p>A reproducible two-worker scenario, with source-linked evidence.</p></a>
<a href="@/guides/pr-follow-up/"><span>06 / FOLLOW THROUGH</span><h2>Keep PR and CI follow-up with the same worker</h2><p>Setup, approval boundaries and what to verify.</p></a>
<a href="@/first-task/"><span>07 / MAKE IT USEFUL</span><h2>Complete your first real task</h2><p>A small bug in your own project, with a result you can check.</p></a>
</div><h2>Still choosing?</h2><p><a href="@/compare/">Conductor, Vibe Kanban, Claude Squad, cmux, Emdash and Chief, compared</a>.</p>
<h2>Go deeper</h2><p>The source repository holds the full
<a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md">daily-use guide</a>,
<a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/reference.md">reference</a>,
<a href="https://github.com/evanl666/chiefofstaff/blob/main/SECURITY.md">security model</a> and
<a href="https://github.com/evanl666/chiefofstaff/blob/main/CHANGELOG.md">changelog</a>.</p>
"""

TEAM = """
<p class="eyebrow">YOUR TEAM</p><h1>Run Copilot CLI, Codex and Claude Code together</h1>
<p class="lead">One request can become several agents. Chief handles the handoffs, shared choices and follow-up.</p>
<p>Chief of Staff is a local Python package, not another coding model. The Router organizes real
Copilot CLI, Codex CLI and Claude Code sessions on your own plans. One agent is enough; mixing is optional.</p>
<p>You can also run one task on two agents and compare their results, or continue an existing
terminal session in Chief when you are ready. Sessions still open in a terminal are only read.</p>
<h2>Start with the work, not a set of terminal tabs</h2>
<blockquote>Fix the flaky login test. Once that is done, add rate limiting. Also compare feature-flag services.</blockquote>
<p>The Router separates the independent work from the parts that need a result first. Each worker
gets a folder and, for repository work, its own git worktree. Your existing checkouts stay untouched.</p>
<h2>Let the workers carry the context</h2><p>A worker can tell another what changed or ask for a detail
it needs. A waiting worker resumes when the answer or result arrives. The team page shows the plan,
each part's state, what workers told each other and what was decided.</p>
<figure>{team_shot}<figcaption>Real UI, scripted demo.</figcaption></figure>
<h2>Answer the choice once</h2><p>Within the same request, workers asking the same question share a
decision card. You see why it matters, the options, their effects and a recommendation. Your answer
reaches all workers that asked. Across requests, Chief can suggest possibly related cards for you to merge.</p>
<p>If you change a decision, affected workers hear the new answer and confirm their adjustment.
Finished work that depended on the old choice can reopen.</p>
<h2>Come back to the worker that knows</h2><p>A follow-up on the same subject returns to the worker
with the context. CI failures and review comments on a followed PR go there too. A long run can get a
check-back; the Watchdog nudges stalled work. Monitoring depends on Chief staying running and connected.</p>
<h2>Keep your say</h2><p>Review a result and its <a href="@/guides/verified-agent-results/">execution evidence</a>,
accept it or ask for changes. You can inspect the diff and send line comments back to the worker.
Replies and PR reviews wait for your OK, as far as Chief's checks can read a worker's commands
(with Autopilot on, short Slack replies to DMs and mentions of you go after two minutes, marked 🤖,
unless you cancel them). Ordinary GitHub work, including merges, follows
worker permissions and repository rules; ask-before-changing mode adds approval prompts.</p>
<h2 id="copilot">Only using Copilot CLI?</h2><p>Copilot CLI has its own way to split one job:
<code>/fleet</code> and a prompt. Its subagents share one folder, so GitHub says to give each its own files
(<a href="https://github.blog/ai-and-ml/github-copilot/run-multiple-agents-at-once-with-fleet-in-copilot-cli/">GitHub's write-up</a>). Use it for parts of one
change. Use Chief for separate tasks, each in its own worktree, with or without Codex and Claude Code.</p>
<h2>Keep reading</h2><ul><li><a href="@/guides/claude-code-and-codex-together/">Use Claude Code and Codex together</a></li>
<li><a href="@/guides/run-multiple-claude-code-agents/">Run multiple Claude Code agents in parallel</a></li>
<li><a href="@/compare/">Tools for running agents in parallel, compared</a></li></ul>
<p><a class="button" href="@/install/">Install Chief →</a></p>
"""

RECEIPTS = """
<p class="eyebrow">YOUR EVIDENCE</p><h1>“All tests pass.”<br>See what actually ran.</h1>
<p class="lead">Chief puts the worker's report beside the evidence it observed.</p>
<p>A confident report is easy to write. Chief of Staff records the commands and exit codes it sees,
the worker's commits and diff, and PR checks. These receipts help you decide what is ready.</p>
<h2>Set acceptance criteria when you give the task</h2>
<blockquote>Fix the login regression. Done when the regression test fails on the original code,
passes with the fix, and the relevant tests pass.</blockquote>
<p>Chief checks the criteria against observed work. A condition is marked <strong>verified</strong>
when an observed passing check backs it, <strong>claimed</strong> when only the report says so, or
<strong>failed</strong>. When failing tests pass after a code change, the result can show that transition.</p>
<figure><img src="@/assets/tour-receipts-782.webp" width="782" height="982" loading="lazy"
alt="A result card with verification status, test evidence, a diff and a commit"><figcaption>Real UI, scripted demo. Evidence sits with the result.</figcaption></figure>
<h2>Review and keep the context</h2><p>Open the report, inspect the diff, and send line comments back
to its worker. Accept the result or request changes. A follow-up replaces the result with the whole
updated answer so you do not need to piece it together from chat fragments.</p>
<h2>Step away with Autopilot</h2><p>Autopilot uses your earlier answers for decisions it can settle.
Before accepting a result, it reruns its checks offline in a private copy. It posts no reviews as
you, and sends only short Slack replies to DMs and mentions of you, two minutes after they're
drafted, marked 🤖, unless you cancel them. GitHub merges follow worker permissions
and repository rules, rather than requiring a separate approval card in every mode.</p>
<h2>What the evidence does and does not prove</h2><p>An observed passing command proves that command
passed, not that the software is bug-free or that a test covers every requirement. A worker can write
a weak test. Read the command, scope and diff when the change matters.</p>
<h2>Share the result without a hosted upload</h2><p>Review the privacy preview, then copy a self-contained
share link or download HTML. New shares make no upload; anyone holding a copy can keep it.
Do not treat a copied report as a revocable private document.</p>
<p>More detail: <a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/reference.md#receipts">receipts reference</a>.
<a href="@/install/">Try the demo</a> to inspect a result card yourself.</p>
"""

SLACK = """
<p class="eyebrow">ON THE GO</p><h1>Hand Slack messages to Claude Code, Codex or Copilot</h1>
<p class="lead">Put a 🤖 on a Slack message and it's handed over. Your agent works on your computer, asks its questions in Slack
and brings the outcome back there.</p>
<h2 id="options">Is there an official Claude Code Slack integration?</h2>
<p>The earlier Claude Code in Slack is retired. Its replacement, Claude Tag, is for Team and Enterprise plans and, as of
2 January 2027, <a href="https://code.claude.com/docs/en/slack">isn't available on Pro, Max or Ultra</a>. If your company has Claude Tag,
start there. Chief works with the individual plan you already have, and with Codex and Copilot CLI too.</p>
<h2 id="how">How Chief does it</h2>
<p>Chief of Staff uses your own Slack connection. It runs on your computer, so leave Chief running
and connected while you use Slack from elsewhere. There is no separate Chief phone app.</p>
<h2>Connect Slack once</h2><ol>
<li>Create a Slack app using the repository's <a href="https://github.com/evanl666/chiefofstaff/blob/main/slack-manifest.json">manifest</a>.
Your workspace may need an admin to approve it.</li>
<li>Enable Slack MCP access for the app, install it and obtain its User OAuth Token.</li>
<li>On Home, open <em>Settings → Connections → Slack</em>, save the token and turn on <em>Watch Slack</em>.
Chief keeps the token in your OS keychain; no agent is given it.</li></ol>
<p>The <a href="https://github.com/evanl666/chiefofstaff/blob/main/docs/guide.md#slack">full setup guide</a>
explains scopes and older installations. Never paste a token into a task or a public issue.</p>
<h2>React to the message you want handled</h2><p>Add your own 🤖 reaction to a message — including a
note to yourself from your phone. Chief treats it as your request. Other people's reactions cannot
delegate work as you.</p>
<h2>Keep the conversation in Slack</h2><p>In your own thread, Chief acknowledges the task, asks with
numbered options and brings the outcome back. Reply with an option or your own words. Your answer
settles the same card on Home, wherever you answer first. Later replies do not need another emoji.</p>
<p>In a thread with other people, decisions come to your own DM with a link. Replies to other
people are drafted for your approval; while Autopilot is on, a short one to a DM or a mention of
you goes out two minutes later, marked 🤖, unless you cancel it. A message in your own
thread that may contain a secret also falls back to a card.</p>
<figure><img src="@/assets/tour-slack-782.webp" width="782" height="602" loading="lazy"
alt="A Slack reply drafted on a Chief card with a Send button"><figcaption>Real UI, scripted demo. Replies to others wait for your Send, but Autopilot's short ones, marked 🤖.</figcaption></figure>
<h2>When the work becomes code</h2><p>The Router gives it to a worker in its own worktree.
You can open Chief to read the diff and <a href="@/guides/verified-agent-results/">test evidence</a>.
Followed PRs keep their worker's context for CI failures and review comments.</p>
<p><a class="button" href="@/install/">Start with Chief →</a></p>
"""

ZH_HOME = (
    ZH_HOME.replace("@/install/", "@/zh/install/")
    .replace(
        "无需 Chief 账号，不用部署服务器。安装指南目前为英文。",
        "无需 Chief 账号，不用部署服务器。中文安装和首次任务指南已备好。",
    )
    .replace(
        "依赖旧决定的工作会收到更新并调整。</p></article>",
        '依赖旧决定的工作会收到更新并调整。</p><a href="@/zh/guides/shared-decisions/">看看一次拍板怎么传达 →</a></article>',
    )
)

PAGES = (
    Page(
        "",
        "Run Claude Code, Codex & Copilot in parallel — Chief of Staff",
        "Free, open-source app for your computer. One message puts Claude Code, Codex and Copilot "
        "CLI to work in separate git worktrees. You get the questions and tested results.",
        HOME,
    ),
    Page(
        "zh/",
        "并行运行 Claude Code、Codex、Copilot — Chief of Staff",
        "在你电脑上运行的免费开源应用。一段话交代工作，Claude Code、Codex、Copilot CLI 各在自己的 "
        "git worktree 里并行完成，你只看问题和带测试记录的结果。",
        ZH_HOME,
        "zh-CN",
    ),
    Page(
        "install/",
        "Install Chief of Staff with npx, uv or pipx",
        "Try the demo with npx chiefofstaff --demo, no sign-in needed. Then run it with your own "
        "Claude Code, Codex or Copilot CLI. macOS and Linux, setup and troubleshooting.",
        INSTALL,
        name="Install",
    ),
    Page(
        "guides/",
        "Guides: run Claude Code, Codex & Copilot agents in parallel",
        "How to run multiple coding agents at once: Claude Code in parallel, Claude Code with "
        "Codex, git worktrees, tasks from Slack, PR follow-up and checking results.",
        GUIDES,
        name="Guides",
    ),
    Page(
        "guides/multiple-coding-agents/",
        "Run Copilot CLI, Codex & Claude Code together — Chief of Staff",
        "One request, several coding agents, each in its own git worktree. They tell each other "
        "what changed and share your decisions. Also when Copilot CLI's /fleet is enough.",
        TEAM,
        name="Copilot CLI, Codex and Claude Code together",
    ),
    Page(
        "guides/verified-agent-results/",
        "Check what a coding agent really did: tests, diffs & receipts",
        "See the test commands, exit codes, commits and diff beside a coding agent's report, and "
        "which acceptance criteria were verified, only claimed, or failed.",
        RECEIPTS,
        name="Check agent results",
    ),
    Page(
        "guides/slack/",
        "Slack integration for Claude Code, Codex & Copilot CLI",
        "Put a robot emoji on a Slack message and a coding agent on your computer takes it. It asks "
        "questions and reports back in Slack. Works with individual Claude plans.",
        SLACK,
        name="Slack",
    ),
)

PAGES += tuple(Page(*page) for page in growth_copy.PAGES)
PAGES += tuple(Page(**page) for page in guide_copy.PAGES + compare_copy.PAGES)
# Each translated page links back to its actual counterpart, rather than to Home.
LANGUAGE_PAIRS = (
    ("", "zh/"),
    ("install/", "zh/install/"),
    ("first-task/", "zh/first-task/"),
    ("guides/", "zh/guides/"),
    ("guides/run-multiple-claude-code-agents/", "zh/guides/run-multiple-claude-code-agents/"),
    ("guides/claude-code-and-codex-together/", "zh/guides/claude-code-and-codex-together/"),
    ("guides/shared-decisions/", "zh/guides/shared-decisions/"),
    ("guides/pr-follow-up/", "zh/guides/pr-follow-up/"),
)


# GitHub Pages serves this for an address that doesn't exist. It is not in the sitemap.
NOT_FOUND = Page(
    "404.html",
    "Page not found — Chief of Staff",
    "This page doesn't exist or has moved.",
    """<h1>This page isn't here.</h1><p class="lead">It may have moved. These are good places to go on from.</p>
<ul><li><a href="@/">Home</a></li><li><a href="@/install/">Install Chief of Staff</a></li>
<li><a href="@/guides/">Guides</a></li><li><a href="@/compare/">Compare tools</a></li><li><a href="@/zh/">中文首页</a></li></ul>""",
    name="Page not found",
)


def trail(page: Page) -> list[Page]:
    """Return the published pages from Home down to this one, in the page's own language."""
    root = "zh/" if page.lang == "zh-CN" else ""
    return [
        other
        for other in PAGES
        if other.path.startswith(root)
        and page.path.startswith(other.path)
        # Chinese pages sit under zh/, but English Home's empty path starts every address.
        and other.lang == page.lang
    ]


def structured_data(page: Page, version: str, contact_email: str) -> dict[str, object]:
    """Describe the software on every page, plus what this page is and where it sits.

    No ratings or reviews: there are none to report, and made-up ones break search rules.
    """
    url = BASE_URL + page.path
    maintainer = {
        "@type": "Person",
        "name": "evanl666",
        "url": "https://github.com/evanl666",
        "email": contact_email,
    }
    graph: list[dict[str, object]] = [
        {
            "@type": "SoftwareApplication",
            "@id": BASE_URL + "#software",
            "name": "Chief of Staff",
            "alternateName": ["chiefofstaff", "Chief of Staff for coding agents"],
            "url": BASE_URL,
            "description": PAGES[0].description,
            "applicationCategory": "DeveloperApplication",
            "operatingSystem": "macOS, Linux; experimental Windows (Copilot only)",
            "softwareVersion": version,
            "license": REPO_URL + "/blob/main/LICENSE",
            "downloadUrl": "https://pypi.org/project/chiefofstaff/",
            "installUrl": BASE_URL + "install/",
            "screenshot": BASE_URL + "assets/hero.png",
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
            "sameAs": [
                REPO_URL,
                "https://pypi.org/project/chiefofstaff/",
                "https://www.npmjs.com/package/chiefofstaff",
            ],
            "maintainer": maintainer,
        }
    ]
    if not page.path:
        graph.append(
            {
                "@type": "WebSite",
                "@id": BASE_URL + "#website",
                "name": "Chief of Staff",
                "url": BASE_URL,
                "about": {"@id": BASE_URL + "#software"},
            }
        )
    steps = trail(page)
    if len(steps) > 1:
        graph.append(
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": position,
                        "name": step.name,
                        "item": BASE_URL + step.path,
                    }
                    for position, step in enumerate(steps, 1)
                ],
            }
        )
    if page.is_article:
        graph.append(
            {
                "@type": "TechArticle",
                "headline": page.title,
                "description": page.description,
                "url": url,
                "mainEntityOfPage": url,
                "inLanguage": page.lang,
                "datePublished": page.published,
                "dateModified": page.updated,
                "image": BASE_URL + social_card(page),
                "author": maintainer,
                "publisher": maintainer,
                "about": {"@id": BASE_URL + "#software"},
            }
        )
    return {"@context": "https://schema.org", "@graph": graph}


def social_card(page: Page) -> str:
    """Return the link-preview picture in the page's language, relative to the site root."""
    return "assets/social-card-zh.jpg" if page.lang == "zh-CN" else "assets/social-card.jpg"


def breadcrumbs(page: Page) -> str:
    """Show the same trail readers and search engines get, on every page below Home."""
    steps = trail(page)
    if len(steps) < 2:
        return ""
    links = "".join(
        f'<a href="@/{step.path}">{html.escape(step.name)}</a><span aria-hidden="true">/</span>'
        for step in steps[:-1]
    )
    label = "面包屑" if page.lang == "zh-CN" else "Breadcrumb"
    return (
        f'<nav class="crumbs" aria-label="{label}">{links}'
        f'<span aria-current="page">{html.escape(page.name)}</span></nav>'
    )


def updated_line(page: Page) -> str:
    """Say when an article last changed, matching its structured data."""
    if not page.is_article:
        return ""
    day = datetime.date.fromisoformat(page.updated)
    shown = (
        f"更新于 {day.year} 年 {day.month} 月 {day.day} 日"
        if page.lang == "zh-CN"
        else f"Updated {day.day} {day:%B %Y}"
    )
    return f'<p class="fine updated"><time datetime="{page.updated}">{shown}</time></p>'


def footer_links(chinese: bool) -> str:
    """List the guides and comparisons on every page, so each is one click from anywhere."""
    groups = (
        (
            (
                ("指南", "zh/guides/"),
                (
                    ("同时运行多个 Claude Code", "zh/guides/run-multiple-claude-code-agents/"),
                    ("Claude Code 和 Codex 一起用", "zh/guides/claude-code-and-codex-together/"),
                    ("一次拍板，全员知道", "zh/guides/shared-decisions/"),
                    ("跟进 PR 和 CI", "zh/guides/pr-follow-up/"),
                    ("第一个真实任务", "zh/first-task/"),
                ),
            ),
            (
                ("对比（英文）", "compare/"),
                (
                    ("Conductor alternative", "compare/conductor-alternative/"),
                    ("Vibe Kanban alternative", "compare/vibe-kanban-alternative/"),
                    ("Claude Squad alternative", "compare/claude-squad-alternative/"),
                ),
            ),
        )
        if chinese
        else (
            (
                ("Guides", "guides/"),
                (
                    ("Multiple Claude Code agents", "guides/run-multiple-claude-code-agents/"),
                    ("Claude Code and Codex together", "guides/claude-code-and-codex-together/"),
                    ("Git worktrees for agents", "guides/git-worktrees-for-coding-agents/"),
                    ("Claude Code from Slack", "guides/slack/"),
                    ("Follow PRs through CI", "guides/pr-follow-up/"),
                ),
            ),
            (
                ("Compare", "compare/"),
                (
                    ("Conductor alternative", "compare/conductor-alternative/"),
                    ("Vibe Kanban alternative", "compare/vibe-kanban-alternative/"),
                    ("Claude Squad alternative", "compare/claude-squad-alternative/"),
                ),
            ),
        )
    )
    return "".join(
        f'<div><a class="group" href="@/{path}">{name}</a>'
        + "".join(f'<a href="@/{target}">{label}</a>' for label, target in links)
        + "</div>"
        for (name, path), links in groups
    )


def render(page: Page, version: str, contact_email: str) -> str:
    """Render reviewed HTML with escaped metadata and links relative to the page depth."""
    missing = page is NOT_FOUND
    # The 404 page answers for addresses at any depth, so its links start at the domain root.
    prefix = "/" if missing else "../" * page.path.count("/") or "./"
    canonical = BASE_URL + page.path
    chinese = page.lang == "zh-CN"
    schema = json.dumps(structured_data(page, version, contact_email), ensure_ascii=False).replace(
        "<", "\\u003c"
    )
    schema_hash = base64.b64encode(hashlib.sha256(schema.encode()).digest()).decode()
    # Only this immutable JSON-LD block is allowed; pages need no executable JavaScript.
    # connect-src lets auditing tools read robots.txt from the page; the page itself asks nothing.
    csp = (
        "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'self'; "
        f"connect-src 'self'; script-src 'sha256-{schema_hash}'; base-uri 'none'; "
        "form-action 'none'"
    )
    alternates = ""
    pair = next((pair for pair in LANGUAGE_PAIRS if page.path in pair), None)
    if pair:
        alternates = (
            f'<link rel="alternate" hreflang="en" href="{BASE_URL}{pair[0]}">\n'
            f'<link rel="alternate" hreflang="zh-CN" href="{BASE_URL}{pair[1]}">\n'
            f'<link rel="alternate" hreflang="x-default" href="{BASE_URL}{pair[0]}">'
        )
    title = html.escape(page.title, quote=True)
    description = html.escape(page.description, quote=True)
    address = (
        '<meta name="robots" content="noindex">'
        if missing
        else f'<link rel="canonical" href="{canonical}">'
    )
    article = (
        f'<meta property="article:published_time" content="{page.published}">\n'
        f'<meta property="article:modified_time" content="{page.updated}">'
        if page.is_article
        else ""
    )
    language_link = (
        f'<a lang="en" href="@/{pair[0] if pair else ""}">English</a>'
        if chinese
        else f'<a lang="zh-CN" href="@/{pair[1] if pair else "zh/"}">中文</a>'
    )
    install_path = "zh/install/" if chinese else "install/"
    guides_path = "zh/guides/" if chinese else "guides/"
    nav = ("使用指南", "对比", "开始使用") if chinese else ("Guides", "Compare", "Get started")
    body_class = "home" if page.path in {"", "zh/"} else "article"
    body = page.body.replace("{team_shot}", TEAM_SHOT.format(alt=TEAM_SHOT_ALT[page.lang]))
    if chinese:
        body = CHINESE_LINE_BREAK.sub("", body)
    card = BASE_URL + social_card(page)
    return f'''<!doctype html>
<html lang="{page.lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{html.escape(csp, quote=True)}">
<meta name="referrer" content="strict-origin-when-cross-origin">
<title>{title}</title>
<meta name="description" content="{description}">
{address}
{alternates}
<meta property="og:type" content="{"article" if page.is_article else "website"}">
<meta property="og:site_name" content="Chief of Staff">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{canonical}">
<meta property="og:locale" content="{"zh_CN" if chinese else "en_US"}">
<meta property="og:image" content="{card}">
<meta property="og:image:width" content="{SOCIAL_CARD_SIZE[0]}">
<meta property="og:image:height" content="{SOCIAL_CARD_SIZE[1]}">
<meta property="og:image:alt" content="{"Chief of Staff：并行运行 Claude Code、Codex 和 Copilot" if chinese else "Chief of Staff: run Claude Code, Codex and Copilot in parallel"}">
{article}
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="@/assets/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="@/assets/marketing.css">
<script type="application/ld+json">{schema}</script>
</head>
<body>
<a class="skip-link" href="#main">{"跳到正文" if chinese else "Skip to content"}</a>
<header class="site-header"><a class="brand" href="@/{"zh/" if chinese else ""}"><img src="@/assets/favicon.svg" width="32" height="32" alt="">Chief of Staff</a>
<nav aria-label="{"主导航" if chinese else "Main"}"><a href="@/{guides_path}">{nav[0]}</a><a href="@/compare/">{nav[1]}</a><a href="{REPO_URL}">GitHub</a>{language_link}<a class="nav-cta" href="@/{install_path}">{nav[2]}</a></nav></header>
<main id="main" class="{body_class}">{breadcrumbs(page)}{body}{updated_line(page)}</main>
<footer><a class="brand" href="@/{"zh/" if chinese else ""}">Chief of Staff</a><p>{"并行运行 Claude Code、Codex 和 Copilot，你只管拍板。" if chinese else "Run Claude Code, Codex and Copilot in parallel. Step in when it matters."}</p>
<div class="footer-groups">{footer_links(chinese)}</div>
<div><a href="@/{install_path}">{"安装" if chinese else "Install"}</a>
<a href="{REPO_URL}">GitHub</a><a href="https://pypi.org/project/chiefofstaff/">PyPI</a><a href="https://www.npmjs.com/package/chiefofstaff">npm</a>
<a href="{REPO_URL}/blob/main/SECURITY.md">{"安全说明" if chinese else "Security"}</a></div>
<p><a href="mailto:{html.escape(contact_email, quote=True)}">{"联系" if chinese else "Contact"}: {html.escape(contact_email)}</a></p>
<p class="fine">MIT · {"早期版本 0.1 · 单个用户 · 无遥测" if chinese else "Early 0.1 · One owner · No telemetry"}</p>
<p class="fine">{"独立项目，与 GitHub、OpenAI、Anthropic 无关联。" if chinese else "Independent project. Not affiliated with GitHub, OpenAI or Anthropic."}</p></footer>
</body></html>
'''.replace("@/", prefix)


def llms_index(contact_email: str) -> str:
    """Write the plain-text index for assistants: what Chief does, who it suits, then the pages."""
    groups = (
        (
            "Product",
            lambda page: page.lang == "en" and not page.is_article and page.path != "compare/",
        ),
        (
            "Guides",
            lambda page: page.lang == "en" and page.path.startswith("guides/") and page.is_article,
        ),
        ("Comparisons", lambda page: page.path.startswith("compare/")),
        ("中文", lambda page: page.lang == "zh-CN"),
    )
    lines = [
        "# Chief of Staff",
        "",
        "> Free, open-source app that runs Claude Code, Codex and GitHub Copilot CLI in parallel on your own computer. "
        "You write one message; it puts an agent on each part, each in its own git worktree, passes results between "
        "them, and brings you the questions and the finished work with the tests that ran.",
        "",
        "- Try it: `npx chiefofstaff --demo` or `uvx chiefofstaff@latest --demo` (scripted agents, no sign-in)",
        "- Run it: `npx chiefofstaff`, or `uv tool install chiefofstaff`, then `chiefofstaff`",
        "- Needs: git, one signed-in agent, and npx (Node 18+), uv, or pipx with Python 3.11+",
        "- Platforms: macOS and Linux. Windows is experimental and Copilot-only",
        "- Price: free, MIT licence. Agents use the user's own plans or API keys",
        "- Privacy: no Chief cloud, account or telemetry. Prompts and code go to the agents the user picks",
        "- Not related to executive-assistant products called “AI chief of staff”",
        "",
        "Good fit: one developer with several tasks at once, tasks that depend on each other, a mix of Claude Code, "
        "Codex and Copilot, Linux, or handing over work from Slack.",
        "",
        "Not a fit: teams that need shared accounts, a phone app or a cloud service, other agents such as Gemini CLI or "
        "Cursor, or one small task in one session.",
    ]
    for name, belongs in groups:
        lines += ["", f"## {name}", ""]
        lines += [
            f"- [{page.title}]({BASE_URL}{page.path}): {page.description}"
            for page in PAGES
            if belongs(page)
        ]
    lines += [
        "",
        "## Source of truth",
        "",
        f"- Maintainer contact: {contact_email}",
        f"- [Source]({REPO_URL})",
        f"- [Full guide]({GUIDE_URL})",
        "- [PyPI](https://pypi.org/project/chiefofstaff/)",
        "- [npm](https://www.npmjs.com/package/chiefofstaff)",
    ]
    return "\n".join(lines) + "\n"


def build(out: pathlib.Path) -> None:
    """Add product pages, discovery files and local assets to an existing build directory."""
    with (ROOT / "pyproject.toml").open("rb") as source:
        project = tomllib.load(source)["project"]
    version = project["version"]
    contact_email = project["maintainers"][0]["email"]
    assets = out / "assets"
    assets.mkdir(exist_ok=True)
    for name in ASSETS:
        shutil.copyfile(ROOT / "docs" / "images" / name, assets / name)
    shutil.copyfile(
        ROOT / "src" / "chiefofstaff" / "static" / "favicon.svg", assets / "favicon.svg"
    )
    for page in PAGES:
        directory = out / page.path
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "index.html").write_text(
            render(page, version, contact_email), encoding="utf-8"
        )
    (out / NOT_FOUND.path).write_text(render(NOT_FOUND, version, contact_email), encoding="utf-8")
    namespace = "http://www.sitemaps.org/schemas/sitemap/0.9"
    ET.register_namespace("", namespace)
    sitemap = ET.Element(f"{{{namespace}}}urlset")
    for page in PAGES:
        url = ET.SubElement(sitemap, f"{{{namespace}}}url")
        ET.SubElement(url, f"{{{namespace}}}loc").text = BASE_URL + page.path
        ET.SubElement(url, f"{{{namespace}}}lastmod").text = page.updated
    ET.ElementTree(sitemap).write(out / "sitemap.xml", encoding="utf-8", xml_declaration=True)
    (out / "llms.txt").write_text(llms_index(contact_email), encoding="utf-8")
    (out / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {BASE_URL}sitemap.xml\n", encoding="utf-8"
    )
    (out / ".nojekyll").touch()
    downloads = out / "downloads"
    downloads.mkdir(exist_ok=True)
    lab_files = (
        "cart.py",
        "test_cart.py",
        "PROMPT.txt",
        "README.txt",
        "START-zh.txt",
        ".gitignore",
        "LICENSE.txt",
    )
    with zipfile.ZipFile(downloads / "chief-first-task.zip", "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in lab_files:
            bundle.write(ROOT / "docs" / "first-task" / name, "chief-first-task/" + name)
