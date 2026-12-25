# API Reference

> Machine-readable schema: `backend/docs/openapi.json` (auto-exported via
> `python backend/scripts/export_openapi.py`). The complete endpoint index
> (method / path / router) lives in `docs/api/README.md`; this page documents
> authentication, semantics, error codes and examples, and is mirrored to the
> wiki as `API.md`.

All routes require an authenticated session cookie except `/healthz`, `GET` /
`POST /login` and `POST /logout`. Unauthenticated `/api/*` requests receive
`401 {"detail":"Authentication required"}`; other paths (including `/metrics`)
are redirected (`303`) to `/login`. The SPA obtains the cookie via `POST /login`.

- **Base URL**: `http://<host>:8001`
- **Content-Type**: `application/json` (except `POST /login`, which is
  `application/x-www-form-urlencoded`).
- **Auth**: session cookie `galleryvault_session` (HttpOnly, SameSite=lax).
- **Security headers**: every response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, and a `Content-Security-Policy` with `frame-ancestors 'none'` / `worker-src 'self'`.
- **HTTP Basic Auth**: Supported on `GET /api/opds` and `GET/HEAD /api/galleries/{id}/export.cbz`. Fixed username `galleryvault` (not an ExHentai account); password is the web login password. Missing or invalid credentials on these endpoints return `401 Unauthorized` with `WWW-Authenticate: Basic realm="GalleryVault OPDS"`. Session cookies remain valid. All other `/api/*` routes are cookie-only.

## Authentication

| Method | Path | Auth | Description |
| ------ | ---- | ---- | ----------- |
| GET | `/healthz` | no | `{status: "ok"}` — liveness probe (used by the compose healthcheck). `503` when the database is unreachable. |
| GET | `/metrics` | session | Prometheus-text request counters (`gv_http_requests_total`, `gv_http_errors_total`). Label values are escaped per the Prometheus text format (backslash, quote, newline). This is a non-`/api` path: an unauthenticated request gets `303` to `/login` (not `401`). |
| GET | `/api/auth/session` | yes | `{authenticated, auth_required, must_change_password, cookie_health}` or `401`. |
| GET | `/api/onboarding/status` | yes | `{password_default, exhentai_configured, library_count}` — setup progress for the first-run wizard. |
| GET | `/login` | no | Redirects (`303`) to `/`; the SPA serves the login form. |
| POST | `/login` | no | Form field `password`. Success sets the session cookie and redirects (`303`) to `/`; failure redirects to `/login?error=1`. After 5 consecutive failures for the administrator account, exponential backoff applies (5s up to 15 min) and login returns `429` with a `Retry-After` header; a separate per-IP window allows 10 attempts per minute (`429` when exceeded). Counters are process-local. |
| POST | `/logout` | no | Clears the session cookie, redirects to `/login`. |
| POST | `/api/auth/change-password` | yes | JSON `{current, new}`. `403` if current is wrong; `204` on success. Persists the new hash in the DB so it survives restarts. |

Login is **password-only**. `must_change_password` is `true` when login is
required and either no password hash is configured anywhere (the built-in
default `p1a2s3s4` is in effect) or the configured password is still the
default; the SPA flags it on the login and settings pages but does not force a
redirect (`#/welcome` is opened manually). Turning off login entirely is done by
disabling `auth_required` in Settings (or `AUTH_REQUIRED=false` in the
environment), which lets the API through without a session — in that mode
`must_change_password` is always `false`.

### API tokens (companion scripts)

A single companion-script token can be generated from Settings. It is accepted
only through `Authorization: Bearer <token>` and only on the routes in
`_BEARER_ALLOWED_ROUTES` (`app/middleware.py`): `GET /api/auth/session`,
`GET /api/eh/status`, `GET /api/favorites/categories`, `POST /api/favorites/add`,
`POST /api/favorites/remove`, `POST /api/downloads`, `GET /api/downloads`. Any
other endpoint returns `403` when a Bearer token is used; token management itself
requires the session cookie.

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/api/auth/api-token` | Generate or replace the single token. The plaintext is returned **once** as `{token}`. |
| GET | `/api/auth/api-token` | `{configured, created_at}`; the token/hash is never returned. |
| DELETE | `/api/auth/api-token` | Revoke the current token (`204`); a later Bearer request fails with `401`. |

Example login (curl):

```bash
curl -c cookies.txt -X POST http://localhost:8001/login \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'password=YOUR_PASSWORD'
```

Subsequent calls pass the cookie:

```bash
curl -b cookies.txt http://localhost:8001/api/settings
```

For the OPDS feed, HTTP Basic authentication is also accepted (username `galleryvault`, password is the web login password):

```bash
curl -H "Authorization: Basic <base64(galleryvault:password)>" http://localhost:8001/api/opds
```

## Settings

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/settings` | Public subset of effective settings (library roots, proxies, quality, favorites, tag-sync, Telegram status, …). A failed database re-read returns `503` (or `500` for non-database errors) instead of stale `200` values. |
| POST | `/api/settings` | Persist settings. See `SettingsRequest` fields below. Changing a security-sensitive key (`auth_required`, `trusted_proxies`, `download_root`, `library_roots`) requires confirmation: send `current_password`, `confirm_security_change: true` in the JSON body, or the header `X-Confirm-Security-Change: true`. Missing confirmation returns `428` and writes nothing; when no password is configured the explicit flag is the only accepted form. |
| GET | `/api/settings/cookie-health` | Probe or return current ExHentai Cookie login status (`{state, detail, checked_at}`). Cached ~10 min then re-probes. States: `ok`, `not_logged_in` (session expired), `no_exhentai_access` (lacks ExHentai access, e.g. empty/blank 200 on exhentai.org or Sad Panda; distinct from expired session), or `failed` (network/site error, or empty 200 on e-hentai.org / unknown hosts). |
| POST | `/api/settings/exhentai/test` | Validate the configured ExHentai cookies. Returns `{status, message}`. |
| POST | `/api/telegram/test` | Send a test message to every configured `telegram_chat_ids`. Returns `{ok, results}`. `422` if the bot token or chat IDs are missing. |

`POST /api/settings` body (all fields optional):

