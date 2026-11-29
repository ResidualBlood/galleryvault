# 记录与文档写法

> 过程记录与代码同一提交；决定当轮写下，不留在聊天、工单或本机记忆里。本文件只规定“写在哪、何时写”，执行纪律与硬边界以仓根 `AGENTS.md` 为准。

## 先确认

- 这条记录属于哪类：决策、开发记录、计划状态；不同类不混写。
- 是否已有同类文件：一个决定/任务一个文件，不追加到别人的文件里。
- 影响面：改默认值、接口或行为口径的，先写决策记录，再改代码。

## 决策

- 位置 `docs/decisions/<YYYY-MM-DD>-<短名>.md`，一条一个文件；字段与正文结构见 [decisions/README](../decisions/README.md)。
- 只有用户拍板、改变默认值/接口/行为口径、难以回退的决定才单独成文；小决定写进开发记录。
- 被推翻时保留旧文件，只改 `status` 与 `superseded_by`，新文件用 `supersedes` 指向旧文件。

## 开发记录

- 位置 `docs/devlog/<YYYY>/<MM-DD>-<任务ID>-<短名>.md`，一个任务一个文件，与代码同一提交；格式见 [devlog/README](../devlog/README.md)。
- 缺记录只告警、不阻塞合入；提交信息带 `[no-devlog]` 的纯文档改动可免。

## 计划与状态

- `docs/plan/ROADMAP.md`：里程碑、完成标准与依赖，出口含“文档已更新”。
- `docs/plan/STATUS.md`：当前状态、在飞、阻塞、下一步；长期规则不进这里。
- `docs/plan/OPEN-QUESTIONS.md`：需要拍板的事；`docs/plan/SESSION-PROMPT.md` 是交接开场提示。
- 编排用的运行态计划不进 Git；批次验收时把结论提升到上述文档与决策记录。

## 索引与运行态

- `docs/decisions/`、`docs/devlog/` 的索引由 opencode 的 `project_docs.py`（project-bootstrap 技能脚本）按需生成，本仓当前未生成 `INDEX.md`；冲突时重跑生成，不手工逐行合并。
- 运行态 `.opencode/{plans,state,local,tmp}` 不进 Git，worktree 里看不到；执行者只认已跟踪的 `docs/`、`AGENTS.md` 与任务单。
- 文件用绝对日期与英文短名命名，并行分支各写一个，合并不冲突。
