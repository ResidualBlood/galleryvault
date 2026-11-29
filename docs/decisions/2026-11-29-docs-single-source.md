---
status: accepted
date: 2026-11-29
decider: user
source: 用户「对照当前代码巡检所有文档：删过时、改正保留、凝练精简便于定位代码」；范围与 CHANGELOG 压缩、删旧 PLAN 由用户拍板，结构由主控按审计结论定
tickets: []
supersedes: []
superseded_by: null
---

# 文档按“每类信息唯一出处”收敛，代码定位写路径+符号名

## 决定

1. 端点清单唯一出处 `docs/api/README.md`；端点语义/示例 `backend/docs/API.md`（同步为 wiki `API`）；机读契约只认 `backend/docs/openapi.json`，删除手维护的 `docs/api/galleryvault-api.yaml`。
2. wiki `Development` 页归后端（`sync-docs` 从 `backend/docs/DEVELOPMENT.md` 生成）；前端开发页改名 `docs/wiki/Frontend-Development.md` / `-EN.md`。
3. `docs/wiki/` 内部链接保持 GitHub wiki 裸页名（不带 `.md`）；docs-site 同步时由 `docs-site/scripts/wiki-links-to-md.py` 补后缀。`scripts/check_doc_links.py` 对 wiki 须在补后缀的副本上跑。
4. `docs/ui/design-system.md` 并入 `docs/ui/README.md`；`frontend/docs/design/DESIGN.md` 的 C 编号被源码引用，只改内容不重排。
5. 删除空壳 `docs/spec/requirements-index.md`、`docs/sources/README.md`；旧 PLAN 中仍有效的两条决定迁入 `docs/decisions/legacy-decisions.md`。
6. `CHANGELOG.md`：1.11.0 起逐字保留，更早版本保留标题、每版 1–3 条要点。
7. 文档中定位代码写“仓库相对路径 + 符号名”，不写行号。
8. 本地 `HANDOFF.md` 退役（用户「没有意义就无所谓，旧的可以删」）：完成记录改写 `docs/plan/STATUS.md`『最近完成批次』，打 tag 时写 `CHANGELOG.md`；避坑迁 `docs/dev/pitfalls.md`；旧计划推迟项迁 `docs/plan/ROADMAP.md`『待办池』；登录口令只存本机 local-credentials，不入库。
