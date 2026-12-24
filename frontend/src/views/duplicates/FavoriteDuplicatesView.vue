<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Checkbox from "@/components/ui/Checkbox.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Icon from "@/components/icons/Icon.vue";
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
  executeDedupDeletes,
  fetchFavoriteDuplicatesStatus,
  ignoreFavoriteDuplicate,
  removeFavorites,
  scanFavoriteDuplicates,
  submitDedupDecision,
  type DedupDeleteRunSummary,
  type DedupDeleteTarget,
  type DedupTier,
  type FavoriteDuplicateGroup,
  type FavoriteDuplicateItem,
  type FavoriteDuplicatesStatus,
} from "@/api/duplicates";
import { apiErrorCode, formatDeleteError, isDeleteUncertainError } from "@/api/errors";
import { useUiStore } from "@/stores/ui";
import { formatBytes, formatDate } from "@/stores/library";
import { galleryThumbUrl } from "@/views/updates/url";
import ConfirmDialog from "@/views/updates/components/ConfirmDialog.vue";
import { ensureMaintenanceMessages } from "@/views/updates/i18n";

ensureMaintenanceMessages();

const route = useRoute();
const router = useRouter();
const ui = useUiStore();
const { t } = useI18n();

type Filter = "all" | "local" | "cloud";
type RemoveMode = "unfav" | "delete";
const FILTERS: readonly Filter[] = ["all", "local", "cloud"];
const TIERS: readonly DedupTier[] = ["deletable", "version", "review"];
const TITLE_PAGE_SIZE = 24;

const status = ref<FavoriteDuplicatesStatus | null>(null);
const loading = ref(true);
const error = ref("");
const scanning = ref(false);
const actionBusy = ref(false);
const selected = ref<number[]>([]);
const locallyIgnored = ref<string[]>([]);
const confirmOpen = ref(false);
const removeMode = ref<RemoveMode>("unfav");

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

const isContentEngine = computed(() => status.value?.engine === "content");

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

function isLocal(item: FavoriteDuplicateItem): boolean {
  return item.gallery_id != null;
}

