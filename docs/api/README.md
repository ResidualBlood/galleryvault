# GalleryVault API 文档入口

> 本文件是**端点清单唯一出处**：方法、路径、所属 router 文件与处理函数。
> 端点语义、错误码与 curl 示例见 `backend/docs/API.md`（英文，同步为 wiki `API.md`）；
> 机读契约以 `backend/docs/openapi.json` 为准（由 `backend/scripts/export_openapi.py` 从 `app.openapi()` 导出）。

## 概览

- 后端是 FastAPI 纯 JSON API，容器内监听 `:8001`，由前端 nginx 反代 `/api`、`/login`、`/logout`。应用装配见 `backend/galleryvault/app/main.py` 的 `create_app()`，各域 router 在 `main.py` 末尾统一 `include_router`。
- 端点数量以 `backend/docs/openapi.json` 为准（约 150 个操作，含 `HEAD`）。

## 鉴权模型

全局中间件 `auth_and_csrf_middleware`（`backend/galleryvault/app/middleware.py`）对请求统一做鉴权 + CSRF 校验；安全响应头见同文件的 `SECURITY_HEADERS`。

| 鉴权方式 | 适用端点 | 说明 |
| :--- | :--- | :--- |
| **无鉴权** | `/healthz`、`GET/POST /login`、`POST /logout` | 中间件豁免清单（`middleware.py` 的 `_auth_and_csrf`）；登录 `POST /login` 为表单 `password` 字段 |
| **会话 Cookie** | 其余全部路由（含 `/metrics`） | `galleryvault_session`（HttpOnly、SameSite=lax）；未认证的 `/api/*` 返回 `401`，其他路径 303 到 `/login` |
| **CSRF** | 所有变更类（POST/PUT/PATCH/DELETE） | 校验 `Origin`→`Referer`→`X-CSRF-Token`（cookie `galleryvault_csrf`，前端 `frontend/src/api/client.ts` 自动附带） |
| **HTTP Basic** | `GET /api/opds`、`GET/HEAD /api/galleries/{id}/export.cbz` | 固定用户名 `galleryvault`，密码 = Web 登录密码；返回 `401` + `WWW-Authenticate: Basic realm="GalleryVault OPDS"` |
| **Bearer Token**（伴侣脚本） | 仅 `_BEARER_ALLOWED_ROUTES` 白名单（`middleware.py`）：`GET /api/auth/session`、`GET /api/eh/status`、`GET /api/favorites/categories`、`POST /api/favorites/add`、`POST /api/favorites/remove`、`POST /api/downloads`、`GET /api/downloads` | 其余端点（设置、改密、token 管理）返回 `403`，必须走会话 Cookie |

## 端点清单

除特别标注外，下表端点默认 **会话 Cookie** 鉴权；文件路径均相对 `backend/galleryvault/app/routers/`。

### 认证与会话 — `galleryvault/app/routers/auth.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| POST | `/login` | `login` |
| GET | `/login` | `login_get` |
| POST | `/logout` | `logout` |
| GET | `/api/auth/session` | `auth_session` |
| POST | `/api/auth/api-token` | `create_api_token` |
| GET | `/api/auth/api-token` | `get_api_token` |
| DELETE | `/api/auth/api-token` | `revoke_api_token` |
| GET | `/api/onboarding/status` | `onboarding_status` |
| POST | `/api/auth/change-password` | `change_password` |

### 健康与指标 — `core.py`

| 方法 | 路径 | 处理函数 | 鉴权 |
| --- | --- | --- | --- |
| GET | `/healthz` | `healthz` | 无 |
| GET | `/metrics` | `metrics` | 会话 Cookie（未登录 303 到 `/login`） |

### 下载 — `downloads.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| POST | `/api/downloads` | `create_download` |
| POST | `/api/downloads/batch` | `create_downloads_batch` |
| GET | `/api/downloads` | `list_downloads` |
| POST | `/api/downloads/clear-success` | `clear_success_downloads` |
| POST | `/api/downloads/retry-all` | `retry_all_downloads` |
| POST | `/api/downloads/{task_id}/retry` | `retry_download` |
| POST | `/api/downloads/{task_id}/cancel` | `cancel_download` |
| DELETE | `/api/downloads/{task_id}` | `delete_download_task` |