```json
{
  "library_roots": ["/library"],
  "exhentai_base_url": "https://exhentai.org",
  "exhentai_cookies": {"ipb_member_id": "...", "ipb_pass_hash": "...", "igneous": "..."},
  "http_proxy": null, "socks5_proxy": null,
  "download_root": "/downloads",
  "download_concurrency": 2,
  "page_concurrency": 4,
  "download_quality": "resample",
  "download_title": "japanese",
  "archive_quality": "resample",
  "favorites_archive_enabled": false,
  "favorites_archive_max_pages": 0,
  "archive_fallback_pages": true,
  "use_hah": false,
  "image_download_timeout_seconds": 120,
  "image_slow_warmup_seconds": 30,
  "image_min_speed_kb_s": 10,
  "title_display": "japanese",
  "favorites_categories": [0, 5],
  "download_favorites_enabled": false,
  "favorites_poll_interval_minutes": 720,
  "auto_sync_tags": true,
  "tag_sync_interval_seconds": 1.5,
  "tag_sync_concurrency": 4,
  "telegram_bot_token": null,
  "telegram_chat_ids": ["12345"],
  "telegram_allowed_user_ids": [67890],
  "telegram_notify_level": "summary",
  "telegram_notify_lang": "zh",
  "duplicate_policy": "keep_first",
  "archive_roots": ["/archive1", "/archive2"],
  "auto_archive_downloads": false,
  "archive_delete_source": false,
  "auth_required": true,
  "tag_translation_update_interval_minutes": 720,
  "trusted_proxies": ["192.168.1.10/32"],
  "favorites": [
    {"favcat": 0, "enabled": true, "mode": "incremental", "poll_interval_minutes": 720}
  ]
}
```

Sending `favorites` updates every folder row (enable flag, mode, interval) and
derives `favorites_categories` from the enabled ones.

Security-sensitive changes require confirmation (see the `POST /api/settings`
row above). The confirmation fields are read outside the schema, so they may be
sent alongside the normal body:

```json
{
  "auth_required": false,
  "confirm_security_change": true
}
```

or with the current password:

```json
{
  "library_roots": ["/library"],
  "current_password": "YOUR_PASSWORD"
}
```

Without either form the request returns `428 Precondition Required` with the
list of changed keys in `detail.keys`, and nothing is written.

`telegram_notify_level` controls download notifications: `summary` (default,
buffers terminal download events into a single digest flushed when the queue is
idle), `immediate` (one message per event, the legacy behaviour),
`failures_only` (only final failures), or `off` (no automatic notifications).

`telegram_notify_lang` selects the language of Telegram notification copy:
`zh` (default) or `en`. All notifications (downloads, library scans, favorites
checks and the Telegram bot replies) share this language; gallery titles are
always shown untranslated.

`duplicate_policy` decides how the library scan resolves a gallery (same gid)
found under more than one scan root: `keep_first` (default, the already-stored
copy wins), `prefer_more_pages`, `prefer_newer`, `prefer_larger`,
`prefer_smaller`, or `manual` (never auto-resolve — everything is reported for
manual cleanup on the *Duplicate copies* page). All duplicates are recorded in
`duplicate_groups` (`kind = 'same_gid'`) regardless of policy.

`archive_roots` specifies multiple cold storage directories (multi-line string in Settings UI).
When cold archiving is triggered, the archiver queries remaining free disk space across all
configured roots via `statvfs` and automatically balances archives onto the mount point with the
most available space. Cold CBZ archives land under a two-level hash partition
(`cbz/{hh}/{ii}/{gid}-{safe_title}.cbz`, see `compute_cold_path` in
`services/cold/paths.py`); the title is only sanitized (unsafe characters replaced), not
transliterated.

## ExHentai search (discover)

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/eh/search` | Live ExHentai listing. Query: `q`, `category` (`f_cats` 0–1023 or comma-separated names), `min_rating` (`f_srdd`), `next` (`gid-ts` cursor), `list` (`search` default / `popular` / `watched` / `toplist`), `tl` for toplist (11 yesterday / 12 month / 13 year / 15 all-time). Paths: `/`, `/popular`, `/watched`, `/toplist.php?tl=`. **Never** `page=N`. Response `{state, items, next, list, tl}`. `state` is `ok` / `empty` / `not_logged_in` / `no_exhentai_access` / `challenge` / `rate_limited`. A 302 through `remoteapi.php` is `challenge`, not cookie failure. Items include local badges from `galleries` + `favorite_items`. EH payload cached 90s (errors 15s) keyed by query+list+cursor. Download/favorite reuse `POST /api/downloads` and `POST /api/favorites/add`. |

## Online reading (ExHentai, no local copy)

Browsing a gallery without downloading it. Direct H@H URLs are the primary
path; the image endpoint is a per-device server-side fallback. Except
`GET /api/eh/status` (allowed with a Bearer token), these routes are
session-cookie only. Invalid `gid`/`token` return `422`; upstream failures
return `502`.

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/eh/galleries/{gid}/{token}` | Online gallery detail, cached briefly. Returns `{state, gallery}`; `gallery` also carries local flags `in_library`, `gallery_id`, `favorited`, `favcat`, `download` when known. `state` is `ok`, `challenge`, `banned`, `auth` (not logged in), or `error`. |
| GET | `/api/eh/galleries/{gid}/{token}/pages` | Preview page listing. Query `p` (0-based page of the preview, default 0). Returns `{state, p, per_page, total, items: [{index, thumb}]}`; `total` is `null` when unknown, and `per_page` falls back to the cached first-page size. `state` uses the same values as the detail route. |
| GET | `/api/eh/galleries/{gid}/{token}/pages/{n}/resolve` | Resolve one 1-based page `n` to a direct H@H image URL. Query `retry` (0–2) retries through the alternate node. Returns `{state, page, url, width, height, expires_at}`. Errors use `{detail: {code}}`: `404 page_out_of_range`, `429 image_limit`, `502 upstream` / `host_not_allowed`, `503 banned` / `auth` / `challenge`. |
| GET | `/api/eh/galleries/{gid}/{token}/pages/{n}/image` | Server-side image proxy (fallback when the browser cannot reach image hosts). Serves bytes from a private disk cache with `ETag` and `Cache-Control: private`; supports `If-None-Match` → `304`. Shares the `online_reader_concurrency` limit with resolve. |
| GET | `/api/eh/galleries/{gid}/{token}/progress` | Online reading progress; `404` when none is stored. |
| PUT | `/api/eh/galleries/{gid}/{token}/progress` | Body `{page (1-based), total_pages?, title?, thumb?}`. Saves the cursor plus display metadata; `422` when `page > total_pages` or `thumb` points at a non-EH host. Oversized `title`/`thumb` values are dropped rather than failing the save. |
| GET | `/api/eh/history` | Recently read online galleries (newest first). Query `page`, `page_size` (≤100). |
| GET | `/api/eh/status` | Local state for up to 100 comma-separated `gids`. Returns `{items: [{gid, in_library, gallery_id, favorited, favcat, download_status}]}`; invalid or >100 gids return `422`. |

