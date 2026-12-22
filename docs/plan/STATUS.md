# 当前状态

> 每批合入后由主控更新；只写当前事实，长期规则写进根 `AGENTS.md`。时间只写日期，不写“刚刚”“最近”。

- 更新日期：2026-11-29
- 当前分支 / HEAD：`dev`（文档巡检精简批次合入后，未 push）
- 最近完成批次（来源 git log / CHANGELOG / 决策）：
  - E 站风控：识别 IP 封禁并全局暂停、429/509 冷却、缺 GP 即停、带 `nw=1`（PR #54，`5e64360`，未打 tag；第 3 轮复核剩余 10 条经所有者豁免，已由 PR #55 `c130951` 修复；余三项只影响历史记录与恢复及时性，见 PR 描述）（2026-12-22）
  - 文档巡检精简：全仓文档对照代码校正、删空壳/手维护 yaml、wiki 前端开发页改名、CHANGELOG 压缩（2026-11-29，决策 `docs/decisions/2026-11-29-docs-single-source.md`）
  - 前端 modern-web-guidance 审查修复：模态迁原生 `<dialog>`、菜单键盘契约、Toast region/暂停/top layer、详情封面 fetchpriority（2026-11-27，决策 `docs/decisions/2026-11-27-native-dialog-overlays.md`）
  - Dependabot #44-#48 依赖下限合并（2026-11-27）
  - 修复保存设置后运行时 Cookie/Bot Token 被清空（2026-11-22，`c84d8af`）
- 进行中：发布本批到 dev/main 与生产（用户授权）
- 阻塞：—
- 下一步：网格首屏卡片 eager、阅读器当前页 fetchpriority、AppShell Popover 显式声明非菜单 role（后续可选）

## 在飞与阻塞

| 项 | 谁在做 | 开始日期 | 当前进展 | 解除条件 |
|---|---|---|---|---|
| — | — | — | — | — |

## 协同

- 本轮总协调：build 主控
- 冻结文件 / 互斥区：—

## 缺口

| 缺口 | 影响 | 何时补 | 记录位置 |
|---|---|---|---|
| `check_doc_links.py` 不识别 wiki 裸页名 | wiki 链接检查须在补 `.md` 的副本上跑 | 待定 | 决策 2026-11-29-docs-single-source |
| 真实 GID 换版 finalize E2E 未执行 | 换版迁移缺端到端证据 | 待定 | `e58a59c`（2026-11-15 后端加固） |
| Q9 超时默认值未对生产验证 | 生产超时行为未实证 | 待定 | `e58a59c`（2026-11-15 后端加固） |
| 容器内 test_cold_* + test_storage_usage 组合偶发 1 例 503 | 既有测试隔离问题 | 待定 | `e58a59c`（2026-11-15 后端加固） |