### 查重 — `duplicates.py` + `duplicates_delete.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/scan/duplicates` | `list_duplicates` |
| POST | `/api/scan/duplicates/{gid}/resolve` | `resolve_duplicate` |
| POST | `/api/scan/duplicates/{gid}/dismiss` | `dismiss_duplicate` |
| POST | `/api/scan/duplicates/{gid}/restore` | `restore_duplicate` |
| POST | `/api/scan/duplicates/{gid}/{status}` | `set_duplicate_status_route` |
| GET | `/api/scan/duplicates/thumb/{key}` | `duplicate_thumb` |
| GET | `/api/library/duplicates/cross-gid` | `list_cross_gid_groups` |
| POST | `/api/library/duplicates/cross-gid/{group_id}/dismiss` | `dismiss_cross_gid_duplicate` |
| POST | `/api/library/duplicates/cross-gid/{group_id}/restore` | `restore_cross_gid_duplicate` |
| POST | `/api/library/duplicates/cross-gid/refresh` | `refresh_cross_gid_groups` |
| POST | `/api/library/duplicates/decisions` | `write_pair_decisions` |
| POST | `/api/library/duplicates/decisions/revoke` | `revoke_pair_decisions` |
| POST | `/api/library/duplicates/delete` | `delete_duplicates`（`duplicates_delete.py`） |
| GET | `/api/library/duplicates/engine` | `dedup_engine_status` |
| POST | `/api/library/duplicates/verify` | `start_dedup_verify` |

### ExHentai 在线 — `eh.py` / `eh_online.py` / `eh_online_proxy.py` / `eh_progress.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/eh/search` | `eh_search` |
| GET | `/api/eh/galleries/{gid}/{token}` | `eh_online_gallery_detail` |
| GET | `/api/eh/galleries/{gid}/{token}/pages` | `eh_online_pages` |
| GET | `/api/eh/galleries/{gid}/{token}/pages/{n}/resolve` | `eh_online_resolve_page` |
| GET | `/api/eh/status` | `eh_local_status` |
| GET | `/api/eh/galleries/{gid}/{token}/pages/{n}/image` | `eh_online_page_image` |
| GET | `/api/eh/galleries/{gid}/{token}/progress` | `eh_online_progress` |
| PUT | `/api/eh/galleries/{gid}/{token}/progress` | `save_eh_online_progress` |
| GET | `/api/eh/history` | `eh_online_history` |

### 收藏夹 — `favorites.py` + `maintain/favorite_duplicates.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/favorites/{favcat}/items` | `favorite_items` |
| POST | `/api/archives/preview` | `archives_preview` |
| POST | `/api/favorites/download-selected` | `favorites_download_selected` |
| POST | `/api/favorites/download-batch` | `favorites_download_batch`（同上别名） |
| POST | `/api/favorites/remove` | `favorites_remove` |
| POST | `/api/favorites/move` | `favorites_move` |
| POST | `/api/favorites/add` | `favorites_add` |
| POST | `/api/favorites/note` | `favorites_set_note` |
| GET | `/api/favorites/cover` | `favorite_cover` |
| GET | `/api/favorites/categories` | `favorite_categories` |
| GET | `/api/favorites/check-status` | `favorites_check_status` |
| POST | `/api/favorites/download-missing` | `download_missing_favorites` |
| POST | `/api/favorites/sync-categories` | `sync_favorite_categories` |
| POST | `/api/favorites/{favcat}/check` | `check_favorites` |
| POST | `/api/favorites/check-all` | `check_all_favorites` |
| POST | `/api/favorites/duplicates/scan` | `duplicates_scan` |
| GET | `/api/favorites/duplicates/status` | `duplicates_status` |
| GET | `/api/favorites/duplicates/ignored` | `duplicates_ignored_list` |
| POST | `/api/favorites/duplicates/ignore` | `duplicates_ignore` |
| DELETE | `/api/favorites/duplicates/ignore` | `duplicates_unignore` |
| POST | `/api/favorites/duplicates/unignore` | `duplicates_unignore` |