function applyFilter(groups: FavoriteDuplicateGroup[]): FavoriteDuplicateGroup[] {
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
const titleGroups = computed(() => applyFilter(status.value?.groups ?? []));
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
const contentGroups = computed(() => status.value?.groups ?? []);
const contentTotalGroups = computed(
  () => status.value?.total_groups ?? status.value?.group_count ?? contentGroups.value.length,
);
const contentPageSize = computed(
  () => status.value?.page_size ?? DEDUP_CONTENT_PAGE_SIZE,
);
const contentTotalPages = computed(() =>
  Math.max(1, Math.ceil(contentTotalGroups.value / Math.max(1, contentPageSize.value))),
);
const tierCounts = computed(() => ({
  deletable: status.value?.counts?.deletable ?? 0,
  version: status.value?.counts?.version ?? 0,
  review: status.value?.counts?.review ?? 0,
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
const selectedCount = computed(() => selected.value.length);

const selectedContentDeleteTargets = computed<DedupDeleteTarget[]>(() => {
  if (!isContentEngine.value || tier.value !== "deletable") return [];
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

function groupTitle(group: FavoriteDuplicateGroup): string {
  const item = group.items[0];
  return item?.display_title || item?.title || group.key;
}

function itemTitle(item: FavoriteDuplicateItem): string {
  return item.display_title || item.title || `gid ${item.gid}`;
}

function itemThumb(item: FavoriteDuplicateItem): string {
  return isLocal(item) && item.gallery_id != null
    ? galleryThumbUrl(item.gallery_id)
    : item.cover_data || item.cover_url || "";
}

function itemTo(item: FavoriteDuplicateItem) {
  return isLocal(item) ? { name: "gallery", params: { id: item.gallery_id } } : null;
}

function isIgnored(group: FavoriteDuplicateGroup): boolean {
  return locallyIgnored.value.includes(group.key);
}

function setFilter(next: string): void {
  if (!FILTERS.includes(next as Filter)) return;
  void router.push({
    name: "favorites-manage",
    query: { ...(next === "all" ? {} : { filter: next }) },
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
    name: "favorites-manage",
    query: buildContentQuery({ tier: next as DedupTier, page: 1 }),
  });
}

function submitSearch(): void {
  selected.value = [];
  void router.push({
    name: "favorites-manage",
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
      name: "favorites-manage",
      query: buildContentQuery({ page: next }),
    });
    return;
  }
  void router.push({
    name: "favorites-manage",
    query: {
      ...(filter.value === "all" ? {} : { filter: filter.value }),
      ...(next > 1 ? { page: next } : {}),
    },
  });
}

function openIgnored(): void {
  void router.push({ name: "favorites-ignored" });
}

function toggle(gid: number): void {
  selected.value = selected.value.includes(gid)
    ? selected.value.filter((value) => value !== gid)
    : [...selected.value, gid];
}

function toggleGroup(group: FavoriteDuplicateGroup): void {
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

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function applyStatus(next: FavoriteDuplicatesStatus): void {
  status.value = next;
  const available = new Set(
    (next.groups ?? []).flatMap((group) => group.items.map((item) => item.gid)),
  );
  selected.value = selected.value.filter((gid) => available.has(gid));
}

async function load(): Promise<void> {
  const token = ++seq;
  loading.value = true;
  error.value = "";
  try {
    const knownTitle = status.value !== null && status.value.engine !== "content";
    let next: FavoriteDuplicatesStatus;
    if (knownTitle) {
      next = await fetchFavoriteDuplicatesStatus();
    } else {
      next = await fetchFavoriteDuplicatesStatus({
        tier: tier.value,
        q: searchQuery.value || undefined,
        page: page.value,
        page_size: DEDUP_CONTENT_PAGE_SIZE,
      });
      if (
        next.engine !== "content" &&
        next.total_groups != null &&
        next.total_groups > (next.groups?.length ?? 0)
      ) {
        next = await fetchFavoriteDuplicatesStatus();
      }
    }
    if (token !== seq) return;
    applyStatus(next);
    if (next.engine === "content") {
      const fallback = resolveEmptyPageFallback({
        page: page.value,
        pageSize: next.page_size ?? DEDUP_CONTENT_PAGE_SIZE,
        groupCount: next.groups?.length ?? 0,
        totalGroups: next.total_groups,
      });
      if (fallback !== null) {
        void router.replace({
          name: "favorites-manage",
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

async function scan(): Promise<void> {
  if (scanning.value) return;
  scanning.value = true;
  try {
    await scanFavoriteDuplicates();
    if (isContentEngine.value) {
      ui.success(t("maintenance.duplicates.content.scanStarted"));
      await load();
      return;
    }
    for (let index = 0; index < 120; index += 1) {
      await delay(600);
      const next = await fetchFavoriteDuplicatesStatus();
      applyStatus(next);
      if (!next.running) break;
    }
  } catch (cause) {
    const code = apiErrorCode(cause);
    if (code === "worker_disabled") {
      ui.error(t("maintenance.duplicates.content.workerDisabled"));
    } else {
      ui.error(cause instanceof Error ? cause.message : String(cause));
    }
  } finally {
    scanning.value = false;
  }
}

/* ----------------------------------------------------- title-engine actions */

function openRemove(mode: RemoveMode): void {
  if (!selected.value.length) {
    ui.error(t("maintenance.duplicates.favorites.selectRequired"));
    return;
  }
  removeMode.value = mode;
  confirmOpen.value = true;
}

async function confirmRemove(): Promise<void> {
  const gids = [...selected.value];
  confirmOpen.value = false;
  try {
    const result = await removeFavorites(gids, removeMode.value === "delete");
    const removed = new Set(result.successful_gids ?? gids);
    let message =
      (removeMode.value === "delete"
        ? t("maintenance.duplicates.favorites.confirmDeleteTitle")
        : t("maintenance.duplicates.favorites.unfav")) +
      (result.cloud_ok ? "" : ` · ${t("maintenance.duplicates.favorites.cloudFailed")}`) +
      (result.deleted_local_galleries
        ? t("maintenance.duplicates.favorites.deletedLocal", {
            n: result.deleted_local_galleries,
          })
        : "");
    if (result.failed_deletions?.length) {
      message += ` · ${t("maintenance.duplicates.favorites.deleteFail", { n: result.failed_deletions.length })}`;
    }
    ui.success(message);
    selected.value = [];
    if (status.value) {
      status.value = {
        ...status.value,
        groups: status.value.groups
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

async function ignoreSelected(): Promise<void> {
  if (!selected.value.length) {
    ui.error(t("maintenance.duplicates.favorites.selectRequired"));
    return;
  }
  const chosen = new Set(selected.value);
  const targets = (status.value?.groups ?? []).filter((group) =>
    group.items.some((item) => chosen.has(item.gid)),
  );
  let ok = 0;
  for (const group of targets) {
    try {
      await ignoreFavoriteDuplicate({
        key: group.key,
        title: groupTitle(group),
        gids: group.items.map((item) => item.gid),
      });
      locallyIgnored.value = [...new Set([...locallyIgnored.value, group.key])];
      ok += 1;
    } catch {
      /* keep going; the summary below reports the successful count */
    }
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
      scope: "favorites",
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
    ? t("maintenance.duplicates.favorites.confirmDeleteBody", { n: selectedCount.value })
    : t("maintenance.duplicates.favorites.confirmUnfavBody", { n: selectedCount.value }),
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
</script>

<template>
  <section class="favdup" data-testid="dupfav-view">
    <PageHeader
      :title="t('maintenance.duplicates.favorites.title')"
      :count="headerCount"
      :count-label="summary"
      :subtitle="
        isContentEngine
          ? t('maintenance.duplicates.content.subtitleFavorites')
          : t('maintenance.duplicates.favorites.subtitle')
      "
      testid="dupfav-header"
    >
      <template #actions>
        <Button variant="text" icon="favorite-outline" data-testid="dupfav-ignored-link" @click="openIgnored">
          {{ t("maintenance.duplicates.favorites.ignoredPageLink") }}
        </Button>
      </template>
    </PageHeader>

    <MaintenanceNav />

    <Toolbar class="favdup__actions" testid="dupfav-toolbar">
      <ToolbarGroup v-if="isContentEngine">
        <Input
          v-model="searchDraft"
          type="search"
          icon="search"
          :placeholder="t('maintenance.duplicates.content.searchPlaceholder')"
          :aria-label="t('maintenance.duplicates.content.searchPlaceholder')"
          data-testid="dupfav-search"
          @enter="submitSearch"
        />
        <Button
          variant="outlined"
          icon="search"
          data-testid="dupfav-search-submit"
          @click="submitSearch"
        >
          {{ t("legacy.search") }}
        </Button>
        <Button
          v-if="searchQuery"
          variant="text"
          icon="clear"
          data-testid="dupfav-search-clear"
          @click="clearSearch"
        >
          {{ t("maintenance.duplicates.content.searchClear") }}
        </Button>
      </ToolbarGroup>
      <ToolbarGroup end>
        <Button icon="favorites" :loading="scanning" data-testid="dupfav-scan" @click="scan">
          {{
            scanning
              ? t("maintenance.duplicates.favorites.scanning")
              : t("maintenance.duplicates.favorites.scan")
          }}
        </Button>
      </ToolbarGroup>
    </Toolbar>

    <!-- Content engine: tier tabs + stale banner -->
    <template v-if="isContentEngine">
      <Tabs
        :model-value="tier"
        :items="tierTabs"
        :label="t('maintenance.duplicates.content.tierLabel')"
        testid="dupfav-tiers"
        @update:model-value="setTier"
      />

      <p class="favdup__tier-desc" data-testid="dupfav-tier-desc">
        {{ t(`maintenance.duplicates.content.tierDesc.${tier}`) }}
      </p>

      <div
        v-if="status?.stale"
        class="favdup__stale"
        role="status"
        data-testid="dedup-stale-banner"
      >
        <Icon name="status-warning" size="dense" aria-hidden="true" />
        <span>{{ t("maintenance.duplicates.content.staleNotice") }}</span>
      </div>
    </template>

    <!-- Title engine: legacy local/cloud filter -->
    <Toolbar v-else class="favdup__filters" size="sm" testid="dupfav-filters">
      <ToolbarGroup>
        <SegmentedControl
          :model-value="filter"
          :options="filterOptions"
          :label="t('maintenance.duplicates.favorites.filterAll')"
          testid="dupfav-filter"
          @update:model-value="setFilter"
        />
      </ToolbarGroup>
    </Toolbar>

    <p class="favdup__summary" data-testid="dupfav-summary">{{ summary }}</p>

    <p v-if="!isContentEngine" class="favdup__summary" data-testid="dupfav-persisted">
      {{ t("maintenance.duplicates.persisted") }}
    </p>

    <div v-if="status?.running" class="favdup__progress" data-testid="dupfav-progress">
      <span class="favdup__progress-bar">
        <span
          class="favdup__progress-fill"
          :style="{
            width: `${status.total ? Math.min(100, Math.round((status.done / status.total) * 100)) : 0}%`,
          }"
        />
      </span>
      <span class="favdup__progress-text">
        {{
          t("maintenance.duplicates.favorites.progress", {
            stage: status.stage ?? "",
            done: status.done,
            total: status.total,
          })
        }}
      </span>
    </div>

    <!-- Content engine SelectionBar: ONLY in deletable tier -->
    <SelectionBar
      v-if="isContentEngine && tier === 'deletable'"
      :count="selectedContentDeleteTargets.length"
      :label="t('maintenance.shared.selected', { n: selectedContentDeleteTargets.length })"
      testid="dupfav-selection"
      @clear="clearSelection"
    >
      <Button
        v-if="selectedContentFavoritedTargets.length"
        variant="outlined"
        icon="favorite-outline"
        :disabled="actionBusy || deleting"
        data-testid="dupfav-content-unfav-selected"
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
          data-testid="dupfav-content-delete-selected"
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
      v-else-if="!isContentEngine"
      :count="selectedCount"
      :label="t('maintenance.shared.selected', { n: selectedCount })"
      testid="dupfav-selection"
      @clear="clearSelection"
    >
      <Button variant="outlined" data-testid="dupfav-ignore" @click="ignoreSelected">
        {{ t("maintenance.duplicates.favorites.ignoreSelected") }}
      </Button>
      <template #danger>
        <Button variant="outlined" danger data-testid="dupfav-unfav" @click="openRemove('unfav')">
          {{ t("maintenance.duplicates.favorites.unfav") }} ({{ selectedCount }})
        </Button>
        <Button
          variant="outlined"
          danger
          data-testid="dupfav-unfav-delete"
          @click="openRemove('delete')"
        >
          {{ t("maintenance.duplicates.favorites.unfavDelete") }}
        </Button>
      </template>
    </SelectionBar>

    <div v-if="loading" class="favdup__skeletons" aria-hidden="true">
      <Skeleton v-for="index in 4" :key="index" variant="list" />
    </div>

    <ErrorState
      v-else-if="error"
      :title="t('common.errorTitle')"
      :body="error"
      :retry-label="t('maintenance.shared.retry')"
      @retry="load"
    />

    <template v-else>
      <p v-if="status?.last_error" class="favdup__error" role="alert">
        {{ status.last_error }}
      </p>

      <!-- Content engine list -->
      <template v-if="isContentEngine">
        <EmptyState
          v-if="!contentGroups.length"
          icon="favorites"
          :title="t(`maintenance.duplicates.content.emptyTier.${tier}`)"
          :body="t(`maintenance.duplicates.content.emptyTier.${tier}Body`)"
          :action-label="
            searchQuery
              ? t('maintenance.duplicates.content.searchClear')
              : t('maintenance.duplicates.favorites.scan')
          "
          testid="dupfav-empty"
          @action="searchQuery ? clearSearch() : scan()"
        />

        <template v-else>
          <DedupContentGroups
            :groups="contentGroups"
            :tier="tier"
            status="open"
            :selected-gids="selected"
            :busy="actionBusy || deleting"
            testid-prefix="dupfav"
            @toggle-select="toggle"
            @select-group-redundant="selectGroupRedundant"
            @request-delete="openContentDelete"
            @request-unfav="openContentUnfav"
            @dismiss-group="dismissContentGroup"
            @decide-pair="decideReviewPair"
          />

          <Pager
            v-if="contentTotalPages > 1"
            :page="page"
            :total-pages="contentTotalPages"
            testid="dupfav-pager"
            @update:page="goPage"
          />
        </template>
      </template>

      <!-- Title engine list -->
      <template v-else>
        <EmptyState
          v-if="!titleGroups.length"
          icon="favorites"
          :title="status ? t('maintenance.duplicates.favorites.empty') : t('maintenance.duplicates.favorites.hint')"
          :body="t('maintenance.duplicates.favorites.emptyBody')"
          :action-label="t('maintenance.duplicates.favorites.scan')"
          testid="dupfav-empty"
          @action="scan"
        />

        <template v-else>
          <DuplicateGroupCard
            v-for="group in titlePageGroups"
            :key="group.key"
            :title="groupTitle(group)"
            :muted="isIgnored(group)"
            :testid="`dupfav-group-${group.key}`"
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
                variant="outlined"
                size="sm"
                data-testid="dupfav-select-group"
                @click="toggleGroup(group)"
              >
                {{ t("maintenance.shared.select") }}
              </Button>
            </template>

            <DuplicateCopyRow
              v-for="item in group.items"
              :key="item.gid"
              :title="itemTitle(item)"
              :thumb="itemThumb(item)"
              :to="itemTo(item)"
              :href="isLocal(item) ? null : item.url"
              :tags="item.tags ?? []"
              :testid="`dupfav-item-${item.gid}`"
            >
              <template #leading>
                <Checkbox
                  :model-value="selected.includes(item.gid)"
                  :aria-label="t('maintenance.shared.select')"
                  :data-testid="`dupfav-select-${item.gid}`"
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
                <DuplicateBadge v-if="item.favcat != null">#{{ item.favcat }}</DuplicateBadge>
                <DuplicateBadge v-if="item.posted_at">{{ formatDate(item.posted_at) }}</DuplicateBadge>
                <DuplicateBadge v-if="item.file_size">{{ formatBytes(item.file_size) }}</DuplicateBadge>
              </template>
            </DuplicateCopyRow>
          </DuplicateGroupCard>

          <Pager
            v-if="titleGroups.length > TITLE_PAGE_SIZE"
            :page="page"
            :total-pages="titleTotalPages"
            testid="dupfav-pager"
            @update:page="goPage"
          />
        </template>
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
      testid="dupfav-confirm"
      @confirm="confirmRemove"
      @cancel="confirmOpen = false"
    />

    <!-- Content-engine delete confirm + result dialogs -->
    <DedupDeleteDialog
      :open="deleteDialogOpen"
      :targets="deleteTargets"
      :default-remove-favorite="true"
      :show-remove-favorite="true"
      :busy="deleting"
      testid="dupfav-content-delete-dialog"
      @confirm="confirmContentDelete"
      @cancel="deleteDialogOpen = false"
    />

    <DedupDeleteResultDialog
      :open="deleteResultOpen"
      :summary="deleteResultSummary"
      :titles="deleteResultTitles"
      :busy="deleting"
      testid="dupfav-content-delete-result"
      @close="deleteResultOpen = false"
      @open-duplicates="goLibraryDuplicates"
      @retry="retryContentDelete"
    />

    <ConfirmDialog
      :open="unfavDialogOpen"
      :title="t('maintenance.duplicates.content.unfavDialog.title')"
      :body="contentUnfavBody"
      :confirm-label="t('maintenance.duplicates.content.unfavDialog.confirm')"
      testid="dupfav-content-unfav-dialog"
      @confirm="confirmContentUnfav"
      @cancel="unfavDialogOpen = false; unfavTargets = []"
    />
  </section>
</template>

<style scoped>
.favdup {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.favdup__summary,
.favdup__tier-desc {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.favdup__stale {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
  padding: var(--gv-space-2) var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
  font: var(--gv-type-body-small);
}

.favdup__filters {
  flex-wrap: nowrap;
}

.favdup__filters :deep(.segmented) {
  min-width: max-content;
}

.favdup__error {
  margin: 0;
  color: var(--gv-color-error);
  font: var(--gv-type-body-small);
}

.favdup__progress {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
}

.favdup__progress-bar {
  display: block;
  height: var(--gv-space-1);
  overflow: hidden;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
}

.favdup__progress-fill {
  display: block;
  height: 100%;
  background: var(--gv-color-primary);
  transition: width var(--gv-motion-duration-medium) var(--gv-motion-ease-standard);
}

.favdup__progress-text {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.favdup__skeletons {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
}
</style>
