# GalleryVault 架构

> 面向接手开发者的模块划分与数据流。用户向功能说明见 wiki [功能特性](../wiki/Features.md)；后端更细的说明见 `backend/docs/DEVELOPMENT.md`。

## 总览

Monorepo：`backend/`（FastAPI JSON API + PostgreSQL）+ `frontend/`（Vue 3 + Vite + TS SPA，nginx 服务）+ `docs/`（文档）。拓扑：

```
Browser ── :8000 ──▶ nginx (frontend/: SPA + 反代 /api,/login,/logout)
                        │
Browser ── :8001 ──▶ FastAPI (backend/galleryvault/app/main.py + routers) ──▶ PostgreSQL
```

后端是纯 JSON API（`backend/galleryvault/app/main.py` 的 `create_app()` 创建 `FastAPI(title="GalleryVault")`）；前端 SPA 由 nginx 服务并反代 `/api`、`/login`、`/logout`。

## 后端模块划分（`backend/galleryvault/`）

| 包/模块 | 职责 | 关键文件 |
| :--- | :--- | :--- |
| `app/` | 应用装配与横切：工厂、中间件、异常、生命周期、全局状态 | `app/main.py`、`app/middleware.py`、`app/exceptions.py`、`app/state.py`、`app/lifespan.py` |
| `app/routers/` | HTTP 路由，按领域拆分（`galleries/`、`maintain/` 为子包） | `app/routers/*.py`（见 [API 文档](../api/README.md)） |
| `app/schemas/` | Pydantic 请求/响应模型 | `app/schemas/{common,gallery,updates}.py` |
| `app/core/` | 应用核心协作对象（EhClient 管理、任务分发、UoW） | `app/core/eh_client_manager.py`、`task_dispatcher.py`、`uow.py` |
| `config.py` | `Settings`（pydantic-settings），全部环境变量与默认值 | `config.py` |
| `db/` | SQLAlchemy 模型、session、repository、UoW | `db/models.py`、`db/session.py`、`db/repository.py`、`db/repositories/` |
| `services/` | 业务用例，按领域分包；任务管理是模块 | `services/{download,eh,favorites,reading,library,cold,maintain,tgbot}/`、`services/tasks.py` |
| `scanners/` | 文件系统扫描（Ehviewer 目录、CBZ/RAR/7z/PDF） | `scanners/` |
| `metadata/` | SpiderInfo / sidecar 元数据解析 | `metadata/` |
| `scripts/` | 运维/导出脚本（含 `export_openapi.py`） | `scripts/` |
| `alembic/` | 数据库迁移（47 个版本） | `alembic/versions/` |

`services/` 是按领域拆包后的业务层；旧的平铺模块通过 re-export 保留兼容。`services/tgbot/` 是 Telegram Bot 控制面。

## 关键横切设计

- **鉴权/CSRF**：全局中间件 `auth_and_csrf_middleware`（`app/middleware.py`）；会话 Cookie + 双提交 CSRF，Bearer 白名单见同文件 `_BEARER_ALLOWED_ROUTES`。
- **全局状态**：`app_state`（`app/state.py`）持有 settings、engine、task_manager、eh_client 等单例；`create_app()` 时装配。
- **后台 worker**：`app/workers.py` + `services/tasks.py` 的任务管理器；下载/标签同步/收藏检查/缩略图/更新检测等后台任务通过 `app/state.py` 的 `task_manager` 调度。
- **EH 客户端**：`app/core/eh_client_manager.py` 管理 ExHentai 客户端生命周期；`services/eh/` 实现解析与请求。三套并发预算都在 `services/eh/session.py` 的 `EhSession`（页面 / 图片 / archive 各一，数字见仓根 `AGENTS.md`「限流数字」）；下载解析第一页取 HTML 里的 `showkey`，其余页走 `showpage` API，失败回退 HTML。

### 画廊更新何时可删旧本

- `finalize_gallery_update`（`services/maintain/updates_finalize.py`）是唯一删除旧本的入口，扫描后的立即完结、点击更新、入库钩子、定时循环都走它。同一事务内依次锁定更新行（`GalleryUpdatesRepository.get_for_update`）、旧画廊、新画廊，只有真正删掉旧本才返回 `None`，完成数只计这种情况。
- 删除前复核（`_refusal`）：行存在且未忽略；旧画廊当前 gid 仍等于 `old_gid`；新画廊按 `new_gid` 查得且未进回收站；新旧不是同一条记录，新本也不在旧本路径之内（`_shares_storage`）；授权仍成立。
- 授权只有两种：`gallery_updates.confirmed_at` 非空，或 `replacement_chain_pairs` 查到新画廊的 `parent_gid` 等于旧 gid。`parent_gid` 只由官方 API 的 gdata 经 `upsert_metadata` 写入。网页解析出的 `newer_gid`（含历史值）不授权删除。`match_evidence` 的 `parent_chain` 同义。
- `confirmed_at` 只由 `run_gallery_updates` 经 `mark_confirmed` 写在所选行上，已有下载任务时直接复用该任务，不波及同任务的其他行。`status`、`download_task_id`、任务 `mode` 自动下载也会写，不能当依据。
- 点击授权（`confirmed_at`）何时有效、何时清空见下表。
- `parse_newer_gallery` 只认页面官方提示区块 `#gnd` 内的链接，评论里的链接不算；画廊标记失效时 `eh_metadata` 清空 `newer_gid`。解析结果只用于在线详情页的新版跳转链接。
- 不做：下载自动跟随官方新版。`fetch_gallery` 与 `fetch_gallery_metadata`（`services/eh/gallery.py`）都不填 `replaced_by`（前者记一条日志并返回所请求画廊的全部页），因此 `raise_if_replaced` 的改下、`prepare_galleries` 的链式解析都不触发，`newer_gid` 不写入。启用前要单独设计：归档任务改下会丢掉旧 gid 已付费的临时目录并重新扣 GP；改下后更新行仍指向旧的 `new_gid`，永远完结不了。
- 迁移 `0047_update_confirmed_at` 只加可空列，旧代码可读写升级后的库；但旧镜像启动时的 `alembic upgrade head` 不认识该修订号，回退镜像前先用新镜像降级到目标版本的 head：v1.14.0 是 `0046_task_runs`（丢掉已记录的点击），带 `0047` 的旧 `dev` 镜像是 `0047_update_confirmed_at`。库里有 `0048_dedup_content` 时先导出人工数据再降级（`CHANGELOG.md`『升级须知』，`dedup-series.md` 7.4）。