### 画廊 — `galleries/delete.py`、`galleries/detail.py`、`galleries/listing.py`、`galleries_media.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| DELETE | `/api/galleries/{identifier}` | `delete_gallery` |
| POST | `/api/galleries/delete-bulk` | `delete_galleries_bulk` |
| POST | `/api/galleries/delete-filtered` | `delete_galleries_filtered` |
| GET | `/api/galleries/{identifier}/next` | `gallery_next` |
| GET | `/api/galleries/{identifier}` | `get_gallery` |
| PATCH | `/api/galleries/{identifier}/local` | `patch_gallery_local` |
| POST | `/api/galleries/{identifier}/download-original` | `download_gallery_original` |
| GET | `/api/galleries/{identifier}/favorite` | `gallery_favorite_status` |
| POST | `/api/galleries/{identifier}/redownload` | `redownload_gallery` |
| POST | `/api/galleries/{identifier}/archive` | `archive_gallery` |
| POST | `/api/galleries/{identifier}/unarchive` | `unarchive_gallery` |
| POST | `/api/galleries/{identifier}/sync-tags` | `sync_gallery_tags` |
| GET | `/api/galleries` | `list_galleries` |
| GET | `/api/galleries/trash` | `list_trash` |
| GET | `/api/galleries/expunged` | `list_expunged` |
| POST | `/api/galleries/expunged/redownload` | `redownload_expunged` |
| POST | `/api/galleries/restore` | `restore_galleries` |
| POST | `/api/galleries/purge` | `purge_galleries` |
| GET | `/api/galleries/random` | `random_gallery` |
| GET | `/api/galleries/{identifier}/export.cbz` | `export_gallery_cbz` |
| GET | `/api/galleries/{identifier}/pages/{page_index}` | `get_page` |
| GET | `/api/galleries/{identifier}/pages/{page_index}/meta` | `get_page_meta` |
| GET | `/api/galleries/{identifier}/thumb/{page_index}` | `get_thumbnail` |

### 本地列表 — `lists.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/lists` | `list_local_lists` |
| POST | `/api/lists` | `create_local_list` |
| PATCH | `/api/lists/{list_id}` | `rename_local_list` |
| DELETE | `/api/lists/{list_id}` | `delete_local_list` |
| POST | `/api/lists/{list_id}/items` | `add_local_list_items` |
| POST | `/api/lists/{list_id}/items/remove` | `remove_local_list_items` |
| GET | `/api/galleries/{identifier}/lists` | `gallery_local_lists` |

### 完整性体检 — `maintain/integrity.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/galleries/integrity` | `list_integrity` |
| POST | `/api/galleries/integrity/scan` | `trigger_integrity_scan` |

### 通知与 Telegram — `notifications.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/notifications` | `get_notifications` |
| POST | `/api/notifications/read` | `read_notifications` |
| POST | `/api/notifications/clear` | `clear_notifications_endpoint` |
| POST | `/api/telegram/test` | `telegram_test` |

### OPDS — `opds.py`

| 方法 | 路径 | 处理函数 | 鉴权 |
| --- | --- | --- | --- |
| GET | `/api/opds` | `opds_catalog` | Basic 或会话 |

### 阅读进度与历史 — `reading.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/galleries/{identifier}/progress` | `gallery_progress` |
| PUT | `/api/galleries/{identifier}/progress` | `save_gallery_progress` |
| GET | `/api/history` | `history` |
| DELETE | `/api/history` | `clear_history` |
| DELETE | `/api/galleries/progress` | `clear_all_gallery_progress` |
| DELETE | `/api/galleries/{identifier}/progress` | `clear_gallery_progress` |

### 保存的搜索 — `saved_searches.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/saved-searches` | `saved_searches_list` |
| POST | `/api/saved-searches` | `saved_searches_add` |
| DELETE | `/api/saved-searches/{search_id}` | `saved_searches_delete` |

