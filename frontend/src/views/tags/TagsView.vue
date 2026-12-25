<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Chip from "@/components/ui/Chip.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Icon from "@/components/icons/Icon.vue";
import Input from "@/components/ui/Input.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Pager from "@/components/ui/Pager.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import ToolbarGroup from "@/components/ui/ToolbarGroup.vue";
import TagChip from "@/components/tags/TagChip.vue";
import TagMenu from "@/components/tags/TagMenu.vue";
import {
  namespaceLabel,
  tagKey,
  type TagLike,
  type TagMenuEvent,
} from "@/components/tags/tag-utils";
import { useTagNavigation } from "@/components/tags/useTagNavigation";
import "@/components/tags/i18n";
import { ApiError } from "@/api/client";
import { fetchTagFacets, type TagSuggestion } from "@/api/library";
import { fetchSeries, seriesLabel, type SeriesSummary } from "@/api/series";
import { waitForTagTranslation } from "@/api/settings";
import {
  fetchTags,
  isCjkQuery,
  refreshTagCategories,
  reloadTags,
  startTagSync,
  waitForCategoryRefresh,
} from "@/api/tags";
import { useUiStore } from "@/stores/ui";
import { ensureTagsMessages } from "./messages";

ensureTagsMessages();

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const ui = useUiStore();
const tagNav = useTagNavigation("local");

const PAGE_SIZES = [50, 100, 200];
const SERIES_TAB = "series";

const items = ref<TagSuggestion[]>([]);
const seriesItems = ref<SeriesSummary[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(100);
const facets = ref<Record<string, number>>({});
const facetTotal = ref(0);
const seriesTotal = ref(0);
const q = ref("");
const namespace = ref("");
const loading = ref(true);
const error = ref("");
const reloadBusy = ref(false);
const reloadPolling = ref(false);
const syncBusy = ref(false);
const categoryBusy = ref(false);
const categoryPolling = ref(false);
let reloadPoll: AbortController | null = null;
let categoryPoll: AbortController | null = null;
const menu = ref<TagMenuEvent | null>(null);

let controller: AbortController | null = null;

const isSeriesMode = computed(() => namespace.value === SERIES_TAB);
const cjk = computed(() => !isSeriesMode.value && isCjkQuery(q.value.trim()));
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));
const headerCount = computed(() =>
  namespace.value || q.value.trim() ? total.value : facetTotal.value || total.value,
);
const hasResults = computed(() =>
  isSeriesMode.value ? seriesItems.value.length > 0 : items.value.length > 0,
);

const groups = computed(() => {
  const order = Object.entries(facets.value)
    .sort((a, b) => b[1] - a[1])
    .map(([value]) => value);
  const rank = (value: string): number => {
    const index = order.indexOf(value);
    return index < 0 ? order.length + 1 : index;
  };

  const buckets = new Map<string, TagSuggestion[]>();
  for (const tag of items.value) {
    const key = (tag.namespace || "misc").trim() || "misc";
    const bucket = buckets.get(key);
    if (bucket) bucket.push(tag);
    else buckets.set(key, [tag]);
  }

  return [...buckets.keys()]
    .sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
    .map((key) => ({
      namespace: key,
      label: namespaceLabel(key, t),
      count: facets.value[key] ?? buckets.get(key)?.length ?? 0,
      items: buckets.get(key) ?? [],
    }));
});

const namespacePills = computed(() => {
  const entries = Object.entries(facets.value).sort((a, b) => b[1] - a[1]);
  return [
    {
      value: "",
      label: t("tagsPage.allNamespaces"),
      title: t("tagsPage.allNamespaces"),
      count: facetTotal.value,
    },
    ...entries.map(([value, count]) => ({
      value,
      label: namespaceLabel(value, t),
      title: `${namespaceLabel(value, t)}（${value}）`,
      count,
    })),
    {
      value: SERIES_TAB,
      label: t("tagsPage.seriesTab"),
      title: t("tagsPage.seriesTab"),
      count: seriesTotal.value,
    },
  ];
});

function message(cause: unknown): string {
  if (cause instanceof ApiError || cause instanceof Error) return cause.message;
  return String(cause);
}

function first(value: unknown): string {
  if (Array.isArray(value)) return value[0] ?? "";
  return value === null || value === undefined ? "" : String(value);
}

async function loadFacets(): Promise<void> {
  const [facetResult, seriesResult] = await Promise.allSettled([
    fetchTagFacets(),
    fetchSeries({ page: 1, page_size: 1, category: "all" }),
  ]);

  if (facetResult.status === "fulfilled") {
    const counts: Record<string, number> = {};
    for (const facet of facetResult.value.facets ?? []) {
      if (facet.namespace && facet.namespace !== SERIES_TAB) {
        counts[facet.namespace] = facet.total;
      }
    }
    facets.value = counts;
    facetTotal.value = Object.values(counts).reduce((sum, value) => sum + value, 0);
  } else {
    facets.value = {};
    facetTotal.value = 0;
  }

  if (seriesResult.status === "fulfilled") {
    seriesTotal.value = seriesResult.value.total ?? 0;
  } else {
    seriesTotal.value = 0;
  }
}

