<script lang="ts">
const savedScrollByPath = new Map<string, number>();
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Chip from "@/components/ui/Chip.vue";
import Dialog from "@/components/ui/Dialog.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Input from "@/components/ui/Input.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Pager from "@/components/ui/Pager.vue";
import Select from "@/components/ui/Select.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import ToolbarGroup from "@/components/ui/ToolbarGroup.vue";
import { ApiError } from "@/api/client";
import { apiErrorCode } from "@/api/errors";
import {
  createSeries,
  fetchSeries,
  fetchSeriesTombstones,
  rebuildSeries,
  revokeSeriesTombstone,
  type SeriesCategory,
  type SeriesSort,
  type SeriesSummary,
  type SeriesTombstone,
} from "@/api/series";
import { formatDate } from "@/stores/library";
import { useSettingsStore } from "@/stores/settings";
import { useUiStore } from "@/stores/ui";
import SeriesCard from "./SeriesCard.vue";
import { ensureSeriesMessages } from "./messages";

ensureSeriesMessages();

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const settings = useSettingsStore();
const ui = useUiStore();

const items = ref<SeriesSummary[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(24);
const searchInput = ref("");
const loading = ref(true);
const error = ref("");
const busy = ref(false);

let controller: AbortController | null = null;

function firstQueryValue(value: unknown): string {
  if (Array.isArray(value)) return value[0] ?? "";
  return typeof value === "string" ? value : "";
}

function clampPage(value: unknown): number {
  const parsed = Number.parseInt(firstQueryValue(value), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 1;
}

function parseCategory(query: Record<string, unknown>): SeriesCategory {
  const raw = firstQueryValue(query.category);
  if (raw === "comics" || raw === "other" || raw === "all") return raw;
  if (firstQueryValue(query.show_all) === "1") return "all";
  return "comics";
}

function parseSort(query: Record<string, unknown>): SeriesSort {
  const raw = firstQueryValue(query.sort);
  if (raw === "updated" || raw === "count" || raw === "name") return raw;
  return "updated";
}

const activeQuery = computed(() => firstQueryValue(route.query.q).trim());
const activeCategory = computed<SeriesCategory>(() =>
  parseCategory(route.query as Record<string, unknown>),
);
const activeSort = computed<SeriesSort>(() =>
  parseSort(route.query as Record<string, unknown>),
);
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));

const categoryOptions = computed<Array<{ value: SeriesCategory; label: string }>>(() => [
  { value: "comics", label: t("seriesPage.categoryComics") },
  { value: "other", label: t("seriesPage.categoryOther") },
  { value: "all", label: t("seriesPage.categoryAll") },
]);

const sortOptions = computed<Array<{ value: SeriesSort; label: string }>>(() => [
  { value: "updated", label: t("seriesPage.sortUpdated") },
  { value: "count", label: t("seriesPage.sortCount") },
  { value: "name", label: t("seriesPage.sortName") },
]);

function message(cause: unknown): string {
  if (cause instanceof ApiError || cause instanceof Error) return cause.message;
  return String(cause);
}

function buildQuery(patch: Record<string, string> = {}): Record<string, string> {
  const base: Record<string, string> = {
    q: activeQuery.value,
    category: activeCategory.value === "comics" ? "" : activeCategory.value,
    sort: activeSort.value === "updated" ? "" : activeSort.value,
    page: page.value > 1 ? String(page.value) : "",
  };
  const merged = { ...base, ...patch };
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(merged)) {
    if (value) out[key] = value;
  }
  return out;
}

async function restoreScrollIfReturning(fullPath: string): Promise<void> {
  const saved = savedScrollByPath.get(fullPath);
  if (saved === undefined) return;
  savedScrollByPath.delete(fullPath);
  if (!window.history.state?.forward) return;
  await nextTick();
  window.scrollTo(0, saved);
}

