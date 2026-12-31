<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { onBeforeRouteLeave, useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Chip from "@/components/ui/Chip.vue";
import Dialog from "@/components/ui/Dialog.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import FilterButton from "@/components/ui/FilterButton.vue";
import Input from "@/components/ui/Input.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Pager from "@/components/ui/Pager.vue";
import SegmentedControl from "@/components/ui/SegmentedControl.vue";
import SelectionBar from "@/components/ui/SelectionBar.vue";
import Select from "@/components/ui/Select.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import ToolbarGroup from "@/components/ui/ToolbarGroup.vue";
import GalleryCard from "@/components/gallery/GalleryCard.vue";
import GalleryCollection from "@/components/gallery/GalleryCollection.vue";
import ViewModeToggle from "@/components/gallery/ViewModeToggle.vue";
import type { GalleryItem } from "@/api/library";
import {
  ONLINE_JUMP_VALUES,
  isValidCursor,
  isValidJump,
  isValidSeekDate,
  supportsSearchExtras,
  type OnlineJumpValue,
  type OnlineListType,
} from "@/api/eh";
import type { TagLike } from "@/components/tags/tag-utils";
import {
  createDownloadsInChunks,
  DOWNLOAD_BATCH_SIZE,
  type ChunkedDownloadResult,
} from "@/api/downloads";
import { fetchOnlineStatus } from "@/api/eh";
import { addFavoritesBatch, type FavoriteCategory } from "@/api/favorites";
import { useFavoritesStore } from "@/stores/favorites";
import { readDefaultQuality, useDownloadsStore } from "@/stores/downloads";
import { useUiStore } from "@/stores/ui";
import { useViewMode } from "@/composables/useViewMode";
import {
  DEFAULT_ONLINE_FILTERS,
  ONLINE_CATEGORIES,
  enabledCategories,
  filtersToQuery,
  hasFilterQuery,
  loadOnlineDefaults,
  normalizeFilters,
  parseFiltersFromQuery,
  readOnlineAutoLoad,
  RANGE_RUN_LIMIT,
  saveOnlineDefaults,
  toggleCategory,
  useOnlineStore,
  type OnlineCategory,
  type OnlineCursorState,
  type OnlineFilters,
} from "@/stores/online";
import OnlineExtraFilters from "./OnlineExtraFilters.vue";
import OnlineListRow from "./OnlineListRow.vue";
import OnlineStateNotice from "./OnlineStateNotice.vue";
import { categoryToken } from "./category";
import { ensureOnlineMessages } from "./messages";
import {
  ONLINE_TABLE_COLUMNS,
  appendEhTagQuery,
  normalizePosted,
  withUploader,
  withoutLanguageTags,
} from "./helpers";

ensureOnlineMessages();

const route = useRoute();
const router = useRouter();
const store = useOnlineStore();
const favorites = useFavoritesStore();
const downloads = useDownloadsStore();
const ui = useUiStore();
const { t } = useI18n();

const view = useViewMode("online", {
  allowed: ["grid", "list", "table"] as const,
  fallback: "list",
});

const filters = reactive<OnlineFilters>({ ...DEFAULT_ONLINE_FILTERS });
const term = ref("");
const filtersOpen = ref(true);
const skeletonCount = 6;

const tagMax = ref(4);
let media: MediaQueryList | null = null;

function syncCompact(event?: MediaQueryListEvent): void {
  const compact = event ? event.matches : Boolean(media?.matches);
  tagMax.value = compact ? 3 : 4;
}

const selected = ref<number[]>([]);
const batchBusy = ref(false);
const batchFavoriteOpen = ref(false);
const favoriteTarget = ref("0");
const favoriteCategories = ref<FavoriteCategory[]>([]);
const autoLoad = ref(readOnlineAutoLoad());
const supportsExtras = computed(() => supportsSearchExtras(filters.list));
const batchConfirmOpen = ref(false);
interface BatchSummary {
  total: number;
  submitted: number;
  skipped: number;
  gone: number;
  failed: number;
  unsubmitted: number;
  unconfirmed: number;
}

const batchSummary = ref<BatchSummary | null>(null);

const favoriteOptions = computed(() => {
  const source = favoriteCategories.value.length
    ? favoriteCategories.value
    : Array.from({ length: 10 }, (_, favcat) => ({ favcat, name: "" }));
  return source.map((folder) => ({
    value: String(folder.favcat),
    label: folder.name ? `${folder.name} #${folder.favcat}` : `#${folder.favcat}`,
  }));
});

const listOptions = computed<Array<{ value: OnlineListType; label: string }>>(() => [
  { value: "search", label: t("online.list.search") },
  { value: "popular", label: t("online.list.popular") },
  { value: "watched", label: t("online.list.watched") },
  { value: "toplist", label: t("online.list.toplist") },
]);

const toplistOptions = [
  { value: "11", label: t("online.toplist.11") },
  { value: "12", label: t("online.toplist.12") },
  { value: "13", label: t("online.toplist.13") },
  { value: "15", label: t("online.toplist.15") },
];

const ratingOptions = computed(() => [
  { value: "", label: t("online.ratingAny") },
  ...["2", "3", "4", "5"].map((value) => ({
    value,
    label: t("online.ratingAtLeast", { value }),
  })),
]);

const minRatingValue = computed({
  get: () => (filters.min_rating === null ? "" : String(filters.min_rating)),
  set: (value: string) => {
    apply({ min_rating: value ? Number(value) : null });
  },
});

const selectedCats = computed(() => new Set(enabledCategories(filters.category)));
const allSelected = computed(() => filters.category === 0);

const activeFilterCount = computed(
  () =>
    (filters.category > 0 ? 1 : 0) +
    (filters.min_rating !== null ? 1 : 0) +
    (filters.min_pages !== null || filters.max_pages !== null ? 1 : 0) +
    (filters.from || filters.to ? 1 : 0) +
    (filters.list !== "search" ? 1 : 0),
);

function categoryChipStyle(name: OnlineCategory): Record<string, string> {
  const token = categoryToken(name);
  return {
    "--chip-bg": `var(${token})`,
    "--chip-ink": `var(${token}-ink)`,
  };
}

function categoryLabel(name: OnlineCategory): string {
  return t(`online.categories.${name}`);
}

const cards = computed<GalleryItem[]>(() =>
  store.visibleItems.map((item) => {
    const favorite = favorites.entries[item.gid];
    const download = downloads.entries[item.gid];
    const tags = (item.tags ?? []).map((tag) => ({
      namespace: tag.namespace,
      name: tag.name,
      display: tag.display ?? null,
    }));
    return {
      id: item.gid,
      gid: item.gid,
      token: item.token,
      title: item.title,
      category: item.category,
      page_count: item.pages,
      cover_url: item.thumb ?? null,
      tags,
      tag_count: tags.length,
      uploader: item.uploader?.trim() || null,
      posted_at: normalizePosted(item.posted_text || item.posted),
      file_size: null,
      rating: item.rating ?? null,
      favorite: favorite ? favorite.favorited : Boolean(item.favorited),
      favorite_category: favorite ? favorite.favcat : (item.favcat ?? null),
      in_library: Boolean(item.in_library) || Boolean(download?.inLibrary),
      download_status:
        download && download.status !== "idle" ? download.status : (item.download_status ?? null),
    };
  }),
);

const collectionItems = computed<GalleryItem[]>(() => {
  if (view.mode.value !== "table") return cards.value;
  return cards.value.map((card) => {
    const tags = withoutLanguageTags(card.tags);
    return { ...card, tags, tag_count: tags.length };
  });
});

function isSelected(id: number): boolean {
  return selected.value.includes(id);
}

function onSelect(id: number, next: boolean): void {
  if (next) {
    if (!isSelected(id)) selected.value = [...selected.value, id];
    return;
  }
  selected.value = selected.value.filter((value) => value !== id);
}

const selectableGids = computed(() =>
  cards.value
    .filter((card) => card.token && !card.in_library)
    .map((card) => card.gid ?? card.id),
);

function selectAllLoaded(): void {
  selected.value = [...new Set([...selected.value, ...selectableGids.value])];
}

function clearSelection(): void {
  selected.value = [];
}

function selectedCards(): GalleryItem[] {
  const chosen = new Set(selected.value);
  return cards.value.filter((card) => card.gid !== null && chosen.has(card.gid) && card.token);
}

function tagFromChip(chip: HTMLElement): TagLike | null {
  const label = chip.getAttribute("aria-label") ?? chip.getAttribute("title") ?? "";
  const marker = label.lastIndexOf("：");
  const raw = (marker >= 0 ? label.slice(marker + 1) : label).trim();
  const separator = raw.indexOf(":");
  if (separator <= 0) return null;
  return { namespace: raw.slice(0, separator), name: raw.slice(separator + 1) };
}

function onTagSelect(tag: TagLike): void {
  const next = appendEhTagQuery(term.value || filters.q, tag);
  term.value = next;
  apply({ q: next });
}

function onUploaderSelect(name: string): void {
  const next = withUploader(filters.q, name);
  term.value = next;
  apply({ q: next });
}

const selectedCount = computed(() => selectedCards().length);
const selectedInLibrary = computed(
  () => selectedCards().filter((card) => card.in_library).length,
);

const gridAutoLoad = computed(() => {
  if (!autoLoad.value) return false;
  if (!store.rangeActive) return true;
  return !filters.from && !store.rangeCapped && store.visibleItems.length > 0;
});

const gridHasMore = computed(() => (store.rangeActive ? store.canLoadRange : store.hasMore));

const gridLoadMoreLabel = computed(() =>
  store.rangeActive && autoLoad.value ? t("online.range.continue") : "",
);

function onGridLoadMore(): void {
  if (store.rangeActive && !gridAutoLoad.value) void store.continueRange();
  else void store.loadMore();
}

const rangeFinishedEmpty = computed(
  () =>
    store.rangeActive &&
    !store.loading &&
    !store.error &&
    store.rangeDone !== null &&
    store.visibleItems.length === 0,
);

const rangeNotice = computed(() => {
  if (!store.rangeActive) return "";
  if (store.rangeDone === "nodate") return t("online.range.noDate");
  if (store.loading) return t("online.range.loading", { count: store.totalRequests + 1 });
  if (store.rangeCapped) {
    return filters.from
      ? t("online.range.notReached")
      : t("online.range.capped", { count: RANGE_RUN_LIMIT });
  }
  if (store.canLoadRange && filters.from && !store.running) return t("online.range.notReached");
  return "";
});

function onTagClickCapture(event: MouseEvent): void {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const chip = target.closest<HTMLElement>(".tag-chip");
  if (!chip || chip.closest(".online-row")) return;
  const tag = tagFromChip(chip);
  if (!tag) return;
  event.preventDefault();
  event.stopPropagation();
  onTagSelect(tag);
}

function routeFilters(): OnlineFilters {
  const fromQuery = parseFiltersFromQuery(route.query);
  const base = hasFilterQuery(route.query) ? DEFAULT_ONLINE_FILTERS : loadOnlineDefaults();
  return normalizeFilters({ ...base, ...fromQuery });
}

function routeCursor(next: OnlineFilters): OnlineCursorState {
  const query = route.query;
  const raw = (key: string): string => {
    const value = query[key];
    return typeof value === "string" ? value.trim() : "";
  };
  const out: OnlineCursorState = {};
  if (next.list === "toplist") {
    const page = Number.parseInt(raw("page"), 10);
    if (Number.isInteger(page) && page > 1 && page <= 200) {
      out.cursor = String(page - 1);
      out.direction = "next";
    }
  } else {
    const prev = raw("prev");
    const nextCursor = raw("next");
    if (prev && isValidCursor(prev, next.list)) {
      out.cursor = prev;
      out.direction = "prev";
    } else if (nextCursor && isValidCursor(nextCursor, next.list)) {
      out.cursor = nextCursor;
      out.direction = "next";
    }
  }
  if (!out.cursor) return out;
  const jump = raw("jump");
  const seek = raw("seek");
  if (jump && isValidJump(jump)) out.jump = jump;
  else if (seek && isValidSeekDate(seek)) out.seek = seek;
  return out;
}

function assignFilters(next: OnlineFilters): void {
  filters.q = next.q;
  filters.category = next.category;
  filters.min_rating = next.min_rating;
  filters.list = next.list;
  filters.tl = next.tl;
  filters.min_pages = next.min_pages;
  filters.max_pages = next.max_pages;
  filters.from = next.from;
  filters.to = next.to;
  term.value = next.q;
}

function cursorQuery(): Record<string, string> {
  const out: Record<string, string> = {};
  if (filters.list === "toplist") {
    const page = store.currentCursor ? Number(store.currentCursor) + 1 : 1;
    if (page > 1) out.page = String(page);
  } else if (store.currentCursor) {
    out[store.currentDirection === "prev" ? "prev" : "next"] = store.currentCursor;
  }
  if (store.jump) out.jump = store.jump;
  else if (store.seek) out.seek = store.seek;
  return out;
}

async function navigateCursor(action: Promise<boolean>): Promise<void> {
  const ok = await action;
  if (!ok) return;
  const target = { ...filtersToQuery(filters), ...cursorQuery() };
  if (!sameQuery(target)) await router.push({ name: "online", query: target });
}

const pagerPage = computed(() =>
  filters.list === "toplist" && store.currentCursor ? Number(store.currentCursor) + 1 : 1,
);

const jumpOptions = computed(() =>
  ONLINE_JUMP_VALUES.map((value) => ({
    value,
    label: t(`online.jump.preset.${value}`),
  })),
);
const jumpPreset = ref<OnlineJumpValue>("1m");
const seekDate = ref("");

function applyDateJump(): void {
  if (filters.list === "toplist") return;
  const value: { jump?: string; seek?: string } = seekDate.value
    ? { seek: seekDate.value }
    : { jump: jumpPreset.value };
  if (value.seek && !isValidSeekDate(value.seek)) {
    ui.info(t("online.jump.invalidDate"));
    return;
  }
  void navigateCursor(store.jumpDate(value));
}

function onPagerPage(page: number): void {
  if (filters.list === "toplist") {
    void navigateCursor(store.goToPage(page));
    return;
  }
  if (page <= 0) void navigateCursor(store.goPrev());
  else void navigateCursor(store.goNext());
}

function sameQuery(target: Record<string, string>): boolean {
  for (const key of Object.keys(target)) {
    const current = route.query[key];
    if (String(Array.isArray(current) ? current[0] : (current ?? "")) !== target[key]) return false;
  }
  for (const key of Object.keys(route.query)) {
    if (!(key in target) && route.query[key] !== undefined) return false;
  }
  return true;
}

function restoreScrollSoon(): void {
  const target = store.savedScroll();
  if (target <= 0) return;
  void nextTick(() => {
    window.requestAnimationFrame(() => window.scrollTo(0, target));
  });
}

function startWith(next: OnlineFilters, cursor: OnlineCursorState = {}): void {
  const resumed = store.start(next, cursor);
  if (resumed) restoreScrollSoon();
}

function apply(custom?: Partial<OnlineFilters>): void {
  const next = normalizeFilters({ ...filters, ...custom });
  saveOnlineDefaults(next);
  assignFilters(next);
  const target = filtersToQuery(next);
  if (!sameQuery(target)) {
    void router.push({ name: "online", query: target });
    return;
  }
  startWith(next);
}

function submit(): void {
  apply({ q: term.value });
}

function reset(): void {
  term.value = "";
  filtersOpen.value = true;
  apply({ ...DEFAULT_ONLINE_FILTERS });
}

function setList(list: OnlineListType): void {
  apply({ list, tl: list === "toplist" ? filters.tl : 15 });
}

function onToplist(value: string): void {
  apply({ tl: Number(value) });
}

function toggleCat(name: OnlineCategory): void {
  apply({ category: toggleCategory(filters.category, name) });
}

function selectAllCats(): void {
  apply({ category: 0 });
}

function batchDownload(): void {
  if (batchBusy.value) return;
  const count = selectedCards().length;
  if (!count) {
    ui.info(t("legacy.select"));
    return;
  }
  if (count > DOWNLOAD_BATCH_SIZE) batchConfirmOpen.value = true;
  else void submitBatchDownload();
}

async function splitForRetry(picked: GalleryItem[]) {
  const send: GalleryItem[] = [];
  const confirmed: number[] = [];
  const held: number[] = [];
  const unsure = picked.filter((card) => store.uncertain.has(card.gid as number));
  const statuses = unsure.length
    ? await fetchOnlineStatus(unsure.map((card) => card.gid as number))
    : [];
  const rows = new Map(statuses.map((row) => [row.gid, row]));
  downloads.syncLibrary(statuses);
  for (const row of statuses) {
    downloads.applySeed(row.gid, { status: row.download_status, inLibrary: row.in_library });
  }
  for (const card of picked) {
    const gid = card.gid as number;
    const before = store.uncertain.get(gid);
    if (!before) {
      send.push(card);
      continue;
    }
    const row = rows.get(gid);
    const status = row?.download_status ?? null;
    const active = status === "pending" || status === "downloading";
    if (active || (row?.in_library && !before.inLibrary)) {
      confirmed.push(gid);
    } else if (!before.warned) {
      before.warned = true;
      held.push(gid);
    } else {
      send.push(card);
    }
  }
  return { send, confirmed, held };
}

function dropSelected(gids: Iterable<number>): void {
  const gone = new Set(gids);
  selected.value = selected.value.filter((gid) => !gone.has(gid));
}

function summaryParts(summary: BatchSummary): string[] {
  const parts: Array<[number, string, string]> = [
    [summary.submitted, "online.batch.submitted", "count"],
    [summary.skipped, "legacy.dlSkippedCount", "count"],
    [summary.gone, "legacy.dlGoneCount", "count"],
    [summary.failed, "online.batch.failed", "count"],
    [summary.unsubmitted, "online.batch.unsubmitted", "count"],
    [summary.unconfirmed, "online.batch.unconfirmed", "count"],
  ];
  return parts.filter(([count]) => count > 0).map(([count, key]) => t(key, { count }));
}

async function submitBatchDownload(): Promise<void> {
  batchConfirmOpen.value = false;
  if (batchBusy.value) return;
  const picked = selectedCards();
  if (!picked.length) return;
  batchBusy.value = true;
  batchSummary.value = null;
  const version = store.listVersion;
  try {
    const { send, confirmed, held } = await splitForRetry(picked);
    const result: ChunkedDownloadResult = await createDownloadsInChunks({
      items: send.map((card) => ({
        gid: card.gid as number,
        token: card.token as string,
        title: card.title,
      })),
      quality: readDefaultQuality(),
    });
    for (const item of result.items) {
      if (!item.gid) continue;
      if (item.status === "queued" || item.status === "updated") {
        downloads.applySeed(item.gid, { status: "queued" });
        downloads.watch(item.gid);
      }
    }
    for (const gid of confirmed) store.uncertain.delete(gid);
    for (const card of send) {
      const gid = card.gid as number;
      if (result.requestFailedGids.includes(gid)) {
        store.uncertain.set(gid, {
          inLibrary: Boolean(card.in_library),
          warned: false,
        });
      } else if (!result.unsubmittedGids.includes(gid)) {
        store.uncertain.delete(gid);
      }
    }
    const summary: BatchSummary = {
      total: picked.length,
      submitted: result.submittedGids.length,
      skipped: result.skippedGids.length + confirmed.length,
      gone: result.goneGids.length,
      failed: result.failedGids.length,
      unsubmitted: result.unsubmittedGids.length,
      unconfirmed: held.length,
    };
    const keep = new Set([
      ...result.goneGids,
      ...result.failedGids,
      ...result.unsubmittedGids,
      ...held,
    ]);
    if (version === store.listVersion) {
      dropSelected(picked.map((card) => card.gid as number).filter((gid) => !keep.has(gid)));
    }
    if (keep.size) {
      batchSummary.value = summary;
      if (result.error) ui.error(result.error);
      return;
    }
    ui.success(summaryParts(summary).join(" · "));
  } catch (cause) {
    ui.error(cause instanceof Error ? cause.message : t("legacy.discoverError"));
  } finally {
    batchBusy.value = false;
  }
}

async function openBatchFavorite(): Promise<void> {
  if (!selectedCards().length) {
    ui.info(t("legacy.select"));
    return;
  }
  batchFavoriteOpen.value = true;
  if (!favoriteCategories.value.length) {
    try {
      favoriteCategories.value = await favorites.loadCategories();
    } catch {
      favoriteCategories.value = [];
    }
  }
  if (!favoriteOptions.value.some((option) => option.value === favoriteTarget.value)) {
    favoriteTarget.value = favoriteOptions.value[0]?.value ?? "0";
  }
}

async function submitBatchFavorite(): Promise<void> {
  if (batchBusy.value) return;
  const picked = selectedCards();
  if (!picked.length) {
    ui.info(t("legacy.select"));
    return;
  }
  const target = Number.parseInt(favoriteTarget.value, 10);
  if (!Number.isInteger(target) || target < 0 || target > 9) return;
  batchBusy.value = true;
  try {
    const result = await addFavoritesBatch(
      picked.map((card) => ({
        gid: card.gid as number,
        token: card.token as string,
        title: card.title,
      })),
      target,
    );
    for (const gid of result.successful_gids) {
      favorites.applyFavorite(gid, target);
    }
    ui.success(
      t("legacy.favAddBatch", {
        count: result.successful_gids.length || result.local_added || 0,
        failed: result.cloud_failed.length,
      }),
    );
    batchFavoriteOpen.value = false;
  } catch (cause) {
    ui.error(cause instanceof Error ? cause.message : t("legacy.favAddFail"));
  } finally {
    batchBusy.value = false;
  }
}

watch(
  () => route.query,
  () => {
    const next = routeFilters();
    assignFilters(next);
    startWith(next, routeCursor(next));
  },
  { immediate: true, deep: true },
);

watch(
  () => store.listVersion,
  () => {
    selected.value = [];
    batchSummary.value = null;
  },
);

onMounted(() => {
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    media = window.matchMedia("(max-width: 599px)");
    syncCompact();
    media.addEventListener?.("change", syncCompact);
  }
  if (store.items.length > 0) restoreScrollSoon();
});

