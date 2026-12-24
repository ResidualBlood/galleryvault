# GalleryVault 测试数据规范

> 测试数据只放仓库 `backend/tests/` 下或测试栈 DB；生产数据、真实 Cookie、口令一律不进仓库。真实环境验证进测试容器（:8200/:8201）。

## 仓库内测试数据

| 位置 | 内容 | 用途 |
| :--- | :--- | :--- |
| `backend/tests/fixtures/eh_online/` | `gallery-detail.html`、`search-list-compact.html`（E-Hentai 页面 HTML 快照） | EH 解析器单测（不联网） |
| `backend/tests/contract/golden/` | 11 个响应快照（`galleries_list.json`、`downloads_list.json`、`settings.json`、`gallery_detail.json` 等） | 契约测试（`backend/tests/contract/`）比对响应结构 |

## 测试栈数据（不进仓库）

- 测试 compose 挂载 `test-data/db-data`（PostgreSQL，uid 999，勿 chown）、`library`、`TEMP`、`test-data/downloads`、`test-data/cache` 等目录（见 skill `galleryvault-maintenance`）。
- 测试库含少量真实画廊（用于真实 E2E/截图），登录口令按名加载 `local-credentials/galleryvault-test.env`（禁止抄进仓库）。
- E-Hentai 表站测试账号：无里站权限（`igneous` 空），Cookie 只放本地 `TEMP/cookies.txt`；测发现页须 `exhentai_base_url=https://e-hentai.org`。禁止配进生产。

## 后端测试套（`backend/tests/`）

- 数据库连不上时，要真库的测试会跳过而不是失败：不只迁移测试（`test_alembic_00*`）和名字带 `_pg` 的，`test_schema_drift.py`、`test_dedup_copies.py`、`test_series_plan.py`、`test_local_delete_lock.py` 等文件里也有。本机全绿不代表它们跑过，看输出里的 skipped 数和 `-rs` 列出的原因。
- `conftest.py` 的 `_fast_asyncio_sleep` 让下载相关模块里的 `asyncio.sleep`，以及非测试文件里 1 秒以上的 `asyncio.sleep` 立即返回。测退避或超时的时长时，要断言传入的秒数，不能量实际耗时。
- 测试库如果和正在运行的测试后端共用，后端的入库循环会抢先认领 `ingest_status='pending'` 的行。`test_download_ingest_pg.py` 因此先写别的状态，调用入库循环前一刻才改成 `pending`。
- 并行的测试进程共用一个库，会互相影响的全局量要按进程或按次分开：`test_local_delete_lock.py` 的 `private_lock_key` 给每个进程一把删除锁，否则测试会断开别的进程持锁的连接；`test_eh_risk_control.py` 换掉 `_PARKED_PREFIX`，免得放行别的行。
- 测试里调用 alembic 命令时不要加载 `alembic.ini`，照 `test_schema_drift.py` 的 `_alembic_config()` 直接设 `script_location`：`env.py` 见到配置文件会执行 `fileConfig`，它默认停用已有的日志记录器，同一进程里后面用 `caplog` 的测试会失败。
- 响应快照：`CONTRACT_GOLDEN_UPDATE=1` 跑 `test_response_shapes.py` 会重写 `golden/` 里的响应结构；`route_resolution.json` 没有这个开关，用 `test_route_resolution.py` 的 `collect_route_resolution()` 的结果手工更新。
- `backend/tests/e2e/` 会登录并改写它连上的后端：把 `exhentai_base_url` 改成表站且不改回，提交一次下载，对列表里的第一本画廊改评分、备注和标签（结束时清空，不是还原）、删掉它的阅读进度、移进回收站再恢复，还会用已配置的 E 站账号把它加进云端收藏、移动，最后从云端收藏里移除（原来就收藏了也会移除）。所以默认跳过，设了 `E2E_PASSWORD` 或 `E2E_BASE_URL` 才跑，在 CI 里还要 `RUN_E2E=1`。不要对着生产跑。
- `test_eh_risk_control.py` 的 `BAN` 是真实封禁页的原文，取自 EhPanda 仓库的 `Parser/Other/IPBanned.html`，不要为了好看改写。

## 约定

- **不复制被测算法**：测试真实实现，按需 mock，不用复制被测算法来“证明”自己（AGENTS.md）。
- **凭据零落盘**：Playwright/测试里读口令只走 env 或 local-credentials 注入，不写进测试文件、报告、截图。
- **污染隔离**：测试栈与生产隔离；测完 `docker compose stop` 保留（不 down/rmi），下次有更新先 `docker cp` + `pip install -e ".[dev]"` 再 `start`。
- **新增 fixture**：EH HTML 快照要脱敏（去掉个人 Cookie/账号痕迹）再入库。
