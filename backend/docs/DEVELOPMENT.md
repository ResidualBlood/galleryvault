# Development Guide

This document explains how GalleryVault is structured. The project is organized
as a **monorepo** containing the backend (`backend/`: FastAPI JSON API + PostgreSQL),
the frontend (`frontend/`: Vue 3 + Vite + TypeScript SPA built to `dist/` and
served by nginx), and documentation.
This file covers the backend.

## Architecture overview

```
Browser ── :8000 ──▶ nginx (frontend/: built SPA, proxies /api,/login,/logout)
                          │
Browser ── :8001 ──▶ FastAPI app (backend/galleryvault/app/main.py + routers) ──▶ PostgreSQL
                          │
                    /api/* JSON routes (galleryvault.app.routers)
```

- **Frontend** (`frontend/`) is a Vue 3 + Vite + TypeScript SPA. `npm run build`
  emits `dist/`, which nginx serves on port 8000 and reverse-proxies `/api`,
  `/login` and `/logout` to the backend service (`http://backend:8001`).
- **Backend** (`backend/`) is a **pure JSON API** on port 8001 (container
  port 8001): no HTML pages, no static files.
- **Database**: PostgreSQL 18 runs alongside the backend in the root
  `docker-compose.yml`; its data persists in `./db-data` (next to the compose
  file).

Key points:

- **Authentication is cookie-based.** The `auth_and_csrf_middleware`
  (`galleryvault/app/middleware.py` → `_auth_and_csrf`) returns `401` JSON for
  unauthenticated `/api/*` requests and `303` to `/login` for other paths; the
  SPA detects the `401` and shows the login form. Login is performed by
  `POST /login` (form-encoded) which sets the session cookie, and `POST /logout`
  clears it. Only `/healthz`, `GET/POST /login` and `POST /logout` bypass auth
  (so `/metrics` needs a session too). Companion-script Bearer tokens are
  accepted on `_BEARER_ALLOWED_ROUTES` only.
- **CSRF**: `/api/` mutations check `Origin` → `Referer` → `X-CSRF-Token`
  (cookie `galleryvault_csrf`, set on GET, 30-day `lax`, readable by JS). The
  SPA (`frontend/src/api/client.ts`) sends `X-CSRF-Token` on POST/PUT/DELETE/PATCH.
  `Sec-Fetch-Site: cross-site` is rejected. HTML form POSTs still use the
  double-submit cookie.
- **Observability**: `GET /metrics` exposes Prometheus-style counters (requests,
  download/scan/tag-sync activity); every request carries a `X-Request-ID`
  correlation header (echoed in responses and structured logs), so a failing
  request can be traced across the nginx / backend / DB boundary.
- **Favorites skip heuristic**: a scheduled check may skip the full folder
  listing only when the live cloud count equals the known local count, every gid
  on page 1 is already recorded, and the persisted full-check deadline
  (`app_config` key `favorites_full_check`, `FAVORITES_FULL_CHECK_MAX_AGE_DAYS`
  = 15 days in `services/favorites/poll.py`) has not expired. Manual runs and
  `force` folders never skip; a skipped run does not refresh the deadline.

## Project layout

```
galleryvault/          # Monorepo root
backend/
  galleryvault/
    app/
      main.py          # FastAPI application factory and assembly (<=100 lines)
      state.py         # AppState runtime container and service factories
      middleware.py    # Authentication and CSRF protection middleware
      lifespan.py      # Lifespan startup/shutdown and background workers
      dependencies.py  # FastAPI dependencies and injection helpers
      routers/         # domain route handlers
        auth.py core.py tasks.py settings.py downloads.py favorites.py updates.py
        eh.py eh_online.py eh_online_proxy.py eh_progress.py
        galleries/     # listing.py / detail.py / delete.py
        maintain/      # integrity.py / favorite_duplicates.py
        series.py lists.py reading.py tags.py duplicates.py saved_searches.py
        notifications.py opds.py galleries_media.py
      params.py        # shared query/auth/alias helpers (_tags_for_galleries, _tag_count)
    auth.py            # password hashing + session cookies
    config.py          # Settings model + DB persistence
    db/                # SQLAlchemy models, session, Unit of Work
      models.py repositories/  # galleries/favorites/downloads/updates/jobs/settings
      repository.py    # backward-compatible re-exports
    logging.py         # structured log formatter, ring buffer, httpx 2xx filter
    observability.py   # request-id middleware + /metrics counters
    secrets.py         # at-rest encryption (ENCRYPTION_KEY)
    scanners/          # ehviewer / zip / rar / folder scanners + registry
    services/          # modules + subpackages:
      cold/ download/ eh/ favorites/ library/ maintain/ reading/ tgbot/
      (e.g. downloader.py, download/, favorites/, eh_client.py, ingest.py,
       library/, tag_sync.py, tag_translation.py, telegram.py, thumbnails.py)
  alembic/             # database migrations (0001..0048)
  tests/               # pytest suite
  docs/                # this guide, API.md, openapi.json
  Dockerfile
  pyproject.toml
  requirements.txt
```