async function load(): Promise<void> {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  loading.value = true;
  error.value = "";
  menu.value = null;
  q.value = first(route.query.q);
  namespace.value = first(route.query.ns);
  page.value = Math.max(1, Number.parseInt(first(route.query.page) || "1", 10) || 1);
  try {
    if (namespace.value === SERIES_TAB) {
      items.value = [];
      const data = await fetchSeries(
        {
          q: q.value.trim(),
          category: "all",
          sort: "count",
          page: page.value,
          page_size: pageSize.value,
        },
        current.signal,
      );
      if (controller !== current) return;
      seriesItems.value = data.items ?? [];
      total.value = data.total ?? seriesItems.value.length;
      if (!q.value.trim()) seriesTotal.value = total.value;
      pageSize.value = data.page_size || pageSize.value;
      return;
    }

    seriesItems.value = [];
    const data = await fetchTags(
      {
        q: q.value,
        namespace: namespace.value,
        page: page.value,
        page_size: pageSize.value,
      },
      current.signal,
    );
    if (controller !== current) return;
    let rows = data.items ?? [];
    if (isCjkQuery(q.value) && q.value) {
      rows = rows.filter((item) => item.usage_count > 0);
      if (namespace.value) rows = rows.filter((item) => item.namespace === namespace.value);
    }
    items.value = rows;
    total.value = data.total ?? rows.length;
    pageSize.value = data.page_size || pageSize.value;
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") return;
    if (controller !== current) return;
    error.value = message(cause);
    items.value = [];
    seriesItems.value = [];
    total.value = 0;
  } finally {
    if (controller === current) loading.value = false;
  }
}

function query(patch: Record<string, string> = {}): Record<string, string> {
  const merged: Record<string, string> = {
    q: q.value.trim(),
    ns: namespace.value,
    ...patch,
  };
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(merged)) if (value) out[key] = value;
  return out;
}

function selectNamespace(value: string): void {
  void router.push({ name: "tags", query: query({ ns: value, page: "" }) });
}

function search(): void {
  void router.push({ name: "tags", query: query({ page: "" }) });
}

function goPage(target: number): void {
  if (cjk.value) return;
  const next = Math.min(totalPages.value, Math.max(1, target));
  void router.push({ name: "tags", query: query({ page: next > 1 ? String(next) : "" }) });
}

function onPageSize(value: number): void {
  pageSize.value = value;
  void router.push({ name: "tags", query: query({ page: "" }) });
}

function onTagSelect(tag: TagLike): void {
  void tagNav.navigate(tag);
}

function onTagExclude(tag: TagLike): void {
  void tagNav.navigate(tag, { exclude: true });
}

function openTagMenu(event: TagMenuEvent): void {
  menu.value = event;
}

function onCopied(): void {
  ui.success(t("tagsUi.copied"));
}

async function reload(): Promise<void> {
  if (reloadBusy.value || reloadPolling.value) return;
  reloadBusy.value = true;
  try {
    await reloadTags();
    ui.info(t("tagsPage.reloadStarted"));
  } catch (cause) {
    ui.error(message(cause));
    return;
  } finally {
    reloadBusy.value = false;
  }
  reloadPolling.value = true;
  reloadPoll?.abort();
  const controller = new AbortController();
  reloadPoll = controller;
  try {
    const status = await waitForTagTranslation({ signal: controller.signal });
    if (controller.signal.aborted) return;
    if (status.last_error) {
      ui.error(status.last_error);
      return;
    }
    if (status.running) return;
    await loadFacets();
    await load();
    ui.success(t("tagsPage.reloadOk"));
  } catch (cause) {
    if (!controller.signal.aborted) ui.error(message(cause));
  } finally {
    if (reloadPoll === controller) reloadPoll = null;
    reloadPolling.value = false;
  }
}

async function syncAll(): Promise<void> {
  if (syncBusy.value) return;
  syncBusy.value = true;
  try {
    const result = await startTagSync();
    if (result.status === "paused") {
      ui.info(t("tagsPage.syncPaused"));
    } else {
      ui.success(t("tagsPage.syncQueued"));
    }
  } catch (cause) {
    ui.error(message(cause));
  } finally {
    syncBusy.value = false;
  }
}

