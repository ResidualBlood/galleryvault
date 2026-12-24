# Download Management

> [中文](Downloads) · English | Part of the [Usage Guide](Usage-EN) series

Download queue, retries, and ExHentai's official zip archive channel.

## Downloads (#/downloads)

The download management view oversees queued, downloading, and historical tasks, providing quota monitoring, status filtering, and batch operations.

### Enqueue Methods & Image Quality

The "Add Download" modal at the top supports multi-line URL or `gid/token` batch enqueueing.

| Enqueue Method | Input Format | Quality Determination Rule | Behavior & Constraints |
| :--- | :--- | :--- | :--- |
| **Page-by-page** | Multi-line URLs or `gid/token` | Explicitly choose Original or Resampled; defaults to the global image quality setting (resampled if unspecified) | Fetches images sequentially across H@H nodes. Downloads the gallery you asked for even when ExHentai lists a newer version and never follows it automatically (archive and favorites auto downloads behave the same); newer versions in your favorites are handled on the Gallery Updates page; 404/deleted galleries abort immediately with explicit prompts |
| **Archive download** | Multi-line URLs or `gid/token` | Select Original or Resampled in the popup cost preview window | Uses the official ExHentai archive channel, streaming a single zip package over one connection; consumes account GP |

Task titles are parsed into Japanese or English based on the "Title display" configuration in Settings.

### Status, Badges & Task Operations

The task list refreshes automatically every 2 seconds and supports filtering by status; idle refreshes update only changed rows instead of redrawing the whole table.

