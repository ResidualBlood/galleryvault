<script setup lang="ts">
/**
 * Home / browse page (DESIGN.md C19).
 *
 * PageHeader (real library count) → real EH category quick-filter pills →
 * continue reading strip (hidden scrollbar + desktop smooth scroll arrows +
 * mobile swipe, amber progress bar, 1-based page + relative time) →
 * OnlineContinue → recently added collection (adaptive grid / list / table) →
 * BrowseTagOverview.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave, RouterLink, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import IconButton from "@/components/ui/IconButton.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import GalleryCollection from "@/components/gallery/GalleryCollection.vue";
import ViewModeToggle from "@/components/gallery/ViewModeToggle.vue";
import {
  BROWSE_TABLE_COLUMNS,
  orderByFor,
  type SortState,
  type TableColumn,
} from "@/components/gallery/table-columns";
import OnlineContinue from "@/views/history/online/OnlineContinue.vue";
import BrowseTagOverview from "./extra/BrowseTagOverview.vue";
import { ensureLibraryMessages } from "@/views/library/messages";
import { useViewMode } from "@/composables/useViewMode";
import {
  fetchHistory,
  fetchRandomGallery,
  galleryThumbUrl,
  type HistoryItem,
} from "@/api/library";
import { displayPageNumber, progressPercent, useLibraryStore } from "@/stores/library";
import { useSettingsStore } from "@/stores/settings";
import { useUiStore } from "@/stores/ui";

ensureLibraryMessages();

/** Real backend EH CATEGORIES enum (backend/galleryvault/metadata/sidecar.py). */
const QUICK_CATEGORIES: ReadonlyArray<{ value: string; key: string }> = [
  { value: "", key: "all" },
  { value: "doujinshi", key: "catDoujinshi" },
  { value: "manga", key: "catManga" },
  { value: "artistcg", key: "catArtistcg" },
  { value: "gamecg", key: "catGamecg" },
  { value: "western", key: "catWestern" },
  { value: "non-h", key: "catNonH" },
  { value: "image_set", key: "catImageSet" },
  { value: "cosplay", key: "catCosplay" },
  { value: "asianporn", key: "catAsianporn" },
  { value: "misc", key: "catMisc" },
];

const { t } = useI18n();
const router = useRouter();
const store = useLibraryStore();
const settings = useSettingsStore();
const ui = useUiStore();

const view = useViewMode("browse", {
  allowed: ["grid", "list", "table"] as const,
  fallback: "grid",
});

const activeCategory = ref("");
const history = ref<HistoryItem[]>([]);
const historyLoading = ref(true);
const sort = ref<SortState | null>(null);
const continueTrack = ref<HTMLElement | null>(null);
const canScrollPrev = ref(false);
const canScrollNext = ref(false);
const randomBusy = ref(false);
let historyController: AbortController | null = null;
let continueResizeObserver: ResizeObserver | null = null;

const latestTotal = computed(() => store.total);
const totalBooksLabel = computed(() =>
  store.total > 0 ? t("library.page.totalBooks", { n: store.total }) : "",
);

function queryFor(orderBy: string | null, category = activeCategory.value) {
  return {
    page_size: settings.pageSize,
    tags_limit: 0,
    ...(category ? { category } : {}),
    ...(orderBy ? { order_by: orderBy } : {}),
  };
}

function categoryPillLabel(item: { value: string; key: string }): string {
  return item.value === "" ? t("library.home.allCategories") : t(`legacy.${item.key}`);
}

function selectCategory(category: string): void {
  if (activeCategory.value === category) return;
  activeCategory.value = category;
  const orderBy = sort.value
    ? orderByFor(
        BROWSE_TABLE_COLUMNS.find((c) => c.key === sort.value?.key) ?? BROWSE_TABLE_COLUMNS[0],
        sort.value.direction,
      )
    : null;
  store.start(queryFor(orderBy, category), settings.pageSize);
}

async function openRandom(): Promise<void> {
  if (randomBusy.value) return;
  randomBusy.value = true;
  try {
    const picked = await fetchRandomGallery();
    if (picked?.id) {
      await router.push({ name: "gallery", params: { id: picked.id } });
    } else {
      ui.info(t("legacy.noGalleries"));
    }
  } catch (caught) {
    ui.error(caught instanceof Error ? caught.message : t("legacy.error"));
  } finally {
    randomBusy.value = false;
  }
}

