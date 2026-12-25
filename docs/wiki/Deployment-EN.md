# Deployment Guide

> [中文](Deployment) · **English**

How to deploy GalleryVault with Docker Compose, plus reverse proxy, storage, and permission notes.

---

## Production Architecture Topology

In a typical production or private NAS deployment, it is strongly recommended to terminate TLS via an external reverse proxy (such as Nginx or Caddy) and forward traffic to GalleryVault:

```text
               ┌────────────────────────────────────────────────────────┐
               │           Public / LAN Clients (Web & OPDS)            │
               └───────────────────────────┬────────────────────────────┘
                                           │ HTTPS (:443) / HTTP
                                           ▼
               ┌────────────────────────────────────────────────────────┐
               │         External Reverse Proxy (Nginx / Caddy)          │
               │   - TLS Certificate Termination & HSTS                  │
               │   - Forwards Host, X-Real-IP, and X-Forwarded-Proto     │
               └───────────────────────────┬────────────────────────────┘
                                           │ HTTP (:8000)
    ┌──────────────────────────────────────┴──────────────────────────────────────┐
    │  Docker Compose Container Stack                                             │
    │                                                                             │
    │  ┌───────────────────────┐              ┌────────────────────────────────┐  │
    │  │ galleryvault-frontend │              │      galleryvault-backend      │  │
    │  │ (SPA Web + Nginx)     ├─────────────►│      (FastAPI Business Core)   │  │
    │  │ Port: 8000            │ Proxies /api │ Port: 127.0.0.1:8001 (Loopback)│  │
    │  └───────────────────────┘              └───────┬────────────────────────┘  │
    │                                                 │                           │
    │                                                 │ PostgreSQL Protocol       │
    │                                                 ▼                           │
    │                                         ┌────────────────────────────────┐  │
    │                                         │        galleryvault-db         │  │
    │                                         │     (PostgreSQL Database)      │  │
    │                                         └────────────────────────────────┘  │
    └─────────────────────────────────────────────────────────────────────────────┘
```

---

## Docker Compose Standard Deployment

The repository's `docker-compose.yml` provisions three integrated services:

| Service | Container Name | Port Mapping | Purpose |
| :--- | :--- | :--- | :--- |
| Frontend Gateway | `galleryvault-frontend` | `0.0.0.0:8000 -> 80` | Static SPA hosting, internal API proxy, and request rate limiting |
| Backend Core | `galleryvault-backend` | `127.0.0.1:8001 -> 8001` | FastAPI core service, bound only to host loopback interface |
| Relational DB | `galleryvault-db` | Internal port only | PostgreSQL 18 database storing indexes, histories, and settings |

```bash
mkdir -p galleryvault && cd galleryvault
curl -fsSL https://raw.githubusercontent.com/ResidualBlood/galleryvault/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

Pre-built Docker Hub images are distributed as multi-arch manifests (`linux/amd64` and `linux/arm64`), which automatically pull the architecture matching your host.

> Open `http://<host-ip>:8000` with the default password **`p1a2s3s4`**. Login lands on `#/browse`, and the login and settings pages remind you to change the default password (no forced redirect); you can also open `#/welcome` manually to walk through the first-run wizard. The shipped compose sets `TZ: Asia/Shanghai` (notification timestamps follow the container TZ). The default password only works while no administrator password is configured; once one is set it is always rejected. OPDS HTTP Basic authentication also does not accept the default password when no password is configured.

---

## Storage Topology & Volume Mounts

### 1. Persistent Storage Roots

| Local Host Path | Container Path | Access Mode | Purpose |
| :--- | :--- | :--- | :--- |
| `./db-data` | `/var/lib/postgresql` | Read-Write (`rw`) | PostgreSQL 18 data (UID 999); stores primary index and credentials (mount to `/var/lib/postgresql`; do not use legacy `/var/lib/postgresql/data`) |
| `./library` | `/library` | `rw` or `ro` | Primary library root for existing archives; **downloads never land here** |
| `./downloads` | `/downloads` | Read-Write (`rw`) | Target directory for active downloads; automatically indexed |
| `./cache` | `/gv-cache` | Read-Write (`rw`) | Thumbnail and cover image cache; saves external bandwidth |
| `./archive` | `/archive` | Read-Write (`rw`) | **Optional**; commented out in compose. Set `archive_roots` in Settings after mounting |

