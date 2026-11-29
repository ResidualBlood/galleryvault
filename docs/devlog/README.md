# 开发记录

> 一个任务 / 返修 / 热修一个文件，与代码同一提交。只记实际发生的事；未验证的如实写。

## 命名

`<YYYY>/<MM-DD>-<任务ID>-<短名>.md`；短名用英文小写与连字符。

## 何时写

- 有代码改动的任务建议写一条，返修与热修同样。
- 纯格式化、错别字可免；提交信息带 `[no-devlog]` 的纯文档改动可免。
- 未启用 `records` 的小工具用提交说明代替。

## 字段（YAML front matter，键名固定）

| 字段 | 说明 |
|---|---|
| `task` | 任务 ID |
| `date` | `YYYY-MM-DD` |
| `kind` | `feature` / `fix` / `chore` / `refactor` / `docs` |
| `source` | 来源：用户原话要点、任务单或评审记录 |
| `tickets` | 外部工单/来源编号或链接数组，可为 `[]`；只写编号或 URL，不写凭据 |
| `commits` | 短 SHA 数组，可为 `[]` |
| `decisions` | 相关决策文件名数组，可为 `[]` |
| `docs` | 同批更新的文档相对路径数组，可为 `[]` |
| `verified` | 实际跑过的 `命令 :: 结果`，可为 `[]` |
| `unverified` | 未验证项，可为 `[]` |

## 正文结构

`# <任务ID> <一句话>`，然后依次是 `## 改了什么`、`## 为什么`、`## 验证`、`## 缺口与后续`。外部系统的任务在 `tickets` 写编号或链接，不写凭据。

## 索引与运行态

- `docs/devlog/INDEX.md` 由 opencode 的 `project_docs.py`（project-bootstrap 技能脚本）按需生成；本仓当前未生成，以目录内文件为准。缺记录只告警、不阻塞合入。
- 运行态 `.opencode/{plans,state,local,tmp}` 不进 Git，worktree 里看不到；执行者只认已跟踪的 `docs/`、`AGENTS.md` 与任务单。
