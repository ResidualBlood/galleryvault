# galleryvault 文档总目录

> 按模块找文档。文档与代码同一提交，只写“为什么/怎么做”与代码入口；事实以代码与仓根 `AGENTS.md` 为准。

## 本地快速检查

在仓库根目录运行 `./scripts/check.sh`。使用 Bash 和 Node.js 22，无需 `npm install`。
脚本检查前端设计 token、源码样式和旧版 API 覆盖，首项失败后停止并返回该检查的退出码。

## 文档地图

| 读者 | 文档 | 路径 |
|---|---|---|
| 主控、全体 | 路线、当前状态、待决问题、交接提示 | `docs/plan/` |
| 全体 | 决策记录（一条决定一个文件） | `docs/decisions/` |
| 执行者、主控 | 开发记录（一个任务一个文件） | `docs/devlog/` |
| 接手开发 | 架构、配置项、约定、踩坑、发布、测试数据、记录写法 | `docs/dev/` |
| 集成方、开发 | 端点清单与字段；机读契约 | `docs/api/README.md`、`backend/docs/openapi.json` |
| 开发 | 规格：规则、数据模型、接口契约、验收断言、不做 | `docs/specs/` |
| 前端、设计 | 页面清单与设计 token | `docs/ui/` |
| 运维 | 安装、升级、备份、排障 | `docs/ops/` |
| 用户 | 使用说明（中英成对） | `docs/wiki/` |

## 约定

- 未到起写时机的文档只在任务书或 `docs/plan/` 登记，不预建空文件。
- 决策、开发记录与计划状态的写法见 [dev/workflow.md](dev/workflow.md)。
- `docs/decisions/`、`docs/devlog/` 的索引由 opencode 的 `project_docs.py`（project-bootstrap 技能脚本）按需生成；本仓当前未生成 `INDEX.md`，以目录内文件为准。
