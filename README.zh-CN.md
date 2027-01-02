<p align="center">
  <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/captain.svg" width="360" alt="船长：Chief of Staff 的小鸭子，五种状态：空闲、工作中、需要你、盯着、完成">
</p>

<h1 align="center">Chief of Staff</h1>

<h3 align="center">你的工程幕僚长：替你干得越多，就越像你。</h3>

<p align="center">
  <b>在一个页面里并行运行 Claude Code、Codex 和 Copilot CLI。</b>你说一次要做什么，每一部分都有自己的 agent 和 git worktree，它们互相告知改了什么，Chief 把每件事跟到底，只把需要你拍板的决定交给你。
</p>

<p align="center">
  <a href="https://pypi.org/project/chiefofstaff/"><img src="https://img.shields.io/pypi/v/chiefofstaff" alt="PyPI"></a>
  <a href="https://pypi.org/project/chiefofstaff/"><img src="https://img.shields.io/pypi/pyversions/chiefofstaff" alt="Python"></a>
  <a href="https://www.npmjs.com/package/chiefofstaff"><img src="https://img.shields.io/npm/v/chiefofstaff?label=npx" alt="npm"></a>
  <a href="https://github.com/evanl666/chiefofstaff/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/runs-on%20your%20machine-2ea44f" alt="跑在你自己的电脑上">
  <img src="https://img.shields.io/badge/telemetry-none-2ea44f" alt="没有遥测">
</p>

<p align="center"><a href="https://github.com/evanl666/chiefofstaff/blob/main/README.md">English</a> · <b>简体中文</b></p>

<p align="center"><a href="https://chiefofstaff-agent.com/zh/">官网</a> · <a href="https://chiefofstaff-agent.com/zh/install/">开始使用</a> · <a href="https://chiefofstaff-agent.com/zh/first-task/">第一个真实任务</a> · <a href="https://chiefofstaff-agent.com/zh/guides/">使用指南</a> · <a href="https://chiefofstaff-agent.com/compare/">同类对比（英文）</a> · <a href="mailto:liut9012@outlook.com">联系</a></p>

<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.png">
    <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.gif" width="900" alt="一句话变成一个团队，分别跑在 Copilot、Codex 和 Claude 上；一个 worker 告诉另一个它改了什么；只有一张决定卡片来找你；结果凭证据验收">
  </picture>
  <br>
  <sub>真实界面的 demo 模式，21 秒。<a href="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/hero.mp4">高清版（MP4）</a></sub>
</p>

<p align="center">
  <b>一个跑在你自己电脑上的 Python 包。</b>它的数据留在你电脑上的一个文件夹里：没有服务器、没有账号、没有遥测。你的代码和提示词只发给你本来就在用的编程 agent。
</p>

<p align="center">
  <b>看证据，不听自述</b> · <b>一个问题，一张卡片</b> · <b>底线写在代码里，不靠嘱咐</b> · <b>本地运行，没有遥测</b>
</p>

## 10 秒上手

```bash
npx chiefofstaff --demo   # 脚本模拟的 agent：不用登录，什么都不离开你的电脑
npx chiefofstaff          # 正式使用：先登录 Copilot CLI、Codex CLI 或 Claude Code 之一
```

装了 uv？`uvx chiefofstaff@latest --demo` 是同一个应用。第一次运行时，`npx` 会先问你要不要下载启动器；没有 uv 的话，启动器会再问一次，然后把 uv（约 17 MB）下载到它自己的缓存文件夹。`pipx run chiefofstaff --demo` 也行。浏览器会自己打开。

## 它能做什么