## Downloads

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/api/downloads` | Enqueue a gallery. Body: `{gid, token, title, mode, max_pages?, quality?}`. `max_pages` (int) requests a partial/sample download — only the first N pages are fetched; it is persisted and honored by the background worker. `quality` (`resample`/`original`) overrides the global `download_quality` for this task (page-by-page original downloads ignore H@H and fetch full-size images). Returns `202 {id, gid, status}`. |
| GET | `/api/downloads` | List tasks. Query: `page`, `page_size` (≤500), `status` (pending/downloading/success/failed/cancelled; any other value returns `422`). Items include `current_page`/`total_pages` progress, `retry_count`/`max_retries`, `archive_fallback` (boolean indicating whether an archive task fell back to page-by-page H@H mode), and `ingest_status` (`null`/`pending`/`done`/`failed`). Downloading and importing are separate phases: the task stays `downloading` with `ingest_status=pending` after the files are written, `success` is only recorded once the import finishes (`ingest_status=done`), and an import failure ends the task as `failed` with `ingest_status=failed` and an `error_message` starting with `ingest:`. Backed by the `idx_download_tasks_status_id` composite index to eliminate N+1 filesystem checks. A running task that hits an IP ban or an exhausted image quota goes back to `pending` with an `error_message` starting with `自动暂停：ExHentai` and spends no retry; tasks already queued are simply not claimed until the pause ends. |
| POST | `/api/downloads/{task_id}/cancel` | Cancel a pending or downloading task. An in-flight download is interrupted (page writes stop, partial files are removed; the worker does not write to disk upon cancellation). Cancel latency is bounded by the page-progress ticks (at most one in-flight page finishes first). A task that already reached a terminal state returns `409` with `detail: {status: "<real status>", message: "task already finished"}`. |
| POST | `/api/downloads/{task_id}/retry` | Re-queue a failed/cancelled/successful task (`{id, status:pending}`) and reset its retry counter. Returns `409` when another active task already exists for the same gid (`detail: "An active download already exists for this gid"`). A task that failed during import (`ingest_status=failed`) whose downloaded directory is still on disk is retried as `downloading` + `ingest_status=pending`: only the import runs again, with no network request and no GP spent. Otherwise the task goes back to `pending` with the ingest state cleared for a normal re-download. Transient failures re-queue automatically with exponential backoff up to `max_retries` (default 10); there is **no** automatic sweep that resurrects exhausted/failed tasks — recovery is manual retry (single or `/retry-all`). |
| DELETE | `/api/downloads/{task_id}` | `204` – permanently remove a download task and its attempt log. |
| POST | `/api/downloads/clear-success` | Remove every task with `status=success`. Returns `{deleted}`. Does not delete ingested gallery files. |
| POST | `/api/downloads/retry-all` | Re-queue pending/failed/cancelled tasks and reset their retry counters: at most one task per gid, gids already downloading are skipped, and an import failure whose files are still on disk only re-runs the import. Returns `{retried_count, count, task_ids}`. |
| POST | `/api/downloads/batch` | `202` — batch enqueue downloads. Body: `{items: [{gid, token, title?, mode?, quality?, max_pages?}], mode?, quality?, max_pages?}`. |

```bash
curl -b cookies.txt -X POST http://localhost:8001/api/downloads \
  -H 'Content-Type: application/json' \
  -d '{"gid": 12345, "token": "abcdef", "title": "Example", "mode": "full"}'
