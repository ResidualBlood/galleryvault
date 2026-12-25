# Library Maintenance

> [中文](Manage) · English | Part of the [Usage Guide](Usage-EN) series

The **Manage** sidebar group has two destinations: **Updates** (`#/updates`) and **Maintenance** (opens the last visited maintenance sub-page). Maintenance sub-pages share one tab bar: **Recycle**, **Duplicate copies** (`#/duplicates`), **Favorite duplicates** (`#/duplicates/favorites`), **Cross-GID** (`#/duplicates/cross-gid`), **Integrity** (`#/integrity`), and **Cold archive** (`#/archive`). Updates (`#/updates`) is a separate destination outside that tab bar; Logs (`#/logs`) is pinned at the bottom of the sidebar.

## Duplicate Copies & Deduplication (#/duplicates)

The three dedupe tabs use independent hashes (no `?tab=` parameter):

### Duplicate copies (#/duplicates)

When the same gallery (same GID) exists across multiple scan roots (e.g. EhViewer download directory, CBZ archive, manual copy), the scan keeps one copy automatically according to the `duplicate_policy` setting and records extra copies on this tab.

| Policy value (`duplicate_policy`) | Retention rule |
| :--- | :--- |
| `keep_first` (default) | Prioritizes the copy already ingested into the library |
| `prefer_more_pages` | Prioritizes the copy with more pages |
| `prefer_newer` | Prioritizes the copy with a newer posted date |
| `prefer_larger` | Prioritizes the copy with larger file size |
| `prefer_smaller` | Prioritizes the copy with smaller file size |
| `manual` | Requires manual review; no automatic retention |

- **Scan**: Click **Scan library** in the toolbar to rescan the library and refresh the list; scan progress and result messages are shown verbatim. When globally paused, the page displays a paused notification and does not trigger a scan.
- **Selection & display**: Each group displays cover thumbnail, tags, page count, size, and posted date, with a "Current" badge indicating the active index target. Groups can be filtered by "All / Pending / Dismissed" status.
- **Execution**:
  - **Keep this copy**: Re-points the library index to this copy.
  - **Keep & delete others**: Retains the selected copy and deletes remaining copy files. Paths are resolved with `Path.resolve()` and must strictly reside within configured scan roots or archive roots (`archive_roots`, falling back to `cold_storage_root`) before deletion to prevent path traversal; archived copies in cold storage can likewise be kept here while deleting the rest. Deletions acquire the shared local delete lock and re-read files live before removing anything, rejecting the delete if the kept copy does not contain every page of the copy being removed (or if the format is unsupported or both paths point to the same file). Deletion is also rejected if any path validation fails or if the filesystem is read-only. If some copies cannot be deleted, the group stays in the list and the undeleted paths are returned in `failed_paths`.
- **Content-engine recommendations**: When `dedup_engine` is switched to `content` under **Settings → Library**, same-GID copies display content-based delete suggestions and go through the same live-read check before deletion.
- **Dismiss & restore**: Click **Dismiss group** to hide the duplicate group; can be reviewed and restored later via the "Dismissed" filter option.

### Favorite duplicates (#/duplicates/favorites)

Groups different re-uploaded versions of the same title across favorite folders:

- **Dual-engine modes**: Defaults to the title engine (normalized title + artist); under the `content` engine, results split into **Deletable / Versions / Review** tiers and local deletions go through the same live-read verification.
- **Actions**: Supports batch unfavorite, unfavorite and delete local copies, or dismiss group (under the `content` engine, dismissals are recorded per pair of galleries). Dismissed items can be viewed and restored under `#/favorites/ignored` (or via the "Dismissed" filter under the `content` engine).
- **Note**: The legacy route `#/favorites/manage` renders this page as an alias without changing the URL.

### Cross-GID duplicates (#/duplicates/cross-gid)

Aggregates local library galleries with cloud favorites across distinct GIDs to identify exact duplicates and re-uploads (translations, revisions, uncensored releases), supporting two engines (configured under **Settings → Library → Duplicate detection mode**, default `title`):

- **Title engine (`title`, default)**:
  - **Clustering & scoring**: The algorithm strips doujinshi convention prefixes (e.g. `(C100)`, `(COMIC1☆15)`), scanlation group and circle tags (e.g. `[Group]`), and version suffixes (e.g. `[DL-raw]`, `[Chinese]`, `[Digital]`), extracting the canonical title and the `artist` namespace to score clusters via weighted edit distance and token similarity.
  - **Refresh & recomputation**: Clustering is computed in the background after scans and persisted; click **Refresh** to recompute.
