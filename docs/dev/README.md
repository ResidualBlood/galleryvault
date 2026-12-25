# GalleryVault 开发文档

> 接手开发者的入口。先读仓根 `AGENTS.md`（铁律 + 环境端口 + 限流数字），再按需读本目录。后端运行说明见 `backend/docs/DEVELOPMENT.md`，端点唯一清单见 `docs/api/README.md`。

| 文档 | 回答什么 |
| :--- | :--- |
| [architecture.md](architecture.md) | 模块划分、数据流、横切设计 |
| [backend-notes.md](backend-notes.md) | 后端里代码看不出来的事实：顺序的原因、外部站点的怪行为、失败过的做法 |
| [config.md](config.md) | 环境变量/配置项名称、默认值、能否在 UI 修改 |
| [conventions.md](conventions.md) | 写代码要遵守、能脚本校验的约定 |
| [goals.md](goals.md) | 项目定位、能力边界、非目标 |
| [pitfalls.md](pitfalls.md) | 真实踩过的坑（现象→根因→处置） |
| [release.md](release.md) | 构建/测试/CI/发布/回滚命令 |
| [testdata.md](testdata.md) | 测试数据放哪、脱敏与隔离约定 |
| [workflow.md](workflow.md) | 决策/开发记录/计划状态的写法 |

## 相邻文档

- 接口：`../api/README.md`（端点清单）+ `backend/docs/openapi.json`（机读契约）。
- 页面与样式：`../ui/README.md`。
- 运维：`../ops/README.md`。
- 用户向 wiki：`../wiki/`（中英成对）。
- 计划状态：`../plan/STATUS.md`、`../plan/ROADMAP.md`。
