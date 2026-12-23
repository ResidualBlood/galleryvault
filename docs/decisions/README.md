# 决策记录

> 一条决定一个文件，只新增、不就地改写结论。命名 `<YYYY-MM-DD>-<短名>.md`，短名用英文小写与连字符。

## 何时单独记录

- 用户拍板、改变默认值 / 接口 / 行为口径、难以回退的决定。
- 小决定在开发记录里一句话带过。

## 字段（YAML front matter，键名固定）

| 字段 | 取值 |
|---|---|
| `status` | `proposed` / `accepted` / `superseded` |
| `date` | `YYYY-MM-DD` |
| `decider` | `user` / `maintainer` / `team` / 姓名 |
| `source` | 用户原话要点、工单号、评审记录 |
| `tickets` | 外部工单/来源编号或链接数组，可为 `[]`；只写编号或 URL，不写凭据 |
| `supersedes` | 旧决策文件名数组，可为 `[]` |
| `superseded_by` | 新决策文件名，生效中为 `null` |

## 正文结构

`# 一句话标题`，然后依次是 `## 背景`、`## 决定`、`## 理由与备选`、`## 影响`、`## 确认方式`、`## 更多信息`。外部系统的决定在 `tickets` 写编号或链接，不写凭据。

## 取代关系

被推翻时不删旧文件：旧文件 `status` 改 `superseded`、`superseded_by` 指向新文件；新文件在 `supersedes` 列出旧文件。只允许改状态与取代关系。

## 索引与并行

- `docs/decisions/INDEX.md` 由 opencode 的 `project_docs.py`（project-bootstrap 技能脚本）按需生成；本仓当前未生成，以目录内文件为准。
- 文件名带日期与短名，不用顺序编号；并行分支各写一个文件，合并不会冲突。