- **Page-content engine (`content`, optional)**:
  - **Prerequisites**: Turn on **Enable background page indexing** (`dedup_worker_enabled`) under **Settings → Library**, wait for the background worker to backfill page manifests and thumbnail looks, and pass **Run pre-switch check** before switching `dedup_engine` to `content`; switching back to `title` has no prerequisites.
  - **Three tiers**:
    - **Deletable**: Shown only when every page of one gallery is contained byte-for-byte in another, clearly marking the keeper and redundant copies. Preview the target first; upon confirmation the backend re-reads current files on disk before deleting (refusing if containment no longer holds or the delete lock is busy). Deletion transfers local lists, manual series memberships, ratings, notes, and `local:` tags to the keeper, plus reading progress when pages match page-for-page (CBZ and directory galleries only).
    - **Versions**: Shows translations, uncensored editions, rescans, and anthologies/parts for comparison and cloud unfavorite actions without offering automatic delete advice.
    - **Review**: Lists candidate pairs with evidence summaries so you can mark them as "Different works" or "Same work", or revoke prior verdicts.
  - **Pair-level decisions & auto-updates**: Dismissals are stored per pair of galleries so adding a new member to a group does not re-open already-judged pairs. Under the `content` engine this page does not offer a "Recompute" action; **Refresh** only re-reads the list while the background worker automatically updates relations when galleries or rules change.
- **Local vs cloud comparison**: Both engines display local ingested copies (gallery ID, disk path, page count, quality) alongside uningested cloud favorites (cover, posted date), with batch cloud unfavorite actions.

## Recycle Bin (#/recycle)

- Maintenance sub-page (`#/recycle`). Two tabs: **User deleted** (removed from library without deleting files from disk) and **Scan missing** (not found on disk during scans).
- **Restore**: Restores selected items back into the library (user-deleted galleries only; scan-missing entries are not restored into the library).
- **Purge**: Prompts for confirmation before deleting disk files. When disk deletion is selected, the item is staged in the Recycle Bin and removed from the index only after disk deletion succeeds; if deletion fails, the item remains in the Recycle Bin. When files are kept, the response lists the now-untracked disk copies in `orphan_paths` and logs a warning so they can be handled manually. If any copy path falls outside the scan-root or archive-root whitelist, the entire gallery is skipped without deleting sibling files; a target that is itself a scan root is likewise refused. Archived (cold-storage) copies can be purged the same way; symlinks pointing outside the roots are judged by their resolved real path and still refused.
- **Semantic protection**: Galleries in the Recycle Bin are not treated as "newer version in library" and will not trigger old version cleanup. Clearing history (`/api/history`) and resetting progress (`/api/galleries/progress`) require `?confirm=true`, prompting a confirmation modal. Deleting files and purging duplicate copies require absolute paths to reside within scan roots or archive roots (`archive_roots`, `archive_root`, `cold_storage_root`); filtered bulk deletion is rejected when no filter criteria are provided.

## Cold archive (#/archive)

