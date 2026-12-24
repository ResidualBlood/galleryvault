import { DELETE_LOCK_TIMEOUT_MS, ep, request } from "./client";
import { isDeleteBusyError, isDeleteUncertainError } from "./errors";

/* ----------------------------------------------------- library duplicate scan */

export const libraryScanEp = ep("POST", "/api/scan");
export const libraryScanStatusEp = ep("GET", "/api/scan");
export const libraryDuplicatesEp = ep("GET", "/api/scan/duplicates");
export const resolveDuplicateEp = ep("POST", "/api/scan/duplicates/{gid}/resolve");
export const duplicateStatusEp = ep("POST", "/api/scan/duplicates/{gid}/{status}");
export const duplicateThumbEp = ep("GET", "/api/scan/duplicates/thumb/{key}");

/* --------------------------------------------------- content-engine endpoints */

export const dedupEngineEp = ep("GET", "/api/library/duplicates/engine");
export const dedupVerifyEp = ep("POST", "/api/library/duplicates/verify");
export const dedupDecisionsEp = ep("POST", "/api/library/duplicates/decisions");
export const dedupDecisionsRevokeEp = ep("POST", "/api/library/duplicates/decisions/revoke");
export const dedupDeleteEp = ep("POST", "/api/library/duplicates/delete");

/* --------------------------------------------------------- cross-gid groups */

export const crossGidDuplicatesEp = ep("GET", "/api/library/duplicates/cross-gid");
export const refreshCrossGidDuplicatesEp = ep(
  "POST",
  "/api/library/duplicates/cross-gid/refresh",
);
export const dismissCrossGidDuplicateEp = ep(
  "POST",
  "/api/library/duplicates/cross-gid/{id}/dismiss",
);
export const restoreCrossGidDuplicateEp = ep(
  "POST",
  "/api/library/duplicates/cross-gid/{id}/restore",
);

/* ------------------------------------------------------ favorite duplicates */

export const favoriteDuplicatesStatusEp = ep(
  "GET",
  "/api/favorites/duplicates/status",
);
export const scanFavoriteDuplicatesEp = ep(
  "POST",
  "/api/favorites/duplicates/scan",
);
export const ignoreFavoriteDuplicateEp = ep(
  "POST",
  "/api/favorites/duplicates/ignore",
);
export const unignoreFavoriteDuplicateEp = ep(
  "DELETE",
  "/api/favorites/duplicates/ignore",
);
export const ignoredFavoriteDuplicatesEp = ep(
  "GET",
  "/api/favorites/duplicates/ignored",
);

/* ---------------------------------------------------------- favorite removal */

export const removeFavoritesEp = ep("POST", "/api/favorites/remove");

/* ------------------------------------------------------- contract constants */

export const DEDUP_DELETE_BATCH_BYTES = 2 * 1024 * 1024 * 1024;
export const DEDUP_DELETE_TIMEOUT_MS = DELETE_LOCK_TIMEOUT_MS;
/** Spec §8.5: at most 20 items per delete request. */
export const DEDUP_DELETE_MAX_ITEMS = 20;
/** Spec §8.8: server-side page size for content-engine duplicate lists. */
export const DEDUP_CONTENT_PAGE_SIZE = 50;

export type DedupEngine = "title" | "content";
export type DedupTier = "deletable" | "version" | "review";
export type DedupItemRole = "keeper" | "redundant" | "whole" | "part" | "member";
export type DedupScope = "library" | "favorites";

export interface DedupCounts {
  deletable: number;
  version: number;
  review: number;
}

export interface DedupLink {
  gid_a: number;
  gid_b: number;
  tier: DedupTier;
  kind: string;
  redundant_gid?: number | null;
  inside_gid?: number | null;
  shared?: number;
  a_in_b?: number;
  b_in_a?: number;
  looks_matched?: number;
  coverage?: number | null;
  decision?: "same" | null;
}

export interface DedupEngineProgress {
  galleries: number;
  fingerprints: number;
  fingerprints_stale: number;
  links_stale: number;
  errors: number;
  errors_retrying: number;
  look_complete: number;
  running: boolean;
}