```

## Favorites (ExHentai)

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/favorites/categories` | The ten favorite folders with `enabled`/`mode`, plus `cloud_count` (live folder size from the favorites page header; when the header cannot be parsed the recorded count is returned instead, the unparsed result is not treated as a confirmed 0 and is cached only briefly, ~60 s, before retrying), `local_count`/`local_size` (galleries already local, from `favorite_items`), `cloud_size` (exact: local real size + fetched sizes of missing galleries, with an average estimate for the unfetched tail). |
| POST | `/api/favorites/sync-categories` | Refresh folder names from ExHentai. |
| POST | `/api/favorites/{favcat}/check` | `202` – scan folder `favcat`. A disabled folder runs check-only (`monitor_only`): records items and sizes but never downloads; an enabled folder downloads missing galleries per its mode. Mode semantics: `incremental` enqueues only gids never recorded in `favorite_items` (new additions), `monitor_only` never downloads, and `force` skips the recorded-set filter and enqueues every folder gallery not already in the local library (`galleries` table). Both `incremental` and `force` skip already-local galleries. Local `favorite_items` rows missing from a complete cloud listing are pruned; a failed page fetch fails the whole check, a listing that returns fewer than 50% of the recorded rows while ≥20 rows are recorded is treated as truncated and skips pruning (so a broken `nexturl` cannot delete the local set), and a folder reported as 0 by a successfully parsed page header is confirmed empty and prunes all its recorded rows. Manual runs always list the folder fully and refresh the persisted full-check deadline (`app_config` key `favorites_full_check`, 15-day max age; a missing entry is due, so the first run after an upgrade is full). Scheduled runs may skip the listing only when the live cloud count equals the known local count **and** every gid on page 1 is already recorded; a failed probe, an empty first page, or an unknown gid (e.g. a replaced version with an unchanged total) runs the full listing instead. A skipped run does not refresh the deadline but still triggers gallery-update detection. |
| POST | `/api/favorites/check-all` | `202` – check every configured folder at once (spawns one check per favcat). Returns `409` while a favorites check is already running. |
| GET | `/api/favorites/check-status` | Per-folder check progress: `{running, categories: {favcat: {running, done, total, error, skipped?}}, last_error}`. `done`/`total` track the cursor walk; `skipped: true` marks a scheduled run that skipped the full listing. |
| GET | `/api/favorites/cover` | Query `gid` + `token`. Fetches and caches a remote gallery cover (served as the image bytes); `404` when the gallery has no usable cover. |
| GET | `/api/favorites/{favcat}/items` | Paginated folder galleries (`page`, `page_size`, optional `state` = `all`/`local`/`cloud`, `q` = title search, `order_by` = `last_seen_desc`/`first_seen_desc`/`first_seen_asc`/`title_asc`/`title_desc`/`posted_at_desc`/`file_size_desc`/`rating_desc`/`page_count_desc`). Each row: `favcat`, `gid`, `token`, `title`, `url`, `first_seen_at`, `state` (`local`/`cloud`), and when the gallery is local (not expunged/trashed) `gallery_id`, `category`, `page_count`, `cover_url`, `file_size`, `tags`. Cloud-only galleries get cached metadata (`file_size`, `title_jpn`, `tags`, category) and `cover_url=/api/favorites/cover?gid=&token=` (disk-first; the check/`download-missing` pass warms `/gv-cache/remote-covers/{gid}.img`). The items response does not download covers. |
| POST | `/api/favorites/download-missing` | `202` – spawns a per-folder `_favorite_size_sync` pass that downloads cover files for every gallery in the folder missing a cover on disk (using the thumb URL captured from the favorites listing). Returns `409` while a favorites metadata sync is already running. |
| POST | `/api/favorites/remove` | Body `{gids: [...], delete_local?: bool}`. Remove galleries from ExHentai favorites (all folders, `favorites.php` `ddact=delete` like SXJ, chunked 25/batch with per-gid retry). Local `favorite_items` (and `delete_local` on-disk deletes) apply only to cloud-successful gids; `cloud_failed` keep their local rows. Returns `{cloud_ok, cloud_removed, cloud_failed, local_removed, deleted_local_galleries, failed_deletions}`. |
| POST | `/api/favorites/move` | Body `{gids: [...], target_favcat: int}` (0-9). Move galleries to another ExHentai favorite folder (`favorites.php` `ddact=favX`, chunked 25/batch with per-gid retry) and update local `favorite_items`. Returns `{gids, target_favcat, cloud_ok, cloud_moved, cloud_failed, local_moved}`. |
| POST | `/api/favorites/add` | Body `{gid?: int, token?: str, target_favcat: int, note?: str, items?: [{gid, token, title, note}]}`. Add galleries to an ExHentai favorite folder (`gallerypopups.php?act=addfav`; EH move — one gid one folder). Local write only for `successful_gids`, then migrate out of other local folders. Auth/network failure does not mark already-succeeded gids as failed. Returns `{gids, target_favcat, cloud_ok, cloud_added, cloud_failed, successful_gids, local_added}`. |
| POST | `/api/favorites/note` | Body `{gid, note, token?, favcat?}`. Update favnote via the same addfav channel; **local `favorite_items.note` is written only after cloud success**. |
| POST | `/api/favorites/download-selected` | Body `{gids: [...], archive?: bool, quality?: string}` — `202`; enqueues each selected **cloud-only** favorite gid (`{queued, skipped}`). Trashed/expunged local copies count as cloud (can re-download). `quality` applies to page-by-page as well as archive; `archive: true` uses the ExHentai zip channel. Alias: `POST /api/favorites/download-batch`. |
| POST | `/api/favorites/duplicates/scan` | `202` – background scan grouping favorite items into duplicate sets (same normalized title + same artist). |
| GET | `/api/favorites/duplicates/status` | Scan progress (`stage`, `done`, `total`, `last_error`) and result `groups` (`key`, `artist`, `items: [{favcat, gid, token, title, url, gallery_id, file_size, posted_at, first_seen_at, title_jpn, cover_data, tags}]`), `group_count`, `item_count`, plus `ignored` (always `[]`; the ignored page reads `/ignored`). Groups come from the persisted `duplicate_groups` rows (`kind='favorites'`, `status='open'`) so they survive a restart without rescanning. Cloud items are enriched via the batched gdata API (cover, size, posted date, tags); local items' posted dates are persisted onto `galleries.posted_at`. |
| POST | `/api/favorites/duplicates/ignore` | Body `{key, title?, gids?}` – dismiss the `kind='favorites'` group with that key (creates a dismissed row when the group has not been scanned yet). Only the favorites page is affected: a cross-GID group with the same key stays visible. |
| DELETE | `/api/favorites/duplicates/ignore?key=` | Restore a previously ignored favorites group (re-opens its `kind='favorites'` row). |
| POST | `/api/favorites/duplicates/unignore` | Query `key` – restore an ignored duplicate group (alias for DELETE ignore). |
| GET | `/api/favorites/duplicates/ignored` | List the dismissed `kind='favorites'` rows (each with `key`, `title`, `gids`, `items`) so they can be restored. |
| GET | `/api/galleries/{identifier}/favorite` | Which favorite folders a gallery is in: `{gid, favorite: bool, favcats: [...]}`. |

## Archives (ExHentai zip channel)

ExHentai's official archive download: the server packs the whole gallery into a
zip (charging GP) and the client streams it on a single connection, which is
much faster than per-page H@H fetches for large galleries. Tasks created with
`archive: true` (or `mode` containing `"archive"`) run through this channel.
The executor reads `archiver.php`, requests the zip once (the returned URL is
persisted under `.gv-{gid}/.archive.json` so retries resume with a Range request
instead of re-charging GP), streams it, unzips, renames images by page order and
writes the same `.ehviewer`/`.galleryvault.json` metadata as a page-by-page
download. If the task's quality tier changes between attempts, the cached URL and
partial zip are discarded and the archive is requested again for the new tier
(which may charge GP again). Streaming is capped at 2 concurrent archive
transfers and aborts when throughput stays below the low-speed floor (default
10KB/s after a 30s warm-up). Insufficient GP, a missing tier or an expired link
falls back to page-by-page download, or fails the task without retries when
`archive_fallback_pages` is off.

Every extracted page is verified before anything is published. Any bad page fails
the task (`error_message` starts with `ArchiveBadPagesError:` and lists the page
numbers), nothing is ingested, there is no fallback or automatic retry, and the
paid URL is kept so that a manual retry downloads the zip again without a new
charge while the link is valid.

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/api/archives/preview` | Body `{gids: [...]}`. Read-only, **does not charge GP**: returns `{funds, items:[{gid, title, resample_cost, resample_size, original_cost, original_size, resample_available, original_available}]}`. Tokens are resolved from `favorite_items` (and gallery-update rows); unavailable gids are omitted and per-gallery fetch failures carry an `error` field. Uses the leased ExHentai client (`get_leased_eh_client`), so a hot client rebuild never retires the instance used by an in-flight request; returns `503` when no client is available. |

The scheduled favorites check uses the archive channel when
`favorites_archive_enabled` is on: galleries whose `filecount` exceeds
`favorites_archive_max_pages` (0 = all) are archived with the `archive_quality`
tier, the rest download page-by-page.

## Gallery updates (re-uploaded versions)

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/updates` | Re-upload tracking. Query `page`, `page_size`, `state` (`active` = everything except ignored, `all`, `pending`, `downloading`, `failed`, `ignored`). `active` filters ignored rows in SQL, so `total` matches the returned items. Each row: `id`, `gallery_id` (old local copy), `old_gid`, `new_gid`, `title`, `favcat`, `favcat_name`, `status` (`pending`/`downloading`/`failed`/`ignored`), `error_message`, `detected_at`, `updated_at`, `cover_url`. Detection: a local gallery whose gid is not in any favorite folder but whose normalized title matches a favorite item. If the new gid is already in the local library, detection finalizes immediately (deletes the old copy; ignored rows are left alone). An in-flight download for the new gid is pinned onto the update row (`downloading`) so the finalize loop can close it. |
| POST | `/api/updates/scan` | `202` – trigger a detection scan now (also runs automatically after every favorites check). Returns `409` while a detection scan is already running. |
| GET | `/api/updates/status` | Detection/update status: `{detecting, last_detected_at, last_run, last_error, last_found, counts: {pending, downloading, failed, ignored}}`. |
| POST | `/api/updates/update` | Body `{ids: [...], archive?: bool, quality?: string}` – `202`; enqueues the new-gid download for each pending row (`{started, skipped}`). If the new gid is already local, the old copy is deleted immediately (no extra download). `archive: true` uses the ExHentai archive channel with the given quality tier. When the download finishes, the old local copy is deleted (files + row, cascade-deleting the update row). |
| POST | `/api/updates/ignore` | Body `{ids: [...]}` – mark rows ignored (hidden from the active list, restorable). |
| POST | `/api/updates/unignore` | Body `{ids: [...]}` – restore ignored rows to `pending`. |
| GET | `/api/updates/ignored` | Paginated list of currently ignored rows (for the restore page). |
| POST | `/api/updates/delete` | Body `{ids: [...]}` – permanently remove failed/ignored update records (`200 {deleted}`). |

