import type {
  CrossGidGroup,
  CrossGidItem,
  DedupDeleteItemResult,
  DedupDeleteTarget,
  DedupLink,
  FavoriteDuplicateGroup,
  FavoriteDuplicateItem,
  RemoveFavoritesResult,
} from "@/api/duplicates";

export type ContentDupItem = CrossGidItem | FavoriteDuplicateItem;
export type ContentDupGroup = CrossGidGroup | FavoriteDuplicateGroup;

export const STORAGE_KEYS = [
  "folder",
  "ehviewer_dir",
  "jhentai_dir",
  "cbz",
  "cbr",
  "pdf",
  "7z",
] as const;

const KNOWN_REASONS = new Set([
  "identical",
  "contained",
  "covered",
  "near",
  "near_part",
  "visual_dense",
  "part_look",
  "parts",
  "chain",
  "visual",
  "visual_part",
  "manual",
  "size_match",
  "partial",
  "partial_look",
  "title",
]);

export function itemTitle(item: ContentDupItem): string {
  return item.display_title || item.title || `gid ${item.gid}`;
}

export function isLocalItem(item: ContentDupItem): boolean {
  return item.gallery_id != null;
}

export function itemPages(item: ContentDupItem): number | null {
  return item.page_count ?? item.pages ?? null;
}

export function resolveEmptyPageFallback(params: {
  page: number;
  pageSize: number;
  groupCount: number;
  totalGroups: number | null | undefined;
}): number | null {
  const { page, pageSize, groupCount, totalGroups } = params;
  if (groupCount > 0) return null;
  if (totalGroups == null || totalGroups <= 0) return null;
  const lastPage = Math.max(1, Math.ceil(totalGroups / Math.max(1, pageSize)));
  if (lastPage >= page) return null;
  return lastPage;
}

export function describeContentUnfavOutcome(
  result: RemoveFavoritesResult,
  requestedCount: number,
  t: (key: string, params?: Record<string, unknown>) => string,
): { kind: "success" | "error"; message: string } {
  const removed = Array.isArray(result.successful_gids)
    ? result.successful_gids.length
    : result.cloud_ok
      ? requestedCount
      : 0;
  const failed = Array.isArray(result.cloud_failed)
    ? result.cloud_failed.length
    : Math.max(0, requestedCount - removed);
  if (removed <= 0) {
    return {
      kind: "error",
      message: t("maintenance.duplicates.content.unfavDialog.failed"),
    };
  }
  if (!result.cloud_ok || failed > 0 || removed < requestedCount) {
    return {
      kind: "error",
      message: t("maintenance.duplicates.content.unfavDialog.partialFailed", {
        ok: removed,
        failed: Math.max(1, failed || requestedCount - removed),
      }),
    };
  }
  return {
    kind: "success",
    message: t("maintenance.duplicates.content.unfavDialog.doneOk", { n: removed }),
  };
}

export function isKeeperItem(group: ContentDupGroup, item: ContentDupItem): boolean {
  if (item.role === "keeper") return true;
  return group.keeper_gid != null && item.gid === group.keeper_gid;
}

export function isRedundantItem(group: ContentDupGroup, item: ContentDupItem): boolean {
  if (item.role === "redundant") return true;
  if (group.redundant_gids?.includes(item.gid)) return true;
  return group.tier === "deletable" && group.keeper_gid != null && item.gid !== group.keeper_gid;
}

export function isPartsGroup(group: ContentDupGroup): boolean {
  return group.kind === "parts" || group.whole_gid != null;
}

export function wholeItemOf(group: ContentDupGroup): ContentDupItem | null {
  if (!isPartsGroup(group)) return null;
  return (
    group.items.find((item) => item.role === "whole" || item.gid === group.whole_gid) ??
    group.items[0] ??
    null
  );
}

export function partItemsOf(group: ContentDupGroup): ContentDupItem[] {
  const whole = wholeItemOf(group);
  if (!whole) return [];
  return group.items.filter((item) => item.gid !== whole.gid);
}

export function keeperItemOf(group: ContentDupGroup): ContentDupItem | null {
  return (
    group.items.find((item) => isKeeperItem(group, item)) ??
    group.items[0] ??
    null
  );
}

export function findLinkBetween(
  group: ContentDupGroup,
  gid1: number,
  gid2: number,
): DedupLink | null {
  const links = group.links ?? [];
  const lo = Math.min(gid1, gid2);
  const hi = Math.max(gid1, gid2);
  return links.find((link) => link.gid_a === lo && link.gid_b === hi) ?? null;
}