async function load(): Promise<void> {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  loading.value = true;
  error.value = "";
  const currentPath = route.fullPath;
  searchInput.value = activeQuery.value;
  page.value = clampPage(route.query.page ?? "");
  pageSize.value = settings.pageSize || 24;
  try {
    const data = await fetchSeries(
      {
        page: page.value,
        page_size: pageSize.value,
        q: activeQuery.value,
        category: activeCategory.value,
        sort: activeSort.value,
      },
      current.signal,
    );
    if (controller !== current) return;
    pageSize.value = data.page_size || pageSize.value;
    const rows = data.items ?? [];
    const totalCount = data.total ?? rows.length;
    if (totalCount > 0 && rows.length === 0) {
      const lastPage = Math.max(1, Math.ceil(totalCount / pageSize.value));
      if (lastPage !== page.value) {
        void router.replace({
          name: "series",
          query: buildQuery({ page: lastPage > 1 ? String(lastPage) : "" }),
        });
        return;
      }
    }
    items.value = rows;
    total.value = totalCount;
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") return;
    if (controller !== current) return;
    error.value = message(cause);
    items.value = [];
    total.value = 0;
  } finally {
    if (controller === current) loading.value = false;
  }
  if (!error.value && currentPath === route.fullPath) {
    await restoreScrollIfReturning(currentPath);
  }
}

function rememberScroll(): void {
  savedScrollByPath.set(route.fullPath, window.scrollY);
}

function submitSearch(): void {
  void router.push({
    name: "series",
    query: buildQuery({ q: searchInput.value.trim(), page: "" }),
  });
}

function selectCategory(next: SeriesCategory): void {
  void router.push({
    name: "series",
    query: buildQuery({ category: next === "comics" ? "" : next, page: "" }),
  });
}

function selectSort(next: string): void {
  const valid: SeriesSort = next === "count" || next === "name" ? next : "updated";
  void router.push({
    name: "series",
    query: buildQuery({ sort: valid === "updated" ? "" : valid, page: "" }),
  });
}

function goPage(target: number): void {
  const next = Math.min(totalPages.value, Math.max(1, target));
  void router.push({
    name: "series",
    query: buildQuery({ page: next > 1 ? String(next) : "" }),
  });
}

watch(
  () => route.query,
  () => {
    void load();
  },
);

onMounted(() => {
  void load();
  void loadTombstones();
});

onBeforeUnmount(() => {
  controller?.abort();
});

const createOpen = ref(false);
const createName = ref("");
const createError = ref("");

function openCreate(): void {
  createName.value = "";
  createError.value = "";
  createOpen.value = true;
}

async function submitCreate(): Promise<void> {
  const name = createName.value.trim();
  if (!name || busy.value) return;
  busy.value = true;
  createError.value = "";
  try {
    const created = await createSeries(name);
    ui.success(t("seriesPage.created"));
    createOpen.value = false;
    if (created?.id) {
      await router.push({ name: "series-detail", params: { id: created.id } });
    } else {
      await load();
    }
  } catch (cause) {
    createError.value = message(cause);
  } finally {
    busy.value = false;
  }
}

async function rebuild(): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  try {
    const result = await rebuildSeries();
    if (result.kept_manual != null || result.skipped_tombstoned != null) {
      ui.success(
        t("seriesPage.rebuiltDetail", {
          created: result.created ?? 0,
          merged: result.merged ?? 0,
          kept: result.kept_manual ?? 0,
          skipped: result.skipped_tombstoned ?? 0,
        }),
      );
    } else {
      ui.success(
        t("seriesPage.rebuilt", {
          created: result.created ?? 0,
          merged: result.merged ?? 0,
        }),
      );
    }
    await load();
  } catch (cause) {
    ui.error(message(cause));
  } finally {
    busy.value = false;
  }
}

const tombstones = ref<SeriesTombstone[]>([]);
const tombstonesOpen = ref(false);
const tombstonesLoading = ref(false);
const tombstonesError = ref("");
const revokingTombstoneId = ref<number | null>(null);

async function loadTombstones(): Promise<void> {
  tombstonesLoading.value = true;
  tombstonesError.value = "";
  try {
    const data = await fetchSeriesTombstones();
    tombstones.value = Array.isArray(data) ? data : [];
  } catch (cause) {
    tombstones.value = [];
    if (tombstonesOpen.value) tombstonesError.value = message(cause);
  } finally {
    tombstonesLoading.value = false;
  }
}

