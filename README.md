<p align="center">
  <img src="docs/assets/Personal-Mentor.gif" width="100%" alt="Personal Mentor">
</p>

<p align="center">
  <strong>让 Codex 当你的导师，陪你边做边学。</strong>
</p>

<p align="center">
  <a href="skills/personal-mentor/SKILL.md"><img alt="Codex Skill" src="https://img.shields.io/badge/Codex-Skill-218875?style=flat-square"></a>
  <a href="#快速开始"><img alt="Python 3.8+" src="https://img.shields.io/badge/Python-3.8%2B-407CB0?style=flat-square"></a>
  <a href="LICENSE"><img alt="License MITNC-1.0" src="https://img.shields.io/badge/License-MITNC--1.0-8259A6?style=flat-square"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#学习场景">学习场景</a> ·
  <a href="#学习记录">学习记录</a> ·
  <a href="#版本更新">版本更新</a>
</p>

## 一次只问一个问题

> **你**　`$personal-mentor` 为什么我只改了左上角，第一列却全变成了 1？
>
> ```python
> board = [[0] * 3] * 3
> board[0][0] = 1
> ```
>
> **导师**　先猜一下，`board[0] is board[1]` 会返回什么？
>
> **你**　我猜是 `False`，但跑出来是 `True`。三行其实是同一个列表？
>
> **导师**　对。外层的 `* 3` 让三行都指向了同一个列表。要让每行都独立，你会把创建列表的那一步放在哪里？

知道三行共享同一个列表，却写不出初始化代码时，导师会带你试写一行。若你还在想为什么三行会一起变，导师会先用一个小例子帮你看清它们指向哪里。

想自己试，就说「再给一点提示」。赶时间，也可以随时说「直接给我修好的代码，顺便解释原因」。

## 快速开始