The frontend is a Vue 3 + Vite + TypeScript SPA; its layout, build and test
commands live in `frontend/README.md`. User docs live in `docs/wiki/` and
`docs-site/`.

## Running locally (without Docker)

1. Create a virtualenv with Python 3.12 and install:

   ```bash
   cd backend
   python -m venv .venv && source .venv/bin/activate
   pip install -e ".[dev]"
   ```

2. Start PostgreSQL and export the connection string, e.g.:

   ```bash
   export DATABASE_URL=postgresql+asyncpg://galleryvault:galleryvault@localhost:5432/galleryvault
   export AUTH_SECRET=dev-secret
   export AUTH_PASSWORD_HASH=$(python -c "from galleryvault.auth import hash_password; print(hash_password('changeme'))")
   ```

3. Apply migrations and run the API:

   ```bash
   alembic upgrade head
   uvicorn galleryvault.app.main:app --reload --port 8001
   ```

4. Run the frontend dev server from `frontend/` (`npm ci && npm run dev`); it
   proxies `/api`, `/login`, `/logout` to `$GV_BACKEND` (default
   `http://127.0.0.1:8201`). `docker compose -f docker-compose.dev.yml up -d
   --build` starts the hot-reloading backend and database alongside it.

## Building the container

From the **monorepo root** (`galleryvault/`):

```bash
docker compose build
docker compose up -d
```

This builds `backend/` and `frontend/` images, starts PostgreSQL with
persistence in `./db-data`, and maps frontend to host port 8000 and backend
to host port 8001.

Published images are `residualblood/galleryvault-backend` and
`residualblood/galleryvault-frontend`. Runtime containers are **authoritative**:
`docker cp` edits do **not** persist across recreation.

## Testing

```bash
# inside the container (or a venv with the same DB configured)
python -m pytest tests -q -p no:cacheprovider
```