async function loadHistory(): Promise<void> {
  historyController?.abort();
  historyController = new AbortController();
  historyLoading.value = true;
  try {
    const data = await fetchHistory(1, 10, historyController.signal);
    history.value = data.items ?? [];
  } catch (caught) {
    if (caught instanceof DOMException && caught.name === "AbortError") return;
    history.value = [];
  } finally {
    historyLoading.value = false;
  }
  await nextTick();
  updateContinueScrollState();
}

watch(continueTrack, (el) => {
  continueResizeObserver?.disconnect();
  continueResizeObserver = null;
  if (el && typeof ResizeObserver !== "undefined") {
    continueResizeObserver = new ResizeObserver(() => updateContinueScrollState());
    continueResizeObserver.observe(el);
  }
  updateContinueScrollState();
});

function updateContinueScrollState(): void {
  const el = continueTrack.value;
  if (!el) {
    canScrollPrev.value = false;
    canScrollNext.value = false;
    return;
  }
  canScrollPrev.value = el.scrollLeft > 4;
  canScrollNext.value = el.scrollLeft + el.clientWidth < el.scrollWidth - 4;
}

function scrollContinue(direction: -1 | 1): void {
  const el = continueTrack.value;
  if (!el) return;
  const distance = Math.max(240, Math.round(el.clientWidth * 0.72));
  el.scrollBy({ left: direction * distance, behavior: "smooth" });
}

function onSort(column: TableColumn, direction: "asc" | "desc"): void {
  const mapped = orderByFor(column, direction);
  if (!mapped) return;
  sort.value = { key: column.key, direction };
  store.start(queryFor(mapped));
}

function historyTitle(item: HistoryItem): string {
  return item.display_title || item.title || `#${item.gallery_id}`;
}

function historyProgress(item: HistoryItem): number {
  return progressPercent(item.current_page, item.total_pages);
}

function historyPageText(item: HistoryItem): string {
  const page = displayPageNumber(item.current_page, item.total_pages);
  return item.total_pages > 0 ? `P.${page} / ${item.total_pages}` : `P.${page}`;
}

function relativeTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const time = new Date(iso).getTime();
  if (Number.isNaN(time)) return "";
  const diffMin = Math.max(0, Math.floor((Date.now() - time) / 60000));
  if (diffMin < 2) return t("library.continueReading.justNow");
  if (diffMin < 60) return t("library.continueReading.minutesAgo", { n: diffMin });
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 24) return t("library.continueReading.hoursAgo", { n: diffHours });
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays === 1) return t("library.continueReading.yesterday");
  if (diffDays < 30) return t("library.continueReading.daysAgo", { n: diffDays });
  const d = new Date(time);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${pad(d.getDate())}`;
}

function thumbFor(item: HistoryItem): string {
  return galleryThumbUrl(item.gallery_id);
}

function hideBroken(event: Event): void {
  (event.target as HTMLImageElement).style.display = "none";
}

function restoreScrollSoon(): void {
  if (!store.items.length) return;
  const target = store.savedScroll();
  if (target <= 0) return;
  void nextTick(() => {
    window.requestAnimationFrame(() => {
      window.scrollTo(0, target);
    });
  });
}

onMounted(() => {
  store.start(queryFor(null), settings.pageSize);
  restoreScrollSoon();
  void loadHistory();
  window.addEventListener("resize", updateContinueScrollState);
});

onBeforeRouteLeave(() => {
  store.saveScroll(window.scrollY);
});

onBeforeUnmount(() => {
  historyController?.abort();
  continueResizeObserver?.disconnect();
  continueResizeObserver = null;
  window.removeEventListener("resize", updateContinueScrollState);
  store.saveScroll(window.scrollY);
});
</script>

<template>
  <section class="browse" data-testid="browse-view">
    <PageHeader
      :title="t('library.home.title')"
      :count="totalBooksLabel"
      :count-label="totalBooksLabel"
      testid="browse-header"
    >
      <template #actions>
        <Button
          class="browse__random-btn"
          variant="tonal"
          size="sm"
          icon="random"
          :loading="randomBusy"
          data-testid="browse-random"
          @click="openRandom"
        >
          {{ t("app.actions.random") }}
        </Button>
      </template>
    </PageHeader>

    <div
      class="browse__categories"
      role="group"
      :aria-label="t('library.page.categoryLabel')"
      data-testid="browse-categories"
    >
      <Button
        v-for="cat in QUICK_CATEGORIES"
        :key="cat.value || 'all'"
        size="sm"
        class="browse__cat-pill"
        :variant="activeCategory === cat.value ? 'filled' : 'outlined'"
        :aria-pressed="activeCategory === cat.value"
        :data-category="cat.value || 'all'"
        @click="selectCategory(cat.value)"
      >
        {{ categoryPillLabel(cat) }}
      </Button>
    </div>

    <section
      v-if="history.length || historyLoading"
      class="browse__section"
      data-testid="continue-reading"
    >
      <div class="browse__section-head">
        <h2 class="browse__section-title">{{ t("library.continueReading.title") }}</h2>
        <div class="browse__section-controls">
          <RouterLink class="browse__link" to="/history">
            {{ t("library.continueReading.viewAll") }}
          </RouterLink>
          <div v-if="history.length > 2" class="browse__arrows">
            <IconButton
              name="chevron-left"
              size="sm"
              :label="t('library.home.scrollPrev')"
              :disabled="!canScrollPrev"
              data-testid="continue-prev"
              @click="scrollContinue(-1)"
            />
            <IconButton
              name="chevron-right"
              size="sm"
              :label="t('library.home.scrollNext')"
              :disabled="!canScrollNext"
              data-testid="continue-next"
              @click="scrollContinue(1)"
            />
          </div>
        </div>
      </div>

      <div v-if="historyLoading" class="browse__continue">
        <Skeleton v-for="index in 5" :key="index" variant="card" />
      </div>
      <div
        v-else
        ref="continueTrack"
        class="browse__continue"
        @scroll.passive="updateContinueScrollState"
      >
        <article
          v-for="item in history"
          :key="item.gallery_id"
          class="continue-card"
          :data-testid="`continue-${item.gallery_id}`"
        >
          <RouterLink
            class="continue-card__cover"
            :to="{ name: 'reader', params: { id: item.gallery_id, page: item.current_page } }"
            :aria-label="`${historyTitle(item)} ${historyPageText(item)}`"
          >
            <img
              class="continue-card__image"
              :src="thumbFor(item)"
              :alt="historyTitle(item)"
              loading="lazy"
              decoding="async"
              @error="hideBroken"
            />
            <span class="continue-card__progress" aria-hidden="true">
              <span
                class="continue-card__progress-fill"
                :style="{ width: `${historyProgress(item)}%` }"
              />
            </span>
          </RouterLink>
          <RouterLink
            class="continue-card__title"
            :to="{ name: 'gallery', params: { id: item.gallery_id } }"
            :title="historyTitle(item)"
          >
            {{ historyTitle(item) }}
          </RouterLink>
          <div class="continue-card__meta">
            <span class="continue-card__page">
              {{ historyPageText(item) }} · {{ historyProgress(item) }}%
            </span>
            <span v-if="relativeTime(item.last_read_at)" class="continue-card__time">
              {{ relativeTime(item.last_read_at) }}
            </span>
          </div>
        </article>
      </div>
    </section>

    <OnlineContinue class="browse__section" />

    <section class="browse__section browse__latest">
      <div class="browse__section-head">
        <h2 class="browse__section-title">
          {{ t("library.home.latest") }}
          <span v-if="latestTotal" class="browse__count">{{ latestTotal }}</span>
        </h2>
        <ViewModeToggle
          :model-value="view.mode.value"
          :options="view.available.value"
          @update:model-value="view.setMode"
        />
      </div>

      <div v-if="store.initialLoading" class="browse__skeletons" aria-hidden="true">
        <Skeleton v-for="index in 12" :key="index" variant="card" />
      </div>

      <ErrorState
        v-else-if="store.error && store.items.length === 0"
        :title="t('common.errorTitle')"
        :body="store.error"
        :retry-label="t('common.retry')"
        @retry="store.retry"
      />

      <div v-else-if="!store.items.length" class="browse__empty">
        <!-- C18: an empty table keeps its header (only the table view). -->
        <GalleryCollection
          v-if="view.mode.value === 'table'"
          :items="[]"
          mode="table"
          :columns="BROWSE_TABLE_COLUMNS"
          :sort="sort"
          testid="browse-grid"
          @sort="onSort"
        />
        <EmptyState
          :title="t('library.page.emptyTitle')"
          :body="t('legacy.noGalleries')"
          testid="browse-empty"
        />
      </div>

      <GalleryCollection
        v-else
        :items="store.items"
        :mode="view.mode.value"
        :columns="BROWSE_TABLE_COLUMNS"
        :sort="sort"
        :loading="store.loading"
        :has-more="store.hasMore"
        :error="store.error"
        :failures="store.failures"
        :total="store.total"
        testid="browse-grid"
        @load-more="store.loadMore"
        @retry="store.retry"
        @sort="onSort"
      />
    </section>

    <BrowseTagOverview class="browse__section" />
  </section>
</template>

<style scoped>
.browse {
  --gv-table-head-top: var(--gv-size-topbar);

  display: flex;
  flex-direction: column;
  gap: var(--gv-space-5);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.browse__categories {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: var(--gv-space-2);
  overflow-x: auto;
  scrollbar-width: none;
  padding-bottom: 2px;
}

.browse__categories::-webkit-scrollbar {
  display: none;
}

.browse__cat-pill {
  flex: none;
  white-space: nowrap;
}

.browse__section {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.browse__section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.browse__latest > .browse__section-head {
  position: sticky;
  top: var(--gv-size-topbar);
  z-index: 6;
  padding-block: var(--gv-space-2);
  background: var(--gv-color-background);
}

.browse__random-btn {
  display: inline-flex;
}

@media (min-width: 840px) {
  .browse__random-btn {
    display: none;
  }
}

.browse__section-title {
  display: flex;
  align-items: baseline;
  gap: var(--gv-space-2);
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-medium);
}

.browse__count {
  padding: 2px var(--gv-space-2);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-container-high);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.browse__section-controls {
  display: flex;
  align-items: center;
  gap: var(--gv-space-3);
}

.browse__link {
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-large);
  text-decoration: none;
  white-space: nowrap;
}

.browse__link:hover {
  text-decoration: underline;
}

.browse__arrows {
  display: none;
  align-items: center;
  gap: var(--gv-space-1);
}

/* Hidden scrollbar + touch swipe + desktop smooth scroll arrows. */
.browse__continue {
  display: grid;
  grid-auto-columns: 164px;
  grid-auto-flow: column;
  gap: var(--gv-space-3);
  overflow-x: auto;
  overscroll-behavior-x: contain;
  scroll-snap-type: x proximity;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}

.browse__continue::-webkit-scrollbar {
  display: none;
}

.continue-card {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  min-width: 164px;
  padding: var(--gv-space-2);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
  box-shadow: var(--gv-elev-1);
  scroll-snap-align: start;
  transition:
    border-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard),
    box-shadow var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.continue-card:hover {
  border-color: var(--gv-color-outline);
  box-shadow: var(--gv-elev-2);
}

.continue-card__cover {
  position: relative;
  display: block;
  aspect-ratio: var(--gv-size-card-cover-aspect);
  overflow: hidden;
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container-highest);
}

.continue-card__image {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.continue-card__progress {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  height: 4px;
  background: color-mix(in srgb, var(--gv-color-scrim) 55%, transparent);
}

.continue-card__progress-fill {
  display: block;
  height: 100%;
  background: var(--gv-color-primary);
}

.continue-card__title {
  display: -webkit-box;
  min-height: calc(var(--gv-type-title-small-line) * 2);
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
  text-decoration: none;
}

.continue-card__title:hover {
  color: var(--gv-color-primary-text);
}

.continue-card__meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.continue-card__page {
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-small);
}

.continue-card__time {
  overflow: hidden;
  text-overflow: ellipsis;
}

.browse__empty {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
}

.browse__skeletons {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(152px, 1fr));
  gap: var(--gv-space-3);
}

@media (min-width: 600px) {
  .browse__arrows {
    display: inline-flex;
  }
}

@media (min-width: 840px) {
  .browse {
    gap: var(--gv-space-6);
  }

  .browse__continue {
    grid-auto-columns: 184px;
  }
}
</style>
