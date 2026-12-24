import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";
import { sessionEp } from "@/api/auth";
import {
  crossGidDuplicatesEp,
  dedupDecisionsEp,
  dedupDecisionsRevokeEp,
  dedupDeleteEp,
  dedupEngineEp,
  dedupVerifyEp,
  duplicateThumbEp,
  favoriteDuplicatesStatusEp,
  libraryDuplicatesEp,
  removeFavoritesEp,
  resolveDuplicateEp,
} from "@/api/duplicates";
import { favoriteCategoriesEp } from "@/api/favorites";
import { galleryThumbEp } from "@/api/galleries";
import {
  deleteSeriesEp,
  deleteSeriesTombstoneEp,
  rebuildSeriesEp,
  seriesEp,
  seriesTombstonesEp,
} from "@/api/library";
import {
  saveSettingsEp,
  settingsEp,
  tagSearchStatusEp,
  thumbsStatusEp,
} from "@/api/settings";
import { notificationsEp, pauseEp } from "@/api/system";
import {
  expectNoGlyphIcons,
  expectNoHorizontalOverflow,
  watchCsp,
} from "./support/polish";

const API_ROOT = "/api";
const SHOT_DIR = process.env.GV_SHOTS || "/tmp/gv-shots/batch-g";

const SOLID_PLACEHOLDER_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="160" height="213" viewBox="0 0 160 213">
<rect width="160" height="213" fill="#4f6d7a"/>
</svg>`;

function thumbUrl(id: number, page = 0): string {
  return galleryThumbEp.path.replace("{id}", String(id)).replace("{id}", String(page));
}

function pathMatcher(pattern: string): RegExp {
  const parts = pattern.split(/\{[^}]+\}/g);
  const escaped = parts.map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  return new RegExp(`^${escaped.join("\\d+")}$`);
}

const RE_THUMB = pathMatcher(galleryThumbEp.path);
const RE_DUP_THUMB = new RegExp(
  `^${duplicateThumbEp.path.replace("{key}", "[^/]+").replace(/[.*+?^${}()|[\]\\]/g, (m) => (m === "[" || m === "]" || m === "^" || m === "+" ? m : `\\${m}`))}$`,
);
const RE_RESOLVE = pathMatcher(resolveDuplicateEp.path);
const RE_SERIES_DELETE = pathMatcher(deleteSeriesEp.path);
const RE_TOMBSTONE_DELETE = pathMatcher(deleteSeriesTombstoneEp.path);

function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function makeReviewPairs(total: number) {
  const list = [];
  for (let index = 0; index < total; index += 1) {
    const gidA = 80000 + index * 2;
    const gidB = gidA + 1;
    const kind =
      index === 0
        ? "size_match"
        : index === 1
          ? "partial"
          : index % 2 === 0
            ? "partial_look"
            : "title";
    list.push({
      id: null,
      key: `review:${gidA}:${gidB}`,
      status: "open",
      tier: "review",
      kind,
      artist: `synthetic artist ${(index % 7) + 1}`,
      keeper_gid: null,
      redundant_gids: [],
      whole_gid: null,
      part_gids: [],
      links: [
        {
          gid_a: gidA,
          gid_b: gidB,
          tier: "review",
          kind,
          redundant_gid: null,
          inside_gid: null,
          shared: kind === "size_match" ? 37 : kind === "partial" ? 18 : 0,
          a_in_b: kind === "size_match" ? 0.93 : 0.42,
          b_in_a: kind === "size_match" ? 0.9 : 0.35,
          looks_matched: 0,
          coverage: kind === "partial_look" ? 0.38 : null,
          decision: null,
        },
      ],
      items: [
        {
          gid: gidA,
          gallery_id: 4000 + index * 2,
          title: `Synthetic Review Pair ${index + 1}A`,
          display_title: `Synthetic Review Pair ${index + 1}A`,
          page_count: 28,
          file_size: 42 * 1024 * 1024,
          storage_type: "cbz",
          favorited: true,
          role: "member",
        },
        {
          gid: gidB,
          gallery_id: 4000 + index * 2 + 1,
          title: `Synthetic Review Pair ${index + 1}B`,
          display_title: `Synthetic Review Pair ${index + 1}B`,
          page_count: 30,
          file_size: 45 * 1024 * 1024,
          storage_type: "cbz",
          favorited: true,
          role: "member",
        },
      ],
    });
  }
  return list;
}

interface ContentMockState {
  crossGidLoads: number;
  favoriteLoads: number;
  sameGidLoads: number;
  deleteCalls: Array<{ items: Array<{ gid: number; keeper_gid: number }>; remove_favorite: boolean }>;
  removeFavCalls: Array<{ gids: number[]; delete_local: boolean }>;
  decisionCalls: Array<Record<string, unknown>>;
  revokeCalls: Array<Record<string, unknown>>;
  resolveCalls: Array<Record<string, unknown>>;
  seriesDeleteCalls: number[];
  tombstoneRevokeCalls: number[];
  verifyCalls: number;
  settingsPosts: Array<Record<string, unknown>>;
  deleteMode:
    | "ok"
    | "reject_not_contained"
    | "reject_has_copies"
    | "reject_same_file"
    | "reject_extra_files"
    | "fail_favorite_sync"
    | "fail_kept_then_ok"
    | "fail_partial"
    | "fail_cloud_removed_local_changed"
    | "timeout";
  dismissShouldConflict: boolean;
  sameGidSameFileOnce: boolean;
  sameGidTimeoutOnce: boolean;
  sameGidNotContainedOnce: boolean;
  sameGidBusyOnce: boolean;
  workerCrashed: boolean;
  engineFallback: boolean;
  stale: boolean;
}

async function installContentMock(
  page: Page,
  options: { reviewCount?: number } = {},
): Promise<ContentMockState> {
  const state: ContentMockState = {
    crossGidLoads: 0,
    favoriteLoads: 0,
    sameGidLoads: 0,
    deleteCalls: [],
    removeFavCalls: [],
    decisionCalls: [],
    revokeCalls: [],
    resolveCalls: [],
    seriesDeleteCalls: [],
    tombstoneRevokeCalls: [],
    verifyCalls: 0,
    settingsPosts: [],
    deleteMode: "ok",
    dismissShouldConflict: false,
    sameGidSameFileOnce: false,
    sameGidTimeoutOnce: false,
    sameGidNotContainedOnce: true,
    sameGidBusyOnce: false,
    workerCrashed: false,
    engineFallback: false,
    stale: true,
  };

  let deletableGroups = [
    {
      id: null,
      key: "keep:50001",
      status: "open",
      tier: "deletable",
      kind: "covered",
      artist: "studio_north",
      keeper_gid: 50001,
      redundant_gids: [50002, 50003],
      whole_gid: null,
      part_gids: [],
      links: [
        {
          gid_a: 50001,
          gid_b: 50002,
          tier: "deletable",
          kind: "identical",
          redundant_gid: 50002,
          shared: 36,
          a_in_b: 1,
          b_in_a: 1,
        },
        {
          gid_a: 50001,
          gid_b: 50003,
          tier: "deletable",
          kind: "contained",
          redundant_gid: 50003,
          shared: 24,
          a_in_b: 0.67,
          b_in_a: 1,
        },
      ],
      items: [
        {
          gid: 50001,
          gallery_id: 101,
          title: "Synthetic Complete Anthology Vol.1 [Full]",
          display_title: "Synthetic Complete Anthology Vol.1 [Full]",
          page_count: 36,
          file_size: 180 * 1024 * 1024,
          storage_type: "cbz",
          favorited: true,
          role: "keeper",
          tags: [
            { namespace: "artist", name: "studio_north", display: "studio_north" },
            { namespace: "language", name: "chinese", display: "中文" },
          ],
        },
        {
          gid: 50002,
          gallery_id: 102,
          title: "Synthetic Complete Anthology Vol.1 [Mirror Copy]",
          display_title: "Synthetic Complete Anthology Vol.1 [Mirror Copy]",
          page_count: 36,
          file_size: 180 * 1024 * 1024,
          storage_type: "cbz",
          favorited: true,
          role: "redundant",
          tags: [
            { namespace: "artist", name: "studio_north", display: "studio_north" },
          ],
        },
        {
          gid: 50003,
          gallery_id: 103,
          title: "Synthetic Anthology Vol.1 [Sample 24p]",
          display_title: "Synthetic Anthology Vol.1 [Sample 24p]",
          page_count: 24,
          file_size: 112 * 1024 * 1024,
          storage_type: "folder",
          favorited: false,
          role: "redundant",
        },
      ],
    },
  ];

  let versionGroups = [
    {
      id: null,
      key: "whole:60001",
      status: "open",
      tier: "version",
      kind: "parts",
      artist: "studio_east",
      keeper_gid: null,
      redundant_gids: [],
      whole_gid: 60001,
      part_gids: [60002, 60003],
      links: [
        {
          gid_a: 60001,
          gid_b: 60002,
          tier: "version",
          kind: "part_look",
          inside_gid: 60002,
          coverage: 0.94,
        },
        {
          gid_a: 60001,
          gid_b: 60003,
          tier: "version",
          kind: "near_part",
          inside_gid: 60003,
          shared: 20,
          a_in_b: 0.2,
          b_in_a: 0.95,
        },
      ],
      items: [
        {
          gid: 60001,
          gallery_id: 201,
          title: "Fabricated Tankobon Omnibus #01",
          display_title: "Fabricated Tankobon Omnibus #01",
          page_count: 140,
          file_size: 420 * 1024 * 1024,
          storage_type: "cbz",
          role: "whole",
        },
        {
          gid: 60002,
          gallery_id: 202,
          title: "Fabricated Chapter 01 (Magazine)",
          display_title: "Fabricated Chapter 01 (Magazine)",
          page_count: 24,
          file_size: 64 * 1024 * 1024,
          storage_type: "cbz",
          role: "part",
        },
        {
          gid: 60003,
          gallery_id: 203,
          title: "Fabricated Chapter 02 (Magazine)",
          display_title: "Fabricated Chapter 02 (Magazine)",
          page_count: 21,
          file_size: 58 * 1024 * 1024,
          storage_type: "cbz",
          role: "part",
        },
      ],
    },
    {
      id: null,
      key: "version:61001",
      status: "open",
      tier: "version",
      kind: "visual_dense+chain",
      artist: "studio_west",
      keeper_gid: null,
      redundant_gids: [],
      whole_gid: null,
      part_gids: [],
      links: [
        {
          gid_a: 61001,
          gid_b: 61002,
          tier: "version",
          kind: "visual_dense",
          coverage: 0.88,
        },
      ],
      items: [
        {
          gid: 61001,
          gallery_id: 211,
          title: "Mock Sketchbook Alpha [Original JP]",
          display_title: "Mock Sketchbook Alpha [Original JP]",
          page_count: 48,
          file_size: 160 * 1024 * 1024,
          storage_type: "cbz",
          role: "member",
        },
        {
          gid: 61002,
          gallery_id: 212,
          title: "Mock Sketchbook Alpha [Translated Edition]",
          display_title: "Mock Sketchbook Alpha [Translated Edition]",
          page_count: 49,
          file_size: 148 * 1024 * 1024,
          storage_type: "cbz",
          role: "member",
        },
      ],
    },
  ];

  let reviewGroups = makeReviewPairs(options.reviewCount ?? 1012);

  const sameGidGroups = [
    {
      gid: 77001,
      status: "open",
      policy: "prefer_larger",
      winner_path: "/library/synthetic-77001-full.cbz",
      suggestion: {
        keep_path: "/library/synthetic-77001-full.cbz",
        redundant_paths: ["/library/synthetic-77001-part.cbz"],
        reason: "contained",
      },
      copies: [
        {
          key: "copy-full",
          path: "/library/synthetic-77001-full.cbz",
          gallery_id: 701,
          storage_type: "cbz",
          title: "Synthetic Same-GID Full Archive",
          display_title: "Synthetic Same-GID Full Archive",
          page_count: 40,
          file_size: 120 * 1024 * 1024,
          is_current: true,
          tags: [],
        },
        {
          key: "copy-part",
          path: "/library/synthetic-77001-part.cbz",
          gallery_id: null,
          storage_type: "cbz",
          title: "Synthetic Same-GID Partial Archive",
          display_title: "Synthetic Same-GID Partial Archive",
          page_count: 34,
          file_size: 98 * 1024 * 1024,
          is_current: false,
          tags: [],
        },
      ],
    },
  ];

  let seriesGroups = [
    {
      id: 301,
      name: "Synthetic Auto Chronicle",
      match_key: "studio_north|chronicle",
      name_manual: false,
      count: 2,
      created_at: "2026-12-01T00:00:00Z",
      galleries: [
        {
          id: 311,
          gallery_id: 311,
          is_local: true,
          gid: 91001,
          token: "tok-91001",
          title: "Synthetic Chronicle Part 1",
          category: "doujinshi",
          page_count: 28,
          cover_url: thumbUrl(311),
          source: "auto",
          tags: [],
        },
        {
          id: 312,
          gallery_id: 312,
          is_local: true,
          gid: 91002,
          token: "tok-91002",
          title: "Synthetic Chronicle Bonus (Manually Added)",
          category: "manga",
          page_count: 16,
          cover_url: thumbUrl(312),
          source: "manual",
          tags: [],
        },
      ],
    },
    {
      id: 302,
      name: "Synthetic Manual Shelf",
      match_key: null,
      name_manual: true,
      count: 1,
      created_at: "2026-12-02T00:00:00Z",
      galleries: [
        {
          id: null,
          gallery_id: null,
          is_local: false,
          gid: 92001,
          favcat: 1,
          token: "tok-92001",
          title: "Synthetic Cloud Extra",
          category: "artistcg",
          page_count: 20,
          cover_url: null,
          source: "manual",
          tags: [],
        },
      ],
    },
  ];

  let tombstones = [
    {
      id: 501,
      match_key: "studio_south|old_bundle",
      member_gids: [93001, 93002],
      deleted_at: "2026-12-20T09:30:00Z",
    },
  ];

  const settingsData: Record<string, unknown> = {
    library_roots: ["/library"],
    library_root_warnings: [],
    duplicate_policy: "keep_first",
    dedup_worker_enabled: true,
    dedup_engine: "title",
    generate_thumbnails: true,
    favorites_cloud_open: "app",
    title_display: "japanese",
    auth_required: true,
    auth_hash_configured: true,
    must_change_password: false,
  };

  let engineState = {
    engine: "title",
    saved_engine: "title",
    fallback_reasons: [] as string[],
    worker_enabled: true,
    ready: false,
    blockers: ["fingerprints_missing", "verify_missing"],
    progress: {
      galleries: 1200,
      fingerprints: 960,
      fingerprints_stale: 12,
      links_stale: 30,
      errors: 3,
      errors_retrying: 2,
      look_complete: 920,
      running: true,
    },
    nomination: {
      author_block_limit: 1000,
      skipped_galleries: 1150,
      skipped_authors: [{ author: "synthetic_anthology_group", galleries: 1150 }],
    },
    verify: {
      status: "none",
      completed_at: null as string | null,
      deletable_checked: 0,
      deletable_failed: 0,
      dismissed_groups: 0,
      dismissed_pairs_missing: 0,
      links: { deletable: 0, version: 0, review: 0 },
      by_kind: {},
    },
    imported: true,
    worker: {
      alive: true,
      failures: 0,
      last_error: null as string | null,
      retry_at: null as string | null,
    },
  };

  type AnyMockGroup = {
    items: Array<{ title?: string; display_title?: string }>;
    [key: string]: unknown;
  };

  function filterByQuery(groups: AnyMockGroup[], q: string): AnyMockGroup[] {
    if (!q) return groups;
    const lower = q.toLowerCase();
    return groups.filter((group) =>
      group.items.some((item) =>
        `${item.display_title ?? ""} ${item.title ?? ""}`.toLowerCase().includes(lower),
      ),
    );
  }

  function tierBucket(tier: string): AnyMockGroup[] {
    if (tier === "version") return versionGroups as unknown as AnyMockGroup[];
    if (tier === "review") return reviewGroups as unknown as AnyMockGroup[];
    return deletableGroups as unknown as AnyMockGroup[];
  }

  await page.route(
    (url) => url.pathname.startsWith(`${API_ROOT}/`),
    async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      const path = url.pathname;
      const method = request.method();
      let body: Record<string, unknown> | null = null;
      try {
        body = request.postDataJSON() as Record<string, unknown>;
      } catch {
        body = null;
      }

      if (path === sessionEp.path && method === "GET") {
        await json(route, {
          authenticated: true,
          auth_required: true,
          must_change_password: false,
          cookie_health: { state: "ok" },
        });
        return;
      }
      if (path === notificationsEp.path && method === "GET") {
        await json(route, { items: [], unread: 0 });
        return;
      }
      if (path === pauseEp.path && method === "GET") {
        await json(route, { paused: false });
        return;
      }
      if (method === "GET" && (RE_THUMB.test(path) || RE_DUP_THUMB.test(path))) {
        await route.fulfill({
          status: 200,
          contentType: "image/svg+xml",
          body: SOLID_PLACEHOLDER_SVG,
        });
        return;
      }

      if (path === crossGidDuplicatesEp.path && method === "GET") {
        state.crossGidLoads += 1;
        const tier = url.searchParams.get("tier") || "deletable";
        const q = (url.searchParams.get("q") || "").trim();
        const pageNum = Math.max(1, Number(url.searchParams.get("page") || 1));
        const pageSize = Math.max(1, Number(url.searchParams.get("page_size") || 50));
        const matched = filterByQuery(tierBucket(tier), q);
        const slice = matched.slice((pageNum - 1) * pageSize, pageNum * pageSize);
        await json(route, {
          engine: "content",
          ready: true,
          stale: state.stale,
          count: slice.length,
          total_groups: matched.length,
          page: pageNum,
          page_size: pageSize,
          counts: {
            deletable: deletableGroups.length,
            version: versionGroups.length,
            review: reviewGroups.length,
          },
          groups: slice,
        });
        return;
      }

      if (path === favoriteDuplicatesStatusEp.path && method === "GET") {
        state.favoriteLoads += 1;
        const tier = url.searchParams.get("tier") || "deletable";
        const q = (url.searchParams.get("q") || "").trim();
        const pageNum = Math.max(1, Number(url.searchParams.get("page") || 1));
        const pageSize = Math.max(1, Number(url.searchParams.get("page_size") || 50));
        const matched = filterByQuery(tierBucket(tier), q);
        const slice = matched.slice((pageNum - 1) * pageSize, pageNum * pageSize);
        await json(route, {
          engine: "content",
          running: false,
          stage: "done",
          done: 200,
          total: 200,
          last_error: null,
          stale: state.stale,
          group_count: slice.length,
          total_groups: matched.length,
          page: pageNum,
          page_size: pageSize,
          counts: {
            deletable: deletableGroups.length,
            version: versionGroups.length,
            review: reviewGroups.length,
          },
          groups: slice,
          ignored: [],
        });
        return;
      }

      if (path === dedupDeleteEp.path && method === "POST") {
        const items = Array.isArray(body?.items)
          ? (body.items as Array<{ gid: number; keeper_gid: number }>)
          : [];
        const removeFavorite = Boolean(body?.remove_favorite);
        state.deleteCalls.push({ items, remove_favorite: removeFavorite });

        if (state.deleteMode === "timeout") {
          await route.abort("timedout");
          return;
        }
        if (state.deleteMode === "reject_not_contained") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "rejected",
              reason: "not_contained",
              detail: { missing_pages: 4 },
            })),
            deleted: 0,
            rejected: items.length,
            failed: 0,
          });
          return;
        }
        if (state.deleteMode === "reject_has_copies") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "rejected",
              reason: "has_copies",
            })),
            deleted: 0,
            rejected: items.length,
            failed: 0,
          });
          return;
        }
        if (state.deleteMode === "reject_same_file") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "rejected",
              reason: "same_file",
            })),
            deleted: 0,
            rejected: items.length,
            failed: 0,
          });
          return;
        }
        if (state.deleteMode === "reject_extra_files") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "rejected",
              reason: "extra_files",
              detail: { files: ["ComicInfo.xml", "notes.txt"] },
            })),
            deleted: 0,
            rejected: items.length,
            failed: 0,
          });
          return;
        }
        if (state.deleteMode === "fail_favorite_sync") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "failed",
              reason: "favorite_sync_failed",
              detail: { cloud_removed: true, favorite_synced: false },
            })),
            deleted: 0,
            rejected: 0,
            failed: items.length,
          });
          return;
        }
        if (state.deleteMode === "fail_kept_then_ok") {
          state.deleteMode = "ok";
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "failed",
              reason: "delete_failed",
              detail: {
                files: "kept",
                failed_paths: ["/library/synthetic-50002.cbz"],
                cloud_removed: true,
                favorite_synced: true,
              },
            })),
            deleted: 0,
            rejected: 0,
            failed: items.length,
          });
          return;
        }
        if (state.deleteMode === "fail_partial") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "failed",
              reason: "delete_failed",
              detail: {
                files: "partial",
                remaining: ["001.jpg", "002.jpg"],
                remaining_count: 6,
                failed_paths: ["/library/synthetic-50003"],
              },
            })),
            deleted: 0,
            rejected: 0,
            failed: items.length,
          });
          return;
        }
        if (state.deleteMode === "fail_cloud_removed_local_changed") {
          await json(route, {
            results: items.map((entry) => ({
              gid: entry.gid,
              keeper_gid: entry.keeper_gid,
              status: "failed",
              reason: "delete_failed",
              detail: { cloud_removed: true, favorite_synced: true },
            })),
            deleted: 0,
            rejected: 0,
            failed: items.length,
          });
          return;
        }

        const removedGids = new Set(items.map((entry) => entry.gid));
        deletableGroups = deletableGroups
          .map((group) => ({
            ...group,
            items: group.items.filter((item) => !removedGids.has(item.gid)),
            redundant_gids: group.redundant_gids.filter((gid) => !removedGids.has(gid)),
          }))
          .filter((group) => group.items.length > 1);
        await json(route, {
          results: items.map((entry) => ({
            gid: entry.gid,
            keeper_gid: entry.keeper_gid,
            status: "deleted",
            reason: null,
          })),
          deleted: items.length,
          rejected: 0,
          failed: 0,
        });
        return;
      }

      if (path === dedupDecisionsEp.path && method === "POST") {
        state.decisionCalls.push(body ?? {});
        if (state.dismissShouldConflict && body?.group_key) {
          state.dismissShouldConflict = false;
          await json(
            route,
            { detail: { code: "group_changed", message: "Group members changed" } },
            409,
          );
          return;
        }
        if (typeof body?.group_key === "string") {
          const key = body.group_key;
          deletableGroups = deletableGroups.filter((group) => group.key !== key);
          versionGroups = versionGroups.filter((group) => group.key !== key);
          await json(route, { verdict: "distinct", pairs: 3, written: 3 });
          return;
        }
        if (Array.isArray(body?.gids)) {
          const pair = new Set(body.gids as number[]);
          const removed = reviewGroups.find((group) =>
            group.items.every((item) => pair.has(item.gid)),
          );
          reviewGroups = reviewGroups.filter(
            (group) => !group.items.every((item) => pair.has(item.gid)),
          );
          if (body.verdict === "same" && removed) {
            versionGroups = [
              ...versionGroups,
              {
                ...removed,
                key: `version:${Math.min(...(body.gids as number[]))}`,
                tier: "version",
                kind: "manual",
                whole_gid: null,
                part_gids: [],
              } as (typeof versionGroups)[number],
            ];
          }
          await json(route, { verdict: String(body.verdict), pairs: 1, written: 1 });
          return;
        }
        await json(route, { verdict: "distinct", pairs: 1, written: 1 });
        return;
      }

      if (path === dedupDecisionsRevokeEp.path && method === "POST") {
        state.revokeCalls.push(body ?? {});
        await json(route, { pairs: 1, removed: 1 });
        return;
      }

      if (path === removeFavoritesEp.path && method === "POST") {
        const gids = Array.isArray(body?.gids) ? (body.gids as number[]) : [];
        const deleteLocal = Boolean(body?.delete_local);
        state.removeFavCalls.push({ gids, delete_local: deleteLocal });
        const removed = new Set(gids);
        for (const group of deletableGroups) {
          for (const item of group.items) {
            if (removed.has(item.gid)) item.favorited = false;
          }
        }
        reviewGroups = reviewGroups.filter(
          (group) => !group.items.some((item) => removed.has(item.gid)),
        );
        await json(route, {
          gids,
          cloud_ok: true,
          successful_gids: gids,
          deleted_local_galleries: 0,
        });
        return;
      }

      if (path === libraryDuplicatesEp.path && method === "GET") {
        state.sameGidLoads += 1;
        await json(route, { groups: sameGidGroups, count: sameGidGroups.length });
        return;
      }

      if (RE_RESOLVE.test(path) && method === "POST") {
        state.resolveCalls.push(body ?? {});
        if (state.sameGidTimeoutOnce) {
          state.sameGidTimeoutOnce = false;
          await route.abort("timedout");
          return;
        }
        if (state.sameGidBusyOnce) {
          state.sameGidBusyOnce = false;
          await json(
            route,
            { detail: { code: "delete_busy", message: "Another delete is active" } },
            409,
          );
          return;
        }
        if (state.sameGidSameFileOnce && body?.delete_others) {
          state.sameGidSameFileOnce = false;
          await json(
            route,
            {
              detail: {
                code: "same_file",
                message: "Deleting these could harm the copy to keep",
                copies: [{ path: "/library/synthetic-77001-part.cbz" }],
              },
            },
            409,
          );
          return;
        }
        if (state.sameGidNotContainedOnce && body?.delete_others && !body?.confirm_not_contained) {
          state.sameGidNotContainedOnce = false;
          await json(
            route,
            {
              detail: {
                code: "not_contained",
                message: "Keeper does not contain all pages",
                copies: [{ path: "/library/synthetic-77001-part.cbz", missing_pages: 6 }],
              },
            },
            409,
          );
          return;
        }
        await json(route, { groups: [], count: 0, failed_paths: [] });
        return;
      }

      if (path === seriesEp.path && method === "GET") {
        await json(route, {
          items: seriesGroups,
          total: seriesGroups.length,
          page: 1,
          page_size: 25,
        });
        return;
      }

      if (RE_SERIES_DELETE.test(path) && method === "DELETE") {
        const id = Number(path.split("/").pop());
        state.seriesDeleteCalls.push(id);
        const found = seriesGroups.find((group) => group.id === id);
        seriesGroups = seriesGroups.filter((group) => group.id !== id);
        const tombstoned = Boolean(found?.match_key);
        if (tombstoned && found?.match_key) {
          tombstones = [
            {
              id: 502,
              match_key: found.match_key,
              member_gids: found.galleries
                .map((member) => member.gid)
                .filter((gid): gid is number => gid != null),
              deleted_at: "2026-12-24T02:45:00Z",
            },
            ...tombstones,
          ];
        }
        await json(route, { deleted: true, tombstoned });
        return;
      }

      if (path === rebuildSeriesEp.path && method === "POST") {
        await json(route, {
          created: 1,
          merged: 0,
          kept_manual: 2,
          skipped_tombstoned: tombstones.length,
          blocked_by_author: 3,
        });
        return;
      }

      if (path === seriesTombstonesEp.path && method === "GET") {
        await json(route, tombstones);
        return;
      }

      if (RE_TOMBSTONE_DELETE.test(path) && method === "DELETE") {
        const id = Number(path.split("/").pop());
        state.tombstoneRevokeCalls.push(id);
        tombstones = tombstones.filter((entry) => entry.id !== id);
        await json(route, { deleted: true, id });
        return;
      }

      if (path === settingsEp.path && method === "GET") {
        await json(route, settingsData);
        return;
      }
      if (path === saveSettingsEp.path && method === "POST") {
        state.settingsPosts.push(body ?? {});
        if (body?.dedup_engine === "content" && engineState.blockers.length > 0) {
          await json(
            route,
            {
              detail: {
                code: "dedup_not_ready",
                message: "Not ready",
                blockers: engineState.blockers,
              },
            },
            409,
          );
          return;
        }
        if (body?.dedup_worker_enabled === false && settingsData.dedup_engine === "content") {
          await json(
            route,
            {
              detail: {
                code: "dedup_worker_required",
                message: "Worker required",
              },
            },
            409,
          );
          return;
        }
        Object.assign(settingsData, body ?? {});
        await json(route, settingsData);
        return;
      }

      if (path === dedupEngineEp.path && method === "GET") {
        const worker = state.workerCrashed
          ? {
              alive: false,
              failures: 2,
              last_error: "exit code 1",
              retry_at: "2030-01-02T03:04:05Z",
            }
          : engineState.worker;
        const fallbackPatch = state.engineFallback
          ? {
              engine: "title",
              saved_engine: "content",
              fallback_reasons: ["relations_missing", "never_verified"],
            }
          : {};
        await json(route, { ...engineState, ...fallbackPatch, worker });
        return;
      }
      if (path === dedupVerifyEp.path && method === "POST") {
        state.verifyCalls += 1;
        engineState = {
          ...engineState,
          verify: {
            status: "passed",
            completed_at: "2026-12-24T02:50:00Z",
            deletable_checked: 18,
            deletable_failed: 0,
            dismissed_groups: 5,
            dismissed_pairs_missing: 0,
            links: { deletable: 18, version: 112, review: 1012 },
            by_kind: { identical: 10, contained: 8 },
          },
        };
        await json(route, { started: true }, 202);
        return;
      }

      if (path === thumbsStatusEp.path) {
        await json(route, { running: false, completed_at: "2026-12-23T00:00:00Z", succeeded: 1200, failed: 0 });
        return;
      }
      if (path === tagSearchStatusEp.path) {
        await json(route, { ok: true, entries: 500, last_error: null });
        return;
      }
      if (path === favoriteCategoriesEp.path) {
        await json(route, [{ favcat: 0, name: "Favorites", enabled: true }]);
        return;
      }

      await json(route, {});
    },
  );

  return state;
}

function watchErrors(page: Page): { consoleErrors: string[]; pageErrors: string[] } {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(err.message));
  return { consoleErrors, pageErrors };
}

async function setTheme(page: Page, theme: "dark" | "light"): Promise<void> {
  await page.emulateMedia({ colorScheme: theme });
  await page.evaluate((mode) => {
    localStorage.setItem("gv_theme", mode);
    document.documentElement.dataset.theme = mode;
  }, theme);
}

async function dismissToasts(page: Page): Promise<void> {
  const buttons = page.locator(".toast button");
  const count = await buttons.count();
  for (let i = 0; i < count; i += 1) {
    if (await buttons.nth(i).isVisible()) {
      await buttons.nth(i).click({ force: true, timeout: 500 }).catch(() => {});
    }
  }
  await page.waitForTimeout(150);
}

async function captureFour(
  page: Page,
  name: string,
  options: { prepare?: (width: number) => Promise<void>; fullPageDesktop?: boolean } = {},
): Promise<void> {
  mkdirSync(SHOT_DIR, { recursive: true });
  await dismissToasts(page);
  for (const theme of ["dark", "light"] as const) {
    for (const viewport of [
      { width: 1280, height: 900, tag: "1280" },
      { width: 390, height: 844, tag: "390" },
    ]) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await setTheme(page, theme);
      if (options.prepare) await options.prepare(viewport.width);
      await page.waitForTimeout(120);
      await expectNoHorizontalOverflow(page);
      await page.screenshot({
        path: join(SHOT_DIR, `${name}-${theme}-${viewport.tag}.png`),
        fullPage: Boolean(options.fullPageDesktop && viewport.width >= 1280),
      });
    }
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await setTheme(page, "dark");
}

test.describe("content dedup & series flows @dedup-content", () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await page.context().addCookies([
      { name: "galleryvault_csrf", value: "test-csrf", url: baseURL ?? "http://127.0.0.1" },
    ]);
  });

  test("duplicates content engine: 3 tiers, confirm/reject/has_copies/timeout/group_changed/stale & 1012 review pairs", async ({
    page,
  }) => {
    const csp = watchCsp(page);
    const errors = watchErrors(page);
    const state = await installContentMock(page);

    await page.goto("/#/duplicates/cross-gid");
    await expect(page.getByTestId("dupxgid-view")).toBeVisible();
    await expect(page.getByTestId("dedup-stale-banner")).toBeVisible();
    await expect(page.getByTestId("dupxgid-refresh")).toBeVisible();
    await expect(page.getByTestId("dupxgid-recompute")).toHaveCount(0);
    await expectNoGlyphIcons(page, { selector: "[data-testid='dupxgid-view']" });

    // Deletable tier: keeper marked, no delete on keeper, delete only on redundant, no "当前保留"
    // Both keeper and redundant items expose inspect & preview links for side-by-side verification
    await expect(page.getByTestId("dedup-role-keeper-50001")).toBeVisible();
    await expect(page.getByTestId("dedup-delete-50001")).toHaveCount(0);
    await expect(page.getByTestId("dedup-inspect-50001")).toBeVisible();
    await expect(page.getByTestId("dedup-preview-50001")).toBeVisible();
    await expect(page.getByTestId("dedup-role-redundant-50002")).toBeVisible();
    await expect(page.getByTestId("dedup-delete-50002")).toBeVisible();
    await expect(page.getByTestId("dedup-inspect-50002")).toBeVisible();
    await expect(page.getByTestId("dedup-preview-50002")).toBeVisible();
    await expect(page.getByTestId("dupxgid-content-list")).not.toContainText("当前保留");
    await expect(page.getByTestId("dedup-group-count-keep:50001")).toHaveText("3 本");

    // Capture CLEAN screenshots of all three tiers BEFORE any mutating toasts
    await captureFour(page, "dedup-deletable");

    // Version tier clean capture + assertions (no delete buttons, containment heading, inspect/preview links)
    await page.getByTestId("dupxgid-tiers").locator('[data-tab-value="version"]').click();
    await expect(page.getByTestId("dedup-contains-heading")).toContainText(
      "Fabricated Tankobon Omnibus #01",
    );
    await expect(page.getByTestId("dedup-contains-heading")).toContainText("包含以下 2 本");
    await expect(page.locator('[data-testid^="dedup-delete-"]')).toHaveCount(0);
    await expect(page.getByTestId("dupxgid-content-list")).not.toContainText("当前保留");
    await expect(page.getByTestId("dedup-group-count-whole:60001")).toHaveText("3 本");
    await expect(page.getByTestId("dedup-inspect-60001")).toBeVisible();
    await expect(page.getByTestId("dedup-preview-60001")).toBeVisible();
    await expect(page.getByTestId("dedup-inspect-60002")).toBeVisible();
    await expect(page.getByTestId("dedup-preview-60002")).toBeVisible();
    await captureFour(page, "dedup-version");

    // Review tier clean capture + assertions (1,012 pairs, size_match copy, inspect/preview links)
    await page.getByTestId("dupxgid-tiers").locator('[data-tab-value="review"]').click();
    await expect(page.getByTestId("dupxgid-summary")).toContainText("1012");
    await expect(page.locator('[data-testid^="dedup-delete-"]')).toHaveCount(0);
    await expect(page.getByTestId("dupxgid-content-list")).not.toContainText("当前保留");
    await expect(page.getByTestId("dedup-group-count-review:80000:80001")).toHaveText("2 本");
    await expect(page.getByTestId("dedup-inspect-80000")).toBeVisible();
    await expect(page.getByTestId("dedup-preview-80000")).toBeVisible();
    const sizeMatchBadge = page.getByTestId("dedup-review-evidence-80000-80001");
    await expect(sizeMatchBadge).toContainText("页面大小吻合");
    await expect(sizeMatchBadge).not.toContainText("37");
    await expect(sizeMatchBadge).not.toContainText("共有");
    await captureFour(page, "dedup-review");

    // Return to deletable tier for confirm dialog screenshots + delete/rejection/timeout flows
    await page.getByTestId("dupxgid-tiers").locator('[data-tab-value="deletable"]').click();
    await page.getByTestId("dedup-delete-50002").click();
    const confirmDialog = page.getByTestId("dupxgid-content-delete-dialog");
    await expect(confirmDialog).toBeVisible();
    await expect(confirmDialog).toContainText("Synthetic Complete Anthology Vol.1 [Mirror Copy]");
    await expect(confirmDialog).toContainText("Synthetic Complete Anthology Vol.1 [Full]");
    await expect(confirmDialog).toContainText("36 页");
    await expect(confirmDialog.getByTestId("dedup-delete-basis-50002")).toContainText("与保留本逐页相同");

    // Capture confirm dialog screenshots (4 variants)
    await captureFour(page, "dedup-confirm");

    // 1. Rejected delete: not_contained with missing_pages
    state.deleteMode = "reject_not_contained";
    await confirmDialog.getByTestId("confirm-accept").click();
    const resultDialog = page.getByTestId("dupxgid-content-delete-result");
    await expect(resultDialog).toBeVisible();
    await expect(resultDialog).toContainText("缺少 4 页");
    await resultDialog.getByTestId("dedup-result-close").click();

    // 1b. Rejected delete: same_file (symlink/hardlink/nested dir)
    state.deleteMode = "reject_same_file";
    await page.getByTestId("dedup-delete-50002").click();
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect(resultDialog).toBeVisible();
    await expect(resultDialog).toContainText("软链、硬链接或目录嵌套");
    await resultDialog.getByTestId("dedup-result-close").click();

    // 1c. Rejected delete: extra_files (detail.files: ComicInfo.xml) + contained basis check on 50003
    state.deleteMode = "reject_extra_files";
    await page.getByTestId("dedup-delete-50003").click();
    await expect(confirmDialog.getByTestId("dedup-delete-basis-50003")).toContainText("全部页面都在保留本里");
    await expect(confirmDialog).toContainText("24 页");
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect(resultDialog).toBeVisible();
    await expect(resultDialog).toContainText("ComicInfo.xml");
    await expect(resultDialog).toContainText("先把这些文件另存");
    await resultDialog.getByTestId("dedup-result-close").click();

    // 1d. Partial deletion: lists remaining files + recycle bin note, no retry button
    state.deleteMode = "fail_partial";
    await page.getByTestId("dedup-delete-50003").click();
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect(resultDialog).toBeVisible();
    const remainingBox = resultDialog.getByTestId("dedup-result-remaining-50003");
    await expect(remainingBox).toBeVisible();
    await expect(remainingBox).toContainText("回收站");
    await expect(remainingBox).toContainText("001.jpg");
    await expect(remainingBox).toContainText("共 6 个");
    await expect(resultDialog.getByTestId("dedup-result-retry-50003")).toHaveCount(0);
    await resultDialog.getByTestId("dedup-result-close").click();

    // 1e. favorite_sync_failed: step-accurate cloud_removed / favorite_synced copy + retry enabled
    state.deleteMode = "fail_favorite_sync";
    await page.getByTestId("dedup-delete-50002").click();
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect(resultDialog).toBeVisible();
    await expect(resultDialog).toContainText("云端收藏已移除");
    await expect(resultDialog).toContainText("本地收藏记录未更新成功");
    await expect(resultDialog.getByTestId("dedup-result-retry-50002")).toBeEnabled();
    await resultDialog.getByTestId("dedup-result-close").click();

    // 1f. Intact-file failure (files: "kept"): direct retry succeeds and removes the redundant copy
    state.deleteMode = "fail_kept_then_ok";
    await page.getByTestId("dedup-delete-50002").click();
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect(resultDialog).toBeVisible();
    await expect(resultDialog).toContainText("文件完好");
    await expect(resultDialog).toContainText("云端收藏已移除且本地收藏记录已同步");
    const retryBtn = resultDialog.getByTestId("dedup-result-retry-50002");
    await expect(retryBtn).toBeEnabled();
    const callsBeforeRetry = state.deleteCalls.length;
    await retryBtn.click();
    await expect.poll(() => state.deleteCalls.length).toBeGreaterThan(callsBeforeRetry);
    // Cloud was already removed, so retry sends remove_favorite: false and succeeds
    expect(state.deleteCalls.at(-1)?.remove_favorite).toBe(false);
    await expect(resultDialog).toBeHidden();

    // 2. Delete timeout -> does NOT report error, reloads list
    state.deleteMode = "timeout";
    const loadsBeforeTimeout = state.crossGidLoads;
    await page.getByTestId("dedup-delete-50003").click();
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect.poll(() => state.crossGidLoads).toBeGreaterThan(loadsBeforeTimeout);
    await expect(page.getByText("超时")).toBeVisible();

    // 3. Rejected with has_copies -> guides user to /duplicates
    state.deleteMode = "reject_has_copies";
    await page.getByTestId("dedup-delete-50003").click();
    await page.getByTestId("dupxgid-content-delete-dialog").getByTestId("confirm-accept").click();
    await expect(page.getByTestId("dupxgid-content-delete-result")).toContainText("重复副本");
    await page.getByTestId("dedup-result-go-duplicates").click();
    await expect(page).toHaveURL(/#\/duplicates$/);
    await expect(page.getByTestId("duplicates-view")).toBeVisible();

    // Same-GID page: suggestion shown + 409 same_file (no force delete, list intact) + 409 not_contained
    await expect(page.getByTestId("duplicates-suggestion-77001")).toBeVisible();
    await expect(page.getByTestId("duplicates-suggest-keep-copy-full")).toBeVisible();
    await expect(page.getByTestId("duplicates-suggest-redundant-copy-part")).toBeVisible();

    state.sameGidSameFileOnce = true;
    await dismissToasts(page);
    await page.getByTestId("duplicates-keep-delete-copy-full").click();
    await page.getByTestId("duplicates-confirm").getByTestId("confirm-accept").click();
    const sameFileDialog = page.getByTestId("duplicates-same-file-dialog");
    await expect(sameFileDialog).toBeVisible();
    await expect(sameFileDialog).toContainText("软链、硬链接或目录嵌套");
    await expect(sameFileDialog.getByTestId("duplicates-same-file-paths")).toContainText(
      "/library/synthetic-77001-part.cbz",
    );
    await expect(sameFileDialog.getByTestId("confirm-accept")).toHaveCount(0);
    await expect(page.getByTestId("duplicates-group-77001")).toBeVisible();
    mkdirSync(SHOT_DIR, { recursive: true });
    await page.setViewportSize({ width: 1280, height: 900 });
    await setTheme(page, "dark");
    await page.waitForTimeout(250);
    await page.screenshot({ path: join(SHOT_DIR, "same-gid-same-file-1280.png") });
    await sameFileDialog.getByTestId("duplicates-same-file-close").click();
    await expect(sameFileDialog).toBeHidden();
    await expect(page.getByTestId("duplicates-group-77001")).toBeVisible();

    await page.getByTestId("duplicates-keep-delete-copy-full").click();
    await page.getByTestId("duplicates-confirm").getByTestId("confirm-accept").click();
    const notContained = page.getByTestId("duplicates-not-contained-dialog");
    await expect(notContained).toBeVisible();
    await expect(notContained).toContainText("缺 6 页");
    await notContained.getByTestId("confirm-accept").click();
    await expect
      .poll(() => state.resolveCalls.at(-1)?.confirm_not_contained)
      .toBe(true);

    // Return to Cross-GID for Version 409 group_changed & Review actions + pagination
    await page.goto("/#/duplicates/cross-gid");
    await expect(page.getByTestId("dupxgid-tiers")).toBeVisible();
    await page.getByTestId("dupxgid-tiers").locator('[data-tab-value="version"]').click();

    // 409 group_changed reloads list
    state.dismissShouldConflict = true;
    const loadsBeforeConflict = state.crossGidLoads;
    await page.getByTestId("dedup-dismiss-whole:60001").click();
    await expect.poll(() => state.crossGidLoads).toBeGreaterThan(loadsBeforeConflict);
    await expect(page.getByText("刚刚发生变化")).toBeVisible();

    // Review actions: distinct, same, and server pagination to page 2
    await page.getByTestId("dupxgid-tiers").locator('[data-tab-value="review"]').click();
    await page.getByTestId("dedup-review-distinct-80000-80001").click();
    await expect
      .poll(() => state.decisionCalls.at(-1))
      .toEqual({ verdict: "distinct", gids: [80000, 80001] });

    await page.getByTestId("dedup-review-same-80002-80003").click();
    await expect
      .poll(() => state.decisionCalls.at(-1))
      .toEqual({ verdict: "same", gids: [80002, 80003] });

    await page.getByTestId("dupxgid-pager").locator('[data-pager="next"]').click();
    await expect(page).toHaveURL(/page=2/);
    await expect(page.getByTestId("dupxgid-item-80104")).toBeVisible();

    // Favorite duplicates page in content engine (including delete_failed with cloud_removed/favorite_synced)
    await page.goto("/#/duplicates/favorites");
    await expect(page.getByTestId("dupfav-tiers")).toBeVisible();
    await expect(page.getByTestId("dedup-stale-banner")).toBeVisible();
    state.deleteMode = "fail_cloud_removed_local_changed";
    await page.getByTestId("dedup-delete-50003").click();
    await expect(
      page.getByTestId("dupfav-content-delete-dialog").getByTestId("dedup-delete-remove-fav").locator("input"),
    ).toBeChecked();
    await page.getByTestId("dupfav-content-delete-dialog").getByTestId("confirm-accept").click();
    const favResult = page.getByTestId("dupfav-content-delete-result");
    await expect(favResult).toBeVisible();
    await expect(favResult).toContainText("云端收藏已移除且本地收藏记录已同步");
    await expect(favResult).toContainText("本地文件没有删");
    await favResult.getByTestId("dedup-result-close").click();

    expect(csp).toEqual([]);
    expect(errors.pageErrors).toEqual([]);
    // Ignore expected browser network logs from intentionally mocked 409 conflicts and aborted timeout
    const unexpectedConsole = errors.consoleErrors.filter(
      (msg) => !/ERR_TIMED_OUT|Failed to fetch|status of 409/i.test(msg),
    );
    expect(unexpectedConsole).toEqual([]);
  });

  test("series flow: manual member badge, auto-delete warning, and tombstones revoke", async ({
    page,
  }) => {
    const csp = watchCsp(page);
    const errors = watchErrors(page);
    const state = await installContentMock(page);

    await page.goto("/#/series");
    await expect(page.getByTestId("series-view")).toBeVisible();
    await expectNoGlyphIcons(page, { selector: "[data-testid='series-view']" });

    // Manual member badge shown on manual members
    const manualMembers = page.locator('[data-testid="series-member"][data-source="manual"]');
    await expect(manualMembers).toHaveCount(2);
    await expect(manualMembers.first()).toContainText("手动加入");

    // Verify 3-badge manual card never overlaps top-left selection/status corner at 1280 or 390
    const assertNoBadgeOverlap = async () => {
      const overlaps = await page.evaluate(() => {
        const hits: string[] = [];
        for (const card of document.querySelectorAll('[data-testid="series-member"] .gallery-card')) {
          const dot = card.querySelector(".gallery-card__status");
          if (!dot) continue;
          const dotRect = dot.getBoundingClientRect();
          for (const badge of card.querySelectorAll(".gallery-card__corner--end .badge")) {
            const b = badge.getBoundingClientRect();
            const overlapX = dotRect.left < b.right && dotRect.right > b.left;
            const overlapY = dotRect.top < b.bottom && dotRect.bottom > b.top;
            if (overlapX && overlapY) {
              hits.push(`${badge.textContent?.trim()} overlaps dot`);
            }
          }
        }
        return hits;
      });
      expect(overlaps).toEqual([]);
    };

    // Capture series page screenshots (4 variants) and assert zero badge/dot overlap on each viewport
    await captureFour(page, "series-page", { prepare: assertNoBadgeOverlap });

    // Deleting auto series shows "不会再自动重建" explanation
    await page.locator('[data-series-id="301"]').getByTestId("series-delete").click();
    await expect(page.getByTestId("series-delete-auto-notice")).toBeVisible();
    await expect(page.getByTestId("series-delete-auto-notice")).toContainText("不会再自动重新生成");
    await page.getByTestId("series-delete-confirm").click();
    await expect.poll(() => state.seriesDeleteCalls).toEqual([301]);

    // Open tombstones dialog & revoke
    await page.getByTestId("series-tombstones").click();
    const tombDialog = page.getByTestId("series-tombstones-dialog");
    await expect(tombDialog).toBeVisible();
    await expect(page.getByTestId("series-tombstone-502")).toBeVisible();
    await expect(page.getByTestId("series-tombstone-501")).toBeVisible();

    await page.getByTestId("series-tombstone-revoke-501").click();
    await expect.poll(() => state.tombstoneRevokeCalls).toEqual([501]);
    await expect(page.getByTestId("series-tombstone-501")).toHaveCount(0);

    expect(csp).toEqual([]);
    const unexpectedConsole = errors.consoleErrors.filter(
      (msg) => !/status of 409/i.test(msg),
    );
    expect(unexpectedConsole).toEqual([]);
    expect(errors.pageErrors).toEqual([]);
  });

  test("settings page: engine status, backfill progress, plain-language blockers, and verify", async ({
    page,
  }) => {
    const csp = watchCsp(page);
    const errors = watchErrors(page);
    const state = await installContentMock(page);

    await page.goto("/#/settings/library");
    await expect(page.getByTestId("dedup-engine-panel")).toBeVisible();
    await expectNoGlyphIcons(page, { selector: "[data-testid='dedup-engine-panel']" });

    await expect(page.getByTestId("dedup-engine-progress")).toContainText("已完成 960 / 1200 本");
    await expect(page.getByTestId("dedup-blocker-fingerprints_missing")).toContainText("页面比对数据");
    await expect(page.getByTestId("dedup-blocker-verify_missing")).toContainText("切换前核对");
    await expect(page.getByTestId("dedup-engine-skipped-authors")).toContainText(
      "可能漏掉一部分重复",
    );
    await expect(page.getByTestId("dedup-engine-skipped-authors")).toContainText(
      "synthetic_anthology_group",
    );

    // Capture settings library group screenshots showing BOTH the engine switch & readiness panel (4 variants)
    await captureFour(page, "settings-dedup", {
      prepare: async (width) => {
        if (width >= 1280) {
          await page.evaluate(() => window.scrollTo(0, 0));
        } else {
          await page.evaluate(() => {
            const el = document.querySelector('[data-setting-key="dedup_worker_enabled"]');
            if (el) {
              const top = el.getBoundingClientRect().top + window.scrollY - 64;
              window.scrollTo(0, Math.max(0, top));
            }
          });
        }
      },
      fullPageDesktop: true,
    });

    // Trying to switch to content engine when not ready shows plain-language error
    await page
      .locator('[data-setting-key="dedup_engine"] select')
      .selectOption("content");
    await page.getByTestId("settings-save").click();
    await expect(page.getByTestId("settings-error")).toContainText("不能切换到按页面内容查重");
    await expect(page.getByTestId("settings-error")).toContainText("页面比对数据");

    // Run pre-switch verification
    await page.getByTestId("dedup-engine-verify").click();
    await expect.poll(() => state.verifyCalls).toBe(1);
    await expect(page.getByTestId("dedup-verify-status")).toContainText("核对通过");

    // Worker crash one-sentence notice + clean screenshot
    await page.getByRole("button", { name: "放弃改动" }).click();
    state.workerCrashed = true;
    await page.getByTestId("dedup-engine-refresh").click();
    await expect(page.getByTestId("dedup-engine-worker")).toContainText("异常退出");
    await expect(page.getByTestId("dedup-worker-crash")).toBeVisible();
    await expect(page.getByTestId("dedup-worker-crash")).toContainText("2 次");
    await expect(page.getByTestId("dedup-worker-crash")).toContainText("exit code 1");
    await page.setViewportSize({ width: 1280, height: 900 });
    await setTheme(page, "dark");
    await dismissToasts(page);
    await page.getByTestId("dedup-engine-panel").scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    await page.screenshot({ path: join(SHOT_DIR, "settings-worker-crash-1280.png") });

    state.workerCrashed = false;
    state.engineFallback = true;
    await page.getByTestId("dedup-engine-refresh").click();
    await expect(page.getByTestId("dedup-engine-fallback")).toBeVisible();
    await expect(page.getByTestId("dedup-engine-fallback")).toContainText("还没有算过页面重复关系");
    await expect(page.getByTestId("dedup-engine-fallback")).toContainText("重启后端");
    await page.getByTestId("dedup-engine-panel").scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    await page.screenshot({ path: join(SHOT_DIR, "settings-engine-fallback-1280.png") });

    expect(csp).toEqual([]);
    const unexpectedConsole = errors.consoleErrors.filter(
      (msg) => !/status of 409/i.test(msg),
    );
    expect(unexpectedConsole).toEqual([]);
    expect(errors.pageErrors).toEqual([]);
  });

  test("review I3 fixes: content unfav-only, delete-lock timeout reload, and empty-page fallback", async ({
    page,
  }) => {
    const csp = watchCsp(page);
    const errors = watchErrors(page);
    const state = await installContentMock(page, { reviewCount: 52 });
    state.stale = false;

    await page.goto("/#/duplicates/favorites?tier=review");
    await expect(page.getByTestId("dedup-unfav-80000")).toBeVisible();
    await page.setViewportSize({ width: 1280, height: 900 });
    await setTheme(page, "dark");
    await dismissToasts(page);
    await page.getByTestId("dedup-unfav-80000").click();
    const favUnfavDialog = page.getByTestId("dupfav-content-unfav-dialog");
    await expect(favUnfavDialog).toBeVisible();
    await expect(favUnfavDialog).toContainText("本地文件会保留，不会被删除");
    mkdirSync(SHOT_DIR, { recursive: true });
    await page.waitForTimeout(200);
    await page.screenshot({ path: join(SHOT_DIR, "content-unfav-only-1280.png") });
    const favLoadsBefore = state.favoriteLoads;
    await favUnfavDialog.getByTestId("confirm-accept").click();
    await expect.poll(() => state.removeFavCalls.length).toBe(1);
    expect(state.removeFavCalls[0]).toEqual({ gids: [80000], delete_local: false });
    await expect.poll(() => state.favoriteLoads).toBeGreaterThan(favLoadsBefore);

    await page.goto("/#/duplicates/cross-gid");
    await expect(page.getByTestId("dedup-unfav-50001")).toBeVisible();
    await expect(page.getByTestId("dedup-unfav-50003")).toHaveCount(0);
    const xgidLoadsBefore = state.crossGidLoads;
    await page.getByTestId("dedup-unfav-50001").click();
    const xgidUnfavDialog = page.getByTestId("dupxgid-content-unfav-dialog");
    await expect(xgidUnfavDialog).toContainText("本地文件会保留，不会被删除");
    await xgidUnfavDialog.getByTestId("confirm-accept").click();
    await expect.poll(() => state.removeFavCalls.length).toBe(2);
    expect(state.removeFavCalls[1]).toEqual({ gids: [50001], delete_local: false });
    await expect.poll(() => state.crossGidLoads).toBeGreaterThan(xgidLoadsBefore);

    await page.goto("/#/duplicates");
    await expect(page.getByTestId("duplicates-group-77001")).toBeVisible();
    state.sameGidTimeoutOnce = true;
    const sameGidLoadsBefore = state.sameGidLoads;
    await page.getByTestId("duplicates-keep-delete-copy-full").click();
    await page.getByTestId("duplicates-confirm").getByTestId("confirm-accept").click();
    await expect.poll(() => state.sameGidLoads).toBeGreaterThan(sameGidLoadsBefore);
    await expect(page.getByText("结果还不确定，已刷新列表")).toBeVisible();
    expect(state.resolveCalls).toHaveLength(1);

    await page.goto("/#/duplicates/cross-gid?tier=review&page=2");
    await expect(page.getByTestId("dedup-review-distinct-80102-80103")).toBeVisible();
    await page.getByTestId("dedup-review-distinct-80102-80103").click();
    await expect(page).not.toHaveURL(/page=2/);
    await expect(page.getByTestId("dupxgid-item-80002")).toBeVisible();

    expect(csp).toEqual([]);
    const unexpectedConsole = errors.consoleErrors.filter(
      (msg) => !/ERR_TIMED_OUT|Failed to fetch|status of 409/i.test(msg),
    );
    expect(unexpectedConsole).toEqual([]);
    expect(errors.pageErrors).toEqual([]);
  });
});
