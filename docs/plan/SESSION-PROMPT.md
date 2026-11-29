# 新会话开场提示（GalleryVault）

> 在新会话按本文件开工；执行纪律、硬边界与完成态以仓根 `AGENTS.md` 为准，本文件只列差异项。不含凭据、内网地址、绝对路径。

## 开工

- 工作目录：仓库根（Monorepo：`backend/`、`frontend/`、`docs/`）。
- 确认 `git status` 无用户未提交改动；测试栈 `docker compose ps`。
- 读仓根 `AGENTS.md` 相关章节（按需 grep，不通读全文），加载 skill `galleryvault-maintenance`。

## 与 AGENTS.md 的差异

1. **依据分级**：事实源（代码、`docs/`、验收记录、git log）> 参考（`backend/docs/API.md`、`backend/docs/DEVELOPMENT.md`、`CHANGELOG.md` 与 `docs/plan/STATUS.md` 的发布记录只摘要点并写出处）> 仅历史（聊天、废弃方案不作依据）；冲突时按此序，无法判断写进 `docs/plan/OPEN-QUESTIONS.md`。
2. **汇报口径**：完成内容、验收结果与命令、缺口、下一步；不贴长日志，给产物路径。
3. **工单编号**：决策、缺口、待确认条目带编号，能回查到工单或记录（账号/API key 位置见项目记忆与本地 `redmine_token`，不写 URL/凭据值进文档）。

## 状态与下一步

- 当前状态以 `docs/plan/STATUS.md` 为准；待拍板以 `docs/plan/OPEN-QUESTIONS.md` 为准。
- 按任务书执行；复杂任务先建 PLAN（`.opencode/plans/PLAN-*.md`，gitignore）。

## 开工命令

```bash
git status
# 后端（测试容器内）：docker compose start；docker cp + pip install -e ".[dev]"
#   ruff check galleryvault/ && pytest -q -n 2 --cov=galleryvault --cov-fail-under=45
cd frontend && npm ci && npm run typecheck && npm run lint && npm run test:unit && npm run build
python3 scripts/check_doc_links.py --root .
```

现在从当前里程碑开始。