1. **越来越像你，也从自己的错误里学。** 它从你的 Slack 消息、PR review 和 commit 里学你的写法，把你反复提的要求变成习惯。worker 修好一个失败的测试后，它会提出一条检查，并在两个版本上验证过（有错的版本失败、修好的版本通过），再交给你启用。
2. **会互相沟通的团队。** 一个请求拆成几部分，每部分有自己的 agent 和 git worktree。worker 之间直接互相告知、互相提问，等彼此的结果，共享你做过的决定；团队页面实时显示计划。也可以让同一个任务在两个 agent 上各跑一遍，并排比较。
3. **每件事跟到底。** 帮你推着 PR 往前走：CI 挂了或有人留了 review 意见，同一个 worker 准备好修复或回复，等你点头。它跟着的讨论和 PR 有新动静直接交给对应的 worker，长时间的任务会定时回来看，Watchdog 会推一把卡住的工作。
4. **在哪都能找到它。** 在 Slack 消息上点 🤖，这个讨论串就成了你和它的对话：它先说一声在办，用带编号的选项问你，最后把结果贴在那里。只认你自己的表情和回复。在任何 app 里按快捷键就能发任务；你不在电脑前时，需要你的事会送到你那里（比如 Slack 私信）。
5. **只有决定来找你。** 一个问题，一张卡片，答一次，问过的 agent 都收到。每个结果都附带证据，而不是自述：它跑了哪些命令、退出码、diff。要走开一会儿？打开 *Autopilot*：它只根据你已经说过的话作答，并且要自己离线重跑一遍检查，才验收结果。
6. **需要你的，只等你点一下。** 日常的 GitHub 工作（PR，包括合并、CI、issue、私有仓库）worker 以你的身份直接做（选了 *Ask before changing things*，其中一些也要等你，比如合并）；批准 PR、以你的身份评论或回复、推到不是它建的仓库的 `main`、强推或删除别人的分支、删除仓库或 release、公开发布、发布包、删除你的主文件夹和改安全设置，会在卡片上等你点 *Allow once*（或在那个 worker 的对话里回一句“可以”；有些卡片还有 *Allow for this task*：这个任务里同类操作、同一个仓库不再问）。不过，这以底线能读懂的命令为限：用它看不出的方式喂给 shell 的代码，或者用某些别的写法指向你主文件夹的命令，可能直接运行（见 [Known limits](SECURITY.md#known-limits)）。它起草的 Slack 回复和 PR review，你说发才发；只有一种例外：开着 Autopilot 时，回复私信或 @你的简短 Slack 回复，起草两分钟后会替你发出，末尾带 🤖，你可以取消。底线写在代码里，不靠嘱咐，在每个 agent 上都一样；已知会打印你凭据的做法，只要它读得出来，就会拒绝。
7. **离线分享报告。** 先确认哪些私密内容要移除，再复制自包含链接或下载 HTML 文件。无需账号，不上传；收到副本的人可以一直保留它。
8. **基本功能。** Copilot CLI、Codex CLI、Claude Code 按任务混着用，用你已有的订阅；某个 agent 用到上限时，新任务在下一个上开始。能接着做你在终端里开的 session。跑在你自己的电脑上，开源（MIT）。

## 你不用再做的事

| 以前 | 用了 Chief of Staff |
| --- | --- |
| 盯着五个终端标签页，看哪个 agent 卡住了 | 一个对话框。每个任务实时显示进行到哪一步；卡住的会被推一把 |
| 在 agent 之间来回复制上下文 | worker 之间直接告诉对方改了什么 |
| 同一个问题回答三个 agent | 一张卡片，你答一次，问过的 worker 都收到 |
| 相信“测试全过了” | 证据：它跑了哪些命令、退出码、提交和 diff |
| 把 Slack 上的请求贴给 agent，再把答案贴回去 | 点 🤖：讨论串就是对话，结果直接贴在那里 |
| 每个 PR 都要回去看 CI 红没红、有没有新评论 | 修复或回复已在同一个 worker 里准备好，等你点头 |
| 每条回复、每个 review 从头写 | 用你的口吻起草，你说发才发 |
| agent 下午用到上限，活就停了 | 新任务在你有的下一个 agent 上开始 |

## 工作原理

<p align="center">
  <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/how-it-works.zh-CN.png" width="900" alt="找上你的事（你的话、Slack、GitHub、你让它盯着的来源、快捷键）交给 Router，Router 在 Copilot、Codex、Claude 上组织一组 worker；只有决定、草稿、带证据的结果和分享链接回到你这里">
</p>

你只跟一个 session 说话，也就是 Router。它拆开你的请求，为每一部分启动一个 worker，各有自己的文件夹和 git worktree，跑在你指定的 agent 上（没指定就用 Settings 里选的），并记住你做的决定。每个 worker 都是对应 agent 的真实 session（Copilot 的会出现在 `copilot --resume` 里）。session 之间的消息都由 Chief of Staff 标明发送者再转交，所以一条 Slack 消息冒充不了你。

## 看看界面

| | |
| --- | --- |
| <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-team.png" width="440" alt="团队页面：请求进展、计划、各部分之间说了什么、做了哪些决定"><br>**团队页面**：计划、各部分之间说了什么、你做了哪些决定 | <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-decision.png" width="300" alt="决定卡片：问题、为什么要决定、三个选项及含义、建议"><br>**一张决定卡片**：选项、各自的含义、建议 |
| <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-receipts.png" width="300" alt="带证据的结果：已验证、失败的测试变通过、改了一个文件、一个提交"><br>**证据**：已验证、失败的测试修好了、diff、提交 | <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-slack.png" width="300" alt="用你的口吻起草的 Slack 回复，带发送按钮"><br>**你的口吻**：起草好的 Slack 回复，你同意才发 |
| <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-team-talk.png" width="440" alt="三个任务分别在 Copilot、Codex、Claude 上启动，一个 worker 告诉另一个它改了什么"><br>**一个请求，三个 agent**：一个 worker 告诉另一个它改了什么 | <img src="https://raw.githubusercontent.com/evanl666/chiefofstaff/main/docs/images/tour-share.png" width="440" alt="两种链接：离线浏览和在本机 Chief of Staff 中打开"><br>**分享报告**：报告就在链接中，不上传 |

## 安全与隐私

| 自己就会做 | 需要你点头 | 绝不：任何模式下，任何 worker 都不能 |
| --- | --- | --- |
| 在自己的文件夹和 git worktree 里干活；你自己的 checkout 原样不动 | 以你的名义发它起草的 Slack 回复、PR review（开着 Autopilot 时，回复私信或 @你的简短 Slack 回复，起草两分钟后发出，末尾带 🤖，可以取消） | 用底线知道的方式打印或交出你的凭据（`gh auth token`、git 的 credential helper、保存凭据的文件和钥匙串条目、打印整个环境）：检查的是命令的文字，因为它以你的身份运行，能读你能读的；用底线看不出的方式喂给 shell 的代码可能运行（见 SECURITY.md 的 *Known limits*） |
| 跑测试和构建；推送自己的 `chief/…` 分支；开、关 PR 和 issue，改 issue 和它自己的 PR；任务需要时合并任何 PR（仍由你的分支保护规则把关，除非 `--admin` 越过它）；启动、重跑和取消 CI；建私有仓库（包括它的 `main`） | 改不是它开的 PR（你自己仓库里你自己开的 PR，只改标题和描述不用等）、批准 PR、以你的身份发评论、回复或 review（卡片上显示它要说的话）、推到不是它建的仓库的 `main`、强推或删除别人的分支、删除仓库或 release、公开发布、以你的身份发布包或镜像、删除你的主文件夹、改安全设置：在卡片上点一次 *Allow once*，或在它的对话里回一句“可以”；以底线能读懂的命令为限（用它看不出的方式喂给 shell 的代码，或者用某些别的写法指向你主文件夹的命令，可能直接运行：见 SECURITY.md 的 *Known limits*） | 拿到你的 Slack token（任何 agent 都拿不到） |
| 读你允许它读的：你的代码、Slack、你的 agent 已有的工具；不确定就问你，不瞎猜 | 启用它学到的检查或个人简介，或你说过不到三次的习惯；选了 *Ask before changing things*，还有更多事要等你：强推别人的分支、`sudo` 及同类命令、GitHub 写操作、写到自己文件夹之外（认得出哪些写法，见 [SECURITY.md](SECURITY.md#known-limits)；其他写法属于那里写明的已知局限） | 运行写明要打印你的凭据的命令行，底线读不全的也一样（读不全的命令行，如果写明了底线把守的其他操作，比如 `npm publish`，就出一张卡片等你；什么都没写明就照常运行，就像脚本一样；命令行没写明的操作可能运行：见 SECURITY.md 的 *Known limits*） |

除此之外，worker 的运行方式和你自己开的 agent session 一样；想管得更严，在 Settings → General 选 *Ask before changing things*，或打开系统级沙箱。最后一列的底线无论怎么选都成立，在每个 agent 上都一样，以它能读懂的命令为限（见 [Known limits](SECURITY.md#known-limits)）。[SECURITY.md](SECURITY.md) 讲清楚了沙箱、Chief of Staff 和模型各自管住什么。

**数据留在你的电脑上。** Chief of Staff 是一个完全跑在你电脑上的 Python 包：没有服务器、没有账号、没有遥测，也没有它自己的云。它的数据（对话、任务、决定、它学到的关于你的东西）都存在你电脑上的数据文件夹里。会离开你电脑的只有这些，而且只去你本来就在用的地方：

- 你的代码和提示词，发给你在用的编程 agent（Copilot、Codex、Claude Code），按它们各自的条款；
- Slack 和 GitHub，用你自己的登录访问；
- 旧版 gist 分享链接仍使用 GitHub；新版链接不上传报告；
- 每天看一次 PyPI 上有没有新版本，不带任何关于你的信息（可以关掉）；
- 断网时，每 15 秒向你的编程 agent 的服务器发一个空请求，看网络恢复了没有。

## 它的位置

| | 擅长 | 还要你自己做的 |
| --- | --- | --- |
| 终端里的 coding agent | 一个任务，深入到你的代码库里 | 开每个 session、盯着它、搬运上下文、跟进 |
| 并行 agent 的面板 | 在多个 worktree 里同时开很多 session | 一个个盯、一个个回答、自己合并 |
| AI 编辑器 | 有 agent 在旁边一起写代码 | 一直待在编辑器里驱动它 |
| 给团队用的 bot 平台 | 替很多人处理来自 Slack、Linear、GitHub 的活 | 能不能信结果、谁能让它做什么、审批 |
| **Chief of Staff** | 你的 agent 之上的那一层：把它们组成团队，替你把事情跟到底 | 做决定 |

**先说清楚。** 还很早期（0.1），迭代很快。它只为一个人服务，就是你，不是团队的 bot。它不是 IDE：是一个本地网页，在你的编辑器和终端旁边。它支持三个 agent：Copilot CLI、Codex CLI 和 Claude Code。你不在电脑前时通过 Slack 找你，没有手机 app。

## 安装

Chief of Staff 是 PyPI 上的一个 Python 包，装在你自己的电脑上运行。需要 macOS 或 Linux（Windows 处于实验阶段，只支持 Copilot）、Python 3.11+、git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 或 pipx，以及**一个** coding agent：[Codex CLI](https://developers.openai.com/codex/cli)、[Claude Code](https://docs.claude.com/en/docs/claude-code) 或 [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli)。在 macOS 和 Linux 上，只装 Codex 或只装 Claude Code 就能运行 Router 和 worker，不需要安装或订阅 Copilot。

```bash
uv tool install chiefofstaff && chiefofstaff
```

有 Node 18+ 的话，也可以不装别的，直接 `npx chiefofstaff` 运行最新版：它用你的 uv，没有就先问你再下载一个（uv 会自带 Python）。

你的 agent 已经登录的话，启动后就能用。还没登录，可以在 Home 点登录，也可以只运行自己那个 agent 的命令：`codex login`、`claude auth login` 或 `copilot login`。如果用 pipx，运行 `pipx install chiefofstaff`；也可以在单独的虚拟环境里 `pip install chiefofstaff`。装好后运行 `chiefofstaff`。

它通过终端里打印的私密链接在浏览器里打开。告诉它你的代码放在哪（比如 `~/workspace`），然后说你要做什么。可选：`gh auth login` 用来 review 和开 PR；在 Settings 里填 Slack user token（[怎么做](docs/guide.md#slack)）。更新：点侧边栏里的 **Update and restart**；未固定版本的 uv 安装也可以用 `uv tool upgrade chiefofstaff`。[旧版固定安装点更新后版本没变？](docs/guide.md#troubleshooting)

**卸载：** 先停掉它；如果在 Settings 里存过 Slack token，先把它删掉。然后 `uv tool uninstall chiefofstaff`（或者 `pipx uninstall chiefofstaff`），再删掉它的数据文件夹（启动时 `Data:` 那一行）、代码文件夹里的 `.chief/`，以及它下载的 Copilot runtime（macOS 上是 `~/Library/Caches/github-copilot-sdk`，Linux 上是 `~/.cache/github-copilot-sdk`）。详见 [FAQ](docs/guide.md#faq)（英文）。

## 了解更多

- [使用指南](docs/guide.md)：上手、概念、日常使用、agent、设置、排错（英文）
- [参考手册](docs/reference.md)：每个行为和设置的细节（英文）
- [安全](SECURITY.md) · [架构](docs/ARCHITECTURE.md) · [更新日志](CHANGELOG.md)

<details>
<summary><b>常见问题</b></summary>

**它会取代 Copilot、Codex 或 Claude Code 吗？** 不会。它用你自己的登录和订阅来运行它们，每个 worker 都还是对应 agent 的真实 session。

**要花钱吗？** 它本身不收费。每个 agent 的用量算在你在那边的订阅里：Home 上显示每个任务用了多少 Copilot credits，Usage 里有每个 agent 的用量。

**它会以我的名义发消息或合并吗？** 合并会：worker 以你的身份开、改、关 PR 和 issue，并按你的分支保护规则合并任务需要合并的任何 PR（需要你批准的，等你批准后才会合并；你的账号有权限时，`--admin` 能越过这条）；选了 *Ask before changing things*，其中一些就要等你，比如合并。批准 PR，以你的身份评论、回复或 review，公开发布，推到不是它建的仓库的 `main`，删除仓库、release 或别人的分支，都要等你在卡片上点 *Allow once*，或在它的对话里回一句“可以”，以底线能读懂的命令为限（见 [Known limits](SECURITY.md#known-limits)）。它起草的回复和 review 要你在卡片上点头才会发出，只有一种例外：开着 Autopilot 时，回复私信、@你的消息或你交出去的讨论串的简短 Slack 回复，起草两分钟后会替你发出，末尾带 🤖，你可以取消（只有问候、感谢、说你稍后回复，或你为那段对话说过的原话；每天最多 20 条）。除此之外，Autopilot 不以你的名义发任何东西。还有一种同意不用点卡片：在 Slack 消息上点 🤖，就等于同意它以你的身份在那个讨论串里和你对话（说一声在办、在那里问你、贴出结果）。

**三个 agent 都要装吗？** 不用，任意一个就够。更多的可以在 Settings → Agents & models 里加，单个任务用 `@codex` 或 `@claude` 指定。

**可以用了吗？** 还很早期（0.1），迭代很快：会有不完善的地方，遇到问题请[提 issue](https://github.com/evanl666/chiefofstaff/issues)。

</details>

## 参与和许可

欢迎提 issue 和想法，参见 [CONTRIBUTING.md](CONTRIBUTING.md)。MIT 许可。Chief of Staff 是独立项目，与 GitHub、OpenAI、Anthropic 没有隶属关系，也不由它们制作；产品名称归各自所有者。