## Galleries (local library)

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/galleries` | Search/browse. Query: `page`, `page_size`, `q`, `tags` (csv `ns:name`), `tag_mode` (and/or), `tag_match` (exact/fuzzy), `category` (including `__not_fav__`), `read_status`, `min_rating`, `page_min`/`page_max`, `size_min`/`size_max` (bytes, `coalesce(storage_size,file_size)`), `posted_from`/`posted_to`, `uploader` (substring), `image_quality` (`original`/`resample`), `min_local_rating` (1–5), `list_id`. Language shortcuts are ordinary `language:` tags. |
| GET | `/api/galleries/trash` | Paginated list of soft-deleted galleries in trash. Query: `page`, `page_size`. (200 JSON, 422). |
| GET | `/api/galleries/expunged` | Paginated list of expunged/banned galleries on EH. Query: `page`, `page_size`. (200 JSON, 422). |
| GET | `/api/galleries/random` | `{id}` of a random non-expunged gallery (`404` when empty). |
| GET | `/api/galleries/{identifier}/next` | `{id}` of the next non-expunged gallery (ascending by id) — used by the reader to advance past the last page (`404` when none). |
| GET | `/api/galleries/{identifier}` | Metadata including `local_rating` / `local_note`, page list, tags (`local:` custom tags live alongside EH tags), `spider_info`, `eh_url`, and `series` (`null` or `{id, name, author}`; `author` follows the `/api/series` list rule and is only filled when another series has the same name). |
| PATCH | `/api/galleries/{identifier}/local` | Body `{local_rating?, local_note?, local_tags?}`. Local stars 1–5 (null clears), note, and `local:` tags only — does not replace ExHentai tags. |
| GET | `/api/galleries/{identifier}/lists` | Local lists that contain this gallery. |
| POST | `/api/galleries/{identifier}/download-original` | `202` – enqueue download for original quality. Body `{archive?: bool}` (supports page-by-page or ExHentai archive channel). A superseded resampled copy under the download root is removed upon completion; a copy under a library root is kept and reported on the duplicates page. |
| POST | `/api/galleries/{identifier}/redownload` | `202` – enqueue redownloading this gallery (`mode=gallery` or `gallery_archive`; does not follow replacement chains). Query: `quality` (`original`/`resample`), `archive` (bool), `allow_copy` (bool). When `storage_path` is outside the download root and `allow_copy` is not set, returns `409` with `detail.code = "requires_copy"`; resend with `allow_copy=true` to create a new copy in the download root (the original stays and is reported as a duplicate). Returns `409` when an active download already exists for the gid. |
| DELETE | `/api/galleries/{identifier}` | Remove a gallery (cascades to pages, tag links, progress, history). Query `delete_files=true` also deletes on-disk files; partial disk deletion failure returns `500` with `failed_paths` and `deleted_paths` in the body, removing deleted copy paths from DB and keeping the row if residual copies remain. Copies inside library/download roots and archive/cold-storage roots (`archive_roots`, falling back to `cold_storage_root`) are deletable; a path equal to a configured root (and the filesystem root), a path outside every root, and a symlink escaping the roots are refused as deletion targets. |
| POST | `/api/galleries/delete-bulk` | Body `{ids: [...], delete_files?: bool}`. Bulk remove galleries by id; `delete_files` also deletes on-disk files, keeping each row whose files failed to delete. Returns `{deleted, failed_deletions}`. Ids are processed in 500-row batches to stay under asyncpg's parameter limit. |
| POST | `/api/galleries/delete-filtered` | Body `{q?, category?, tags?, tag_mode?, tag_match?, delete_files?}`. Remove every gallery matching the current library filter (same semantics as `GET /api/galleries`). The backend pages the filter and deletes in 500-row batches, so the client never sends a huge id list. Returns `{deleted, matched, failed_deletions}`. When `matched` exceeds 5000 the request is rejected with `409` (refine the filter or delete in batches). |
| POST | `/api/galleries/expunged/redownload` | Body `{ids: [...]}`. Batch queue re-download for expunged galleries. (200 JSON, 422). |
| POST | `/api/galleries/restore` | Body `{ids: [...]}`. Restore galleries from trash. (200 JSON, 422). |
| POST | `/api/galleries/purge` | Body `{ids: [...], delete_files?: bool, delete_all_copies?: bool}`. Permanently purge soft-deleted galleries (and disk files when `delete_files=true`). With `delete_files=false` the rows are removed but disk copies are kept; each result then includes `orphan_paths` listing those now-untracked paths and a warning is logged. Disk deletion accepts copies in archive/cold-storage roots as well, using the same root guards as single deletion. (200 JSON, 422). |
| GET | `/api/galleries/{identifier}/export.cbz` | Download the gallery as a CBZ (requires session cookie authentication). An on-disk `.cbz` is streamed with `FileResponse`; a directory gallery is packed in page order (`ZIP_STORED`) to a tempfile. Member paths must resolve inside the gallery directory (zip-slip → `400`); missing files → `404`. Records an `export-cbz` task log. |
| GET | `/api/galleries/{identifier}/pages/{page_index}` | Stream one page image (`image/jpeg`/`image/png`/…). |
| GET | `/api/galleries/{identifier}/pages/{page_index}/meta` | Probe animation properties (`{animated: bool, duration_ms: int}`). GIF/WebP frame delays are summed from a binary scan without decoding bitmaps (`duration_ms` capped at 120000); Pillow fallback is at most 50 frames. Used by the adaptive reader slideshow. `404` when the page does not exist or is out of range, `400` for an invalid page path, `500` when no scanner handles the storage, and `500` when the page file cannot be read (errors are no longer reported as a static image). |
| GET | `/api/galleries/{identifier}/thumb/{page_index}` | Serve a cached static JPEG thumbnail for a page (generated on first access into `/gv-cache/thumbs`, `Cache-Control` + `ETag`). |
| GET | `/api/galleries/{identifier}/progress` | Reading progress (`current_page`, `total_pages`). |
| PUT | `/api/galleries/{identifier}/progress` | Body `{current_page, total_pages}` – advances progress and records history. Progress only moves forward: sending a page lower than the stored one leaves it unchanged (intentional re-reading is not recorded); use the DELETE endpoints to reset. |
| DELETE | `/api/galleries/{identifier}/progress` | Clear reading progress and that gallery's history row (`204`). Removes it from Continue Reading / History. |
| DELETE | `/api/galleries/progress` | Clear / reset reading progress for all galleries (`204`). Requires query parameter `confirm=true` (`400 Bad Request` if omitted) to prevent accidental bulk wipe. |
| POST | `/api/galleries/{identifier}/sync-tags` | Sync tags from ExHentai. |
| GET | `/api/galleries/integrity` | Paged list of galleries with integrity issues (`page`, `page_size` ≤ 500). Does not trigger a scan. Returns `{total, page, page_size, magic_scan, items: [{id, gid, title, page_count, actual_pages, file_count, cover_url, storage_path, tags}]}` where `magic_scan` contains `{running, started_at, completed_at, scanned, total, corrupt}`. |
| POST | `/api/galleries/integrity/scan` | `202` – trigger background file integrity magic header scan (JPEG/PNG/WebP/GIF magic header and 4/8-digit zero padding). If globally paused, returns `200 {"status": "paused", "detail": "Global paused: integrity scan is disabled"}` without spawning. If already running, avoids duplicate spawn. Returns current `magic_scan` summary (`running`, `started_at`, `completed_at`, `scanned`, `total`, `corrupt`). |

Galleries with integrity anomalies (missing pages or corrupted magic headers) can be incrementally repaired via `POST /api/galleries/{identifier}/redownload`. The downloader re-fetches only the corrupt or missing pages while preserving valid images and existing metadata, saving upstream bandwidth and IP quota.

Example:

```bash
curl -b cookies.txt 'http://localhost:8001/api/galleries?q=myth&page=1&page_size=24'
```

## History & Tags

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/history` | Reading history (`page`, `page_size`). |
| DELETE | `/api/history` | Clear history (`204`). Requires query parameter `confirm=true` (`400 Bad Request` if omitted) to prevent accidental clearing. |
| GET | `/api/tags/search` | Search local tags. Query `q`, `page`, `page_size` (≤500), `namespace`. Items include `display` (Chinese translation when available) and `usage_count`. With `zh=1`, `q` is matched against Chinese translations (for the tag-autocomplete in the search box). |
| GET | `/api/tags/search/status` | Tag translation auto-update status (`entries`, `last`, `last_error`, `source`, `interval_minutes`). |
| POST | `/api/tags/search/reload` | `202 {"accepted": true}` – start a background download/reload of the latest EhTagTranslation release (`db.text.json`) and return immediately; progress and errors are reported by `GET /api/tags/search/status`. Returns `409` while a reload is already running and `503` when background tasks are unavailable. |