export interface DedupSkippedAuthor {
  author: string;
  galleries: number;
}

export interface DedupEngineNomination {
  author_block_limit: number;
  skipped_galleries: number;
  skipped_authors: DedupSkippedAuthor[];
}

export interface DedupVerifyStatus {
  status: "none" | "running" | "passed" | "failed" | string;
  completed_at: string | null;
  deletable_checked: number;
  deletable_failed: number;
  dismissed_groups: number;
  dismissed_pairs_missing: number;
  links: DedupCounts;
  by_kind: Record<string, number>;
}

export interface DedupWorkerStatus {
  alive: boolean;
  failures: number;
  last_error: string | null;
  retry_at: string | null;
}

export interface DedupEngineStatus {
  engine: DedupEngine;
  saved_engine: DedupEngine;
  fallback_reasons: string[];
  worker_enabled: boolean;
  ready: boolean;
  blockers: string[];
  progress: DedupEngineProgress;
  nomination: DedupEngineNomination;
  verify: DedupVerifyStatus;
  imported: boolean;
  worker: DedupWorkerStatus;
}

export interface DuplicateTag {
  namespace: string | null;
  name: string;
  display?: string | null;
}

export interface LibraryDuplicateSuggestion {
  keep_path: string | null;
  redundant_paths: string[];
  reason: "identical" | "contained" | "differs" | "no_checksums" | string;
}

export interface LibraryDuplicateCopy {
  path: string;
  key: string;
  gallery_id: number | null;
  storage_type?: string | null;
  title?: string | null;
  title_jpn?: string | null;
  display_title?: string | null;
  page_count?: number | null;
  file_size?: number | null;
  posted_at?: string | null;
  is_current?: boolean;
  is_starred?: boolean;
  rating?: number;
  has_custom_tags?: boolean;
  tags?: DuplicateTag[];
}