| 事件 | `confirmed_at` | 之后新版入库时旧本 | 代码 |
| :--- | :--- | :--- | :--- |
| 更新页点更新（含对失败行重试、删任务后再点） | 写入 | 删除 | `mark_confirmed` |
| 下载失败 | 保留 | 删除 | `mark_failed` |
| 下载取消（任务还在） | 保留 | 删除 | `mark_failed` |
| 下载页重试任务 | 保留 | 删除 | `reset_for_retry` |
| 收藏自动下载接手失败行 | 不变 | 删除（已清空的仍保留） | `attach_download` |
| 删除该行当前关联的下载任务（定时循环标记失败之前或之后） | 清空 | 保留 | `mark_failed_by_task` |
| 删除已被新任务接手的旧任务 | 保留 | 删除 | `mark_failed_by_task` |
| 清理成功记录 | 保留 | 删除 | `delete_success` |
| 服务重启 | 保留 | 删除 | `recover_orphans` |
| 忽略 | 清空 | 保留 | `mark_ignored` |
| 恢复忽略 | 保持为空，需重新点 | 保留 | `unignore` |
| 画廊 gid 变化，或删除前复核不符（`STALE_MESSAGE`） | 清空 | 保留 | `withdraw_confirmations`、`_refusal` |

## 后台任务

`app/lifespan.py` 的 `startup()` 把常驻循环注册进 `app_state.workers`（`restart_policy="always"`，崩溃带退避重启）；一次性启动工作走 `spawn_task`（收藏计数预热、Cookie 探活、`.gv-*` 分片清理）。注册名与入口：

| 注册名 | 入口 |
| :--- | :--- |
| `favorites_poll` | `services/favorites_worker.py` `favorites_poll_loop`（60s tick，按每夹 `poll_interval_seconds` + `last_checked_at` 到期检查） |
| `cookie_health` | `services/eh_client.py` `cookie_health_loop(1800)`（无里站权限与失效分开报） |
| `download_worker` | `services/download_worker.py` `download_worker_loop` |
| `download_ingest_pump` | `services/download_worker.py` `ingest_pump_loop`（下载完成后增量入库） |
| `gallery_updates_finalize` | `services/updates_worker.py` `gallery_updates_finalize_loop`（新版本入库后才删旧版；仅限官方父子关系或用户点过更新的行） |
| `telegram_flush` | `services/download_worker.py` `telegram_flush_loop` |
| `tag_sync_worker` | `services/tag_sync_worker.py` `tag_sync_worker_loop`（等收藏夹检查完再走网络同步） |
| `thumbnail_worker` / `orphan_thumbnail_cleanup` / `thumbnail_periodic_seed` | `services/thumbnail_worker.py` 同名循环 |
| `translation_updater` | `services/tag_sync_worker.py` `translation_update_loop`（词典/翻译数据） |

扫描与完整性体检不是常驻循环：由路由按需触发 `services/scan_worker.py` `run_scan` 与 `services/integrity_worker.py` `run_integrity_magic_scan`。

## 前端模块划分（`frontend/src/`）

Vue 3 + Vite + TS 单页应用，nginx 托管并反代后端。`router/` 是 hash 路由表（`routes.ts`）与守卫；`views/` 每屏一个目录；`components/` 含设计系统原语 `ui/`、画廊视图 `gallery/`、标签 `tags/`、外壳 `shell/`、动作 `actions/`；`stores/` 用 Pinia（auth/settings/ui/library/favorites/downloads/online）；`api/` 按领域分组声明全部端点；`i18n/` + `locales/` 构建期预编译（zh/en）；`reader/` 是阅读器页源抽象（local / online-direct / online-proxy）。

前端权威说明见 `frontend/README.md`（基础组件、视图切换、tag 规则、API client 契约）；设计 token 见 `frontend/docs/design/DESIGN.md`。

## 数据流（核心链路）

1. **扫描入库**：`scanners/` 扫 `<gid>-标题/` 或压缩包 → 解析 `metadata/` → 写入 `galleries`/`gallery_pages`/`tags` → 缩略图 worker 生成封面。
2. **下载**：`POST /api/downloads` 入队 → `services/download` worker 逐页/官方 Archive 下载 → 落盘 → 入库（`services/library`）→ 通知。
3. **收藏同步**：`services/favorites` 定时检查 → 云端确认后写 `favorite_items` → 按模式入队下载。
4. **阅读**：前端 reader 经 `GET /api/galleries/{id}/pages/{n}` 取本地页；在线模式浏览器直连 H@H（后端只解析 URL），回退走 `eh_online_proxy`。