Tag translations are updated **in the backend** from the latest
[`EhTagTranslation/Database`](https://github.com/EhTagTranslation/Database)
release (the same source ehsyringe uses). A background task runs every
`TAG_TRANSLATION_UPDATE_INTERVAL_MINUTES` (default 720, `0` disables); a manual
refresh is available via the button in Settings. Markdown icon syntax
(`![alt](url)`) embedded in translations is stripped for display.

## Series

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/series` | Paged list of series summary cards: `{items, total, page, page_size}`. Query: `page` (default 1, clamped to ≥1), `page_size` (default 25, clamped to `1..200`), `q` (case-insensitive substring match on series name), `category` (`comics` = doujinshi/manga default, `other`, `all`; legacy `show_all=1` maps to `all`), `sort` (`updated` default, `count`, `name`). Each item returns `{id, name, match_key, name_manual, author, count, local_count, cloud_count, cover_url, created_at, updated_at}` without full member lists; `author` is the most common author parsed from member titles and is only filled when another series in the library has the same name (otherwise `null`); `cover_url` matches the first volume in the series detail order, and `updated_at` / `sort=updated` uses the latest local member ingest time (`Gallery.created_at`), falling back to the latest cloud member posted time (`GalleryMetadata.posted_at`) when a series has cloud-only members (and `Series.created_at` when empty) so tag sync or cold archiving does not reorder series. |
| GET | `/api/series/{series_id}` | Series detail with volume-ordered paginated members: `{id, name, match_key, name_manual, count, local_count, cloud_count, cover_url, created_at, updated_at, total, page, page_size, galleries}`. Query: `page` (default 1), `page_size` (default 24, clamped to `1..200`), `tags_limit` (default 4, `0` = all, max 64). Members include local galleries and cloud-only favorites with `source` (`auto` / `manual`) and `cover_url`. Returns `404` when not found. |
| POST | `/api/series` | Body `{name}` — create a manual series group (`201`). |
| PATCH | `/api/series/{series_id}` | Body `{name}` — rename a series group. |
| DELETE | `/api/series/{series_id}` | Delete a series group and its memberships (`{deleted, id, tombstoned}`). |
| POST | `/api/series/{series_id}/items` | Body `{gallery_ids: [...]}` — add local galleries to the series (`422` when `gallery_ids` is missing). |
| POST | `/api/series/{series_id}/items/remove` | Body `{gallery_ids: [...], gids: [...]}` — remove local galleries or gids from the series. |
| GET | `/api/series/{series_id}/cloud-candidates` | Query `q` (optional) — search cloud favorites candidates eligible to add to this series. |
| POST | `/api/series/{series_id}/cloud-items` | Body `{gids: [...]}` — add local or cloud-only favorite members by gid to the series. |
| POST | `/api/series/{series_id}/cloud-items/remove` | Body `{gids: [...]}` — remove cloud members from the series. |
| GET | `/api/series/tombstones` | List deleted auto-series tombstones ordered by `deleted_at` descending. |
| DELETE | `/api/series/tombstones/{tombstone_id}` | Revoke a tombstone (`404` `tombstone_not_found`) so the next rebuild can recreate the series. |
| POST | `/api/series/rebuild` | Trigger full series re-clustering and rebuild; logs progress to task history as `series-rebuild`. Returns `409` while a rebuild is already running. |

## Pause & Cold archive

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/pause` | Get current global background tasks pause status: `{paused: bool}`. |
| POST | `/api/pause` | Set or toggle global pause status. Body: `{paused: bool}`. `paused: false` also lifts an image-quota pause; an ExHentai IP ban stays until it expires. (200 JSON, 422). |
| GET | `/api/archive` | Get cold archive status and statistics. (200 JSON). |
| POST | `/api/archive` | Trigger cold archive packaging/migration run. (202 JSON, 422). |
| POST | `/api/archive/restore` | Body `{ids: [...]}`. `202` – move the given cold galleries back to the download root as a background task (`unarchive`, cancellable, recorded in `#/logs`). Returns `{status: started\|running, total}`; `422` when `ids` is empty. Restore is a move: pages are re-materialised as `0001.ext` under `download_root/<gid>-<title>`, the pointer is switched in one short transaction, and the cold pack is deleted after commit. A per-gallery failure leaves that cold pack and DB row unchanged. |
| POST | `/api/galleries/{identifier}/archive` | `202` – archive a single hot gallery to cold storage in the background. `409` when the gallery is already cold; `422` when no cold root is configured. |
| POST | `/api/galleries/{identifier}/unarchive` | `202` – move one cold gallery back to the download root (background, cancellable, recorded as `unarchive`). `409` when the gallery is not cold; returns `{status: running}` when an unarchive batch is already active. Failure keeps the cold pack and the DB row untouched. |
| POST | `/api/system/purge-archived-sources` | `200` — Safe background purge of unpacked source directories in the downloads directory when a corresponding CBZ archive already exists in cold storage (`archive_roots`). Actively skips galleries with pending or downloading tasks, verifies matching GIDs across cold and hot locations, deletes the source folder only when nothing in it would be lost (otherwise keeps and logs it), decrements physical disk usage, and records a task in `#/logs`. Returns `{deleted_dirs: int, reclaimed_bytes: int, active_skipped: int}`. |

## Library scan, tag-sync & thumbnails

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/scan` | Current scan status (`running`, `started_at`, `completed_at`, `scanned`, `persisted`, `success`, `errors`, `expunged`, `duplicates`, `duplicate_gids`, `last`). |
| POST | `/api/scan` | `202` – trigger a library scan. PDFs without extractable embedded images are not ingested and count as errors; a corrupt/encrypted archive is parsed and reported once per process, then skipped until the file signature changes (repaired/replaced) or the process restarts; the expunge pass also marks rows ingested through a symlink that escapes every root as `expunged` and leaves their disk files untouched, and the whole expunge pass is skipped when the scan is incomplete. |
| GET | `/api/scan/duplicates` | Duplicate-copy groups found by the last scan. Each group (`gid`, `status` (`open`/`dismissed`), `policy`, `winner_path`) lists every physical copy with `path`, `key`, `gallery_id`, `storage_type`, `title`, `page_count`, `file_size`, `posted_at`, `is_current`, `tags`. |
| POST | `/api/scan/duplicates/{gid}/resolve` | Body `{path, delete_others?}` – make `path` the stored copy (the gallery row is re-pointed at it). With `delete_others=true` the other copies are deleted from disk (paths must resolve inside the scan roots or archive roots — `archive_roots`, falling back to `cold_storage_root` — and be listed in the group); a configured root itself, a path outside every root, and a symlink escaping the roots are refused. The group is dropped only when every copy was deleted; otherwise the group stays and `failed_paths` lists the survivors. |
| POST | `/api/scan/duplicates/{gid}/dismiss` | Hide a duplicate group (survives rescans until the copies actually change). |
| POST | `/api/scan/duplicates/{gid}/restore` | Bring a dismissed group back. |
| POST | `/api/scan/duplicates/{gid}/{status}` | Set a duplicate group's status directly: `status` is `open` or `dismissed` (any other value returns `422`; `404` when the group is missing). Canonical route used by the frontend; `/dismiss` and `/restore` remain as aliases. Returns `{status}`. |
| GET | `/api/scan/duplicates/thumb/{key}` | Lazily-generated JPEG cover thumbnail for one copy (cached under `/gv-cache/thumbs/dup/{key}/0.jpg`). Invalid keys (`..`, slashes, or absolute paths) return `404`. |
| GET | `/api/library/duplicates/cross-gid?status=open\|dismissed` | Cross-GID duplicate clusters grouped by normalized title and artist, read from the persisted `duplicate_groups` rows (`kind='cross_gid'`, default `status=open` and still `present`; `status=dismissed` also lists groups the latest scan no longer finds) – a restart does not need a rescan. Returns `{ready: bool, count: int, groups: [{id, key, artist, status, items: [{gid, token, title, title_jpn, display_title, gallery_id, storage_path, cover_url, cloud, ...}]}]}`; `id` is the row id used by the dismiss/restore routes. `ready=false` until this kind has completed at least one scan. Groups combine both local galleries and cloud-only favorite entries with tags, category, and page count. Clustering strips convention/group prefixes (e.g. `(C100)`, `[Group]`) and matches artist namespaces and normalized title strings with multi-tier scoring. |
| POST | `/api/library/duplicates/cross-gid/{id}/dismiss` | `200 {status: "dismissed"}` – hide one cross-GID group from the open list; the decision is stored on its `kind='cross_gid'` row and survives rescans/restarts. `404` when the id is not a cross-GID row. |
| POST | `/api/library/duplicates/cross-gid/{id}/restore` | `200 {status: "open"}` – put a dismissed cross-GID group back on the open list. `404` when the id is not a cross-GID row. |
| POST | `/api/library/duplicates/cross-gid/refresh` | `202` – spawn a background re-clustering of cross-GID candidates and return the current persisted view immediately (`409` while a scan is already running). Ignore/restore state lives on `duplicate_groups`; a rescan keeps dismissed groups dismissed. Under the `content` engine nothing is computed: the answer is the first page of the GET, and the worker keeps relations current on its own. |
| POST | `/api/library/duplicates/decisions` | Body `{verdict: "distinct"\|"same", gids?: [...], scope?: "cross_gid"\|"favorites", group_key?: str, member_count?: int}` – record pair-level content-dedup decisions (`200 {verdict, pairs, written}`; `409 group_changed` if group size shifted, `422 unknown_gid` for unknown gids). |
| POST | `/api/library/duplicates/decisions/revoke` | Body `{gids?: [...], scope?, group_key?, member_count?}` – revoke stored pair-level content-dedup decisions (`200 {pairs, removed}`). |
| POST | `/api/library/duplicates/delete` | Body `{items: [{gid, keeper_gid}], remove_favorite?: bool}` – re-read files live under the shared local delete lock, verify byte-for-byte containment, transfer user metadata (lists, manual series, ratings, notes, `local:` tags, and matching-page reading progress) to `keeper_gid`, and delete redundant copies (`200 {results, deleted, rejected, failed}`). |
| GET | `/api/library/duplicates/engine` | Current content-dedup engine status (`engine`, `saved_engine`, `fallback_reasons`, `worker_enabled`, `worker`, `progress`, `blockers`, `verify`, `skipped_authors`). |
| POST | `/api/library/duplicates/verify` | `202 {started: true}` – run pre-switch content-dedup verification (`dedup-verify`); returns `409` when the worker is disabled, relations are stale, or a check is already running. |
| GET | `/api/tag-sync/status` | Background tag-sync worker status (`running`, `queued`, `total`, `processed`, `succeeded`, `failed`, `retries`, `interval`, `last_error`, `category_refreshed`, `category_refresh_running`). |
| POST | `/api/tag-sync/start` | `202` – re-queue every gallery still needing a tag sync for a manual full run. Returns immediately with `{status: "started", queued: 0}`; the pending-id walk is seeded in the background. Returns `200 {status: "paused", detail: ...}` when globally paused, `409` while a seeding pass is already running, and `503` when background tasks are unavailable. |
| POST | `/api/tag-sync/refresh-categories` | `202` – run a one-time category backfill: galleries in the generic bucket that have ExHentai coordinates but were never category-refreshed are re-fetched and classified; galleries 404 on ExHentai are moved to `deleted`. Status is visible via `category_refreshed`/`category_refresh_running` on `/api/tag-sync/status`. |
| POST | `/api/tag-sync/repair-categories` | `200` — Fast local category self-healing: synchronizes category fields in the local database directly from existing `.galleryvault.json` or cached metadata, instantly repairing galleries mistakenly lumped into `Misc` or `Other` without external network requests to ExHentai. Returns `{repaired: int, total: int}`. |
| GET | `/api/thumbs/status` | Thumbnail generation worker status (`running`, `queued`, `processed`, `succeeded`, `failed`, `total`, `last_error`). |
| POST | `/api/thumbs/generate` | `202` – queue every gallery with missing thumbnails for background generation. Also forgets recorded decode failures, so those pages are tried again. |
| GET | `/api/notifications` | In-app notification ring (maxlen 100): `{items, unread_count}`. Loaded from `cache/notifications.json` on startup and rewritten on change; write failures are logged only. |
| POST | `/api/notifications/read` | Mark every item read; returns the same shape as GET with `unread_count: 0`. |
| POST | `/api/notifications/clear` | Clear every notification; returns `{items: [], unread_count: 0}`. |
| GET | `/api/opds` | OPDS Atom catalog of recently ingested galleries (supports session cookie or HTTP Basic auth). Acquisition links `GET /api/galleries/{id}/export.cbz`. |
| GET | `/api/system/storage` | Library / downloads / cache usage. Missing roots report `bytes: 0` (not 500). `largest` is the top 10 by DB `storage_size`. |
| GET | `/api/saved-searches` | Named library filters stored in `user_settings.saved_searches` (get+merge, max 30). |
| POST | `/api/saved-searches` | Body `{name, query}`. |
| DELETE | `/api/saved-searches/{search_id}` | Remove one saved search. |
| GET | `/api/lists` | Local lists (`id`, `name`, `count`). Independent of ExHentai. |
| POST | `/api/lists` | Body `{name}`. |
| PATCH | `/api/lists/{list_id}` | Rename. |
| DELETE | `/api/lists/{list_id}` | Delete list and memberships. |
| POST | `/api/lists/{list_id}/items` | Body `{gallery_ids}` — add (CBZ without gid allowed). |
| POST | `/api/lists/{list_id}/items/remove` | Body `{gallery_ids}`. |
| GET | `/api/quota` | Cached GP + Image Limit. JSON `{gp, image_limit: {current, limit}, image_limits, checked_at, error, cached}`. On failure `error` is a generic `"quota check failed"` text; internal exception strings are not echoed. |
| GET | `/api/logs` | Aggregated activity log: `{running: [...], finished: [...]}`. `running` lists the live background tasks (each with `task` (scan/tag-sync/thumbs/metadata), `started_at`, `done`, `total`, `stage`, `cancellable`); `finished` is the latest-first history of completed tasks with `task`, `started_at`, `completed_at`, `status` (success/failed/cancelled), `reason`, `done`, `total`. |
| POST | `/api/logs/{task}/cancel` | `202` – request cancellation of a running background task (`scan`, `tag-sync`, `thumbs`, `metadata`, `archive`, `unarchive`). The worker stops at the next safe point; the queue is drained for queue-based tasks, and batch archive/restore stop between galleries. `thumbs`/`tag-sync` return `409` when nothing is running and no jobs are queued. Cancelling only stops the current run: the long-lived worker keeps polling and the next trigger starts a fresh run. |
| GET | `/api/system/logs` | In-memory diagnostic ring buffer (query: `min_level` (default INFO), `limit` (default 100, ≤500), `search` (text search)). Items include timestamp, level, logger, message, and extras (request id, worker context); secrets are masked, including in `exception` tracebacks (stored raw, masked on read). httpx 2xx/3xx access lines (including Telegram `getUpdates` long-poll) are omitted; 4xx/5xx and business logs are kept. |
| POST | `/api/system/logs/level` | Body `{level}` (`DEBUG`/`INFO`/`WARNING`/`ERROR`) — change the process log level without restart. |
| DELETE | `/api/system/logs` | Clear the in-memory ring buffer (`200 {"status":"cleared"}`). |
| GET | `/api/system/logs/download` | Download `galleryvault.log` (rotated file under configured log root plus recent memory lines) as an attachment. The file path must resolve within the log root (`403` if out-of-bounds, `404` if missing). |

## Errors

- `400`/`422` – invalid input (validation).
- `401` – authentication required (API routes), or an invalid/revoked Bearer token.
- `403` – Bearer token used on a non-whitelisted endpoint, or a CSRF / cross-origin rejection.
- `404` – resource not found.
- `409` – conflict (e.g. download already queued, a batch/rebuild task is already running, or a favorites metadata sync is already running).
- `428` – security-sensitive settings change without confirmation (see `POST /api/settings`).
- `429` – login rate limited or account backoff; `Retry-After` states when to retry.
- `502` – upstream ExHentai request failed (error detail is scrubbed of cookies/tokens).
- `503` – a backend service (downloader, database) is unavailable.