### 2. Tiered Storage & Multi-Disk Mounting

To mount multiple storage pools on your NAS, use existing download directories as read-only libraries, or distribute cold archives across multiple disks:

```yaml
    volumes:
      - ./library:/library
      - ./downloads:/downloads
      - ./cache:/gv-cache
      # Additional disk volumes or network shares:
      - /path/to/gallery_export:/mnt/pool2:ro
      - /path/to/cold_disk1:/archive1:rw
      - /path/to/cold_disk2:/archive2:rw
```

**Steps to Apply**:
1. **Update Volumes**: Add paths under `backend.volumes` in `docker-compose.yml` and restart the backend: `docker compose up -d backend`.
2. **Library Scan Roots**: Open *Settings → Library → Library roots*, enter the container paths (e.g. `/mnt/pool2`, one per line), save (confirm with the current administrator password), and click **Scan library**.
3. **Cold Archive Roots (`archive_roots`) & Capacity Balancing**:
   - In *Settings → Archive & cold storage → Cold storage roots*, enter multiple archive mount paths (one per line, e.g. `/archive1` and `/archive2`).
   - **Dynamic Space Balancing**: A cold archive task checks free space across configured roots via `statvfs` and writes to the root where available space ≥ estimated size × 1.2 and free space is greatest.