function openTombstones(): void {
  tombstonesOpen.value = true;
  void loadTombstones();
}

async function revokeTombstone(item: SeriesTombstone): Promise<void> {
  if (revokingTombstoneId.value !== null) return;
  revokingTombstoneId.value = item.id;
  try {
    await revokeSeriesTombstone(item.id);
    tombstones.value = tombstones.value.filter((entry) => entry.id !== item.id);
    ui.success(t("seriesPage.tombstonesRevoked"));
  } catch (cause) {
    if (apiErrorCode(cause) === "tombstone_not_found") {
      ui.info(t("seriesPage.tombstonesNotFound"));
      await loadTombstones();
    } else {
      ui.error(message(cause));
    }
  } finally {
    revokingTombstoneId.value = null;
  }
}
</script>

<template>
  <section class="series" data-testid="series-view">
    <PageHeader
      :title="t('seriesPage.title')"
      :count="total"
      :subtitle="t('seriesPage.subtitle')"
      testid="series-header"
    >
      <template #actions>
        <Button
          variant="text"
          icon="recycle"
          data-testid="series-tombstones"
          @click="openTombstones"
        >
          {{
            tombstones.length
              ? t("seriesPage.tombstonesButtonCount", { n: tombstones.length })
              : t("seriesPage.tombstonesButton")
          }}
        </Button>
      </template>
    </PageHeader>

    <Toolbar size="lg" testid="series-toolbar">
      <form class="series__search" role="search" @submit.prevent="submitSearch">
        <Input
          v-model="searchInput"
          class="series__search-input"
          icon="search"
          :aria-label="t('seriesPage.searchPlaceholder')"
          :placeholder="t('seriesPage.searchPlaceholder')"
          data-testid="series-search-input"
          @enter="submitSearch"
        />
        <Button type="submit" variant="filled" data-testid="series-search-submit">
          {{ t("seriesPage.search") }}
        </Button>
      </form>

      <ToolbarGroup>
        <Select
          class="series__sort"
          :model-value="activeSort"
          :options="sortOptions"
          :aria-label="t('seriesPage.sortLabel')"
          data-testid="series-sort"
          @update:model-value="selectSort"
        />
      </ToolbarGroup>

      <ToolbarGroup class="series__actions" end>
        <Button variant="filled" data-testid="series-create" @click="openCreate">
          {{ t("seriesPage.create") }}
        </Button>
        <Button
          variant="outlined"
          icon="retry"
          :loading="busy"
          data-testid="series-rebuild"
          @click="rebuild"
        >
          {{ t("seriesPage.rebuild") }}
        </Button>
      </ToolbarGroup>
    </Toolbar>

    <div
      class="series__filters"
      role="group"
      :aria-label="t('seriesPage.categoryLabel')"
      data-testid="series-category-filter"
    >
      <Chip
        v-for="option in categoryOptions"
        :key="option.value"
        :label="option.label"
        :selected="activeCategory === option.value"
        :testid="`series-cat-${option.value}`"
        @click="selectCategory(option.value)"
      />
    </div>

    <div v-if="loading" class="series__grid" aria-hidden="true">
      <Skeleton v-for="index in 8" :key="index" variant="card" />
    </div>

    <ErrorState
      v-else-if="error"
      :title="t('seriesPage.loadFailed')"
      :body="error"
      :retry-label="t('seriesPage.retry')"
      @retry="load"
    />

    <EmptyState
      v-else-if="!items.length"
      :title="t('seriesPage.empty')"
      :body="t('seriesPage.subtitle')"
      testid="series-empty"
    />

    <div v-else class="series__grid" data-testid="series-grid">
      <SeriesCard
        v-for="series in items"
        :key="series.id"
        :series="series"
        @open="rememberScroll"
      />
    </div>

    <div v-if="!loading && !error && items.length" class="series__footer">
      <span class="sr-only" data-testid="series-page-info">
        {{ t("seriesPage.page", { page, pages: totalPages }) }}
      </span>
      <Pager
        :page="page"
        :total-pages="totalPages"
        testid="series-pager"
        @update:page="goPage"
      />
    </div>

    <Dialog
      :open="createOpen"
      :title="t('seriesPage.createTitle')"
      testid="series-name-dialog"
      @close="createOpen = false"
    >
      <div class="series__form">
        <Input
          v-model="createName"
          :label="t('seriesPage.nameLabel')"
          :placeholder="t('seriesPage.namePlaceholder')"
          :error="createError"
          data-testid="series-name-input"
          @enter="submitCreate"
        />
      </div>
      <template #footer>
        <Button variant="text" @click="createOpen = false">
          {{ t("seriesPage.cancel") }}
        </Button>
        <Button
          :disabled="!createName.trim() || busy"
          :loading="busy"
          data-testid="series-name-submit"
          @click="submitCreate"
        >
          {{ t("seriesPage.save") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="tombstonesOpen"
      :title="t('seriesPage.tombstonesTitle')"
      testid="series-tombstones-dialog"
      @close="tombstonesOpen = false"
    >
      <div class="series__form">
        <p class="series__hint">{{ t("seriesPage.tombstonesSubtitle") }}</p>
        <p v-if="tombstonesLoading" class="series__hint">{{ t("legacy.loading") }}</p>
        <p v-else-if="tombstonesError" class="series__error">{{ tombstonesError }}</p>
        <EmptyState
          v-else-if="!tombstones.length"
          :title="t('seriesPage.tombstonesEmpty')"
          :body="t('seriesPage.tombstonesEmptyBody')"
          testid="series-tombstones-empty"
        />
        <ul v-else class="tombstones" data-testid="series-tombstones-list">
          <li
            v-for="item in tombstones"
            :key="item.id"
            class="tombstones__item"
            :data-testid="`series-tombstone-${item.id}`"
          >
            <div class="tombstones__info">
              <strong class="tombstones__key">{{ item.match_key }}</strong>
              <span class="tombstones__meta">
                {{ t("seriesPage.tombstonesMembers", { n: item.member_gids.length }) }}
                ·
                {{ t("seriesPage.tombstonesDeletedAt", { date: formatDate(item.deleted_at) }) }}
              </span>
            </div>
            <Button
              variant="outlined"
              size="sm"
              :loading="revokingTombstoneId === item.id"
              :disabled="revokingTombstoneId !== null"
              :data-testid="`series-tombstone-revoke-${item.id}`"
              @click="revokeTombstone(item)"
            >
              {{ t("seriesPage.tombstonesRevoke") }}
            </Button>
          </li>
        </ul>
      </div>
      <template #footer>
        <Button variant="text" @click="tombstonesOpen = false">
          {{ t("seriesPage.close") }}
        </Button>
      </template>
    </Dialog>
  </section>
</template>

<style scoped>
.series {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.series__search {
  display: flex;
  flex: 1 1 260px;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.series__search-input {
  flex: 1 1 auto;
  min-width: 0;
}

.series__sort {
  min-width: 140px;
}

.series__filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
}

.series__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  gap: var(--gv-space-3);
}

.series__footer {
  display: flex;
  justify-content: center;
  padding: var(--gv-space-2) 0;
}

.series__form {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.series__hint {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-medium);
}

.series__error {
  margin: 0;
  color: var(--gv-color-error);
  font: var(--gv-type-body-small);
}

.tombstones {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.tombstones__item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
  padding: var(--gv-space-2) var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container);
}

.tombstones__info {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  min-width: 0;
}

.tombstones__key {
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-medium);
  overflow-wrap: anywhere;
}

.tombstones__meta {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

@media (max-width: 599.98px) {
  .series__search {
    flex: 1 1 100%;
  }

  .series__actions {
    flex-wrap: wrap;
    width: 100%;
    margin-inline-start: 0;
  }

  .series__grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--gv-space-2);
  }
}
</style>