export interface LibraryDuplicateGroup {
  gid: number;
  status: "open" | "dismissed" | string;
  policy?: string | null;
  winner_path?: string | null;
  copies: LibraryDuplicateCopy[];
  suggestion?: LibraryDuplicateSuggestion | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface LibraryDuplicatesResponse {
  groups: LibraryDuplicateGroup[];
  count: number;
}

export interface ResolveDuplicateResult extends LibraryDuplicatesResponse {
  failed_paths?: string[];
}

export interface FavoriteDuplicateItem {
  gid: number;
  title?: string | null;
  title_jpn?: string | null;
  display_title?: string | null;
  url?: string | null;
  token?: string | null;
  favcat?: number | null;
  gallery_id?: number | null;
  category?: string | null;
  pages?: number | null;
  page_count?: number | null;
  file_size?: number | null;
  storage_type?: string | null;
  posted_at?: string | null;
  cover_url?: string | null;
  cover_data?: string | null;
  favorited?: boolean;
  role?: DedupItemRole | null;
  tags?: DuplicateTag[];
}

export interface FavoriteDuplicateGroup {
  id?: number | null;
  key: string;
  status?: "open" | "dismissed" | string;
  tier?: DedupTier | null;
  kind?: string | null;
  artist?: string | null;
  keeper_gid?: number | null;
  redundant_gids?: number[];
  whole_gid?: number | null;
  part_gids?: number[];
  links?: DedupLink[];
  items: FavoriteDuplicateItem[];
}

export interface FavoriteDuplicatesStatus {
  running: boolean;
  stage?: string | null;
  done: number;
  total: number;
  last_error?: string | null;
  groups: FavoriteDuplicateGroup[];
  group_count?: number;
  item_count?: number;
  ignored?: IgnoredFavoriteDuplicate[];
  engine?: DedupEngine;
  total_groups?: number;
  page?: number;
  page_size?: number | null;
  counts?: DedupCounts | null;
  stale?: boolean;
}

export interface IgnoredFavoriteDuplicate {
  key: string;
  title?: string | null;
  gids?: number[];
  items: FavoriteDuplicateItem[];
}

export interface CrossGidItem {
  gid: number;
  gallery_id?: number | null;
  title?: string | null;
  title_jpn?: string | null;
  display_title?: string | null;
  url?: string | null;
  token?: string | null;
  favorited?: boolean;
  category?: string | null;
  favcat?: number | null;
  pages?: number | null;
  page_count?: number | null;
  file_size?: number | null;
  storage_type?: string | null;
  cover_url?: string | null;
  cover_data?: string | null;
  role?: DedupItemRole | null;
  tags?: DuplicateTag[];
}

export interface CrossGidGroup {
  /** `duplicate_groups.id`; null in content engine, integer in title engine. */
  id?: number | null;
  key: string;
  artist?: string | null;
  status?: "open" | "dismissed" | string;
  tier?: DedupTier | null;
  kind?: string | null;
  keeper_gid?: number | null;
  redundant_gids?: number[];
  whole_gid?: number | null;
  part_gids?: number[];
  links?: DedupLink[];
  items: CrossGidItem[];
}

export interface CrossGidResponse {
  ready: boolean;
  count: number;
  groups: CrossGidGroup[];
  engine?: DedupEngine;
  total_groups?: number;
  page?: number;
  page_size?: number | null;
  counts?: DedupCounts | null;
  stale?: boolean;
}

export interface DedupListQuery {
  tier?: DedupTier;
  q?: string;
  page?: number;
  page_size?: number;
}

export interface RemoveFavoritesResult {
  gids?: number[];
  cloud_ok: boolean;
  cloud_failed?: number[];
  successful_gids?: number[];
  deleted_local_galleries?: number;
  failed_deletions?: string[];
}

export type DedupDecisionRequest =
  | { verdict: "distinct" | "same"; gids: number[] }
  | { verdict: "distinct"; group_key: string; scope: DedupScope; member_count: number };

export interface DedupDecisionResponse {
  verdict: "distinct" | "same" | string;
  pairs: number;
  written: number;
}

export type DedupRevokeRequest =
  | { gids: number[] }
  | { group_key: string; scope: DedupScope; member_count: number };

export interface DedupRevokeResponse {
  pairs: number;
  removed: number;
}

export interface DedupDeletePair {
  gid: number;
  keeper_gid: number;
}

export interface DedupDeleteTarget extends DedupDeletePair {
  title: string;
  keeper_title: string;
  keeper_file_size?: number | null;
  file_size?: number | null;
  page_count?: number | null;
  keeper_page_count?: number | null;
  reason_kind?: string | null;
  favorited?: boolean;
}

export interface DedupDeleteItemResult {
  gid: number;
  keeper_gid: number;
  status: "deleted" | "rejected" | "failed" | string;
  reason: string | null;
  detail?: {
    missing_pages?: number;
    /** `string[]` for `extra_files`; `"kept" | "partial" | "gone"` for `delete_failed` / `lock_lost`. */
    files?: string[] | "kept" | "partial" | "gone";
    remaining?: string[];
    remaining_count?: number;
    failed_paths?: string[];
    cloud_removed?: boolean;
    favorite_synced?: boolean;
    [key: string]: unknown;
  } | null;
}

export interface DedupDeleteBatchResponse {
  results: DedupDeleteItemResult[];
  deleted: number;
  rejected: number;
  failed: number;
}

export interface DedupDeleteRunSummary {
  results: DedupDeleteItemResult[];
  targets: DedupDeleteTarget[];
  deleted: number;
  rejected: number;
  failed: number;
  removeFavorite: boolean;
  batchesSent: number;
  batchesTotal: number;
  skippedCount: number;
  timedOut: boolean;
  deleteBusy: boolean;
  errorMessage: string;
}

function isAbortSignal(value: unknown): value is AbortSignal {
  return (
    typeof value === "object" &&
    value !== null &&
    "aborted" in value &&
    typeof (value as AbortSignal).addEventListener === "function"
  );
}

function appendDedupQuery(params: URLSearchParams, query?: DedupListQuery): void {
  if (!query) return;
  if (query.tier) params.set("tier", query.tier);
  if (query.q && query.q.trim()) params.set("q", query.q.trim());
  if (query.page != null && query.page > 0) params.set("page", String(query.page));
  if (query.page_size != null && query.page_size > 0) {
    params.set("page_size", String(query.page_size));
  }
}

export function fetchDedupEngine(signal?: AbortSignal): Promise<DedupEngineStatus> {
  return request<DedupEngineStatus>(dedupEngineEp, { signal });
}

export function startDedupVerify(signal?: AbortSignal): Promise<{ started: boolean }> {
  return request<{ started: boolean }>(dedupVerifyEp, { body: {}, signal });
}

export function fetchLibraryDuplicates(
  signal?: AbortSignal,
): Promise<LibraryDuplicatesResponse> {
  return request<LibraryDuplicatesResponse>(libraryDuplicatesEp, { signal });
}

export function startLibraryScan(signal?: AbortSignal): Promise<{ status?: string }> {
  return request<{ status?: string }>(libraryScanEp, { signal });
}

export function fetchLibraryScanStatus(
  signal?: AbortSignal,
): Promise<{ running?: boolean }> {
  return request<{ running?: boolean }>(libraryScanStatusEp, { signal });
}

export function resolveLibraryDuplicate(
  gid: number,
  path: string,
  deleteOthers: boolean,
  optionsOrSignal?: AbortSignal | { confirmNotContained?: boolean; signal?: AbortSignal },
): Promise<ResolveDuplicateResult> {
  const signal = isAbortSignal(optionsOrSignal) ? optionsOrSignal : optionsOrSignal?.signal;
  const confirmNotContained = isAbortSignal(optionsOrSignal)
    ? false
    : Boolean(optionsOrSignal?.confirmNotContained);
  const body: Record<string, unknown> = { path, delete_others: deleteOthers };
  if (confirmNotContained) body.confirm_not_contained = true;
  return request<ResolveDuplicateResult>(
    {
      method: resolveDuplicateEp.method,
      path: resolveDuplicateEp.path.replace("{gid}", String(gid)),
    },
    { body, timeoutMs: DELETE_LOCK_TIMEOUT_MS, signal },
  );
}

export function setLibraryDuplicateStatus(
  gid: number,
  status: "open" | "dismissed",
  signal?: AbortSignal,
): Promise<{ status?: string }> {
  return request<{ status?: string }>(
    {
      method: duplicateStatusEp.method,
      path: duplicateStatusEp.path
        .replace("{gid}", String(gid))
        .replace("{status}", status),
    },
    { signal },
  );
}

export function duplicateThumbPath(key: string): string {
  return duplicateThumbEp.path.replace("{key}", encodeURIComponent(key));
}

export function fetchCrossGidDuplicates(
  status: "open" | "dismissed" = "open",
  queryOrSignal?: DedupListQuery | AbortSignal,
  signalArg?: AbortSignal,
): Promise<CrossGidResponse> {
  const query = isAbortSignal(queryOrSignal) ? undefined : queryOrSignal;
  const signal = isAbortSignal(queryOrSignal) ? queryOrSignal : signalArg;
  const params = new URLSearchParams();
  if (status !== "open") params.set("status", status);
  appendDedupQuery(params, query);
  const qs = params.toString();
  return request<CrossGidResponse>(
    {
      method: crossGidDuplicatesEp.method,
      path: qs ? `${crossGidDuplicatesEp.path}?${qs}` : crossGidDuplicatesEp.path,
    },
    { signal },
  );
}

export function refreshCrossGidDuplicates(
  signal?: AbortSignal,
): Promise<CrossGidResponse> {
  return request<CrossGidResponse>(refreshCrossGidDuplicatesEp, { signal });
}

export function dismissCrossGidDuplicate(
  id: number,
  signal?: AbortSignal,
): Promise<{ status?: string }> {
  return request<{ status?: string }>(
    {
      method: dismissCrossGidDuplicateEp.method,
      path: dismissCrossGidDuplicateEp.path.replace("{id}", String(id)),
    },
    { signal },
  );
}

export function restoreCrossGidDuplicate(
  id: number,
  signal?: AbortSignal,
): Promise<{ status?: string }> {
  return request<{ status?: string }>(
    {
      method: restoreCrossGidDuplicateEp.method,
      path: restoreCrossGidDuplicateEp.path.replace("{id}", String(id)),
    },
    { signal },
  );
}

export function submitDedupDecision(
  body: DedupDecisionRequest,
  signal?: AbortSignal,
): Promise<DedupDecisionResponse> {
  return request<DedupDecisionResponse>(dedupDecisionsEp, { body, signal });
}

export function revokeDedupDecision(
  body: DedupRevokeRequest,
  signal?: AbortSignal,
): Promise<DedupRevokeResponse> {
  return request<DedupRevokeResponse>(dedupDecisionsRevokeEp, { body, signal });
}

export function deleteDuplicateBatch(
  items: DedupDeletePair[],
  removeFavorite: boolean,
  options: { timeoutMs?: number; signal?: AbortSignal } = {},
): Promise<DedupDeleteBatchResponse> {
  return request<DedupDeleteBatchResponse>(dedupDeleteEp, {
    body: { items, remove_favorite: removeFavorite },
    timeoutMs: options.timeoutMs ?? DEDUP_DELETE_TIMEOUT_MS,
    signal: options.signal,
  });
}

/**
 * Partition redundant-gallery deletions into sequential batches per Spec §8.5:
 *   - at most `maxItems` (20) items per batch;
 *   - sum of distinct keeper `file_size` per batch <= `maxBytes` (2 GiB);
 *   - a single keeper whose `file_size > maxBytes` occupies its own batch(es)
 *     (never mixed with another keeper).
 */
export function planDedupDeleteBatches(
  targets: readonly DedupDeleteTarget[],
  options: { maxBytes?: number; maxItems?: number } = {},
): DedupDeleteTarget[][] {
  const maxBytes = options.maxBytes ?? DEDUP_DELETE_BATCH_BYTES;
  const maxItems = options.maxItems ?? DEDUP_DELETE_MAX_ITEMS;

  const batches: DedupDeleteTarget[][] = [];
  let current: DedupDeleteTarget[] = [];
  let keepers = new Map<number, number>();
  let currentBytes = 0;

  const flush = () => {
    if (!current.length) return;
    batches.push(current);
    current = [];
    keepers = new Map<number, number>();
    currentBytes = 0;
  };

  for (const target of targets) {
    const keeperBytes = Math.max(0, Number(target.keeper_file_size) || 0);
    const oversizedKeeper = keeperBytes > maxBytes;
    const alreadyInBatch = keepers.has(target.keeper_gid);

    if (oversizedKeeper) {
      // Oversized keeper gets its own batch(es), never mixed with another keeper.
      const onlySameKeeper = keepers.size === 1 && alreadyInBatch;
      if (!onlySameKeeper || current.length >= maxItems) {
        flush();
      }
      current.push(target);
      keepers.set(target.keeper_gid, keeperBytes);
      currentBytes = keeperBytes;
      if (current.length >= maxItems) flush();
      continue;
    }

    const currentHasOversized = currentBytes > maxBytes;
    const nextBytes = alreadyInBatch ? currentBytes : currentBytes + keeperBytes;
    if (
      current.length > 0 &&
      (currentHasOversized || current.length >= maxItems || nextBytes > maxBytes)
    ) {
      flush();
    }

    current.push(target);
    if (!keepers.has(target.keeper_gid)) {
      keepers.set(target.keeper_gid, keeperBytes);
      currentBytes += keeperBytes;
    }
  }

  flush();
  return batches;
}

/**
 * Execute duplicate deletions sequentially in keeper-byte-bounded batches.
 *
 * Per Spec §8.5: timeout / network disconnect is NOT treated as failure because
 * the server may still be verifying or deleting; the caller must reload the
 * list instead of asking the user to click delete again.
 */
export async function executeDedupDeletes(
  targets: readonly DedupDeleteTarget[],
  options: {
    removeFavorite: boolean;
    maxBytes?: number;
    maxItems?: number;
    timeoutMs?: number;
    signal?: AbortSignal;
    sendBatch?: (
      items: DedupDeletePair[],
      removeFavorite: boolean,
      requestOptions: { timeoutMs?: number; signal?: AbortSignal },
    ) => Promise<DedupDeleteBatchResponse>;
  },
): Promise<DedupDeleteRunSummary> {
  const batches = planDedupDeleteBatches(targets, {
    maxBytes: options.maxBytes,
    maxItems: options.maxItems,
  });
  const send = options.sendBatch ?? deleteDuplicateBatch;

  const summary: DedupDeleteRunSummary = {
    results: [],
    targets: [...targets],
    deleted: 0,
    rejected: 0,
    failed: 0,
    removeFavorite: options.removeFavorite,
    batchesSent: 0,
    batchesTotal: batches.length,
    skippedCount: 0,
    timedOut: false,
    deleteBusy: false,
    errorMessage: "",
  };

  for (const batch of batches) {
    summary.batchesSent += 1;
    try {
      const response = await send(
        batch.map((item) => ({ gid: item.gid, keeper_gid: item.keeper_gid })),
        options.removeFavorite,
        {
          timeoutMs: options.timeoutMs ?? DEDUP_DELETE_TIMEOUT_MS,
          signal: options.signal,
        },
      );
      summary.results.push(...(response.results ?? []));
      summary.deleted += response.deleted ?? 0;
      summary.rejected += response.rejected ?? 0;
      summary.failed += response.failed ?? 0;
    } catch (cause) {
      if (isDeleteUncertainError(cause)) {
        summary.timedOut = true;
        break;
      }
      if (isDeleteBusyError(cause)) {
        summary.deleteBusy = true;
        break;
      }
      summary.errorMessage = cause instanceof Error ? cause.message : String(cause);
      break;
    }
  }

  summary.skippedCount = Math.max(0, targets.length - summary.results.length);
  return summary;
}

export function fetchFavoriteDuplicatesStatus(
  queryOrSignal?: DedupListQuery | AbortSignal,
  signalArg?: AbortSignal,
): Promise<FavoriteDuplicatesStatus> {
  const query = isAbortSignal(queryOrSignal) ? undefined : queryOrSignal;
  const signal = isAbortSignal(queryOrSignal) ? queryOrSignal : signalArg;
  const params = new URLSearchParams();
  appendDedupQuery(params, query);
  const qs = params.toString();
  return request<FavoriteDuplicatesStatus>(
    {
      method: favoriteDuplicatesStatusEp.method,
      path: qs ? `${favoriteDuplicatesStatusEp.path}?${qs}` : favoriteDuplicatesStatusEp.path,
    },
    { signal },
  );
}

export function scanFavoriteDuplicates(
  signal?: AbortSignal,
): Promise<{ started?: boolean }> {
  return request<{ started?: boolean }>(scanFavoriteDuplicatesEp, { signal });
}

export function ignoreFavoriteDuplicate(
  body: { key: string; title?: string; gids?: number[] },
  signal?: AbortSignal,
): Promise<unknown> {
  return request(ignoreFavoriteDuplicateEp, { body, signal });
}

export function unignoreFavoriteDuplicate(
  key: string,
  signal?: AbortSignal,
): Promise<unknown> {
  return request(
    {
      method: unignoreFavoriteDuplicateEp.method,
      path: `${unignoreFavoriteDuplicateEp.path}?key=${encodeURIComponent(key)}`,
    },
    { signal },
  );
}

export function fetchIgnoredFavoriteDuplicates(
  signal?: AbortSignal,
): Promise<IgnoredFavoriteDuplicate[]> {
  return request<IgnoredFavoriteDuplicate[]>(ignoredFavoriteDuplicatesEp, { signal });
}

export function removeFavorites(
  gids: number[],
  deleteLocal: boolean,
  signal?: AbortSignal,
): Promise<RemoveFavoritesResult> {
  return request<RemoveFavoritesResult>(removeFavoritesEp, {
    body: { gids, delete_local: deleteLocal },
    timeoutMs: DELETE_LOCK_TIMEOUT_MS,
    signal,
  });
}
