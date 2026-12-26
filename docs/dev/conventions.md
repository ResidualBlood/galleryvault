# GalleryVault 开发约定

> 团队共享约定已写进项目根 `AGENTS.md`；本文件只登记“写代码时要遵守、能脚本校验”的约定与出处。

## 后端（`backend/`）

- **lint/格式化**：`ruff`（见 `backend/pyproject.toml` 的 `[tool.ruff]`）；测试容器内 `ruff check galleryvault/`。
- **本地钩子（可选）**：`scripts/hooks/` 里是模板，不自动安装，只带断链检查；在仓库根执行 `cp scripts/hooks/pre-commit.tmpl .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit`，`pre-push` 同理，删掉该文件即卸载。
- **类型与结构**：`.importlinter` 16 条契约，`test_p2_architecture` 钉死导入边界（领域包之间不得互相 import）。
- **生产代码禁止引用 `app.main` 除装配外的符号**（AGENTS.md），避免 import 时连带 DB/worker 副作用；AST 守卫 `backend/tests/test_no_main_facade.py`。
- **错误**：抛 `app/exceptions.py` 里的领域异常，不裸抛 `HTTPException`；错误体 `{detail, code}` 见 [models.md](../api/models.md)。
- **写文件用原子写**：`backend/galleryvault/fsutil.py` 共享一个原子 cache 写入器（commit `63f89af`）。
- **DB 会话**：只读路径用 `Depends(get_session)`；EH 网络请求前先释放 session，避免长事务占用连接。

## 前端（`frontend/`）

- **端点声明只放 `src/api/<domain>.ts`**，用 `ep("GET","/api/...")` 声明；ESLint 拒绝在 `src/api/` 之外出现裸 `/api/` 字面量（`frontend/README.md`「API client contract」）。
- **组件/样式**：只用 `--gv-*` token，禁裸色值/字面量 `font-size`/非 token 圆角；用 `<Icon name="...">` 不用 Unicode glyph；控件走 `src/components/ui/` 的尺寸阶梯。守门脚本 `frontend/scripts/check-design.mjs`（退出码 0）。
- **i18n**：文案按 feature 分 `src/locales/{zh,en}/<feature>.json`，键集必须一致（单测校验）；vue-i18n 构建期预编译。
- **测试钩子**：稳定 `data-testid`（`gallery-card`、`gv-page-header`、`gv-toolbar` 等），mock/real E2E 共用选择器。
- **提交前**：`npm run typecheck`、`npm run lint`、`npm run test:unit`、`npm run build`、`node scripts/check-design.mjs`、`node scripts/check-parity.mjs`。

## 通用

- **验证必须进测试容器**（测试栈 compose，:8200/:8201），不能只在宿主编译树报绿（AGENTS.md 铁律）；测试栈 `docker compose start`/`stop` 只启停常驻依赖、不占排队名额，重测试与重构建统一经 `test-run` 执行（见 `.test-run.json` 与 skill `galleryvault-maintenance`）。
- **完成态拆三截**：验证 → commit（只 commit，默认 `dev`）→ 发布（人授权才 push）。
- **文档**：权威源 `docs/wiki/`（中英成对）；dev 推送后由 `.github/workflows/sync-wiki.yml` rsync 到 wiki 仓，不直接改 wiki 仓。
- **凭据**：密码/cookie/token 不写进仓库、wiki、commit、PLAN 或任何被跟踪文档；值用 `op-run`/env 注入，只写“值放哪”。