export function splitKinds(kind: string | null | undefined): string[] {
  if (!kind) return [];
  return kind
    .split("+")
    .map((part) => part.trim())
    .filter(Boolean);
}

export function kindLabels(
  kind: string | null | undefined,
  t: (key: string) => string,
): string[] {
  const parts = splitKinds(kind);
  const out: string[] = [];
  for (const part of parts) {
    if (KNOWN_REASONS.has(part)) {
      const label = t(`maintenance.duplicates.content.reason.${part}`);
      if (!out.includes(label)) out.push(label);
    }
  }
  return out;
}

export function deletableReasonLabel(
  group: ContentDupGroup,
  item: ContentDupItem,
  t: (key: string) => string,
): string {
  const keeper = keeperItemOf(group);
  const link = keeper ? findLinkBetween(group, keeper.gid, item.gid) : null;
  if (link?.kind === "identical") {
    return t("maintenance.duplicates.content.reason.identical");
  }
  if (link?.kind === "contained") {
    return t("maintenance.duplicates.content.reason.contained");
  }
  return t("maintenance.duplicates.content.reason.covered");
}

function ratioPercent(link: DedupLink): number | null {
  const values = [link.a_in_b, link.b_in_a].filter(
    (value): value is number => typeof value === "number" && Number.isFinite(value) && value > 0,
  );
  if (!values.length) return null;
  return Math.round(Math.max(...values) * 100);
}

/**
 * Human-readable evidence summary for a single link.
 *
 * Spec §8.1 & §8.8: for `kind='size_match'`, `shared` counts adjacent size
 * pairs rather than pages, so NEVER render it as "shared pages"; only show
 * "page sizes match" and the match ratio.
 */
export function linkEvidenceLabel(
  link: DedupLink | null | undefined,
  t: (key: string, params?: Record<string, unknown>) => string,
): string {
  if (!link) return "";
  if (link.kind === "size_match") {
    const pct = ratioPercent(link);
    return pct !== null
      ? t("maintenance.duplicates.content.evidence.sizeMatchRatio", { pct })
      : t("maintenance.duplicates.content.reason.size_match");
  }
  if (link.kind === "partial") {
    const pct = ratioPercent(link);
    if (link.shared && pct !== null) {
      return t("maintenance.duplicates.content.evidence.sharedPagesRatio", {
        n: link.shared,
        pct,
      });
    }
    if (link.shared) {
      return t("maintenance.duplicates.content.evidence.sharedPages", { n: link.shared });
    }
    return t("maintenance.duplicates.content.reason.partial");
  }
  if (link.kind === "partial_look" || link.kind === "part_look" || link.kind === "visual_dense") {
    if (typeof link.coverage === "number" && Number.isFinite(link.coverage) && link.coverage > 0) {
      return t("maintenance.duplicates.content.evidence.coverage", {
        pct: Math.round(link.coverage * 100),
      });
    }
    return KNOWN_REASONS.has(link.kind)
      ? t(`maintenance.duplicates.content.reason.${link.kind}`)
      : "";
  }
  if (link.kind === "visual" || link.kind === "visual_part") {
    if (link.looks_matched && link.looks_matched > 0) {
      return t("maintenance.duplicates.content.evidence.looksMatched", {
        n: link.looks_matched,
      });
    }
    return t(`maintenance.duplicates.content.reason.${link.kind}`);
  }
  if (KNOWN_REASONS.has(link.kind)) {
    return t(`maintenance.duplicates.content.reason.${link.kind}`);
  }
  return "";
}

export function buildDeleteTarget(
  group: ContentDupGroup,
  item: ContentDupItem,
): DedupDeleteTarget | null {
  const keeper = keeperItemOf(group);
  if (!keeper || keeper.gid === item.gid) return null;
  const link = findLinkBetween(group, keeper.gid, item.gid);
  return {
    gid: item.gid,
    keeper_gid: keeper.gid,
    title: itemTitle(item),
    keeper_title: itemTitle(keeper),
    file_size: item.file_size ?? null,
    keeper_file_size: keeper.file_size ?? null,
    page_count: itemPages(item),
    keeper_page_count: itemPages(keeper),
    reason_kind: link?.kind ?? group.kind ?? "covered",
    favorited: Boolean(item.favorited),
  };
}

/**
 * Whether a failed delete result left the local files intact so the user can
 * retry immediately (Spec §8.5 & §13: `cloud_failed`, `favorite_sync_failed`,
 * `transfer_failed`, `lock_lost` without partial/gone files, or `delete_failed`
 * with `detail.files === "kept"`).
 */
