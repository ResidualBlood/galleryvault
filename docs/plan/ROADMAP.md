# galleryvault 路线与里程碑

> 里程碑按顺序推进；出口建议包含“文档已更新”。修订时保留历史行，不删旧记录。已完成批次来自 git log，未标注日期者标“未核实”。

## 里程碑

| ID | 目标 | 完成标准 | 状态 |
|---|---|---|---|
| M0 | 建仓与文档骨架 | 根 `AGENTS.md` 有项目事实；`docs/README.md` 应有文档表已登记；基础检查命令可跑 | 已完成 |
| M1 | 前端 Vue3 重写并逐页打磨 | 旧前端删除，SPA 上线；parity/审计通过（`37d675a`，2026-11-13） | 已完成 |
| M2 | 后端加固 B1–B11 | 下载⇄入库、换 GID、冷存储还原、查重合表、领域拆包 + 导入契约（`e58a59c`，2026-11-15） | 已完成 |
| M3 | 领域重构 T9–T11 | reading/maintain/library/cold 拆包、task_runs 裁剪、saved searches 迁移 | 已完成 |
| M4 | 文档与 wiki 更新 + v4 骨架填充 | wiki 对齐 dev 真实功能、截图重拍并打码、`docs/` 骨架填成真实内容；2026-11-29 全仓文档对照代码巡检精简、HANDOFF 退役（决策 `docs/decisions/2026-11-29-docs-single-source.md`） | 已完成 |

填写规则：完成标准写成“可执行、可核对”的句子；状态只用 `未开始 / 进行中 / 已完成 / 已放弃`。

## 本阶段预算与可砍范围

- 本阶段：文档更新（wiki + `docs/` 骨架 + 截图），本地提交不 push；push 由主控授权。
- 必保范围：`docs/wiki/` 中英成对、`docs/screenshots/` 重拍打码、`docs/api/` 真实端点与机读契约 `backend/docs/openapi.json`。
- 可砍范围：无（本轮为文档补齐，不砍业务）。

## 风险与缓解

| 风险 | 影响 | 触发信号 | 缓解 | 责任人 |
|---|---|---|---|---|
| 截图泄漏私人信息 | 公开仓库泄露 | 打码遗漏 | 逐张自检 + privacy 检查不新增命中 | 本轮会话 |
| 文档编造事实 | 主控抽查打回 | 无 `文件:行` 出处 | 只写可指到代码/文档的事实，查不到写“未核实” | 本轮会话 |

## 待办池（未排期）

来源：已删除的本地计划 `PLAN-round2` / `PLAN-backend-hardening` / `PLAN-frontend-rewrite` 的推迟项，2026-11-29 按代码核对仍未落实。排期时再拆任务，先复核现状。

| 项 | 现状证据 |
|---|---|
| 下载 `asyncio.to_thread` 取消后线程仍续写 | `backend/galleryvault/services/` 内 `to_thread` 调用无取消语义 |
| 普通删除级联丢阅读历史 | 无独立阅读日志表，`db/models.py` 仅 `ReadingProgress`（依赖 gallery） |
| 旧查重表未 DROP | `db/models.py` 仍有 `duplicate_records`、`favorite_duplicate_ignores` 模型 |
| 冷库修复脚本无入口 | `backend/scripts/` 无 `repair_cold_archives.py` |
| 测试便利逻辑泄漏进生产代码 | `resolve_session`、`_is_mock_or_test_instance` 等仍广泛引用 |
| 原地页级修复（只补坏页）未做 | 现为整本重下止血 |
| 性能：默认列表 count 全扫、深分页、标题/uploader/收藏排序索引 | 未见对应迁移 |
| 下载/限流响应 `Retry-After` | 仅登录限流接线（`app/routers/auth.py`） |
| 阅读器全屏跳页浮层、webtoon 虚拟化、pointerup 翻页 | `frontend/src/views/reader/` 未见实现 |
| `ThumbnailError: unsupported image format` 卡缩略图 | 成因未复现 |
| 噪声 token（`[Digital]`、`[完全版]`）未剔除 | gallery-dedup 噪声表与 `services/series.py` `_NOISE_BRACKETS_RE` 均未含 |
| 前端产品项：评论/评分、在线进度并入本机、原图在线阅读与 MPV、SSE/WebSocket 进度、离线阅读、伴侣脚本移动端 | 均未实现 |

已决定不做：查重 `parent_gid` 链方案；翻页 `COUNT(*) OVER()`（见 `docs/decisions/legacy-decisions.md`）。

## 实现历史

- 2026-11-13：前端重写上线（`37d675a`）。
- 2026-11-15：后端加固 B1–B11（`e58a59c`）。
- 2026-11-14 起：T3–T11 领域重构与功能（跨 GID 查重 UI、冷存储过滤、归档还原等，git log）。
- 2026-11-20：v4 项目上下文迁移（`d7bd74a`）；部署示例占位符（`9a6d600`）。
- 2026-11-21：文档与 wiki 更新 + v4 骨架填充。
- 2026-11-29：全仓文档巡检精简、CHANGELOG 压缩、HANDOFF 退役。
