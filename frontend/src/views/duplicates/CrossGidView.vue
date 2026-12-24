<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Checkbox from "@/components/ui/Checkbox.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Icon from "@/components/icons/Icon.vue";
import IconButton from "@/components/ui/IconButton.vue";
import Input from "@/components/ui/Input.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Pager from "@/components/ui/Pager.vue";
import SegmentedControl, { type SegmentedOption } from "@/components/ui/SegmentedControl.vue";
import SelectionBar from "@/components/ui/SelectionBar.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import Tabs, { type TabItem } from "@/components/ui/Tabs.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import ToolbarGroup from "@/components/ui/ToolbarGroup.vue";
import DedupContentGroups from "./components/DedupContentGroups.vue";
import DedupDeleteDialog from "./components/DedupDeleteDialog.vue";
import DedupDeleteResultDialog from "./components/DedupDeleteResultDialog.vue";
import DuplicateBadge from "./components/DuplicateBadge.vue";
import DuplicateCopyRow from "./components/DuplicateCopyRow.vue";
import DuplicateGroupCard from "./components/DuplicateGroupCard.vue";
import MaintenanceNav from "./components/MaintenanceNav.vue";
import {
  buildDeleteTarget,
  isLocalItem,
  isRedundantItem,
  itemTitle as contentItemTitle,
  resolveEmptyPageFallback,
  type ContentDupGroup,
  type ContentDupItem,
} from "./components/dedupContentHelpers";
import {
  DEDUP_CONTENT_PAGE_SIZE,
  dismissCrossGidDuplicate,
  executeDedupDeletes,
  fetchCrossGidDuplicates,
  refreshCrossGidDuplicates,
  removeFavorites,
  restoreCrossGidDuplicate,
  revokeDedupDecision,
  submitDedupDecision,
  type CrossGidGroup,
  type CrossGidItem,
  type CrossGidResponse,
  type DedupDeleteRunSummary,
  type DedupDeleteTarget,
  type DedupTier,
} from "@/api/duplicates";
import { apiErrorCode, formatDeleteError, isDeleteUncertainError } from "@/api/errors";
import { useUiStore } from "@/stores/ui";
import { formatBytes } from "@/stores/library";
import { galleryThumbUrl } from "@/views/updates/url";
import ConfirmDialog from "@/views/updates/components/ConfirmDialog.vue";
import { ensureMaintenanceMessages } from "@/views/updates/i18n";

ensureMaintenanceMessages();

const route = useRoute();
const router = useRouter();
const ui = useUiStore();
const { t, te } = useI18n();

type Filter = "all" | "local" | "cloud";
type RemoveMode = "unfav" | "delete";
type ListStatus = "open" | "dismissed";
const FILTERS: readonly Filter[] = ["all", "local", "cloud"];
const STATUSES: readonly ListStatus[] = ["open", "dismissed"];
const TIERS: readonly DedupTier[] = ["deletable", "version", "review"];
const TITLE_PAGE_SIZE = 24;
const STORAGE_KEYS = ["folder", "ehviewer_dir", "jhentai_dir", "cbz", "cbr", "pdf", "7z"] as const;

const response = ref<CrossGidResponse | null>(null);
const loading = ref(true);
const error = ref("");
const busy = ref(false);
const actionBusy = ref(false);
const selected = ref<number[]>([]);
const listStatus = ref<ListStatus>("open");
const collapsed = ref<string[]>([]);
const confirmOpen = ref(false);
const removeMode = ref<RemoveMode>("unfav");
const infoOpen = ref(false);

/* Content-engine state */
const searchDraft = ref("");
const deleteDialogOpen = ref(false);
const deleteTargets = ref<DedupDeleteTarget[]>([]);
const deleting = ref(false);
const deleteResultOpen = ref(false);
const deleteResultSummary = ref<DedupDeleteRunSummary | null>(null);
const deleteResultTitles = ref<Record<number, string>>({});
const unfavDialogOpen = ref(false);
const unfavTargets = ref<Array<{ gid: number; title: string }>>([]);

let seq = 0;

function first(value: unknown): string {
  if (Array.isArray(value)) return value[0] ?? "";
  return value === null || value === undefined ? "" : String(value);
}

const isContentEngine = computed(() => response.value?.engine === "content");

const filter = computed<Filter>(() => {
  const value = first(route.query.filter);
  return value === "local" || value === "cloud" ? value : "all";
});

const tier = computed<DedupTier>(() => {
  const value = first(route.query.tier);
  return TIERS.includes(value as DedupTier) ? (value as DedupTier) : "deletable";
});

const searchQuery = computed(() => first(route.query.q).trim());