async function refreshCategories(): Promise<void> {
  if (categoryBusy.value || categoryPolling.value) return;
  categoryBusy.value = true;
  try {
    const result = await refreshTagCategories();
    ui.info(
      result.status === "running"
        ? t("tagsPage.categoryRunning")
        : t("tagsPage.categoryStarted"),
    );
  } catch (cause) {
    ui.error(message(cause));
    return;
  } finally {
    categoryBusy.value = false;
  }
  categoryPolling.value = true;
  categoryPoll?.abort();
  const controller = new AbortController();
  categoryPoll = controller;
  try {
    const status = await waitForCategoryRefresh({ signal: controller.signal });
    if (controller.signal.aborted) return;
    if (status.last_error) {
      ui.error(status.last_error);
      return;
    }
    if (status.category_refresh_running) return;
    ui.success(
      t("tagsPage.categoryDone", { count: status.category_refreshed ?? 0 }),
    );
  } catch (cause) {
    if (!controller.signal.aborted) ui.error(message(cause));
  } finally {
    if (categoryPoll === controller) categoryPoll = null;
    categoryPolling.value = false;
  }
}

watch(
  () => route.query,
  () => {
    void load();
  },
);

onBeforeUnmount(() => {
  controller?.abort();
  reloadPoll?.abort();
  categoryPoll?.abort();
});

void loadFacets();
void load();
</script>

<template>
  <section class="tags" data-testid="tags-view">
    <PageHeader
      :title="t('tagsPage.title')"
      :count="headerCount"
      :subtitle="t('tagsPage.subtitle')"
      testid="tags-header"
    />

    <Toolbar class="tags__toolbar" size="lg" testid="tags-toolbar">
      <form class="tags__search" role="search" @submit.prevent="search">
        <Input
          v-model="q"
          class="tags__search-input"
          icon="search"
          :aria-label="t('tagsPage.search')"
          :placeholder="isSeriesMode ? t('tagsPage.seriesSearchPlaceholder') : t('tagsPage.searchPlaceholder')"
          data-testid="tags-search-input"
          @enter="search"
        />
        <Button type="submit" variant="filled" data-testid="tags-search-submit">
          {{ t("tagsPage.search") }}
        </Button>
      </form>
      <ToolbarGroup class="tags__maint" end>
        <Button
          variant="outlined"
          icon="retry"
          :loading="reloadBusy || reloadPolling"
          data-testid="tags-reload"
          :title="t('tagsPage.reloadHint')"
          @click="reload"
        >
          {{ reloadBusy || reloadPolling ? t("tagsPage.reloading") : t("tagsPage.reload") }}
        </Button>
        <Button
          variant="outlined"
          icon="updates"
          :loading="syncBusy"
          data-testid="tags-sync"
          :title="t('tagsPage.syncHint')"
          @click="syncAll"
        >
          {{ t("tagsPage.syncAll") }}
        </Button>
        <Button
          variant="outlined"
          icon="retry"
          :loading="categoryBusy || categoryPolling"
          data-testid="tags-refresh-categories"
          :title="t('tagsPage.categoryHint')"
          @click="refreshCategories"
        >
          {{
            categoryBusy || categoryPolling
              ? t("tagsPage.categoryRefreshing")
              : t("tagsPage.categoryRefresh")
          }}
        </Button>
      </ToolbarGroup>
    </Toolbar>

    <div
      class="tags__namespaces"
      role="group"
      :aria-label="t('tagsPage.title')"
      data-testid="tags-namespaces"
    >
      <Chip
        v-for="pill in namespacePills"
        :key="pill.value || 'all'"
        :label="pill.label"
        :count="pill.count"
        :selected="namespace === pill.value"
        :title="pill.title"
        :testid="`tags-ns-${pill.value || 'all'}`"
        @click="selectNamespace(pill.value)"
      />
    </div>

    <p v-if="namespace" class="tags__current" data-testid="tags-current-ns">
      <template v-if="isSeriesMode">
        {{ t("tagsPage.currentSeries") }}
      </template>
      <template v-else>
        {{ t("tagsPage.currentNamespace", { namespace: namespaceLabel(namespace, t) }) }}
        <span class="tags__current-raw">{{ namespace }}</span>
      </template>
      <RouterLink class="tags__link" :to="{ name: 'tags', query: query({ ns: '', page: '' }) }">
        {{ t("tagsPage.backToAll") }}
      </RouterLink>
    </p>

    <div v-if="loading" class="tags__skeletons" aria-hidden="true">
      <Skeleton v-for="index in 6" :key="index" variant="line" :lines="2" />
    </div>

    <ErrorState
      v-else-if="error"
      :title="t('tagsPage.loadFailed')"
      :body="error"
      :retry-label="t('tagsPage.search')"
      @retry="load"
    />

    <EmptyState
      v-else-if="!hasResults"
      :title="isSeriesMode ? t('tagsPage.seriesEmpty') : t('tagsPage.empty')"
      :body="t('tagsPage.subtitle')"
      testid="tags-empty"
    />

    <div v-else-if="isSeriesMode" class="tags__cloud" data-testid="tags-series-cloud">
      <section class="tags__group" data-group="series">
        <h2 class="tags__group-title">
          <Icon name="series" size="dense" aria-hidden="true" />
          <span>{{ t("tagsPage.seriesTitle") }}</span>
          <span class="tags__group-count">{{ total }}</span>
        </h2>
        <div class="tags__group-chips">
          <span
            v-for="series in seriesItems"
            :key="series.id"
            class="tags__tag"
            data-testid="tags-series-item"
          >
            <RouterLink
              class="tags__series-chip"
              :to="{ name: 'series-detail', params: { id: series.id } }"
              :title="seriesLabel(series)"
              :aria-label="
                t('tagsPage.seriesChipAria', { name: seriesLabel(series), count: series.count })
              "
              data-testid="tags-series-link"
            >
              <span class="tags__series-dot" aria-hidden="true" />
              <span class="tags__series-text">{{ seriesLabel(series) }}</span>
            </RouterLink>
            <span class="tags__usage">{{ series.count }}</span>
          </span>
        </div>
      </section>
    </div>

    <div v-else class="tags__cloud" data-testid="tags-cloud">
      <section
        v-for="group in groups"
        :key="group.namespace"
        class="tags__group"
        :data-group="group.namespace"
      >
        <h2 class="tags__group-title">
          <Icon name="tags" size="dense" aria-hidden="true" />
          <span>{{ group.label }}</span>
          <span class="tags__group-count">{{ group.count }}</span>
        </h2>
        <div class="tags__group-chips">
          <span v-for="tag in group.items" :key="tagKey(tag)" class="tags__tag">
            <TagChip
              :tag="tag"
              :size="24"
              @select="onTagSelect"
              @exclude="onTagExclude"
              @menu="openTagMenu"
            />
            <span class="tags__usage">{{ tag.usage_count }}</span>
          </span>
        </div>
      </section>
    </div>

    <div v-if="!loading && !error && hasResults" class="tags__pager">
      <p v-if="cjk" class="tags__hint">{{ t("tagsPage.cjkHint") }}</p>
      <Pager
        v-else
        :page="page"
        :total-pages="totalPages"
        :page-size="pageSize"
        :page-size-options="PAGE_SIZES"
        testid="tags-pager"
        @update:page="goPage"
        @update:page-size="onPageSize"
      />
    </div>

    <TagMenu
      v-if="menu && !isSeriesMode"
      :tag="menu.tag"
      :x="menu.x"
      :y="menu.y"
      source="local"
      @close="menu = null"
      @copied="onCopied"
    />
  </section>