### 系列 — `series.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/series` | `list_series`（支持 `q`、`category=comics\|other\|all`、`sort=updated\|count\|name`、`page`、`page_size`[截断至 200]，返回精简卡片；`updated` 按本地入库时间最大值/仅云端取发布时间最大值，封面与详情第一本一致） |
| POST | `/api/series` | `create_series` |
| GET | `/api/series/tombstones` | `list_series_tombstones` |
| DELETE | `/api/series/tombstones/{tombstone_id}` | `delete_series_tombstone` |
| GET | `/api/series/{series_id}` | `get_series`（按卷号序 / 发布时间回退分页返回成员，支持 `page`、`page_size`[截断至 200]、`tags_limit`） |
| PATCH | `/api/series/{series_id}` | `rename_series` |
| DELETE | `/api/series/{series_id}` | `delete_series` |
| POST | `/api/series/{series_id}/items` | `add_series_items` |
| GET | `/api/series/{series_id}/cloud-candidates` | `get_series_cloud_candidates` |
| POST | `/api/series/{series_id}/cloud-items` | `add_series_cloud_items` |
| POST | `/api/series/{series_id}/cloud-items/remove` | `remove_series_cloud_items` |
| POST | `/api/series/{series_id}/items/remove` | `remove_series_items` |
| POST | `/api/series/rebuild` | `rebuild_series` |

### 设置与系统 — `settings.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/settings` | `settings_get` |
| POST | `/api/settings` | `settings_save` |
| GET | `/api/settings/cookie-health` | `settings_cookie_health` |
| POST | `/api/settings/exhentai/test` | `settings_test_exhentai` |
| GET | `/api/system/logs` | `system_logs_get` |
| POST | `/api/system/logs/level` | `system_logs_set_level` |
| DELETE | `/api/system/logs` | `system_logs_clear` |
| GET | `/api/system/logs/download` | `system_logs_download` |
| GET | `/api/system/storage` | `system_storage` |
| POST | `/api/system/purge-archived-sources` | `purge_archived_sources` |

### 标签 — `tags.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/tags/search` | `tag_search` |
| GET | `/api/tags/search/status` | `tag_translation_status` |
| POST | `/api/tags/search/reload` | `tag_translation_reload` |

### 后台任务与归档 — `tasks.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/pause` | `get_pause` |
| POST | `/api/pause` | `set_pause` |
| GET | `/api/quota` | `get_quota` |
| POST | `/api/scan` | `trigger_scan` |
| GET | `/api/scan` | `scan_status` |
| GET | `/api/logs` | `background_task_logs` |
| POST | `/api/logs/{task}/cancel` | `cancel_background_task` |
| GET | `/api/archive` | `archive_status` |
| POST | `/api/archive/restore` | `restore_archive` |
| POST | `/api/archive` | `trigger_archive` |
| GET | `/api/tag-sync/status` | `tag_sync_status` |
| POST | `/api/tag-sync/refresh-categories` | `trigger_category_refresh` |
| POST | `/api/tag-sync/repair-categories` | `repair_categories` |
| GET | `/api/thumbs/status` | `thumb_status` |
| POST | `/api/thumbs/generate` | `trigger_thumbnail_generation` |
| POST | `/api/tag-sync/start` | `trigger_tag_sync` |

### 更新画廊 — `updates.py`

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/updates` | `gallery_updates_list` |
| POST | `/api/updates/scan` | `gallery_updates_scan` |
| GET | `/api/updates/status` | `gallery_updates_status` |
| POST | `/api/updates/update` | `gallery_updates_run` |
| POST | `/api/updates/ignore` | `gallery_updates_ignore` |
| GET | `/api/updates/ignored` | `gallery_updates_ignored` |
| POST | `/api/updates/unignore` | `gallery_updates_unignore` |
| POST | `/api/updates/delete` | `gallery_updates_delete` |

## 数据模型与错误格式

错误响应体与数据库模型见 [models.md](models.md)。
