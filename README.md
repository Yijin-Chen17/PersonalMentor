# Personal Mentor

给 Codex 使用的个人导师。默认通过提问带你推理，也可以直接讲解、指导项目或生成带练习的 HTML 课程。

## 使用

完整的 Skill 位于 [skills/personal-mentor/](skills/personal-mentor/SKILL.md)。按 [Codex 的 Skill 目录约定](https://developers.openai.com/codex/skills/)，要在不同项目中共用同一份源码，可以在仓库根目录执行以下命令。目标路径已存在时请先检查已有安装。

```sh
mkdir -p "$HOME/.agents/skills"
target="$HOME/.agents/skills/personal-mentor"
if [ ! -e "$target" ] && [ ! -L "$target" ]; then
  ln -s "$PWD/skills/personal-mentor" "$target"
fi
```

在要学习的对话里手动调用，换窗口后再次调用。

```text
$personal-mentor 带我读懂这个项目的请求流程，一次只问一个问题。
```

画像工具使用 macOS 或 Linux 上的 Python 3.8+ 标准库。学习数据默认保存在 `~/.personal-mentor/`，可通过 `PERSONAL_MENTOR_HOME` 指向仓库外的绝对路径。

## 维护

- [SKILL.md](skills/personal-mentor/SKILL.md) 定义对话规则，[agents/openai.yaml](skills/personal-mentor/agents/openai.yaml) 配置 Codex 显示和手动调用。
- [references/](skills/personal-mentor/references/) 存放教学指南和记录格式，文件名用小写字母和短横线。
- [scripts/](skills/personal-mentor/scripts/) 存放运行脚本，[tests/](tests/) 存放仓库测试。Python 文件名使用小写字母和下划线。
- [NOTICE.md](skills/personal-mentor/NOTICE.md) 收录上游来源和许可，随 Skill 一起分发。

在仓库根目录运行测试，测试数据写入临时目录。

```sh
python3 -m unittest discover -s tests -v
```