onBeforeRouteLeave(() => {
  store.pause();
  store.saveScroll(window.scrollY);
  selected.value = [];
});

onBeforeUnmount(() => {
  media?.removeEventListener?.("change", syncCompact);
  store.saveScroll(window.scrollY);
});
</script>

<template>
  <section class="online" data-testid="online-view" @click.capture="onTagClickCapture">
    <PageHeader
      :title="t('online.title')"
      :subtitle="t('online.subtitle')"
      testid="online-header"
    />

    <form class="online__search-form" role="search" @submit.prevent="submit">
      <Toolbar testid="online-toolbar">
        <Input
          v-model="term"
          class="online__search"
          icon="search"
          :placeholder="t('online.searchPlaceholder')"
          :aria-label="t('online.searchLabel')"
          :clear-label="t('online.clearSearch')"
          clearable
          data-testid="online-search"
          @enter="submit"
        />
        <Button type="submit" variant="filled" data-testid="online-submit">
          {{ t("online.search") }}
        </Button>
        <ToolbarGroup end>
          <FilterButton
            :count="activeFilterCount"
            :label="t('online.filter')"
            :aria-expanded="filtersOpen"
            data-testid="online-filter-button"
            @click="filtersOpen = !filtersOpen"
          />
          <ViewModeToggle
            :model-value="view.mode.value"
            :options="view.available.value"
            @update:model-value="view.setMode"
          />
        </ToolbarGroup>
      </Toolbar>
    </form>

    <div
      v-show="filtersOpen"
      class="online__filters"
      role="group"
      :aria-label="t('online.filtersLabel')"
      data-testid="online-filters-row"
    >
      <SegmentedControl
        :model-value="filters.list"
        :options="listOptions"
        :label="t('online.listLabel')"
        size="sm"
        testid="online-list-types"
        @change="(value: string) => setList(value as OnlineListType)"
      />
      <Select
        class="online__select"
        size="sm"
        :model-value="minRatingValue"
        :options="ratingOptions"
        :aria-label="t('online.minRating')"
        data-testid="online-min-rating"
        @update:model-value="(value: string) => apply({ min_rating: value ? Number(value) : null })"
      />
      <Select
        v-if="filters.list === 'toplist'"
        class="online__select"
        size="sm"
        :model-value="String(filters.tl)"
        :options="toplistOptions"
        :aria-label="t('online.toplist.label')"
        data-testid="online-toplists"
        @update:model-value="onToplist"
      />
      <Chip
        class="online__cat-chip"
        :label="t('online.categoriesAll')"
        :selected="allSelected"
        data-testid="online-cat-all"
        @click="selectAllCats"
      />
      <Chip
        v-for="name in ONLINE_CATEGORIES"
        :key="name"
        class="online__cat-chip"
        :label="categoryLabel(name)"
        :selected="selectedCats.has(name)"
        :style="categoryChipStyle(name)"
        :data-testid="`online-cat-${name}`"
        @click="toggleCat(name)"
      />
    </div>

    <OnlineExtraFilters
      v-show="filtersOpen"
      :filters="filters"
      :disabled="!supportsExtras"
      @apply="apply"
    />

    <p v-if="filters.category > 0" class="online__mask" data-testid="online-mask">
      {{ t("online.mask", { mask: filters.category }) }}
    </p>

    <div v-if="cards.length" class="online__select-all">
      <Button
        variant="outlined"
        :disabled="!selectableGids.length"
        data-testid="online-select-all"
        @click="selectAllLoaded"
      >
        {{ t("online.selectAllLoaded", { count: selectableGids.length }) }}
      </Button>
    </div>

    <div
      v-if="batchSummary"
      class="online__notice"
      role="status"
      data-testid="online-batch-summary"
      :data-total="batchSummary.total"
      :data-submitted="batchSummary.submitted"
      :data-skipped="batchSummary.skipped"
      :data-gone="batchSummary.gone"
      :data-failed="batchSummary.failed"
      :data-unsubmitted="batchSummary.unsubmitted"
      :data-unconfirmed="batchSummary.unconfirmed"
    >
      <p>
        {{ t("online.batch.total", { count: batchSummary.total }) }}
        {{ summaryParts(batchSummary).join(" · ") }}
      </p>
      <p>{{ t("online.batch.kept") }}</p>
      <p v-if="batchSummary.unconfirmed" data-testid="online-batch-unconfirmed">
        {{ t("online.batch.checkFirst", { count: batchSummary.unconfirmed }) }}
      </p>
    </div>

    <p v-if="rangeNotice" class="online__notice" role="status" data-testid="online-range-notice">
      {{ rangeNotice }}
    </p>

    <SelectionBar
      v-if="selectedCount > 0"
      testid="online-selected-count"
      :count="selectedCount"
      :label="t('online.selectedCount', { count: selectedCount })"
      :clear-label="t('online.clearSelection')"
      @clear="clearSelection"
    >
      <Button
        variant="outlined"
        :loading="batchBusy"
        data-testid="online-batch-download"
        @click="batchDownload"
      >
        {{ t("legacy.discoverBatchDl") }}{{ selectedCount ? ` (${selectedCount})` : "" }}
      </Button>
      <Button
        variant="outlined"
        :disabled="batchBusy"
        data-testid="online-batch-favorite"
        @click="openBatchFavorite"
      >
        {{ t("legacy.discoverBatchFav") }}{{ selectedCount ? ` (${selectedCount})` : "" }}
      </Button>
    </SelectionBar>

    <template v-if="store.problem" />

    <div v-else-if="store.initialLoading" class="online__skeletons" aria-hidden="true">
      <Skeleton v-for="index in skeletonCount" :key="index" variant="list" />
    </div>

    <ErrorState
      v-else-if="store.error && store.items.length === 0"
      :title="t('online.loadFailed')"
      :body="store.error"
      :retry-label="t('online.retry')"
      testid="online-error"
      @retry="store.retry"
    />

    <OnlineStateNotice
      v-else-if="store.state !== 'ok' && store.state !== 'empty'"
      :state="store.state"
      @retry="store.retry"
    />

    <EmptyState
      v-else-if="rangeFinishedEmpty"
      :title="t('online.range.empty')"
      :body="t('online.range.emptyBody')"
      :action-label="t('online.reset')"
      testid="online-range-empty"
      @action="reset"
    />

    <template v-else-if="store.state === 'empty' || (store.items.length === 0 && !store.loading)">
      <GalleryCollection
        v-if="view.mode.value === 'table'"
        :items="[]"
        mode="table"
        :columns="ONLINE_TABLE_COLUMNS"
        source="online"
        testid="online-grid"
      />
      <EmptyState
        :title="t('online.emptyTitle')"
        :body="t('online.emptyBody')"
        :action-label="t('online.reset')"
        testid="online-empty"
        @action="reset"
      />
    </template>

    <GalleryCollection
      v-else
      :items="collectionItems"
      :mode="view.mode.value"
      :columns="ONLINE_TABLE_COLUMNS"
      source="online"
      :selectable="true"
      :selected="selected"
      :loading="store.loading"
      :has-more="gridHasMore"
      :auto-load="gridAutoLoad"
      :load-more-label="gridLoadMoreLabel"
      :error="store.error"
      :total="store.visibleItems.length"
      testid="online-grid"
      @load-more="onGridLoadMore"
      @retry="store.retry"
      @select="onSelect"
    >
      <template #card="{ item }">
        <div class="online__card" data-testid="online-card" :data-gid="item.gid">
          <OnlineListRow
            v-if="view.mode.value === 'list'"
            :item="item"
            :selected="isSelected(item.id)"
            :tag-max="tagMax"
            :uploader-clickable="supportsExtras"
            @uploader="onUploaderSelect"
            @select="onSelect"
            @tag="onTagSelect"
          />
          <GalleryCard
            v-else
            :item="item"
            variant="grid"
            source="online"
            :selectable="true"
            :selected="isSelected(item.id)"
            @select="onSelect"
          />
        </div>
      </template>
    </GalleryCollection>

    <OnlineStateNotice
      v-if="store.appendState"
      :state="store.appendState"
      @retry="store.retry"
    />

    <Pager
      v-if="
        !store.rangeActive &&
        !store.problem &&
        !store.initialLoading &&
        store.state !== 'error' &&
        (store.items.length > 0 || store.hasPrev || store.hasMore)
      "
      :page="pagerPage"
      :total-pages="filters.list === 'toplist' ? 200 : 0"
      :has-prev="filters.list === 'toplist' ? undefined : store.hasPrev"
      :has-next="filters.list === 'toplist' ? undefined : store.hasMore"
      :disabled="store.initialLoading"
      testid="online-pager"
      @update:page="onPagerPage"
    >
      <template v-if="filters.list !== 'toplist'" #date-jump>
        <form
          v-if="store.hasPrev || store.hasMore"
          class="online__date-jump"
          @submit.prevent="applyDateJump"
        >
          <Select
            class="online__jump-preset"
            size="sm"
            :model-value="jumpPreset"
            :options="jumpOptions"
            :label="t('online.jump.presetLabel')"
            data-testid="online-jump-preset"
            @update:model-value="jumpPreset = $event as OnlineJumpValue"
          />
          <input
            v-model="seekDate"
            class="online__date-input"
            type="date"
            :aria-label="t('online.jump.dateLabel')"
            data-testid="online-date-input"
          />
          <Button variant="outlined" type="submit" data-testid="online-date-jump">
            {{ t("online.jump.apply") }}
          </Button>
        </form>
      </template>
    </Pager>

    <Dialog
      :open="batchConfirmOpen"
      :title="t('online.batch.confirmTitle')"
      testid="online-batch-download-dialog"
      @close="batchConfirmOpen = false"
    >
      <p class="online__favorite-count">
        {{ t("online.batch.confirmBody", { total: selectedCount, inLibrary: selectedInLibrary }) }}
      </p>
      <template #footer>
        <Button variant="text" type="button" @click="batchConfirmOpen = false">
          {{ t("legacy.cancel") }}
        </Button>
        <Button type="button" data-testid="online-batch-download-confirm" @click="submitBatchDownload">
          {{ t("online.batch.confirm") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="batchFavoriteOpen"
      :title="t('legacy.favAddTitle')"
      testid="online-batch-favorite-dialog"
      @close="batchFavoriteOpen = false"
    >
      <div class="online__favorite-form">
        <p class="online__favorite-count">
          {{ t("online.selectedCount", { count: selectedCount }) }}
        </p>
        <Select
          :model-value="favoriteTarget"
          :options="favoriteOptions"
          :label="t('legacy.favMoveTarget')"
          data-testid="online-batch-favorite-target"
          @update:model-value="favoriteTarget = $event"
        />
      </div>
      <template #footer>
        <Button variant="text" type="button" @click="batchFavoriteOpen = false">
          {{ t("legacy.cancel") }}
        </Button>
        <Button
          type="button"
          :loading="batchBusy"
          data-testid="online-batch-favorite-confirm"
          @click="submitBatchFavorite"
        >
          {{ t("legacy.favAddConfirm") }}
        </Button>
      </template>
    </Dialog>
  </section>
</template>

<style scoped>
.online {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.online__search-form {
  display: block;
  width: 100%;
}

.online__search {
  flex: 1 1 240px;
  min-width: 180px;
}

.online__filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
}

.online__select {
  flex: none;
  width: 150px;
}

.online__date-jump {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
}

.online__jump-preset {
  width: 130px;
}

.online__date-input {
  height: var(--gv-size-control-sm, var(--gv-size-control-md));
  padding: 0 var(--gv-space-2);
  border: 1px solid var(--gv-color-outline);
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-surface-container-lowest);
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-medium);
}

.online__filters :deep(.chip--selected) {
  border-color: transparent;
  background: var(--chip-bg, var(--gv-color-secondary-container));
  color: var(--chip-ink, var(--gv-color-on-secondary-container));
}

.online__select-all {
  display: flex;
}

.online__notice {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-medium);
}

.online__notice p {
  margin: 0;
}

.online__mask {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.online__skeletons {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
}

.online__card {
  height: 100%;
  min-width: 0;
}

.online__favorite-form {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.online__favorite-count {
  margin: 0;
}

@media (max-width: 599.98px) {
  .online__search {
    flex: 1 1 100%;
    min-width: 0;
  }

  .online__select {
    width: 132px;
  }
}

@media (min-width: 840px) {
  .online {
    gap: var(--gv-space-5);
  }
}
</style>
