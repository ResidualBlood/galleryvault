import type {
  CrossGidGroup,
  CrossGidItem,
  DedupDeleteItemResult,
  DedupDeleteTarget,
  DedupLink,
  FavoriteDuplicateGroup,
  FavoriteDuplicateItem,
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

export function formatDeleteResultReason(
  result: DedupDeleteItemResult,
  t: (key: string, params?: Record<string, unknown>) => string,
  options: { removeFavorite?: boolean } = {},
): string {
  const reason = result.reason;
  if (!reason) return "";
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
    const rawFiles = result.detail?.extra_files ?? result.detail?.files;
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
  if (reason === "delete_failed") {
    const failedPaths = result.detail?.failed_paths;
    const hasFailedPaths = Array.isArray(failedPaths) && failedPaths.length > 0;
    if (!hasFailedPaths) {
      return options.removeFavorite
        ? t("maintenance.duplicates.content.deleteDialog.reason.delete_failed_cloud_removed")
        : t("maintenance.duplicates.content.deleteDialog.reason.delete_failed_no_paths");
    }
  }
  const key = `maintenance.duplicates.content.deleteDialog.reason.${reason}`;
  const translated = t(key);
  return translated === key ? reason : translated;
}
