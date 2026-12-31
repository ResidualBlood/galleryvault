# GalleryVault 构建与发布

> 命令清单；流程约束（默认不 push、完成态拆三截）见项目根 `AGENTS.md` 与 skill `galleryvault-maintenance`。

## 本地构建与验证

后端（`backend/`）：

```bash
cd backend
uv pip install --system -e ".[dev]"      # 或 pip install -e ".[dev]"
ruff check galleryvault/                  # lint
pytest -q -n 2 -p no:cacheprovider --cov=galleryvault --cov-fail-under=45
```

前端（`frontend/`）：

```bash
cd frontend
npm ci
npm run typecheck
npm run lint
npm run test:unit
npm run build                 # -> dist/，nginx 服务
node scripts/check-design.mjs
node scripts/check-parity.mjs
npm run e2e:mock -- --grep @shell   # 批处理门禁
```

真实环境验证必须进测试容器（测试栈 :8200/:8201），不能只在宿主编译树报绿。测试栈的 `docker compose start`/`stop` 只启停常驻依赖服务、不占重测试排队名额；后端 `pytest`、容器内 `docker exec galleryvault-test-backend ...` 门禁及前端 `typecheck`/`lint`/`test:unit`/`build`/`e2e:*` 等重计算命令统一经 `test-run` 执行（仓根 `.test-run.json` 已登记项目特有归类）。

## CI 流水线（`.github/workflows/`）

| 工作流 | 触发 | 作用 |
| :--- | :--- | :--- |
| `ci-backend.yml` | push 到 `main`/`dev` 且后端相关文件变更 | Postgres tmpfs + alembic 迁移 + `ruff` + `.importlinter` 契约 + contract 测试 + pytest（覆盖率 ≥45%）；通过后 buildx 多架构（amd64+arm64）构建镜像并 `imagetools create` 合成 manifest，推送 `:dev` |
| `ci-frontend.yml` | push 到 `main`/`dev` 且前端相关文件变更 | gitleaks + typecheck + lint + 单测 + 前端端点契约 + npm 构建 + `check-dist` + 设计/parity 守门 + `nginx -t`（不跑 Playwright E2E）；构建并推送前端镜像 |
| `release-images.yml` | 打 `v*` tag | gitleaks 扫描 + 后端测试 + 发布版镜像构建 |
| `sync-wiki.yml` | push 到 `main`/`dev` 且 `docs/wiki/**` 变更 | `rsync --delete` 把 `docs/wiki/` 同步到 wiki 仓 |
| `sync-docs.yml` | push 到 `main`/`dev` 且 `backend/docs/**` 变更；可手动触发 | 把 `backend/docs/API.md → wiki/API.md`、`DEVELOPMENT.md → wiki/Development.md`、`openapi.json → wiki/openapi.json` |
| `pages.yml` | main 推送（wiki/docs-site/backend/docs）或每小时 cron | 构建 VitePress `docs-site` |
| `sync-dockerhub-desc.yml` | main 推送且 `README.md`、截图、图标等变更；可手动触发 | 同步 Docker Hub 描述。Docker Hub 不解析相对图片路径，先用 `scripts/readme-for-dockerhub.py` 改成绝对地址 |

## 发布节奏

1. **日常**：`git push origin HEAD:dev` → 触发 ci-backend/ci-frontend，测试通过后自动推送 `:dev` 镜像（生产 compose 跟 `:dev` + watchtower 会**自动**拉取，见 [pitfalls](pitfalls.md)）。
2. **发版**：`dev → main` 才发版；`git tag v*` 触发 `release-images.yml`。合 main 必须任务正文点名。Release 附注手工从 `CHANGELOG.md` 对应小节复制（工作流不解析 CHANGELOG）。推 `main` 的 `ci-backend`/`ci-frontend` 也写 `latest`，晚于 `release-images` 结束时会覆盖它；发版后核对两个镜像的版本标签与 `latest` 摘要，不一致就在它们结束后重跑 `release-images` 的对应 `merge-*` 作业。
3. **生产更新**（仅授权后）：生产 `docker compose pull && up -d`；启动时 alembic 自动迁移。
4. **回滚**：镜像 tag（`rb-*`）+ 生产 DB 备份（`gv-pre-*.dump`）；有迁移的回滚先 `alembic downgrade <target>`（目标看 `alembic history` 与当次发布提交）。历史发布明细看 `CHANGELOG.md` 与 `git log`。

## 发布记录

- 打 tag 时把 `CHANGELOG.md` `[Unreleased]` 定型为该版本小节；版本基线 `git tag -l 'v*' --sort=v:refname | tail -1`。
- 发布后只在 `docs/plan/STATUS.md`「最近完成批次」追加一条（日期、标题、commit/是否打 tag、回滚镜像与 DB 备份文件名、缺口），不另建交接文档；细节交给 `git log` 与 `CHANGELOG.md`。

## 文档同步

- 权威源是 `docs/wiki/`（中英成对）。dev 推送后 `sync-wiki.yml` 用 `rsync --delete` 同步到 wiki 仓，**不要直接改 wiki 仓**。
- `API.md`、`Development.md`、`openapi.json` 归 `sync-docs.yml`；`sync-wiki.yml` 的 `rsync --delete` 必须排除这三个文件，否则会把它们删掉。
- `docs-site/scripts/sync-pages.sh` 生成站点页面时会补链接的 `.md` 后缀，并用 `escape-bare-html.py` 转义 `<host>` 这类尖括号（VitePress 会当成 HTML 标签），`docs/wiki/` 里照常写。
- 本地 wiki clone 可能与远端分叉；一律以 CI 同步结果为准，不手工 push wiki。
- wiki 图片引用 `raw.githubusercontent.com/.../main/docs/screenshots/...`，新截图要等 `main` 更新后才在 wiki 显示。
- 发版时合并到 `main` 的提交**不能带 `[skip ci]`**，否则打在该提交上的 `v*` 标签不会触发 `release-images`；只有单独往 `main` 推文档、且内容比 `dev` 旧时才需要避免覆盖 wiki。