const page = computed(() => {
  const parsed = Number.parseInt(first(route.query.page), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 1;
});

function isLocal(item: CrossGidItem): boolean {
  return item.gallery_id != null;
}

function applyFilter(groups: CrossGidGroup[]): CrossGidGroup[] {
  if (filter.value === "all") return groups;
  return groups
    .map((group) => ({
      ...group,
      items: group.items.filter((item) =>
        filter.value === "local" ? isLocal(item) : !isLocal(item),
      ),
    }))
    .filter((group) => group.items.length > 0);
}

/* Title-engine computed values */
const titleGroups = computed(() => applyFilter(response.value?.groups ?? []));
const titleTotalPages = computed(() =>
  Math.max(1, Math.ceil(titleGroups.value.length / TITLE_PAGE_SIZE)),
);
const titlePageGroups = computed(() =>
  titleGroups.value.slice((page.value - 1) * TITLE_PAGE_SIZE, page.value * TITLE_PAGE_SIZE),
);
const titleItemCount = computed(() =>
  titleGroups.value.reduce((sum, group) => sum + group.items.length, 0),
);

/* Content-engine computed values */
const contentGroups = computed(() => response.value?.groups ?? []);
const contentTotalGroups = computed(
  () => response.value?.total_groups ?? response.value?.count ?? contentGroups.value.length,
);
const contentPageSize = computed(
  () => response.value?.page_size ?? DEDUP_CONTENT_PAGE_SIZE,
);
const contentTotalPages = computed(() =>
  Math.max(1, Math.ceil(contentTotalGroups.value / Math.max(1, contentPageSize.value))),
);
const tierCounts = computed(() => ({
  deletable: response.value?.counts?.deletable ?? 0,
  version: response.value?.counts?.version ?? 0,
  review: response.value?.counts?.review ?? 0,
}));
const tierTabs = computed<TabItem[]>(() => [
  {
    value: "deletable",
    label: t("maintenance.duplicates.content.tier.deletable", { n: tierCounts.value.deletable }),
  },
  {
    value: "version",
    label: t("maintenance.duplicates.content.tier.version", { n: tierCounts.value.version }),
  },
  {
    value: "review",
    label: t("maintenance.duplicates.content.tier.review", { n: tierCounts.value.review }),
  },
]);
const contentTotalAllTiers = computed(
  () => tierCounts.value.deletable + tierCounts.value.version + tierCounts.value.review,
);

const headerCount = computed(() =>
  isContentEngine.value ? contentTotalAllTiers.value : titleItemCount.value,
);
const summary = computed(() => {
  if (isContentEngine.value) {
    const key =
      tier.value === "review"
        ? "maintenance.duplicates.content.summaryPairs"
        : "maintenance.duplicates.content.summaryGroups";
    return t(key, {
      total: contentTotalGroups.value,
      page: page.value,
      pages: contentTotalPages.value,
    });
  }
  return t("maintenance.duplicates.favorites.found", {
    groups: titleGroups.value.length,
    items: titleItemCount.value,
  });
});

const filterOptions = computed<SegmentedOption[]>(() =>
  FILTERS.map((item) => ({
    value: item,
    label:
      item === "all"
        ? t("maintenance.duplicates.favorites.filterAll")
        : item === "local"
          ? t("maintenance.duplicates.favorites.filterLocal")
          : t("maintenance.duplicates.favorites.filterCloud"),
  })),
);
const statusOptions = computed<SegmentedOption[]>(() =>
  STATUSES.map((item) => ({
    value: item,
    label:
      item === "open"
        ? t("maintenance.duplicates.cross.statusOpen")
        : t("maintenance.duplicates.cross.statusDismissed"),
  })),
);
const selectedCount = computed(() => selected.value.length);
const favoritedSelected = computed(() => {
  const chosen = new Set(selected.value);
  return (response.value?.groups ?? [])
    .flatMap((group) => group.items)
    .filter((item) => chosen.has(item.gid) && item.favorited)
    .map((item) => item.gid);
});

const selectedContentDeleteTargets = computed<DedupDeleteTarget[]>(() => {
  if (!isContentEngine.value || tier.value !== "deletable" || listStatus.value !== "open") {
    return [];
  }
  const chosen = new Set(selected.value);
  const targets: DedupDeleteTarget[] = [];
  const seen = new Set<number>();
  for (const group of contentGroups.value) {
    for (const item of group.items) {
      if (!chosen.has(item.gid) || seen.has(item.gid)) continue;
      if (!isRedundantItem(group, item) || !isLocalItem(item)) continue;
      const target = buildDeleteTarget(group, item);
      if (target) {
        targets.push(target);
        seen.add(item.gid);
      }
    }
  }
  return targets;
});

function groupTitle(group: CrossGidGroup): string {
  const item = group.items[0];
  return item?.display_title || item?.title || group.key;
}

function itemTitle(item: CrossGidItem): string {
  return item.display_title || item.title || `gid ${item.gid}`;
}

function itemThumb(item: CrossGidItem): string {
  if (isLocal(item) && item.gallery_id != null) return galleryThumbUrl(item.gallery_id);
  return item.cover_url || item.cover_data || "";
}

function itemTo(item: CrossGidItem) {
  return isLocal(item) ? { name: "gallery", params: { id: item.gallery_id } } : null;
}

function storageLabel(storage: string | null | undefined): string {
  if (!storage || !STORAGE_KEYS.includes(storage as (typeof STORAGE_KEYS)[number])) return "";
  return t(`maintenance.duplicates.storage.${storage}`);
}

function categoryLabel(category: string | null | undefined): string {
  const value = (category ?? "").trim();
  if (!value) return "";
  const key = `gallery.categories.${value}`;
  return te(key) ? t(key) : "";
}

function isIgnored(group: CrossGidGroup): boolean {
  return listStatus.value === "dismissed" && group.status !== "open";
}

function groupTestId(group: CrossGidGroup, verb: "dismiss" | "restore"): string {
  return `dupxgid-${verb}-${group.id ?? group.key}`;
}

function isCollapsed(group: CrossGidGroup): boolean {
  return collapsed.value.includes(group.key);
}

function toggleCollapsed(group: CrossGidGroup): void {
  collapsed.value = isCollapsed(group)
    ? collapsed.value.filter((key) => key !== group.key)
    : [...collapsed.value, group.key];
}

function setFilter(next: string): void {
  if (!FILTERS.includes(next as Filter)) return;
  void router.push({
    name: "duplicates-cross-gid",
    query: next === "all" ? {} : { filter: next },
  });
}

function buildContentQuery(patch: {
  tier?: DedupTier;
  q?: string;
  page?: number;
} = {}): Record<string, string> {
  const nextTier = patch.tier ?? tier.value;
  const nextQ = patch.q !== undefined ? patch.q.trim() : searchQuery.value;
  const nextPage = patch.page ?? page.value;
  const query: Record<string, string> = {};
  if (nextTier !== "deletable") query.tier = nextTier;
  if (nextQ) query.q = nextQ;
  if (nextPage > 1) query.page = String(nextPage);
  return query;
}

function setTier(next: string): void {
  if (!TIERS.includes(next as DedupTier) || next === tier.value) return;
  selected.value = [];
  void router.push({
    name: "duplicates-cross-gid",
    query: buildContentQuery({ tier: next as DedupTier, page: 1 }),
  });
}

function submitSearch(): void {
  selected.value = [];
  void router.push({
    name: "duplicates-cross-gid",
    query: buildContentQuery({ q: searchDraft.value, page: 1 }),
  });
}

function clearSearch(): void {
  searchDraft.value = "";
  if (searchQuery.value) submitSearch();
}

function goPage(next: number): void {
  if (isContentEngine.value) {
    selected.value = [];
    void router.push({
      name: "duplicates-cross-gid",
      query: buildContentQuery({ page: next }),
    });
    return;
  }
  void router.push({
    name: "duplicates-cross-gid",
    query: { ...(filter.value === "all" ? {} : { filter: filter.value }), page: next },
  });
}

function toggle(gid: number): void {
  selected.value = selected.value.includes(gid)
    ? selected.value.filter((value) => value !== gid)
    : [...selected.value, gid];
}

function toggleGroup(group: CrossGidGroup): void {
  const gids = group.items.map((item) => item.gid);
  const allSelected = gids.every((gid) => selected.value.includes(gid));
  selected.value = allSelected
    ? selected.value.filter((gid) => !gids.includes(gid))
    : [...new Set([...selected.value, ...gids])];
}

function selectGroupRedundant(group: ContentDupGroup): void {
  const gids = group.items
    .filter((item) => isRedundantItem(group, item) && isLocalItem(item))
    .map((item) => item.gid);
  if (!gids.length) return;
  const allSelected = gids.every((gid) => selected.value.includes(gid));
  selected.value = allSelected
    ? selected.value.filter((gid) => !gids.includes(gid))
    : [...new Set([...selected.value, ...gids])];
}

function applyResponse(data: CrossGidResponse): void {
  response.value = data;
  const available = new Set(
    (data.groups ?? []).flatMap((group) => group.items.map((item) => item.gid)),
  );
  selected.value = selected.value.filter((gid) => available.has(gid));
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function signature(data: CrossGidResponse | null): string {
  return JSON.stringify(
    (data?.groups ?? []).map((group) => [group.key, group.status ?? "", group.items.length]),
  );
}

async function load(): Promise<void> {
  const token = ++seq;
  loading.value = true;
  error.value = "";
  try {
    const knownTitle = response.value !== null && response.value.engine !== "content";
    let data: CrossGidResponse;
    if (knownTitle) {
      data = await fetchCrossGidDuplicates(listStatus.value);
    } else {
      data = await fetchCrossGidDuplicates(listStatus.value, {
        tier: tier.value,
        q: searchQuery.value || undefined,
        page: page.value,
        page_size: DEDUP_CONTENT_PAGE_SIZE,
      });
      // If the server is running the legacy title engine and paginated our initial
      // probe, fetch the full unpaginated list so legacy local filtering stays intact.
      if (
        data.engine !== "content" &&
        data.total_groups != null &&
        data.total_groups > (data.groups?.length ?? 0)
      ) {
        data = await fetchCrossGidDuplicates(listStatus.value);
      }
    }
    if (token !== seq) return;
    applyResponse(data);
    if (data.engine === "content") {
      const fallback = resolveEmptyPageFallback({
        page: page.value,
        pageSize: data.page_size ?? DEDUP_CONTENT_PAGE_SIZE,
        groupCount: data.groups?.length ?? 0,
        totalGroups: data.total_groups,
      });
      if (fallback !== null) {
        void router.replace({
          name: "duplicates-cross-gid",
          query: buildContentQuery({ page: fallback }),
        });
      }
    }
  } catch (cause) {
    if (token !== seq) return;
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    if (token === seq) loading.value = false;
  }
}

function setListStatus(next: string): void {
  if (!STATUSES.includes(next as ListStatus) || next === listStatus.value) return;
  listStatus.value = next as ListStatus;
  selected.value = [];
  if (isContentEngine.value && page.value > 1) {
    void router.push({
      name: "duplicates-cross-gid",
      query: buildContentQuery({ page: 1 }),
    });
    return;
  }
  void load();
}

async function recompute(): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  const before = signature(response.value);
  try {
    await refreshCrossGidDuplicates();
    if (isContentEngine.value) {
      ui.success(t("maintenance.duplicates.content.recomputeStarted"));
      await load();
      return;
    }
    // T5.2 moved the scan off the request path: the POST answers 202 with the
    // current view. Read the persisted result until the scan lands.
    for (let index = 0; index < 6; index += 1) {
      await delay(900);
      await load();
      if (signature(response.value) !== before) break;
    }
    selected.value = [];
    void router.push({ name: "duplicates-cross-gid" });
  } catch (cause) {
    const code = apiErrorCode(cause);
    if (code === "task_running") {
      ui.info(t("maintenance.duplicates.content.taskRunning"));
    } else if (code === "worker_disabled") {
      ui.error(t("maintenance.duplicates.content.workerDisabled"));
    } else {
      error.value = cause instanceof Error ? cause.message : String(cause);
    }
  } finally {
    busy.value = false;
  }
}

/* ----------------------------------------------------- title-engine actions */

function openRemove(mode: RemoveMode): void {
  if (!selected.value.length) {
    ui.error(t("maintenance.duplicates.favorites.selectRequired"));
    return;
  }
  if (!favoritedSelected.value.length) {
    ui.error(t("maintenance.duplicates.cross.noFav"));
    return;
  }
  removeMode.value = mode;
  confirmOpen.value = true;
}

async function confirmRemove(): Promise<void> {
  const gids = [...favoritedSelected.value];
  confirmOpen.value = false;
  try {
    const result = await removeFavorites(gids, removeMode.value === "delete");
    const removed = new Set(result.successful_gids ?? gids);
    let message =
      removeMode.value === "delete"
        ? t("maintenance.duplicates.favorites.unfavDelete")
        : t("maintenance.duplicates.favorites.unfav");
    if (!result.cloud_ok) message += ` · ${t("maintenance.duplicates.favorites.cloudFailed")}`;
    if (result.deleted_local_galleries) {
      message += t("maintenance.duplicates.favorites.deletedLocal", {
        n: result.deleted_local_galleries,
      });
    }
    if (result.failed_deletions?.length) {
      message += ` · ${t("maintenance.duplicates.favorites.deleteFail", { n: result.failed_deletions.length })}`;
    }
    ui.success(message);
    selected.value = [];
    if (response.value) {
      response.value = {
        ...response.value,
        groups: response.value.groups
          .map((group) => ({
            ...group,
            items: group.items.filter((item) => !removed.has(item.gid)),
          }))
          .filter((group) => group.items.length > 0),
      };
    }
  } catch (cause) {
    if (isDeleteUncertainError(cause)) {
      ui.info(t("common.deleteTimeout"));
      await load();
      return;
    }
    ui.error(formatDeleteError(cause, t));
  }
}

function removeGroup(key: string): void {
  if (!response.value) return;
  const groups = response.value.groups.filter((group) => group.key !== key);
  response.value = { ...response.value, groups, count: groups.length };
}

async function dismissGroup(group: CrossGidGroup): Promise<boolean> {
  if (group.id == null) {
    ui.error(t("maintenance.duplicates.cross.missingId"));
    return false;
  }
  try {
    await dismissCrossGidDuplicate(group.id);
    removeGroup(group.key);
    return true;
  } catch (cause) {
    ui.error(cause instanceof Error ? cause.message : String(cause));
    return false;
  }
}

async function restoreGroup(group: CrossGidGroup): Promise<void> {
  if (group.id == null) {
    ui.error(t("maintenance.duplicates.cross.missingId"));
    return;
  }
  try {
    await restoreCrossGidDuplicate(group.id);
    removeGroup(group.key);
    ui.success(t("maintenance.duplicates.cross.restoredOk"));
  } catch (cause) {
    ui.error(cause instanceof Error ? cause.message : String(cause));
  }
}

async function dismissSelected(): Promise<void> {
  if (!selected.value.length) {
    ui.error(t("maintenance.duplicates.favorites.selectRequired"));
    return;
  }
  const chosen = new Set(selected.value);
  const targets = (response.value?.groups ?? []).filter((group) =>
    group.items.some((item) => chosen.has(item.gid)),
  );
  let ok = 0;
  for (const group of targets) {
    if (await dismissGroup(group)) ok += 1;
  }
  selected.value = [];
  ui.success(t("maintenance.duplicates.favorites.ignoredOk", { n: ok }));
}

/* --------------------------------------------------- content-engine actions */

const selectedContentFavoritedTargets = computed<Array<{ gid: number; title: string }>>(() =>
  selectedContentDeleteTargets.value
    .filter((target) => target.favorited)
    .map((target) => ({ gid: target.gid, title: target.title })),
);

function openContentUnfav(item: ContentDupItem): void {
  if (!item.favorited) return;
  unfavTargets.value = [{ gid: item.gid, title: contentItemTitle(item) }];
  unfavDialogOpen.value = true;
}

function openSelectedContentUnfav(): void {
  if (!selectedContentFavoritedTargets.value.length) return;
  unfavTargets.value = [...selectedContentFavoritedTargets.value];
  unfavDialogOpen.value = true;
}

async function confirmContentUnfav(): Promise<void> {
  if (actionBusy.value || !unfavTargets.value.length) return;
  const gids = unfavTargets.value.map((entry) => entry.gid);
  unfavDialogOpen.value = false;
  unfavTargets.value = [];
  actionBusy.value = true;
  try {
    const result = await removeFavorites(gids, false);
    const removedCount = result.successful_gids?.length ?? gids.length;
    let message = t("maintenance.duplicates.content.unfavDialog.doneOk", { n: removedCount });
    if (!result.cloud_ok) message += ` · ${t("maintenance.duplicates.favorites.cloudFailed")}`;
    ui.success(message);
    selected.value = [];
    await load();
  } catch (cause) {
    if (isDeleteUncertainError(cause)) {
      ui.info(t("common.deleteTimeout"));
      await load();
      return;
    }
    ui.error(formatDeleteError(cause, t));
  } finally {
    actionBusy.value = false;
  }
}

const contentUnfavBody = computed(() => {
  if (unfavTargets.value.length === 1) {
    return t("maintenance.duplicates.content.unfavDialog.bodyOne", {
      title: unfavTargets.value[0].title,
    });
  }
  return t("maintenance.duplicates.content.unfavDialog.bodyMany", {
    n: unfavTargets.value.length,
  });
});

function openContentDelete(targets: DedupDeleteTarget[]): void {
  if (!targets.length) return;
  deleteTargets.value = targets;
  deleteDialogOpen.value = true;
}

function openSelectedContentDelete(): void {
  if (!selectedContentDeleteTargets.value.length) {
    ui.error(t("maintenance.duplicates.favorites.selectRequired"));
    return;
  }
  openContentDelete(selectedContentDeleteTargets.value);
}

async function runContentDelete(
  targets: DedupDeleteTarget[],
  removeFavorite: boolean,
): Promise<void> {
  if (deleting.value || !targets.length) return;
  deleting.value = true;
  const titles: Record<number, string> = { ...deleteResultTitles.value };
  for (const target of targets) {
    titles[target.gid] = target.title;
  }
  try {
    const result = await executeDedupDeletes(targets, { removeFavorite });
    deleteDialogOpen.value = false;
    deleteTargets.value = [];
    selected.value = [];

    const stoppedEarly = result.timedOut || result.deleteBusy || Boolean(result.errorMessage);
    if (stoppedEarly) {
      await load();
      if (result.timedOut) {
        ui.info(t("maintenance.duplicates.content.deleteDialog.timeoutNotice"));
      } else if (result.deleteBusy) {
        ui.error(t("common.deleteBusy"));
      } else if (result.errorMessage) {
        ui.error(result.errorMessage);
      }
      if (result.results.length > 0) {
        deleteResultTitles.value = titles;
        deleteResultSummary.value = result;
        deleteResultOpen.value = true;
      } else {
        deleteResultOpen.value = false;
      }
      return;
    }

    if (result.rejected > 0 || result.failed > 0) {
      deleteResultTitles.value = titles;
      deleteResultSummary.value = result;
      deleteResultOpen.value = true;
    } else if (result.deleted > 0) {
      deleteResultOpen.value = false;
      ui.success(
        t("maintenance.duplicates.content.deleteDialog.deletedOk", { n: result.deleted }),
      );
    }
    await load();
  } finally {
    deleting.value = false;
  }
}

async function confirmContentDelete(payload: { removeFavorite: boolean }): Promise<void> {
  await runContentDelete([...deleteTargets.value], payload.removeFavorite);
}

async function retryContentDelete(payload: {
  targets: DedupDeleteTarget[];
  removeFavorite: boolean;
}): Promise<void> {
  await runContentDelete(payload.targets, payload.removeFavorite);
}

async function dismissContentGroup(group: ContentDupGroup): Promise<void> {
  if (actionBusy.value) return;
  actionBusy.value = true;
  try {
    await submitDedupDecision({
      verdict: "distinct",
      group_key: group.key,
      scope: "library",
      member_count: group.items.length,
    });
    ui.success(t("maintenance.duplicates.content.decision.groupDismissed"));
    await load();
  } catch (cause) {
    const code = apiErrorCode(cause);
    if (code === "group_changed") {
      ui.info(t("maintenance.duplicates.content.decision.groupChanged"));
      await load();
    } else if (code === "group_not_found") {
      ui.info(t("maintenance.duplicates.content.decision.groupNotFound"));
      await load();
    } else {
      ui.error(cause instanceof Error ? cause.message : String(cause));
    }
  } finally {
    actionBusy.value = false;
  }
}

async function restoreContentGroup(group: ContentDupGroup): Promise<void> {
  if (actionBusy.value) return;
  actionBusy.value = true;
  try {
    await revokeDedupDecision({
      group_key: group.key,
      scope: "library",
      member_count: group.items.length,
    });
    ui.success(t("maintenance.duplicates.content.decision.groupRestored"));
    await load();
  } catch (cause) {
    const code = apiErrorCode(cause);
    if (code === "group_changed") {
      ui.info(t("maintenance.duplicates.content.decision.groupChanged"));
      await load();
    } else if (code === "group_not_found") {
      ui.info(t("maintenance.duplicates.content.decision.groupNotFound"));
      await load();
    } else {
      ui.error(cause instanceof Error ? cause.message : String(cause));
    }
  } finally {
    actionBusy.value = false;
  }
}

async function decideReviewPair(payload: {
  group: ContentDupGroup;
  verdict: "distinct" | "same";
  gids: number[];
}): Promise<void> {
  if (actionBusy.value || payload.gids.length < 2) return;
  actionBusy.value = true;
  try {
    await submitDedupDecision({
      verdict: payload.verdict,
      gids: payload.gids,
    });
    ui.success(
      payload.verdict === "same"
        ? t("maintenance.duplicates.content.decision.markedSame")
        : t("maintenance.duplicates.content.decision.markedDistinct"),
    );
    await load();
  } catch (cause) {
    ui.error(cause instanceof Error ? cause.message : String(cause));
  } finally {
    actionBusy.value = false;
  }
}

async function restoreReviewPair(payload: {
  group: ContentDupGroup;
  gids: number[];
}): Promise<void> {
  if (actionBusy.value || payload.gids.length < 2) return;
  actionBusy.value = true;
  try {
    await revokeDedupDecision({ gids: payload.gids });
    ui.success(t("maintenance.duplicates.content.decision.pairRestored"));
    await load();
  } catch (cause) {
    ui.error(cause instanceof Error ? cause.message : String(cause));
  } finally {
    actionBusy.value = false;
  }
}

function goLibraryDuplicates(): void {
  deleteResultOpen.value = false;
  void router.push({ name: "duplicates" });
}

function clearSelection(): void {
  selected.value = [];
}

const confirmTitle = computed(() =>
  removeMode.value === "delete"
    ? t("maintenance.duplicates.favorites.confirmDeleteTitle")
    : t("maintenance.duplicates.favorites.confirmUnfavTitle"),
);
const confirmBody = computed(() =>
  removeMode.value === "delete"
    ? t("maintenance.duplicates.favorites.confirmDeleteBody", {
        n: favoritedSelected.value.length,
      })
    : t("maintenance.duplicates.favorites.confirmUnfavBody", {
        n: favoritedSelected.value.length,
      }),
);

const contentEmptyTitle = computed(() => {
  if (listStatus.value === "dismissed") {
    return t("maintenance.duplicates.content.emptyTier.dismissed");
  }
  return t(`maintenance.duplicates.content.emptyTier.${tier.value}`);
});

const contentEmptyBody = computed(() => {
  if (listStatus.value === "dismissed") {
    return t("maintenance.duplicates.content.emptyTier.dismissedBody");
  }
  return t(`maintenance.duplicates.content.emptyTier.${tier.value}Body`);
});

watch(
  () => filter.value,
  () => {
    selected.value = [];
  },
);

watch(
  () => [tier.value, searchQuery.value, page.value] as const,
  ([, q]) => {
    searchDraft.value = q;
    if (isContentEngine.value) {
      selected.value = [];
      void load();
    }
  },
);

onMounted(() => {
  searchDraft.value = searchQuery.value;
  void load();
});

// Keep helper referenced cleanly when debugging titles
void contentItemTitle;
</script>

<template>
  <section class="xgid" data-testid="dupxgid-view">
    <PageHeader
      :title="t('maintenance.duplicates.cross.title')"
      :count="headerCount"
      :count-label="summary"
      :subtitle="
        isContentEngine
          ? t('maintenance.duplicates.content.subtitleCross')
          : t('maintenance.duplicates.cross.subtitle')
      "
      testid="dupxgid-header"
    />

    <MaintenanceNav />

    <Toolbar class="xgid__actions" testid="dupxgid-toolbar">
      <ToolbarGroup v-if="isContentEngine">
        <Input
          v-model="searchDraft"
          type="search"
          icon="search"
          :placeholder="t('maintenance.duplicates.content.searchPlaceholder')"
          :aria-label="t('maintenance.duplicates.content.searchPlaceholder')"
          data-testid="dupxgid-search"
          @enter="submitSearch"
        />
        <Button
          variant="outlined"
          icon="search"
          data-testid="dupxgid-search-submit"
          @click="submitSearch"
        >
          {{ t("legacy.search") }}
        </Button>
        <Button
          v-if="searchQuery"
          variant="text"
          icon="clear"
          data-testid="dupxgid-search-clear"
          @click="clearSearch"
        >
          {{ t("maintenance.duplicates.content.searchClear") }}
        </Button>
      </ToolbarGroup>
      <ToolbarGroup end>
        <Button icon="duplicates" :loading="busy" data-testid="dupxgid-recompute" @click="recompute">
          {{ t("maintenance.duplicates.cross.recompute") }}
        </Button>
        <Button variant="outlined" icon="retry" data-testid="dupxgid-refresh" @click="load">
          {{ t("maintenance.duplicates.cross.refresh") }}
        </Button>
      </ToolbarGroup>
    </Toolbar>

    <Toolbar class="xgid__filters" size="sm" testid="dupxgid-statusbar">
      <ToolbarGroup>
        <SegmentedControl
          :model-value="listStatus"
          :options="statusOptions"
          :label="t('maintenance.duplicates.cross.statusLabel')"
          testid="dupxgid-status"
          @update:model-value="setListStatus"
        />
      </ToolbarGroup>
    </Toolbar>

    <!-- Content engine: three tier tabs + stale warning -->
    <template v-if="isContentEngine">
      <Tabs
        :model-value="tier"
        :items="tierTabs"
        :label="t('maintenance.duplicates.content.tierLabel')"
        testid="dupxgid-tiers"
        @update:model-value="setTier"
      />

      <p class="xgid__tier-desc" data-testid="dupxgid-tier-desc">
        {{ t(`maintenance.duplicates.content.tierDesc.${tier}`) }}
      </p>

      <div
        v-if="response?.stale"
        class="xgid__stale"
        role="status"
        data-testid="dedup-stale-banner"
      >
        <Icon name="status-warning" size="dense" aria-hidden="true" />
        <span>{{ t("maintenance.duplicates.content.staleNotice") }}</span>
      </div>
    </template>

    <!-- Title engine: legacy local/cloud filter -->
    <Toolbar v-else class="xgid__filters" size="sm" testid="dupxgid-filters">
      <ToolbarGroup>
        <SegmentedControl
          :model-value="filter"
          :options="filterOptions"
          :label="t('maintenance.duplicates.favorites.filterAll')"
          testid="dupxgid-filter"
          @update:model-value="setFilter"
        />
      </ToolbarGroup>
    </Toolbar>

    <p class="xgid__summary" data-testid="dupxgid-summary">{{ summary }}</p>

    <!-- Content engine SelectionBar: ONLY in deletable + open -->
    <SelectionBar
      v-if="isContentEngine && tier === 'deletable' && listStatus === 'open'"
      :count="selectedContentDeleteTargets.length"
      :label="t('maintenance.shared.selected', { n: selectedContentDeleteTargets.length })"
      testid="dupxgid-selection"
      @clear="clearSelection"
    >
      <Button
        v-if="selectedContentFavoritedTargets.length"
        variant="outlined"
        icon="favorite-outline"
        :disabled="actionBusy || deleting"
        data-testid="dupxgid-content-unfav-selected"
        @click="openSelectedContentUnfav"
      >
        {{
          t("maintenance.duplicates.content.action.unfavSelected", {
            n: selectedContentFavoritedTargets.length,
          })
        }}
      </Button>
      <template #danger>
        <Button
          variant="filled"
          danger
          icon="delete"
          data-testid="dupxgid-content-delete-selected"
          @click="openSelectedContentDelete"
        >
          {{
            t("maintenance.duplicates.content.action.deleteSelected", {
              n: selectedContentDeleteTargets.length,
            })
          }}
        </Button>
      </template>
    </SelectionBar>

    <!-- Title engine SelectionBar -->
    <SelectionBar
      v-else-if="!isContentEngine && listStatus === 'open'"
      :count="selectedCount"
      :label="t('maintenance.shared.selected', { n: selectedCount })"
      testid="dupxgid-selection"
      @clear="clearSelection"
    >
      <Button variant="outlined" data-testid="dupxgid-ignore" @click="dismissSelected">
        {{ t("maintenance.duplicates.cross.dismissSelected") }}
      </Button>
      <template #danger>
        <Button
          variant="outlined"
          danger
          :disabled="!favoritedSelected.length"
          data-testid="dupxgid-unfav"
          @click="openRemove('unfav')"
        >
          {{ t("maintenance.duplicates.favorites.unfav") }} ({{ selectedCount }})
        </Button>
        <Button
          variant="outlined"
          danger
          :disabled="!favoritedSelected.length"
          data-testid="dupxgid-unfav-delete"
          @click="openRemove('delete')"
        >
          {{ t("maintenance.duplicates.favorites.unfavDelete") }}
        </Button>
      </template>
    </SelectionBar>

    <section
      v-if="!isContentEngine"
      class="xgid__info"
      :aria-label="t('maintenance.duplicates.cross.infoSummary')"
    >
      <Button
        variant="text"
        :icon="infoOpen ? 'chevron-up' : 'chevron-down'"
        :aria-expanded="infoOpen"
        data-testid="dupxgid-info-toggle"
        @click="infoOpen = !infoOpen"
      >
        {{ t("maintenance.duplicates.cross.infoSummary") }}
      </Button>
      <p v-if="infoOpen" class="xgid__info-body">
        {{ t("maintenance.duplicates.cross.infoDetail") }}
      </p>
    </section>

    <div v-if="loading" class="xgid__skeletons" aria-hidden="true">
      <Skeleton v-for="index in 4" :key="index" variant="list" />
    </div>

    <ErrorState
      v-else-if="error"
      :title="t('common.errorTitle')"
      :body="error"
      :retry-label="t('maintenance.shared.retry')"
      @retry="load"
    />

    <EmptyState
      v-else-if="!response?.ready"
      icon="duplicates"
      :title="t('maintenance.duplicates.cross.hintTitle')"
      :body="t('maintenance.duplicates.cross.hintBody')"
      :action-label="t('maintenance.duplicates.cross.recompute')"
      testid="dupxgid-hint"
      @action="recompute"
    />

    <!-- Content engine empty & list -->
    <template v-else-if="isContentEngine">
      <EmptyState
        v-if="!contentGroups.length"
        icon="duplicates"
        :title="contentEmptyTitle"
        :body="contentEmptyBody"
        :action-label="
          searchQuery
            ? t('maintenance.duplicates.content.searchClear')
            : t('maintenance.duplicates.cross.refresh')
        "
        testid="dupxgid-empty"
        @action="searchQuery ? clearSearch() : load()"
      />

      <template v-else>
        <DedupContentGroups
          :groups="contentGroups"
          :tier="tier"
          :status="listStatus"
          :selected-gids="selected"
          :busy="actionBusy || deleting"
          testid-prefix="dupxgid"
          @toggle-select="toggle"
          @select-group-redundant="selectGroupRedundant"
          @request-delete="openContentDelete"
          @request-unfav="openContentUnfav"
          @dismiss-group="dismissContentGroup"
          @restore-group="restoreContentGroup"
          @decide-pair="decideReviewPair"
          @restore-pair="restoreReviewPair"
        />

        <Pager
          v-if="contentTotalPages > 1"
          :page="page"
          :total-pages="contentTotalPages"
          testid="dupxgid-pager"
          @update:page="goPage"
        />
      </template>
    </template>

    <!-- Title engine empty & list -->
    <template v-else>
      <EmptyState
        v-if="!titleGroups.length"
        icon="duplicates"
        :title="
          listStatus === 'dismissed'
            ? t('maintenance.duplicates.cross.noneDismissed')
            : t('maintenance.duplicates.cross.none')
        "
        :body="
          listStatus === 'dismissed'
            ? t('maintenance.duplicates.cross.noneDismissedBody')
            : t('maintenance.duplicates.cross.noneBody')
        "
        :action-label="t('maintenance.duplicates.cross.recompute')"
        testid="dupxgid-empty"
        @action="recompute"
      />

      <template v-else>
        <DuplicateGroupCard
          v-for="group in titlePageGroups"
          :key="group.key"
          :title="groupTitle(group)"
          :muted="isIgnored(group)"
          :testid="`dupxgid-group-${group.key}`"
        >
          <template #badges>
            <DuplicateBadge size="sm" tone="primary">{{ group.items.length }}</DuplicateBadge>
            <DuplicateBadge v-if="group.artist" size="sm">{{ group.artist }}</DuplicateBadge>
            <DuplicateBadge v-if="isIgnored(group)" size="sm" tone="warning">
              {{ t("maintenance.duplicates.favorites.ignored") }}
            </DuplicateBadge>
          </template>
          <template #actions>
            <Button
              v-if="listStatus === 'open'"
              variant="outlined"
              size="sm"
              data-testid="dupxgid-select-group"
              @click="toggleGroup(group)"
            >
              {{ t("maintenance.shared.select") }}
            </Button>
            <Button
              v-if="listStatus === 'open'"
              variant="outlined"
              size="sm"
              :data-testid="groupTestId(group, 'dismiss')"
              @click="dismissGroup(group)"
            >
              {{ t("maintenance.duplicates.cross.dismiss") }}
            </Button>
            <Button
              v-else
              variant="outlined"
              size="sm"
              icon="retry"
              :data-testid="groupTestId(group, 'restore')"
              @click="restoreGroup(group)"
            >
              {{ t("maintenance.duplicates.cross.restore") }}
            </Button>
            <IconButton
              size="sm"
              :name="isCollapsed(group) ? 'chevron-down' : 'chevron-up'"
              :label="
                isCollapsed(group)
                  ? t('maintenance.duplicates.cross.expandGroup')
                  : t('maintenance.duplicates.cross.collapseGroup')
              "
              :aria-expanded="!isCollapsed(group)"
              data-testid="dupxgid-collapse"
              @click="toggleCollapsed(group)"
            />
          </template>

          <div v-show="!isCollapsed(group)">
            <DuplicateCopyRow
              v-for="item in group.items"
              :key="item.gid"
              :title="itemTitle(item)"
              :thumb="itemThumb(item)"
              :to="itemTo(item)"
              :href="isLocal(item) ? null : item.url"
              :link-testid="isLocal(item) ? undefined : `dupxgid-link-${item.gid}`"
              :testid="`dupxgid-item-${item.gid}`"
            >
              <template #leading>
                <Checkbox
                  v-if="listStatus === 'open'"
                  :model-value="selected.includes(item.gid)"
                  :aria-label="t('maintenance.shared.select')"
                  :data-testid="`dupxgid-select-${item.gid}`"
                  @change="toggle(item.gid)"
                />
              </template>
              <template #meta>
                <DuplicateBadge>
                  {{
                    isLocal(item)
                      ? t("maintenance.duplicates.library.current")
                      : t("maintenance.duplicates.favorites.filterCloud")
                  }}
                </DuplicateBadge>
                <DuplicateBadge>#{{ item.gid }}</DuplicateBadge>
                <DuplicateBadge v-if="categoryLabel(item.category)">
                  {{ categoryLabel(item.category) }}
                </DuplicateBadge>
                <DuplicateBadge v-if="item.page_count ?? item.pages">
                  {{ t("maintenance.duplicates.library.pages", { n: item.page_count ?? item.pages }) }}
                </DuplicateBadge>
                <DuplicateBadge v-if="item.file_size">{{ formatBytes(item.file_size) }}</DuplicateBadge>
                <DuplicateBadge v-if="storageLabel(item.storage_type)">
                  {{ storageLabel(item.storage_type) }}
                </DuplicateBadge>
              </template>
            </DuplicateCopyRow>
          </div>
        </DuplicateGroupCard>

        <Pager
          v-if="titleGroups.length > TITLE_PAGE_SIZE"
          :page="page"
          :total-pages="titleTotalPages"
          testid="dupxgid-pager"
          @update:page="goPage"
        />
      </template>
    </template>

    <!-- Title-engine remove confirm -->
    <ConfirmDialog
      :open="confirmOpen"
      :title="confirmTitle"
      :body="confirmBody"
      :confirm-label="
        removeMode === 'delete'
          ? t('maintenance.duplicates.favorites.unfavDelete')
          : t('maintenance.duplicates.favorites.unfav')
      "
      danger
      testid="dupxgid-confirm"
      @confirm="confirmRemove"
      @cancel="confirmOpen = false"
    />

    <!-- Content-engine delete confirm + result dialogs -->
    <DedupDeleteDialog
      :open="deleteDialogOpen"
      :targets="deleteTargets"
      :default-remove-favorite="false"
      :busy="deleting"
      testid="dupxgid-content-delete-dialog"
      @confirm="confirmContentDelete"
      @cancel="deleteDialogOpen = false"
    />

    <DedupDeleteResultDialog
      :open="deleteResultOpen"
      :summary="deleteResultSummary"
      :titles="deleteResultTitles"
      :busy="deleting"
      testid="dupxgid-content-delete-result"
      @close="deleteResultOpen = false"
      @open-duplicates="goLibraryDuplicates"
      @retry="retryContentDelete"
    />

    <ConfirmDialog
      :open="unfavDialogOpen"
      :title="t('maintenance.duplicates.content.unfavDialog.title')"
      :body="contentUnfavBody"
      :confirm-label="t('maintenance.duplicates.content.unfavDialog.confirm')"
      testid="dupxgid-content-unfav-dialog"
      @confirm="confirmContentUnfav"
      @cancel="unfavDialogOpen = false; unfavTargets = []"
    />
  </section>
</template>

<style scoped>
.xgid {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.xgid__summary,
.xgid__tier-desc {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.xgid__stale {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
  padding: var(--gv-space-2) var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
  font: var(--gv-type-body-small);
}

.xgid__filters {
  flex-wrap: nowrap;
}

.xgid__filters :deep(.segmented) {
  min-width: max-content;
}

.xgid__info {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--gv-space-1);
}

.xgid__info-body {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.xgid__skeletons {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
}
</style>