| Task Status | Channel Badge | Progress Display | Available Operations | Behavior Boundary |
| :--- | :--- | :--- | :--- | :--- |
| **Waiting (pending)** | Page-by-page · Original/Resample<br>Archive · Original/Resample | Queued waiting | Cancel | Once cancelled, background workers perform no disk writes |
| **Downloading (downloading)** | Page-by-page · Original/Resample<br>Archive · Original/Resample<br>Fallback pages | Live progress bar (current/total, percentage, speed, and ETA) | Pause (global), Cancel | Global pause halts claiming of new pages while current in-flight pages finish; cancelling stops all page writers first, then removes the `.gv-<gid>` temp directory and releases its usage accounting |
| **Importing** | Corresponding channel badge | Files are downloaded, waiting to be written to the database | Cancel | Marked successful and announced only after the import finishes |
| **Import failed** | Corresponding channel badge | Stopped at the import step | Re-import, Delete | While the downloaded folder still exists only the import is re-run: no site requests, no GP |
| **Success (success)** | Corresponding channel badge (marked with archive ok / pending / fail when entering cold storage) | 100% | Retry, Clear record | Clearing successful tasks only removes entries from the task list and does not delete ingested gallery files; retrying re-enqueues the task |
| **Failed (failed)** | Corresponding channel badge | Paused at failure progress | Retry (single or batch with checkboxes) | Page-by-page tasks fetch only missing or damaged pages; an archive task that failed on bad pages downloads the whole archive again (see [Page Check](#page-check)); clears backoff count and retries immediately |
| **Cancelled (cancelled)** | Corresponding channel badge | Paused at cancellation progress | Retry (single or batch with checkboxes) | Reactivates task to continue downloading unfinished pages |

The toolbar action "Retry all tasks" clears backoff counters on pending, failed, and cancelled tasks and immediately re-enqueues them: at most one task per gallery, galleries already downloading are skipped, and a failed import whose files still exist is only re-imported. "Clear all successful" prompts with a confirmation dialog showing the affected count, then purges all successful task records from the list. Bulk and destructive buttons are disabled while their request is in flight to prevent double submission.

A running task that hits an IP ban or an exhausted image quota goes back to pending (tasks already queued are simply not claimed) with an error message beginning "自动暂停：ExHentai" (auto-paused); no retry is spent.

### Execution Control & Risk Safeguards

- **Global Pause**: The system automatically triggers a global pause upon encountering ExHentai 302 anti-abuse verification challenges (`remoteapi.php`). The web interface toggle and Telegram `/pause` command control the same switch. When pause is active, background workers stop claiming new pages and suspend directory scans, while in-flight page transfers finish downloading. The pause state persists across container restarts. Each task counts 302 challenges independently without consuming its normal retry budget; once the limit is reached (default 5, environment variable `GV_MAX_CHALLENGE_PAUSES`), the task is marked failed with its remaining retry budget preserved, and can be recovered with a manual retry.
- **IP Ban Pause**: After a ban page every site request stops until the announced expiry (plus one minute, at most 7 days; 1 hour if it cannot be parsed): downloads claim no tasks, tag sync is rescheduled, favorite metadata is not applied, and online browsing and reading report the ban. Work resumes by itself. It does not touch the manual pause switch and "resume" does not lift it. Only switching the proxy actually in use (a new exit IP) lifts it early; as long as the backend has not restarted, switching back to an exit whose ban has not expired pauses again until the original expiry.
- **Image Quota Pause**: When the image quota is exhausted (429/509, the 509 placeholder or an exceeded-limit notice), downloads and online image fetching pause (following the server's `Retry-After`, at most 7 days; 30 minutes without one, and at least 30 minutes when the response body also carries the limit notice) and resume by themselves (an already open online reader in direct mode has to be reopened or switched to the other image channel); to retry early, press Pause and then Resume on the Downloads page (Telegram `/resume` does not lift a quota pause).
- **Persistence and Notification**: Both deadlines are stored in the database and survive container restarts. Entering a pause raises one in-app notification (also sent to Telegram when configured).
- **Quota Monitoring**: The header displays cached GP balances and image limits (Image Limit, refreshed roughly every 30 minutes). When image limit consumption exceeds about 80%, the Image Limit row at the top of the Downloads page is highlighted; the online reader shows its own quota notice. There is no top-bar quota banner.

### Retry Mechanism & Integrity Verification

- **Resumable Gap Filling**: A page-by-page retry fetches only missing or damaged pages; pages on disk that pass verification are skipped.
- **Image Integrity Verification**: Page-by-page downloads and extracted archives share one check that rejects empty files, HTML error pages, non-images, and truncated or undecodable content (JPEG, PNG, GIF, WebP, AVIF). Only the first frame of an animation is checked.
- **Node Rotation**: When encountering single-page transfer errors or slow nodes, the request sends the failed node key to the scheduler to switch to another node. If the page provides no node key, HTML is parsed and task state is updated before switching nodes.
- **Exponential Backoff**: Transient network errors trigger exponential backoff retry intervals (30s, 2m, 8m, 30m, 1h, up to 6h), marking the task failed after 10 cumulative attempts. Bad archive pages, an original that needs more GP, and deleted galleries are not retried automatically. Failed tasks are not resurrected by a background sweep; recover them with **Retry** or **Retry all tasks** on the Downloads page (which resets the backoff counters).
- **Image Quota and Rate Limits (429/509)**: The rest of the gallery is not requested and the task is re-queued without spending a retry; see "Image Quota Pause" above.
- **Original Needs GP**: When an original costs GP the account does not have, the task is marked failed and not retried automatically; retry later or switch to resample.

### Task Completion & Notifications

- **Immediate Ingestion**: Upon download completion, gallery records, page entries, and tags are written directly to the database with cover thumbnails generated as needed, bypassing full library scans. Stored file signatures match the scanner, so subsequent manual scans skip these folders automatically. If a full library scan is running, download ingestion is deferred and processed automatically after the scan finishes; it is not dropped.
- **Telegram Notifications**: When Telegram Bot is configured, the system pushes notifications on download completion, download failure, version updates, or 404 deletions. Notifications default to summary digest mode, with options in Settings to switch to immediate, failures-only, or disabled.

## Archive Downloads (ExHentai archive)

The official ExHentai archive channel packages the entire gallery into a single zip file on the server. Clients stream the file over a single connection, providing an efficient path for large galleries.

### Trigger Entries

- **Favorites & Updates**: In Favorites (`#/favorites/<favcat>`) or Updates (`#/updates`), click "Archive download selected" or "Archive update selected" in the toolbar.
- **Scheduled Automatic Archiving**: Enable "Archive large favorites on scheduled scan" in Settings and define a page threshold. During scheduled favorite sweeps, galleries exceeding the threshold use the archive channel (with the specified archive quality), while galleries below the threshold use page-by-page downloads. Setting the threshold to 0 routes all galleries through the archive channel.

### Cost Preview

Initiating an archive download opens a read-only cost preview modal without deducting GP in advance:
- Displays current available GP balance at the top;
- Lists each gallery's estimated cost and file size for Original and Resampled tiers;
- Displays a red missing-tier warning if the server does not provide a specific tier.

### Enqueue Confirmation

After selecting a quality tier (Original or Resampled) in the preview modal and confirming, tasks enter the download queue:
- Original tier downloads full native resolution; Resampled tier downloads the server's single resampled edition;
- Archive tasks share the download queue with page-by-page tasks; archive zip streaming itself is capped at 2 concurrent transfers, independent of `download_concurrency` (which takes effect immediately when changed);
- If a gallery already has a pending page-by-page or archive task, re-adding prompts and skips the duplicate.

### Resumable Transfer

Archive downloads support HTTP Range resumable transfers:
- Assigned quality and zip download URLs are persisted in temporary metadata within the gallery directory;
- Interrupted downloads or manual retries reuse the existing URL for resuming without re-applying on the server and without charging GP again;
- The whole transfer is protected by the low-speed watchdog: after the warm-up window (default 30 seconds), an average rate below the configured floor (default 10KB/s) aborts the transfer as throttled, and it can be resumed by retrying.

### Re-packaging

A downloaded archive is unpacked and checked first:

- **A single member cannot be unpacked**: it counts as a bad page (see [Page Check](#page-check)); the archive is not bought again.
- **The whole zip cannot be opened**: the local zip is deleted and the task retries with backoff. With fallback enabled (default) the link is dropped too and the next attempt requests the archive again (which may consume GP again); with fallback disabled the link is kept and reused.
- **No images, an image count that differs from the gallery (with no bad page), or an unsafe member path**: page-by-page download when fallback is enabled; otherwise the task fails and the paid link is kept.
- **Expired link**: the link is dropped. Page-by-page download when fallback is enabled; otherwise the task fails and a manual retry requests a new archive (consuming GP again).

If the task's quality tier changes between attempts (for example resample to original), the cached link is discarded and the archive is requested again for the new tier, which may consume GP again.

### Page-by-page Fallback

When the archive channel cannot serve the gallery (selected tier unavailable, insufficient GP, expired link, or archive content that does not match the gallery):

- **Fallback Enabled (Default)**: Automatically falls back to page-by-page downloads over H@H nodes without spending archive GP (original-quality pages may still cost GP). The task state updates to fallback pages and displays the "Fallback pages" badge.
- **Fallback Disabled**: With "Fall back to page-by-page if archive is unavailable" turned off in Settings, the task is marked failed directly, with no fallback and no automatic retry; a task that had already fallen back stays page-by-page.

A bad-page failure never falls back.

### Page Check

Every extracted page is checked. Empty, non-image, truncated or undecodable pages are bad.

- One bad page fails the whole task, which lists the bad page numbers (in the task list and the notification). Nothing from that archive is ingested, existing gallery files are left alone, and there is no automatic page-by-page download or retry.
- The paid archive link is kept: a manual retry downloads the archive again from it without spending GP while the link is valid. Changing the quality, or deleting or cancelling the task, discards it.
- After the new pages are published, older damaged files with the same base name but a different extension (for example `00000001.jpg` and `00000001.webp`) are renamed `*.damaged` (then `.damaged2`, …; nothing is overwritten). Delete them by hand once you no longer need them.
- Pages above the decoder's pixel limit: PNG is verified structurally, other formats count as bad.

### Completion & Ingestion

When an archive zip completes downloading, it executes the standard finalization pipeline: writes `.ehviewer` and `.galleryvault.json` metadata, sends notifications, ingests immediately into the database, and deletes superseded version files if you clicked update on that row in the Updates page or the official API names the old gallery as the parent of the new one.