- Manage tab `#/archive`. First configure `archive_roots` under **Settings → Archive & cold storage** (container paths, one per line) and mount the volumes in Compose. Storage topology and path rules are detailed in [Deployment Guide → Tiered Storage & Multi-Disk Mounting](Deployment-EN#2-tiered-storage--multi-disk-mounting).
- **Start archive**: Packs ingested galleries into CBZ, selecting the archive root with the most free space. Target path: `{cold}/cbz/{hh}/{ii}/{gid}-{DB English title}.cbz`. `.galleryvault.json` and `ComicInfo.xml` are packaged inside the archive. Volumes are capped at 500 pages and 2GiB; galleries exceeding these limits are packed into `{cold}/dir/{hh}/{ii}/{gid}/` directories. Click **Cancel archive** to stop a running task.
- **Purge archived sources**: After a valid CBZ is generated on cold storage, deletes matching unpacked folders in the hot download directory. Skips tasks in `pending` or `downloading` state. The same action is available in the Settings storage panel; task progress can be monitored in `#/logs`. A source is kept and logged if it holds anything that is missing from the cold copy and cannot be regenerated (extra files, non-byte-identical `ComicInfo.xml`, images in subfolders, JHenTai metadata), or if its pages differ; `.log` files are never deleted. All local deletion entry points share one delete lock; if archiving cannot acquire the lock, the source is kept and recorded in config so it is retried after restart or at the end of the next archive run.
- Without configured archive roots or explicit user trigger, the system does not automatically pack archives or delete source files.

## Missing Pages & Integrity (#/integrity)

- Access via `#/integrity`. Lists galleries where recorded page count disagrees with files on disk, or that contain corrupt image files (galleries without recorded page counts are excluded). Opening the page does not trigger an automatic scan.
- **Scan missing & corrupt pages** (`POST /api/galleries/integrity/scan`): Click **Scan** in the toolbar to start a background inspection running at 2 worker concurrency:
  - **Magic header & naming validation**: Reads up to 20 bytes of file headers to verify JPEG (`FF D8 FF`), PNG (`89 50 4E 47`), GIF (`47 49 46 38`), and WebP (`RIFF....WEBP`) magic numbers, alongside 4-digit / 8-digit zero-padded naming, detecting truncated images, anti-hotlink 403/503 HTML error pages, and sequence gaps;
  - **Execution tracking**: Writes scan duration, scanned file count, and corrupt gallery count to task history (`#/logs`); displays a paused notice and refrains from starting scans when globally paused.
- **Incremental repair**:
  - Highlights abnormal galleries in red, showing recorded page count alongside valid on-disk image count;
  - Click **Repair** on a gallery card or **Select All & Repair** in the toolbar;
  - Repair re-downloads only missing or validation-failed pages; intact pages are preserved, using the gallery's original quality tier (original or resampled). Detailed logs are available in `#/logs`.
  - The scan checks file headers and naming only. A page with a valid header but broken content is not necessarily caught by downloading the gallery again, because resuming only checks the structure of existing files. For a gallery in the download root with a page whose thumbnail keeps failing, delete that file by hand first, then download again.

## Logs (#/logs)

Split into two tabs:

1. **Task Activity**: Displays background tasks (including library scans, tag synchronization, thumbnail generation, favorite metadata sync, duplicate scans, content-dedup calculation `dedup-compute` and pre-switch verification `dedup-verify`, series rebuilds `series-rebuild`, gallery update checks, and silent maintenance tasks such as orphan thumbnail cleanup, periodic thumbnail seeding, Cookie health checks, and storage capacity calibration); task names and descriptions (including deferred download ingest, and gallery update applied) are shown in the UI language:
   - **Running**: Start time · task name · `running · done/total` · progress bar · description · **Cancel** button; multiple tasks run side by side.
   - **Completed**: Start time · task name · status badge (success / failed / cancelled) · description & reason · **duration** · finish time; completed tasks do not display progress bars.
   - **Silent tasks & automated observability**: In addition to manually triggered operations, the system tracks periodic background maintenance tasks (orphan thumbnail cleanup, missing thumbnail seeding, Cookie session health checks, and disk usage calibration). Execution duration, details, and status can be inspected in the activity panel. Failed downloads are not resurrected automatically; recover them with a manual retry on the Downloads page.
2. **System Logs**: Live diagnostic runtime logs from the backend memory ring buffer (startup backfills only the tail of the log file and never reads a large history in full):
   - **Dynamic log level**: Change global log level (`DEBUG` / `INFO` / `WARNING` / `ERROR`) online without restarting containers;
   - **Real-time filtering & search**: Filter by minimum severity level (`INFO+` / `WARN+` / `ERROR+`) and instant text search; changing the search term or level issues a single request, and stale responses never overwrite the current result;
   - **Exception stack traces & context**: Expandable exception tracebacks with request IDs, worker coroutine context (`gid` / `task_id`), and automated sensitive credential masking (`ipb_*` cookies, Telegram bot token, proxy credentials, API token, secrets; the same in container output, this page, and exported files);
   - **Export logs**: Click **Export Log** to download `galleryvault.log` (ring buffer plus on-disk rotated files via `GET /api/system/logs/download`, restricted to the current log root);
   - **Noise filtering**: Successful httpx requests (2xx/3xx, including Telegram `getUpdates` 30s long-polling) are omitted; 4xx/5xx responses and application WARNING/ERROR events remain logged.

The page auto-refreshes every 2~3 seconds. The "Sync tags now / Generate now / Update translations now" buttons in Settings also leave a trace here.

> Tip: For raw Nginx / backend / database streams use `docker compose logs -f` or `docker logs galleryvault-backend --since 5m`. The default compose stack does not include Dozzle.
