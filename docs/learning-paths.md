# 从真实目标倒推学习路线

假设你想接手上传模块，遇到重试后进度倒退。导师先看你能否用两次请求复现问题，再让你修复并验证多文件互不干扰。如果你已能解释回调乱序，就直接用现有证据核对第一步。若你只在搜索框里处理过乱序，先换成上传情境做一次短预测。测试工具的计时器用到再讲。

## 复用的设计

| 参考 | 用在这里 |
| --- | --- |
| [Wiggins 与 McTighe 的逆向设计，工作手册第 7 页](https://files.ascd.org/pdfs/publications/books/mctighe2004_intro.pdf#page=7) | 先定真实结果，再列可接受的证据，最后选练习。每一步都能解释对最终结果的贡献。 |
| [4C/ID 的真实任务和即时指导](https://www.4cid.org/about/) | 从可独立验证的小任务逐步走向完整项目。工具操作等程序性信息在需要时提供。没有项目时用接近真实用途的情境。 |
| [DeepTutor 的前置检查](https://github.com/HKUDS/DeepTutor/blob/514d192bbfa519726a69214016abbd80fce349e9/deeptutor/learning/prerequisite_check.py#L65-L109)和[返回原任务](https://github.com/HKUDS/DeepTutor/blob/514d192bbfa519726a69214016abbd80fce349e9/docs/pages/zh-cn/docs/learning-workspace/mastery.md#L43-L53) | 只沿当前任务明确依赖的步骤补缺，保留原任务。用已有个人表现和待复核记录决定怎么补。 |
| [DeepTutor 的稳定标识](https://github.com/HKUDS/DeepTutor/blob/514d192bbfa519726a69214016abbd80fce349e9/deeptutor/learning/outline_revision.py#L12-L36)和[依赖校验](https://github.com/HKUDS/DeepTutor/issues/1476) | 调序后保留同一步的验收。拒绝缺失引用、自依赖和环。 |
| [Moodle 的条件访问](https://docs.moodle.org/501/en/Conditional_activities) | 用必要前置的完成情况决定推荐顺序。用户随时可以跳到别处或要求直接交付。 |

## 实现边界

- **按需建路线。** 多阶段目标复用主题的 `MISSION.md`。只新增一份 `PATH.json`，保存有序步骤、依赖、当前要返回的项目步骤及验收摘要。精确到某道题或某次实验的断点仍放 `NOTES.md`。一次答疑、旧课程和单步练习可照旧使用。
- **按事实重算。** 每次读取都用现有 `mastery.progress` 核对本人动作、情境和待复核表现。导师对照原始证据验收具体结果，脚本记录验收条件及相关证据的摘要值。修改条件、纠正归因或遗忘证据后重新核对。其他能力的新增记录和单纯调序不会清空验收。
- **每次推荐一步。** 优先处理指定任务的未完成前置，从最深处可行动的那一步开始。补完沿原路返回。只要已有证据足够，导师可直接核验，避免重复出题。临时缺少一个提示就能解决的问题交给教学决策表。明确的长期目标变化仍须用户确认。
- **控制写入。** 路线和画像共用目录锁，各自维护版本。验收额外校验读取时的画像版本。跨窗口冲突时重读合并。两个文件分别原子写入，先保存事实，若中断则下次从待验收继续。只查看时保持只读。

## 如何验证

在临时目录模拟两个项目共用同一主题。验证依赖链回退和返回、跨情境短验证、辅助完成、用户改目标、证据纠正、并发冲突和旧主题只读。全部阶段验收后，导师仍需核对整体成果与原目标，脚本无法判断自然语言中的结果是否真实达标。运行方式见[路线操作指南](../skills/personal-mentor/references/learning-paths.md)和[测试](../tests/test_learning_path.py)。