4. **Naming Standards & Volume Limits**:
   - Naming conventions, UTF-8 byte boundary truncation, and temporary suffix rules are detailed in [Compatibility and Scope → Graceful Degradation & Fallback](Compatibility-EN#graceful-degradation--fallback).
   - Single-volume threshold is **500 pages and 2GiB** (packaged as CBZ only when both limits are respected). Exceeding either limit results in a directory-based cold archive rather than a multi-volume CBZ.
5. **Safe Source Purge (`purge-archived-sources`)**:
   - After galleries are archived to cold storage, click **Purge archived sources** in *Settings → Storage* (`POST /api/system/purge-archived-sources`).
   - The system verifies gallery GIDs between hot and cold storage, actively skips tasks in `pending` or `downloading` states, and deletes loose image folders from the download root to reclaim disk space. Folders holding content the cold copy lacks are kept (see [Manage](Manage-EN)).

---

## Reverse Proxy Best Practices

To ensure rate limiting, CSRF protections, and session authentication function properly, the reverse proxy must pass client identity headers correctly. Do not strip `Origin`; `Origin: null` or a cookied API mutation with no Origin and no CSRF token is rejected.

### 1. Nginx Configuration Sample

```nginx
# /etc/nginx/conf.d/galleryvault.conf

upstream galleryvault_upstream {
    server 127.0.0.1:8000;
    keepalive 32;
}

server {
    listen 80;
    server_name vault.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name vault.example.com;

    ssl_certificate     /etc/ssl/certs/vault.example.com.crt;
    ssl_certificate_key /etc/ssl/private/vault.example.com.key;
    ssl_protocols       TLSv1.2 TLSv1.3;
    ssl_ciphers         HIGH:!aNULL:!MD5;

    client_max_body_size 500M;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "SAMEORIGIN" always;

    location / {
        proxy_pass http://galleryvault_upstream;
        proxy_http_version 1.1;

        # Mandatory headers for CSRF validation and IP throttling
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_buffering off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
```

### 2. Caddyfile Configuration Sample

```caddyfile
vault.example.com {
    encode gzip zstd
    tls admin@example.com

    reverse_proxy 127.0.0.1:8000 {
        header_up Host {host}
        header_up X-Real-IP {remote_host}
        header_up X-Forwarded-For {remote_host}
        header_up X-Forwarded-Proto {scheme}
        
        transport http {
            read_timeout 600s
            write_timeout 600s
        }
    }
}
```

---

## User Permissions & Troubleshooting (PUID / PGID)

By default, the backend container operates as `root (0:0)`. On dedicated NAS systems (Synology, QNAP, TrueNAS), specifying custom user mappings is recommended:

```yaml
    environment:
      - PUID=1000
      - PGID=1000
```

The shipped `docker-compose.yml` already comments these backend env vars: `PUID` / `PGID`, `ENCRYPTION_KEY`, `AUTH_SECRET`, `TRUSTED_PROXIES`. Uncomment as needed. Library / download / archive paths stay in the Web UI.

### Permission Troubleshooting
- **Files Locked by Root**: If previously run under root, reassign ownership on the host:
  ```bash
  chown -R 1000:1000 ./downloads ./library ./cache
  ```
- **Database Boot Error `Operation not permitted`**:
  - **Important Warning**: The PostgreSQL image strictly relies on container user `postgres` (UID 999). **Never run `chown -R 1000:1000` against `./db-data`**. If changed accidentally, restore ownership to 999:
    ```bash
    chown -R 999:999 ./db-data
    ```

---

## Tuning & Concurrency Safeguards

### 1. Trusted Proxies (TRUSTED_PROXIES)
To prevent spoofed `X-Forwarded-For` headers from bypassing brute-force login throttles, only loopback addresses are trusted by default. Behind an external reverse proxy, list only the specific reverse proxy host IP (e.g. `/32`) rather than the entire client LAN subnet (e.g. `/24`), so LAN clients accessing nginx directly cannot spoof `X-Forwarded-For` to bypass IP rate limiting or lock out other IPs:

```yaml
    environment:
      - TRUSTED_PROXIES=127.0.0.1,172.16.0.0/12,192.168.1.10/32
```

### 2. Concurrency Tuning Guide

Tune these parameters in *Settings* based on your network conditions:

- **`download_concurrency`**: Default `2`. Sets the number of simultaneously downloading galleries; changes take effect immediately without a restart.
- **`page_concurrency`**: Default `4` (max `16`). Adjust according to proxy stability; reduce to `2-4` if connection drops occur over UDP/proxy hops.
- **`exhentai_max_concurrency`**: Default `6`, range `1-32`. Hard global cap protecting your account from burst traffic triggers.
- **`THUMBNAIL_WORKERS`**: Default `4`, range `1-16`. Background thumbnail generation worker count.
- **`GV_CHALLENGE_PROBE_INTERVAL`**: Default `600` seconds. Background probe cycle when auto-paused by anti-bot challenges.
- **`GV_MAX_CHALLENGE_PAUSES`**: Default `5`. Per-task limit on 302 challenge pauses; once reached, the task is marked failed with its remaining retry budget preserved, preventing an endless pause/resume/re-challenge loop.
- **Ban and quota pauses**: Nothing to configure. Deadlines are stored in the database (an IP ban uses the time on the ban page, 1 hour otherwise; image quota defaults to 30 minutes) and survive upgrades and restarts.

### 3. Database Connection Pool Tuning

For high-concurrency background workers, mass gallery imports, and batch fetching workflows, SQLAlchemy async connection pool parameters can be tuned via environment variables in `docker-compose.yml` or `.env`:

| Environment Variable / Key | Default | Description |
| --- | --- | --- |
| `database_pool_size` | `30` | API pool base permanent connection capacity. |
| `database_max_overflow` | `10` | Maximum temporary overflow connections allowed during concurrency bursts; released connections are closed automatically. |
| `database_pool_timeout` | `30` | Seconds to wait for an available API connection; when exhausted the endpoint returns `503 Database pool exhausted`. |
| `database_statement_timeout_ms` | `30000` | Per-statement SQL limit on API connections (ms, `0` disables). PostgreSQL cancels overlong statements so a slow query cannot hold a connection indefinitely. |
| `database_lock_timeout_ms` | `5000` | Per-statement row/table lock wait limit on API connections (ms, `0` disables); PostgreSQL aborts the statement on timeout. |
| `database_idle_in_tx_timeout_ms` | `60000` | Idle-in-transaction limit on API connections (ms). PostgreSQL terminates sessions that opened a transaction but execute no statement, returning the connection. |
| `worker_database_pool_size` | `5` | Permanent connections in the separate background-worker pool, isolated from the API pool so background jobs cannot starve HTTP requests. |
| `worker_database_max_overflow` | `5` | Temporary overflow connections allowed for the worker pool. |
| `worker_database_pool_timeout` | `30` | Seconds the worker pool waits for a connection. |
| `worker_database_statement_timeout_ms` | `0` | Per-statement SQL limit for worker connections (ms). Unlimited by default: full scans, integrity checks, and archive unpacking are inherently long-running. |
| `worker_database_lock_timeout_ms` | `10000` | Per-statement lock wait limit for worker connections (ms, `0` disables). |
| `worker_database_idle_in_tx_timeout_ms` | `300000` | Idle-in-transaction limit for worker connections (ms, 5 minutes by default), reclaiming connections left hanging by mistake. |

The `*_statement_timeout_ms` / `*_lock_timeout_ms` / `*_idle_in_tx_timeout_ms` values are delivered as PostgreSQL session settings through `connect_args={"server_settings": …}` when a connection is established, so they apply uniformly to every connection in that pool and need no per-query setup.

Pool exhaustion (waiting beyond `*_pool_timeout`) is handled separately from a real database failure: exhaustion returns `503 {"detail": "Database pool exhausted"}`, increments the `gv_db_pool_exhausted_total` metric, and writes a dedicated log line so alerting can distinguish "capacity shortfall" from "database unavailable"; other database errors still return `503 Database is unavailable`.

Working in tandem with dependency injection lifecycle management and Unit of Work (UoW) / transaction and network I/O isolation, database sessions are acquired only during active DB operations and released immediately, preventing large-scale batch tasks and slow network I/O from exhausting the pool.

### 4. Migration Lock Wait Limit (`GALLERYVAULT_MIGRATION_LOCK_TIMEOUT`)

The backend runs Alembic migrations automatically on every container start. To keep multiple replicas from racing on the same DDL batch, a migration first acquires a PostgreSQL session-level advisory lock (`pg_advisory_lock`). The wait limit for that lock is controlled by `GALLERYVAULT_MIGRATION_LOCK_TIMEOUT` in seconds, default `120`:

```yaml
    environment:
      - GALLERYVAULT_MIGRATION_LOCK_TIMEOUT=120
```

- On timeout the migration process exits non-zero and prints a lock-timeout message; a restarted container queues again and never runs DDL without the lock.
- Manual host troubleshooting can override it temporarily: `GALLERYVAULT_MIGRATION_LOCK_TIMEOUT=3 alembic upgrade head`.
- Once the lock is held, the migration connection resets `statement_timeout` / `lock_timeout`, so long DDL is not interrupted by those values.

---

## Upgrades

```bash
docker compose pull
docker compose up -d
```

Alembic schema migrations execute automatically during backend container initialization to update database schemas and indexes. Performing a routine database backup prior to major upgrades is recommended.

To roll back to an older image when database migrations lie between the two versions, prefer restoring a database backup taken on the target version. Alternatively downgrade the database with the newer image before switching back (the image's default entrypoint upgrades first, so override it):

The revision depends on the version you are going back to:

| Going back to | Downgrade to |
|---|---|
| v1.14.0 | `0046_task_runs` |
| a `dev` image with `0047` from before the content-dedup migration `0048_dedup_content` | `0047_update_confirmed_at` |
| v1.13.5 | `0041_backfill_gallery_uploader` |

For any other version ask its own image; the line marked `(head)` is the revision. Versions too old to have migration scripts need a backup taken on that version:

```bash
docker run --rm --entrypoint alembic residualblood/galleryvault-backend:v1.14.0 heads
```

If the database has the content-dedup migration, export your manual data **before** downgrading, or duplicate decisions, series edits and hand-added members are lost. Follow the upgrade notes in the [CHANGELOG](https://github.com/ResidualBlood/galleryvault/blob/main/CHANGELOG.md). Without that migration, downgrade directly:

```bash
docker compose stop backend
docker compose run --rm --entrypoint alembic backend downgrade <revision from the table>
```

Without the downgrade the older image fails to start on the unknown revision. Downgrading drops the tables and columns added by the newer version: online reading progress, duplicate-group state and task history are lost.

---

## Offline Maintenance & Repair Utilities

To clean up legacy issues from multi-device migrations (such as overlong filenames or stacked GID contamination), built-in Python maintenance scripts can be executed directly inside the backend container or on the host:

### 1. Cold Archive & Local Directory Repair (repair_cold_archives.py)
- **Function**: Detects and strips duplicate leading GIDs (e.g. `[12345] 12345-Title`), updates the titles in the database from cached metadata or the official GData API (queried in batches), then renames the files and directories on disk. It does not rewrite the `.galleryvault.json` inside a gallery. Successful renames also update the database `path_hash` and the copy paths/keys recorded in `duplicate_groups` so duplicate tracking does not become stale.
- **Parameters**:
  - Preview only by default (same as `--dry-run`): neither disk nor database is touched. Pass `--execute` to rename files and update the database. Files are renamed one by one and the database is committed once at the end, so do not interrupt it;
  - `--cold-root`: Force a different cold storage root. Leave it out normally: without it every gallery stays under the root it is already in and is only renamed. With another directory plus `--execute`, every cold gallery processed is moved under that directory;
  - `--no-fix-titles` / `--no-fix-cold` / `--no-fix-local`: Skip the title, cold CBZ or local directory repair;
  - `--limit`: Maximum number of galleries to process; `--db-url`: Database to use (defaults to `DATABASE_URL`).
- **Execution**:
  - **Host Execution** (local development or host Python environment):
    ```bash
    # Dry-run preview:
    python backend/galleryvault/scripts/repair_cold_archives.py --dry-run

    # Execute cleanup:
    python backend/galleryvault/scripts/repair_cold_archives.py --execute
    ```
  - **Container Execution** (standard production deployment):
    ```bash
    # Dry-run preview:
    docker compose exec backend python /app/galleryvault/scripts/repair_cold_archives.py --dry-run

    # Execute cleanup:
    docker compose exec backend python /app/galleryvault/scripts/repair_cold_archives.py --execute
    ```

### 2. CBZ Filename 243-Byte Boundary Alignment (repair_cbz_filenames.py)
- **Function**: Finds galleries stored in cold storage, recomputes their filenames with the current naming rules (243-byte CBZ base name), renames the ones that differ and updates `storage_path` in the database. Entries whose target already exists or whose source is missing are skipped.
- **Environment Requirement**: Located at repository root `scripts/repair_cbz_filenames.py`, **not packaged into the Docker container image**; must be run on the host.
- **Parameters**:
  - Preview only by default (same as `--dry-run`); pass `--execute` to rename files and update the database. Files are renamed one by one and the database is committed once at the end, so do not interrupt it;
  - `--cold-root`: Force a different cold storage root. Leave it out normally: without it every gallery stays under the root it is already in and is only renamed. With another directory plus `--execute`, every cold gallery processed is moved under that directory;
  - `--limit`: Maximum number of galleries to process; `--db-url`: Database to use (defaults to `DATABASE_URL`).
- **Host Execution**:
  ```bash
  # Dry-run preview:
  python scripts/repair_cbz_filenames.py --dry-run

  # Execute truncation:
  python scripts/repair_cbz_filenames.py --execute
  ```