支持 Windows、macOS 和 Linux。导师使用 Python 3.8+ 标准库。通过 [Skills CLI](https://github.com/vercel-labs/skills) 安装还需要 Node.js 22.20+ 和 npx。

**Windows** 可直接使用 PowerShell，运行 `py -3 --version` 确认版本。若已有 Python 3.8+ 但没有 `py`，把下文的 `py -3` 换成 `python`。在 Windows 上用 `npx.cmd` 调用 Skills CLI。要使用仓库中的最新修复，请展开下方 Git 安装步骤。

**1. 安装到 Codex**　已有安装请看[版本更新](#版本更新)，避免覆盖个人修改。

在 [GitHub Releases](https://github.com/Yijin-Chen17/PersonalMentor/releases) 发布 `v1.1.0` 后，可用以下命令安装该版本。首版发布前或需要修改源码时，使用下方的 Git 方式。

```sh
npx skills@1.13.1 add Yijin-Chen17/PersonalMentor@v1.1.0 -g -a codex -s personal-mentor
```

<details>
<summary>用 Git 安装或直接使用本地仓库（无需 Node.js）</summary>

已有本地仓库时，直接进入仓库根目录，跳过克隆步骤。

```sh
git clone https://github.com/Yijin-Chen17/PersonalMentor.git
cd PersonalMentor
```

在仓库根目录按系统选择一组命令，将源码链接到个人 [Skills 目录](https://developers.openai.com/codex/skills/)。安装后请保留这个仓库。

**Windows PowerShell** 使用本地 NTFS 目录联接（Junction），无需开启开发者模式。

```powershell
$skills = Join-Path $HOME '.agents\skills'
$target = Join-Path $skills 'personal-mentor'
$source = (Resolve-Path -LiteralPath '.\skills\personal-mentor' -ErrorAction Stop).Path
New-Item -ItemType Directory -Path $skills -Force | Out-Null
if (Test-Path -LiteralPath $target) {
    Write-Warning "目标已存在，未覆盖：$target"
} else {
    New-Item -ItemType Junction -Path $target -Value $source -ErrorAction Stop | Out-Null
    py -3 -B "$target\scripts\updater.py" version
}
```

**macOS 和 Linux** 使用符号链接。

```sh
mkdir -p "$HOME/.agents/skills"
target="$HOME/.agents/skills/personal-mentor"
if [ -e "$target" ] || [ -L "$target" ]; then
  echo "目标已存在，未覆盖：$target"
else
  ln -s "$PWD/skills/personal-mentor" "$target"
fi
```

</details>

**2. 在 Codex 对话里输入**

```text
$personal-mentor 带我读懂这个项目。先从入口文件开始，一次只问一个问题。
```

导师只在手动调用后生效。当前对话里可以说「暂停」「恢复」或「退出」。退出或新开对话后，再输入 `$personal-mentor` 即可。长对话建议启用[逐轮提醒和自动恢复](#记忆和会话恢复)，同一窗口可以直接回答或说「继续」。

## 学习场景

| 想做什么 | 试着这样说 |
| --- | --- |
| 读陌生项目 | 从登录按钮开始，带我追到后端校验密码的地方。 |
| 排查报错 | 这条测试单独跑能过，整套跑就失败。先帮我设计一个验证猜想的实验。 |
| 规划路线 | 我想自己接手上传模块。用这个项目安排一条学习路线，先补真正卡住我的基础。 |
| 练习算法 | 我想自己写二分查找。用一个边界用例考考我，先别给代码。 |
| 系统学习 | 给我做一节关于递归的交互式 HTML 短课，让我预测调用顺序，再附一页速查表。 |
| 调整教法 | 刚才画时间线比逐行读日志更容易懂。下次排查异步问题先这样试。 |
| 智能复习 | 今天只有五分钟。结合上传项目，挑一个值得再练的点，先别给答案。 |
| 接着上次学 | 继续上次的递归练习。换道题，看看我能不能独立写出终止条件。 |

**控制提示量**　说「只提问，别给代码」或输入 `/socratic`，就能进入严格提问模式。卡住时，用 `/hint` 要一点提示、`/concept` 听原理，或用 `/pseudocode` 看伪代码。后面三个简写默认只影响当前问题。

### 用科研材料学习

> `$personal-mentor` 带我判断这篇论文的对照是否公平。先给一个提示，等我答完再评价我的分析。

如果当前环境能找到 `research-mentor`，PersonalMentor 会按需查阅它的科研方法。单纯借用不会开启课题或读写课题记忆。没装也能用手头材料练习。

> `$personal-mentor` `$research-mentor` 仅这次。帮我审一下这份实验方案，再根据我写的理由评估我能否独立设计对照。

两者共同使用时，ResearchMentor 负责判断方案能检验什么，PersonalMentor 根据你实际做的部分给学习反馈。两者合并回复。明确调用 ResearchMentor 时，它默认会在明确的课题目录持续开启，例中的「仅这次」可避免开启。详见[科研协作规则](skills/personal-mentor/references/research-mentoring.md)。

## 学习记录

导师会区分「讲过」和「你已经能独立完成」。比如读完递归课件后，下次可以先做一道变式题。课件里的作答不会自动回传，你可以把解法贴回对话，让导师据此调整下一步。

**用 AI 做项目时，可以指定自己想学到哪一步。** 外围任务可以只练验收。日常项目默认练到能接手关键逻辑，明确要深入学习的核心内容则练到能独立实现。

> `$personal-mentor` 上传模块的代码是 AI 写的，我找到了重试时进度回退的原因。以后我想自己接手，帮我看看还差哪一步。

导师会分别看你如何验收、诊断、修改和指导 AI。你能发现错误，代码由 AI 修好，独立修改能力就留待验证。跨项目迁移和隔一段时间能否继续运用也分别记录。详见[判断依据与例子](docs/assessment.md)。

多阶段目标可以按项目成果规划[学习路线](docs/learning-paths.md)。比如排查重试故障时先练回调顺序，验证通过后接着修原问题。换仓库或新窗口后，调用 `$personal-mentor` 说「继续上传模块」，导师会根据最新表现重新选择下一步。

导师会根据[教学反馈](docs/teaching-reflection.md)调整讲法。你可以问「为什么这次先画图」「哪些教法对我有用」或说「撤销这条判断」。日常教学只调整个人学习数据，不改写任何 Skill。

[本机数据保护](docs/local-data.md)会在首次修改时备份旧档，将教学扩展移到 `profile-meta.json`。可以说「检查学习数据」「备份现在的进度」或「预览昨天的恢复点」。旧版可以读主档，不能管理新版扩展和本地恢复点。多窗口建议使用同一新版。

[间隔复习](docs/review.md)会根据你独立展示过的能力选择时机。你可以说「今天该复习什么」「换个场景考我」或「这个 API 以后不用考」。日常只在合适的任务里穿插一项，不在后台发提醒。

学习记录、画像、路线和课件默认保存在本机 `~/.personal-mentor/`，不同项目可以接着学。要更换目录，将 `PERSONAL_MENTOR_HOME` 设为项目和 Skill 目录之外的绝对路径。

Windows 默认目录为 `%USERPROFILE%\.personal-mentor`。在 PowerShell 中可用 `$env:PERSONAL_MENTOR_HOME = 'D:\学习资料\导师'` 为当前进程和之后启动的子进程指定目录。手动通过管道传中文时，按[数据保护指南](skills/personal-mentor/references/data-safety.md)设置 UTF-8。

| 你的要求 | 导师的处理 |
| --- | --- |
| 「这次别记」 | 本次不写入学习数据。 |
| 「这次别用历史」 | 本次跳过历史记录的读取和更新。 |
| 「为什么觉得我不熟悉递归？」 | 展示判断依据。你可以要求纠正或遗忘这条记录。 |

## 记忆和会话恢复

可以问「之前哪些项目遇到过类似的重试问题」「从最初到现在，我解释重试的能力有什么变化」「这个判断依据的是哪次作答」。导师先取当前任务需要的内容，再查跨主题经验，必要时回到原始证据。已完成的目标、已解决的误区和被替代的结论可单独回查。

不同窗口共享学习资料，分别保存教学模式、阶段和任务指针。本线程保存的离线要求会保留到你明确解除，暂停或退出也不会自动解除。新对话仍需显式调用。下列两项按需启用，基础功能只使用 Python 标准库。

- **逐轮提醒和自动恢复**。UserPromptSubmit 在每次提交时运行一次本机检查，仅向当前已激活的导师线程提供简短提醒。SessionStart 在重开或压缩后提醒核对任务。两者都不保存消息、不打开对话转录、不联网。提醒无法保证模型每轮都遵循指导。未启用时可以在原对话手动调用导师接续。
- **本地语义检索**。已有 fastText 文本词表时可在本机建立词表索引。默认使用关键词，缺少可用词向量时自动回退。索引不保存个人学习内容。

在仓库根目录运行。使用其他安装位置时将脚本路径替换为长期保留的安装路径。

```sh
python3 -B skills/personal-mentor/scripts/session.py config
```

Windows 在 PowerShell 中运行 `py -3 -B .\skills\personal-mentor\scripts\session.py config`。请在使用 Hook 的机器上生成配置，以便记录本机的解释器和脚本路径。

1. 上述命令只打印配置。将其中两组处理器合并到用户的 `$CODEX_HOME/hooks.json`（默认 `~/.codex/hooks.json`）。保留其他处理器，旧版已有同一 SessionStart 时原位更新，避免在 config.toml 和 hooks.json 重复注册。
2. 在 Codex CLI 中打开 `/hooks`，按[官方说明](https://developers.openai.com/codex/hooks/#review-and-trust-hooks)核对路径并信任这两项。改动处理器后可能需要重新审阅。也可以在此单独禁用。
3. 在要学习的窗口调用一次 `$personal-mentor`。需要排查时，请导师在该窗口运行 `session.py show` 核实 active、阶段和单元。普通终端没有对应的线程标识。暂停或退出后普通提交不再收到教学提醒。

详见[记忆与会话指南](skills/personal-mentor/references/memory.md)、[会话接续设计](docs/session-continuity.md)和[记忆设计与限制](docs/memory.md)。

## 跨设备同步

两台电脑可以分开学习，需要时再说「用 SSH 和 laptop 比对学习数据，先告诉我哪些会变化」。双方都要装有支持同一同步协议的源码，且已有可信的 SSH 登录配置。默认只预览，不后台连接。

三种系统都能发起同步。远端默认使用 POSIX shell 和 `python3`。远端是 Windows 时，每次都加 `--remote-windows`，并确保远端 SSH 使用 `cmd.exe` 且能运行 `py -3`。

**从旧版升级时，请先把两端都更新到支持同步协议 2 的版本。** 无须删除原有索引或重新配对。

独立新增的证据、笔记和课件可以双向合并。同一份笔记被两端修改时，导师会先让你看差异、选保留哪份。明确遗忘会清理对端相应的历史版本。连接中断后重新比对。

详见[操作指南](skills/personal-mentor/references/sync.md)和[设计与限制](docs/ssh-sync.md)。

## 版本更新

激活导师时，每 24 小时最多自动检查一次 GitHub 稳定版。发现新版会附上主要变化和发行链接，**确认后才会安装**。离线或检查失败时照常学习。

| 在对话里说 | 导师会做什么 |
| --- | --- |
| 「你现在是什么版本？最近改了什么？」 | 查看本地版本和[更新日志](skills/personal-mentor/CHANGELOG.md)，无需联网。 |
| 「检查更新」 | 立即查询最新稳定版，即使今天已经检查过。 |
| 「更新导师」 | 升级到刚才提示的版本。还没选定版本时，先展示变化并等你确认。 |
| 「跳过这个版本」 | 停止提醒这一版。手动检查仍可查看，下个新版会再次提醒。 |

升级后新开对话，再次调用 `$personal-mentor`。如果仍显示旧版，重启 Codex。更新状态保存在数据根目录的 `system/update-state.json`，与画像、学习记录和课件分开。

<details>
<summary>从旧版迁移、手动更新与本地修改保护</summary>

- **旧版没有更新脚本**。如果按旧 README 创建了软链接，先在原仓库用 `git status` 确认工作区干净，再用 `git pull --ff-only` 同步 `main`，取得更新脚本。独立复制的旧版请先把整个旧目录备份到 Skills 目录外，再按快速开始安装。
- **Skills CLI 全局安装**。升级时会比对本地文件和已发布版本，再用 CLI 安装确认的标签并校验文件。检测到个人修改时停止。直接运行 `skills update` 会跟踪原来固定的标签，跨版本升级请用导师或下方命令。
- **Git 符号链接或目录联接安装**。只支持指向官方仓库 `main` 分支的个人安装。升级会将整个仓库快进到指定发布标签。工作区有改动或分支分叉时，请先自行处理。

也可在终端运行下面的命令。先检查，再把最后一行的 `vX.Y.Z` 换成你确认的新版号。

```sh
updater="$HOME/.agents/skills/personal-mentor/scripts/updater.py"
python3 "$updater" version
python3 "$updater" check
python3 "$updater" update --confirm vX.Y.Z
```

Windows PowerShell 使用以下命令。

```powershell
$updater = Join-Path $HOME '.agents\skills\personal-mentor\scripts\updater.py'
py -3 -B $updater version
py -3 -B $updater check
py -3 -B $updater update --confirm vX.Y.Z
```

</details>

## 参与开发

- [对话规则](skills/personal-mentor/SKILL.md) · [教学决策表](skills/personal-mentor/references/teaching-decisions.md) · [Codex 配置](skills/personal-mentor/agents/openai.yaml)
- [项目指导](skills/personal-mentor/references/project-mentoring.md) · [课程设计](skills/personal-mentor/references/lesson-design.md) · [学习者画像](skills/personal-mentor/references/learner-profile.md)
- [能力与目标](skills/personal-mentor/references/mastery.md) · [画像脚本](skills/personal-mentor/scripts/learner_profile.py) · [测试用例](tests/)
- [更新指南](skills/personal-mentor/references/updates.md) · [升级脚本](skills/personal-mentor/scripts/updater.py)

### 测试与评估

在仓库根目录运行以下命令，测试只使用临时合成数据。第一条运行回归测试，第二条还会回放五年学习经历并测量上下文开销。

```sh
python3 -B -m evals test
python3 -B -m evals full
```

Windows 在 PowerShell 中运行 `py -3 -B -m evals test` 和 `py -3 -B -m evals full`。其余评估命令也将 `python3` 换为 `py -3`。

教学规则变化时，可用 `python3 -B -m evals prepare` 生成独立场景，交给现有 Codex Agent 按需作答和复核。不自动调用模型 API。未评审时 full 会明确显示 pending。详见[评估方案及严格验收命令](docs/evaluation.md)和[行为用例](evals/behavior.jsonl)。

连续带练可用 `python3 -B -m evals dialogue prepare` 启动[多轮教学评估](docs/multi-turn.md)。在同一条导师对话中逐轮测试，核对换讲法、撤提示、独立变式、原任务验收和暂停恢复。

**发布稳定版**　同步修改 [VERSION](skills/personal-mentor/VERSION)、[更新日志](skills/personal-mentor/CHANGELOG.md) 和安装命令中的版本号。测试通过后，从同一提交创建 `vX.Y.Z` 标签并发布为 GitHub 最新正式 Release，正文写入本版变化。仅推送 `main` 或创建标签不会触发更新提醒。

## 许可

本项目的原创部分采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE) 许可。第三方材料沿用各自的许可，详见[第三方声明](THIRD_PARTY_NOTICES.md)。