export function canRetryDeleteResult(result: DedupDeleteItemResult): boolean {
  if (result.status !== "failed") return false;
  const filesState = typeof result.detail?.files === "string" ? result.detail.files : "";
  if (filesState === "partial" || filesState === "gone") return false;
  if (result.reason === "delete_failed") {
    return filesState === "kept";
  }
  return (
    result.reason === "cloud_failed" ||
    result.reason === "favorite_sync_failed" ||
    result.reason === "transfer_failed" ||
    result.reason === "lock_lost"
  );
}

export function deleteResultRemainingFiles(result: DedupDeleteItemResult): {
  files: string[];
  total: number;
} | null {
  if (result.detail?.files !== "partial") return null;
  const remaining = Array.isArray(result.detail?.remaining)
    ? result.detail.remaining.map((entry) => String(entry).trim()).filter(Boolean)
    : [];
  const rawCount = result.detail?.remaining_count;
  const total =
    typeof rawCount === "number" && Number.isFinite(rawCount) && rawCount > 0
      ? rawCount
      : remaining.length;
  return { files: remaining, total };
}

function cloudStepNote(
  result: DedupDeleteItemResult,
  t: (key: string, params?: Record<string, unknown>) => string,
): string {
  if (result.status !== "failed" || result.reason === "favorite_sync_failed") return "";
  if (!result.detail?.cloud_removed) return "";
  if (result.detail.favorite_synced === true) {
    return t("maintenance.duplicates.content.deleteDialog.cloudStepSynced");
  }
  if (result.detail.favorite_synced === false) {
    return t("maintenance.duplicates.content.deleteDialog.cloudStepUnsynced");
  }
  return t("maintenance.duplicates.content.deleteDialog.cloudStepRemoved");
}

export function formatDeleteResultReason(
  result: DedupDeleteItemResult,
  t: (key: string, params?: Record<string, unknown>) => string,
): string {
  const reason = result.reason;
  if (!reason) return "";

  const cloudPrefix = cloudStepNote(result, t);
  const join = (body: string) => (cloudPrefix ? `${cloudPrefix} ${body}` : body);

  if (reason === "not_contained") {
    const missing = result.detail?.missing_pages;
    if (typeof missing === "number" && Number.isFinite(missing)) {
      return t("maintenance.duplicates.content.deleteDialog.reason.not_contained", {
        n: missing,
      });
    }
    return t("maintenance.duplicates.content.deleteDialog.reason.not_contained_unknown");
  }
  if (reason === "extra_files") {
    // Spec §8.5 finalized field name: `detail.files` (string[], up to 5 filenames).
    const rawFiles = result.detail?.files;
    const files = Array.isArray(rawFiles)
      ? rawFiles.map((entry) => String(entry).trim()).filter(Boolean).slice(0, 5)
      : [];
    if (files.length) {
      return t("maintenance.duplicates.content.deleteDialog.reason.extra_files", {
        files: files.join(", "),
      });
    }
    return t("maintenance.duplicates.content.deleteDialog.reason.extra_files_unknown");
  }
  if (reason === "favorite_sync_failed") {
    return t("maintenance.duplicates.content.deleteDialog.reason.favorite_sync_failed");
  }
  if (reason === "delete_failed" || reason === "lock_lost") {
    const filesState = typeof result.detail?.files === "string" ? result.detail.files : "";
    if (filesState === "kept") {
      return join(t("maintenance.duplicates.content.deleteDialog.reason.delete_failed_kept"));
    }
    if (filesState === "partial") {
      return join(t("maintenance.duplicates.content.deleteDialog.reason.delete_failed_partial"));
    }
    if (filesState === "gone") {
      return join(t("maintenance.duplicates.content.deleteDialog.reason.delete_failed_gone"));
    }
    if (reason === "delete_failed") {
      const failedPaths = result.detail?.failed_paths;
      const hasFailedPaths = Array.isArray(failedPaths) && failedPaths.length > 0;
      return join(
        hasFailedPaths
          ? t("maintenance.duplicates.content.deleteDialog.reason.delete_failed")
          : t("maintenance.duplicates.content.deleteDialog.reason.delete_failed_changed"),
      );
    }
  }
  const key = `maintenance.duplicates.content.deleteDialog.reason.${reason}`;
  const translated = t(key);
  return join(translated === key ? reason : translated);
}
