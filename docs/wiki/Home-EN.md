# GalleryVault documentation

> [中文](Home.md) · **English**

GalleryVault is a self-hosted gallery library designed for Ehviewer export directories. Files, indexes, and favorite mappings remain on the local machine or NAS. The system scans `<gid>-title/` trees and SpiderInfo metadata. Without cookies configured, it operates as a local gallery library; configuring cookies unlocks online browsing and reading (browser-direct H@H fetches with per-device proxy fallback), favorites synchronization, gallery downloads, and re-upload update detection. For complete feature details, see [Features](Features-EN.md).

---

## Quick start

```bash
mkdir galleryvault && cd galleryvault
curl -fsSL https://raw.githubusercontent.com/ResidualBlood/galleryvault/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

- Access: `http://<host-ip>:8000`
- Default password: `p1a2s3s4` (login opens `#/welcome`; the password must be changed on first login)
- Data directories: `./library`, `./downloads`, `./db-data`, `./cache`

---

## Overview

- Local capabilities: Directly mount Ehviewer `<gid>-title/` directories, CBZ, 7z (extract images), and PDF files; reads SpiderInfo and sidecar metadata without unpacking or mass-renaming.
- Online capabilities (cookies required): Online Discover page, synchronization across ten favorite folders, per-page and official Archive downloads, re-upload update detection, and GID replacement migrations.
- Maintenance & archiving: Same-GID duplicate copy cleanup, favorite folder deduplication, cross-GID deduplication, missing/corrupt page integrity inspections, and multi-disk cold storage CBZ archiving.
- Reader & extensions: Built-in RTL, dual-page, webtoon reader with slideshow playback matching animated GIF/WebP frame durations; supports OPDS, field-level encryption at rest, and Telegram Bot remote control.

Downloads are saved to `downloads/`; cold archives are saved to configured `archive_roots` directories. For details, see [Features](Features-EN.md).

---

## Get started

### A. Existing Ehviewer folders
1. Mount the host directory into the backend container in your compose file (e.g., `/data/Ehviewer:/Ehviewer:ro`).
2. Open **Settings → Library**, add the container path to library roots, and save (you will be asked for the current administrator password to confirm).
3. Open **Library** (`#/library`) and click **Scan library**.
4. See [Compatibility](Compatibility-EN.md) and [Library](Library-EN.md#library-library).

### B. Favorite folders
1. Open **Settings → Site & proxy**, enter cookies, and click **Test login** to verify status.
2. Open **Favorites** (`#/favorites`), enable target folders, and select incremental download or watch-only mode.
3. See [Favorites](Favorites-EN.md#favorites-favorites) and [Downloads](Downloads-EN.md).

### C. Dedupe and GID replacements
1. Open **Manage → Favorite duplicates** (`#/duplicates/favorites`) or **Cross-GID duplicates** (`#/duplicates/cross-gid`) to clean up redundant items.
2. In Favorites, click **Gallery updates** (`#/updates`) to detect re-uploaded galleries and migrate status.
3. See [Manage](Manage-EN.md#duplicate-copies--deduplication-duplicates) and [Gallery updates](Favorites-EN.md#gallery-updates-updates).

### D. Cold archive
1. Mount archive storage volumes in compose, and configure `archive_roots` under **Settings → Archive & cold storage** (Cold storage roots).
2. Open **Manage → Cold archive** (`#/archive`) to execute archiving; afterward, clean up archived source directories via the Settings storage table.
3. See [Deployment](Deployment-EN.md) and [Cold archive](Manage-EN.md#cold-archive-archive).

### E. Series and integrity
1. Open **Series** (`#/series`) in the top navigation to view aggregated works in the same series.
2. Open **Manage → Missing pages / Integrity** (`#/integrity`) to run gallery integrity scans and repair downloads.
3. See [Series](Library-EN.md#series-series) and [Missing pages / Integrity](Manage-EN.md#missing-pages--integrity-integrity).

---

## Index

Per-chapter docs are in the sidebar; common entry points: [Usage](Usage-EN.md), [Features](Features-EN.md), [Deployment](Deployment-EN.md).

- **[Frontend Development & Build](Frontend-Development-EN.md)** — Frontend architecture, development / build / test commands, and design-spec entry points
- The backend development guide and API reference are generated from `backend/docs/DEVELOPMENT.md` and `backend/docs/API.md`, published as the wiki `Development` and `API` pages.

---

## License

[MIT License](https://github.com/ResidualBlood/galleryvault/blob/main/LICENSE)