`tests/test_auth.py` exercises the auth gate and the JSON API contract.
`test_scanners.py`, `test_p1_services.py`, and `test_latest_requirements.py`
cover the library/scanning services. The tests run against a real PostgreSQL
(the container's `DATABASE_URL`); the `db_isolated` autouse fixture stubs the
DB-backed auth bootstrap and disables the background worker loops so they don't
interfere with the test event loop.

## Database migrations

Schema changes go through Alembic:

```bash
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

Migrations are applied automatically on container boot (`CMD` runs
`alembic upgrade head` before uvicorn), so `docker compose pull && up -d` is a
complete upgrade. The tree currently ends at `0048_dedup_content`. Notable
migrations: `0009` added `category_refreshed_at` (one-time category backfill),
`0010` merged `other` into `misc`, `0011` added `download_tasks.max_pages` for
partial/sample downloads, `0012` added `favorite_items.file_size`, `0015` added
pg_trgm title indexes, `0018` added `favorite_items.thumb`, `0021` added the
`background_jobs` queue table, `0025` added `gallery_metadata` versioning
(`parent_gid`, `newer_gid`, `is_replaced`), `0027` added gallery trash, `0031`
added series tables, `0036` added the `idx_download_tasks_status_id` composite
index, `0039` added audit constraints, `0042` added online reading progress,
`0043` added download ingest state, `0044` added the gallery storage tier,
`0045` added `duplicate_groups`, `0046` added `task_runs`, `0047` added
`gallery_updates.confirmed_at`, and `0048` added the content-dedup tables.

## Background job queues

Thumbnail generation and tag sync use a **persistent queue** (`background_jobs`,
one row per `(job_type, gallery_id)` with a `pending`/`claimed` status) instead
of an in-memory `asyncio.Queue`, so queued work survives a restart and a future
multi-process deployment can claim safely. `BackgroundJobsRepository` exposes
`enqueue`/`enqueue_many` (idempotent via a unique constraint),
`claim` (`FOR UPDATE SKIP LOCKED` + a `lease_until` that expires a row back to
`pending` when the claiming worker died — recovered at worker start by
`mark_stale`), `requeue` (retry, bumping `attempts`; `next_attempt_at` defers),
`complete` (deletes the row) and `clear` (used by the cancel API). Tag-sync
network-failure retries count down against the persisted `attempts` column, so
a restart does not reset a poisoned gallery's retry budget.

Related throughput improvements: download progress is batched to at most one
`download_tasks` write every 20 pages / 5 s instead of once per page, the
Chinese tag autocomplete (`search_zh`) and translation-table rebuilds run off
the event loop, and the library scan's heavy work already runs in the
threadpool via `run_in_threadpool`.

## Thumbnails

`services/thumbnails.py` renders static JPEG thumbnails (max 240px wide) into
a dedicated cache dir (`thumbnail_cache_dir`, default `/gv-cache/thumbs`, a
volume mounted at `/gv-cache`) keyed by gallery id + page index. Animated
formats become static first frames. Nothing is ever written into the gallery
archives. A background worker (`_thumbnail_worker_loop`, 4 concurrent) claims
galleries from `background_jobs` (seeded at boot and after each download) and
generates every missing page; progress is exposed via
`GET /api/thumbs/status`. Gallery cover art and the detail-page thumbnail grid
load `/api/galleries/{id}/thumb/{page}` instead of the full-size page.

A page that cannot be decoded (`ThumbnailError`, `BadZipFile`, `zlib.error`)
gets a failure marker holding the source file's signature (inode, size, mtime,
ctime) and is not queued again until the source changes. Read errors stay
retryable. `seed_thumbnails(retry_failed=True)`, used by the manual request,
forgets the markers.

## ExHentai ban and quota pauses

`services/eh/cooldown.py` holds two process-wide deadlines. `banned` (IP ban
page; duration parsed from the page, 1h otherwise) stops every site request;
`quota` (HTTP 429/509, the 509 placeholder or a limit notice; `Retry-After`,
30min otherwise) stops work that spends image quota. Code that may send requests
calls `raise_if_blocked()` or runs inside `needs_quota()`. Deadlines are saved
in user settings (`eh_cooldown_banned_until`, `eh_cooldown_quota_until`) and
restored at startup. Affected download tasks are parked without spending a retry,
tag-sync jobs are deferred, and switching the effective proxy lifts the pauses
for the new exit.

## Page verification

`services/downloader.py` `_image_problem()` is the single check for page-by-page
downloads and extracted archives (magic, truncation, PNG chunk CRCs and row
count, strict decode that ignores `LOAD_TRUNCATED_IMAGES`; first frame only for
animations). An archive with any unusable member raises `ArchiveBadPagesError`
and publishes nothing. After a successful publish, damaged older files with the
same base name are renamed `*.damaged`.

## Favorites

- `fetch_favorites` walks ExHentai's `next` cursor (not `page=`), calling a
  `progress` callback with the walked count; per-folder check progress lives in
  `favorites_check_state` (see `GET /api/favorites/check-status`).
- A **disabled** folder runs check-only (`monitor_only`): it records items and
  fetches sizes but never downloads. Only enabled folders download.
- `remember_many` upserts in 500-row batches (a single INSERT for a folder with
  thousands of galleries exceeds the asyncpg parameter limit). A successful
  full check also prunes `favorite_items` rows for gids no longer in the cloud
  folder (unfavorited / expunged), keeping the recorded set in sync so the
  scheduled "cloud count unchanged" skip keeps working.
- `cloud_size` = local real size + fetched sizes of missing galleries
  (`favorite_items.file_size`, via `_favorite_size_sync`) + an average estimate
  for the unfetched tail.

## Building & deploying

Prefer pulling published images (`docker compose pull && docker compose up -d`).
To build locally from the monorepo root:

```bash
docker build -t residualblood/galleryvault-backend:latest ./backend
docker build -t residualblood/galleryvault-frontend:latest ./frontend
docker compose up -d backend frontend
```

`git push` to `dev` runs CI (test + lint + build-push `:dev` to Docker Hub).
Runtime containers are authoritative: `docker cp` edits do not persist across
recreation.

## Tag translations

**Implemented in the backend**; the frontend only switches the display by
language.

- The backend module `galleryvault/services/tag_translation.py` calls
  `load_translations()` at startup to load the translation database into the
  in-memory `_TRANSLATIONS` dict.
- Load order (later sources override earlier ones):
  1. The bundled `galleryvault/data/tag_translations.json` (~2.1 MB, exported
     from EhTagTranslation / ehsyringe in the
     `{"data":[{"namespace","data":[{"key","name"}]}]}` format).
  2. A user override file `galleryvault/tag_translations.json` (if present).
  3. An external file pointed to by the `TAG_TRANSLATIONS_FILE` environment
     variable (recommended under Docker, e.g. by mounting a host file).
  4. An explicit `path` argument (used by the unit tests).
- `translate_tag()` / `translated_tag()` query the in-memory table; on a hit,
  `clean_display()` strips any nested markdown icon syntax
  `![alt](https://...webp)` the translation database may contain (69 such
  records, e.g. `![贝合图标](...tribadism.webp)贝合` → `贝合`) and truncates
  the result to 60 characters.
- The API returns Chinese `display` fields in three places: `GET /api/galleries`
  per-item `tags[]`, `GET /api/galleries/{id}` `tags[]`, and
  `GET /api/tags/search` `items[]`.
- The frontend `frontend/src/components/gallery/TagGroups.vue` `tagText(tag)`
  shows `tag.display` when the active locale is Chinese and `tag.name`
  otherwise; namespace labels come from the UI message catalog
  (`gallery.namespaces.*`).

**Syncing with EhTagTranslation / ehsyringe**:

- **Built-in auto-update (recommended)**: a backend background task parses the
  latest `db.text.json` asset from the
  [`EhTagTranslation/Database`](https://github.com/EhTagTranslation/Database)
  release every `TAG_TRANSLATION_UPDATE_INTERVAL_MINUTES` (default 720, `0`
  disables it) and hot-reloads it (`load_translations(reset=True)`). You can
  trigger it manually with *Update now* in Settings or check its status there.
  Note that `db.text.json`'s `data` is a `{name: zh}` dict whose values are
  `{name,intro,links}` objects; `merge_translation_data` is compatible with
  that format and with the older `{key,name}` list / flat mapping as well.
- **Manual mount (offline environments)**: put the downloaded JSON in
  `galleryvault/data/tag_translations.json` or mount it at
  `TAG_TRANSLATIONS_FILE`; rebuild to bundle it, or hot-load it via the env var.

```bash
# fetch the latest translation database manually
curl -L https://github.com/EhTagTranslation/Database/releases/latest/download/db.text.json \
  -o ./tag_translations.json
# docker-compose.yml:
#   environment:
#     TAG_TRANSLATIONS_FILE: /app/tag_translations.json
#   volumes:
#     - ./tag_translations.json:/app/tag_translations.json:ro
docker compose up -d backend
```

**List payloads (`tags_limit` / `tag_count`)**:

- Local list endpoints accept a `tags_limit` query parameter: omitted → 4
  (preserves the historical payload size), `0` → every tag, allowed range
  `0..64`. They also return `tag_count`, the gallery's real tag total, so a
  truncated `tags[]` can still render an accurate `+N` badge.
- Affected handlers: `GET /api/galleries`, `GET /api/galleries/trash`,
  `GET /api/galleries/expunged`, favorite items (`GET /api/favorites/{favcat}`),
  series detail, and series member lists. `galleryvault/app/params.py`
  `_tags_for_galleries` / `_tag_count`, `favorites.py` `_clip_tags` /
  `series.py` `_clip_tags` / `_serialize_card` implement the same contract;
  `backend/tests/test_list_tags.py` pins it.
- Browse pages in the frontend request `tags_limit=0` and limit the inline row
  themselves (4 in list rows, 3 in table rows, 6 in the grid overlay).

**Online search tags (`GET /api/eh/search`)**:

- Each item now also carries `tags[]` (`{namespace, name, display}` where
  `display` is the Chinese translation), `posted`, and `uploader`. They are
  parsed from the tag nodes of each listing row (`title="ns:name"` on
  `.gt` / `.gtl`) in the same HTML response — **no additional EH request**, and
  the parse stays under the global EH `Semaphore(6)`.
- Whether a row has tags depends on the account's ExHentai listing display
  mode: modes that render tags include them, Minimal / thumbnail-like modes
  return an empty `tags[]`. The frontend shows an explicit "no tags" state and
  never issues a gdata request to fill the gap.

<a id="dev-compose"></a>
## Local Development

For live-reloading development of both frontend and backend:

```bash
cd galleryvault  # monorepo root
docker compose -f docker-compose.dev.yml up -d --build   # backend + database
(cd frontend && npm ci && npm run dev)                   # Vite dev server
```

- The frontend runs on Vite (`cd frontend && npm run dev`) with hot module reload and proxies the API to the backend;
- Backend runs with `uvicorn --reload --reload-dir /app/galleryvault --proxy-headers --forwarded-allow-ips="172.16.0.0/12,127.0.0.1"` (proxy flags ensure real client IP is resolved behind nginx for rate limiting and logging);
- Development database runs isolated on `./db-data-dev`; host data directories `./library`, `./downloads`, and `./cache` are mapped locally.

## Conventions

- Keep route handlers in `galleryvault/app/routers/` (one module per domain).
  Handlers reference state via `app_state` or FastAPI `Depends` providers.
  Production code directly imports source modules; tests use dependency overrides or `app_state`.
  Each handler is a plain `async def`.
- All errors returned to the client are `HTTPException` (or `_db_error` for
  SQLAlchemy failures). Never leak raw exception text.
- Credential masking has one implementation, `mask_sensitive` in
  `redaction.py`. Log output goes through it (`_Formatter.format`,
  `RingBufferHandler.emit`, uvicorn's own handlers via `_RedactingFormatter`,
  log download via `iter_redacted_file`). New database columns holding error
  text must use `RedactedText` (`db/models.py`), and error text put into
  in-memory state returned to a page must call `mask_sensitive`.
- httpx names the raw address in its proxy errors, so build proxied clients
  with `proxied_client` (`services/http_client.py`), never with
  `httpx.AsyncClient(proxy=...)`. For an unparseable address it returns a
  client that refuses every request, so the app still starts; loops that spend
  a retry budget check `proxy_usable` first. Never fall back to a direct
  connection. A new request field holding a credential
  must be listed for `redact_validation_errors` (`redaction.py`), or 422
  responses echo it.
- Do not commit cookies, `.env`, `TEMP/*`, or `media/`. (There is no longer a
  `config.json`; settings persist in the database.)
- **Runtime settings come from `app_state.settings`.** `get_settings()` /
  `load_settings()` only build the environment baseline (and `load_settings()`
  is cached with `lru_cache(maxsize=1)` for the process lifetime). Anything
  that may be changed through the settings API must read
  `app_state.settings`, not `get_settings()`, and must not mutate the returned
  `Settings` in place — use `model_copy(update=...)`.

## Frontend

The frontend owns its component, design-token and API-client rules: see
`frontend/README.md` and `frontend/docs/design/DESIGN.md`. Backend changes that
alter list payloads or the API contract should read those first.

## Production log analysis scripts

- `scripts/monitor_prod_logs.sh [duration]` — streams `docker logs` from
  `$PROD_HOST` (default `user@your_server_ip`) for `duration` (default `30m`),
  bundles the logs, downloads them locally, then runs the analyzer.
- `scripts/analyze_prod_logs.py <log_dir_or_archive>` — reports HTTP status
  breakdown, top routes/errors, exception clusters, and per-component health.
  Its Nginx access parser accepts both the older combined format and the
  current format with trailing `request_time` and `upstream_response_time`.

Both are read-only diagnostics.