</template>

<style scoped>
.tags {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.tags__search {
  display: flex;
  flex: 1 1 320px;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.tags__search-input {
  flex: 1 1 auto;
  min-width: 0;
}

.tags__namespaces {
  display: flex;
  flex-wrap: nowrap;
  gap: var(--gv-space-1);
  overflow-x: auto;
  padding: 2px;
  scrollbar-width: thin;
}

.tags__current {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.tags__current-raw {
  padding: 0 var(--gv-space-1);
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
}

.tags__link {
  color: var(--gv-color-primary-text);
  text-decoration: none;
}

.tags__link:hover {
  text-decoration: underline;
}

.tags__skeletons {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: var(--gv-space-2);
}

.tags__cloud {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
}

.tags__group {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  min-width: 0;
}

.tags__group-title {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-large);
}

.tags__group-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: var(--gv-space-5);
  padding: 0 var(--gv-space-1);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-secondary-container);
  color: var(--gv-color-on-secondary-container);
  font: var(--gv-type-label-small);
}

.tags__group-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.tags__tag {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-1);
  max-width: 100%;
  min-width: 0;
}

.tags__series-chip {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-1);
  max-width: 100%;
  min-width: 0;
  height: var(--gv-size-tag);
  padding: 0 var(--gv-space-2);
  border: 1px solid transparent;
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  text-decoration: none;
  white-space: nowrap;
  transition:
    background-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard),
    border-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.tags__series-chip:hover {
  background: var(--gv-color-surface-container-highest);
  border-color: var(--gv-color-primary);
}

.tags__series-chip:focus-visible {
  outline: var(--gv-state-focus-ring-width) solid var(--gv-color-focus-ring);
  outline-offset: var(--gv-state-focus-ring-offset);
}

.tags__series-dot {
  display: block;
  width: 6px;
  height: 6px;
  flex: none;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-primary);
}

.tags__series-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tags__usage {
  flex: none;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.tags__pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: var(--gv-space-2);
  padding: var(--gv-space-3) 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.tags__hint {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

@media (max-width: 599.98px) {
  .tags__search {
    flex: 1 1 100%;
  }

  .tags__maint {
    flex-wrap: wrap;
    width: 100%;
    margin-inline-start: 0;
  }
}
</style>
