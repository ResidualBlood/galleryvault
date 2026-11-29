# Usage Guide

> [中文](Usage.md) · English
>
> **Direct Chapters**: [Browsing & Library](Library-EN.md) · [Gallery Details & Reader](Reading-EN.md) · [Download Management](Downloads-EN.md) · [Favorites & Updates](Favorites-EN.md) · [Library Maintenance](Manage-EN.md) · [Settings](Settings-EN.md)

GalleryVault is a single-page application built on hash routing (for example, `#/library`, `#/gallery/7`). Page transitions and interactions are driven entirely by the frontend; page refreshes and browser forward/back navigation operate without requesting a new HTML document. Stale responses that arrive during a view transition are discarded and never overwrite the new view.

**Main Navigation Entries**:
- **Desktop Top Navigation**: The primary row has five entries: Browse, Online, Library, Favorites, Downloads.
- **More Group**: Series, Tags, and History; Settings and Logs are pinned at the bottom.
- **Manage Group**: "Manage" is a group heading (not clickable); its items are Updates (`#/updates`), Duplicate Copies (`#/duplicates`), Recycle Bin (`#/recycle`), Missing Pages / Integrity (`#/integrity`), and Cold Archive (`#/archive`). The legacy `#/favorites/manage` renders Favorite Duplicates as an alias without changing the URL.
- **Mobile**: Uses a flat hamburger menu displaying all navigation items.

**Top Banner Status Indicators**:
- **Cookie / permission warning banner**: The app has a single dismissible warning banner for not configured, not logged in, no ExHentai access, or IP banned; clicking it opens Settings. A failed network probe shows no banner.
- **Quota and global pause**: When the image limit nears exhaustion the Image Limit row on the Downloads page is highlighted, and the online reader shows its own quota notice; there is no top-bar quota banner. Global pause appears in the top-bar global-controls sheet and on the Downloads page.

**In-App Notification Center**:
The bell icon next to the random gallery button serves as the in-app notification center. It logs background events including download completions, download failures, retargeted updates, library scan results, archive progress and status, expired cookies, and IP bans. Background events remain visible in the UI even without Telegram bot integration. The panel provides a one-click clear button, and timestamps reflect the container local timezone.

---

## First-Run Wizard (#/welcome)

Right after initial deployment (while the default password is active), logging in automatically directs to the three-step `#/welcome` wizard:

1. **Change default password**: Replace the built-in default password `p1a2s3s4` with a custom master password. This step is mandatory and cannot be skipped; it can also be modified later in Settings.
2. **Connect ExHentai**: Select your base URL (`https://exhentai.org`, `https://e-hentai.org`, or an official domain subdomain) and enter `ipb_member_id`, `ipb_pass_hash`, and `igneous`. Click "Test login" to verify credential validity. If you do not have an account yet, you may skip this step and configure it later in Settings (see [Configuring ExHentai Cookies](#configuring-exhentai-cookies)).
3. **Fill library**: Click "Scan library" to index local media files, or click "Check all folders" to synchronize cloud records. This step is optional.

Completed steps receive a checkmark indicator. Click "Finish setup" to enter the main interface. Configured instances will not force this wizard upon login, though you can revisit it at any time by navigating directly to `#/welcome`.

## Recommended Workflow

For a new deployment, the recommended initial sequence is:

1. **Configure Cookies (optional)**: Enter ExHentai cookies in the wizard or Settings, and verify reachability with "Test login".
2. **Check favorites to sync metadata**: Open [Favorites & Updates](Favorites-EN.md) (`#/favorites`) and click "Check all folders" to cache cloud gallery metadata and covers into the local database.
3. **Scan the library**: Place existing archives and directories into the `./library` mount, then click "Scan library" in [Browsing & Library](Library-EN.md). The system indexes archives by matching them against cached cloud metadata.
4. **Clean up duplicates**: Open [Library Maintenance](Manage-EN.md) → Duplicate Copies (`#/duplicates`) to resolve identical GID archives across multiple paths. Use Favorite Duplicates (`#/duplicates/favorites`; legacy route `#/favorites/manage` remains functional) to inspect multi-version galleries.
5. **Daily usage and reading**: Enable desired favorite folders and set them to "Incremental download"; see [Gallery Details & Reader](Reading-EN.md) for reading instructions. Navigating into the reader from search results preserves filtering context.

## Configuring ExHentai Cookies

Connecting with ExHentai, synchronizing favorite folders, fetching tags, or downloading galleries requires valid browser login credentials:

1. **Obtain Cookies**:
   - Log into [E-Hentai](https://e-hentai.org) or [ExHentai](https://exhentai.org) using a desktop browser;
   - Press `F12` to open Developer Tools, then switch to the **Application** (Chrome/Edge) or **Storage** (Firefox) tab;
   - Expand **Cookies** on the left panel and select the target site domain;
   - Copy values for the following three fields:
     - `ipb_member_id`: User ID (numeric string);
     - `ipb_pass_hash`: Password hash (32-character hexadecimal string);
     - `igneous`: Secret access token required for `exhentai.org` (generated only for accounts with sadpanda access permissions).
2. **Enter Credentials**:
   - Navigate to step 2 of the `#/welcome` wizard or open the **ExHentai** section in [Settings](Settings-EN.md) (`#/settings`);
   - Keep the base URL default `https://exhentai.org` (or switch to `https://e-hentai.org` if your account lacks sadpanda clearance; only official domains and their subdomains are accepted);
   - Enter the three fields; saved cookies are masked and never echoed back in plain text.
3. **Connectivity Verification & Health Probes**:
   - Click the **Test login** button to send an authentication check and inspect connection status and permissions;
   - The service automatically runs a probe on startup and every 30 minutes thereafter;
   - Expired cookies, missing clearance, or an IP ban show a dismissible warning banner at the top (network failures do not); clicking it opens Settings to update credentials.

> **Security Note**: Cookies are sensitive credentials. Never commit them to version control, public documentation, or share them. The system supports AES-256-GCM database encryption at rest via the `ENCRYPTION_KEY` environment variable (see [Encryption at Rest](Encryption-EN.md)).

## Documentation Chapters

Per-module details are in the sidebar chapters: [Browsing & Library](Library-EN.md), [Online Reading](Online-Reading-EN.md), [Reading](Reading-EN.md), [Downloads](Downloads-EN.md), [Favorites & Updates](Favorites-EN.md), [Library Maintenance](Manage-EN.md), [Settings](Settings-EN.md).
