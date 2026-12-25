<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Checkbox from "@/components/ui/Checkbox.vue";
import Dialog from "@/components/ui/Dialog.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Icon from "@/components/icons/Icon.vue";
import Input from "@/components/ui/Input.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Pager from "@/components/ui/Pager.vue";
import SelectionBar from "@/components/ui/SelectionBar.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import ToolbarGroup from "@/components/ui/ToolbarGroup.vue";
import ViewModeToggle from "@/components/gallery/ViewModeToggle.vue";
import { useViewMode } from "@/composables/useViewMode";
import { ApiError } from "@/api/client";
import { downloadGalleryOriginal, redownloadGallery } from "@/api/gallery";
import { coverSrc } from "@/views/updates/url";
import {
  addSeriesCloudItems,
  deleteSeries,
  downloadSelectedFavorites,
  fetchSeriesCloudCandidates,
  fetchSeriesDetail,
  removeSeriesCloudItems,
  removeSeriesItems,
  renameSeries,
  type SeriesCloudCandidate,
  type SeriesDetail,
  type SeriesMember,
} from "@/api/series";
import { useSettingsStore } from "@/stores/settings";
import { useUiStore } from "@/stores/ui";
import SeriesMemberCard from "./SeriesMemberCard.vue";
import { ensureSeriesMessages } from "./messages";

ensureSeriesMessages();

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const settings = useSettingsStore();
const ui = useUiStore();

const view = useViewMode("series", {
  allowed: ["grid", "list"] as const,
  fallback: "grid",
});

const series = ref<SeriesDetail | null>(null);
const members = ref<SeriesMember[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(24);
const loading = ref(true);
const notFound = ref(false);
const error = ref("");
const busy = ref(false);

const localSelection = ref<Set<number>>(new Set());
const cloudSelection = ref<Map<number, number | null>>(new Map());

let controller: AbortController | null = null;

function firstQueryValue(value: unknown): string {
  if (Array.isArray(value)) return value[0] ?? "";
  return typeof value === "string" ? value : "";
}

function parseSeriesId(raw: unknown): number | null {
  const str = firstQueryValue(raw).trim();
  if (!/^\d+$/.test(str)) return null;
  const parsed = Number.parseInt(str, 10);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

function clampPage(value: unknown): number {
  const parsed = Number.parseInt(firstQueryValue(value), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 1;
}

const seriesId = computed(() => parseSeriesId(route.params.id));
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));
const selectedCount = computed(() => localSelection.value.size + cloudSelection.value.size);
const isAutoSeries = computed(() => Boolean(series.value?.match_key));

const detailSubtitle = computed(() => {
  const current = series.value;
  if (!current) return "";
  const stats = t("seriesPage.detailStats", {
    total: current.count,
    local: current.local_count ?? 0,
    cloud: current.cloud_count ?? 0,
  });
  return `${stats} · ${t("seriesPage.memberOrderHint")}`;
});

function message(cause: unknown): string {
  if (cause instanceof ApiError || cause instanceof Error) return cause.message;
  return String(cause);
}

function isSelected(member: SeriesMember): boolean {
  if (member.is_local && member.gallery_id) return localSelection.value.has(member.gallery_id);
  if (member.gid) return cloudSelection.value.has(member.gid);
  return false;
}

function toggleMember(member: SeriesMember, checked: boolean): void {
  if (member.is_local && member.gallery_id) {
    const next = new Set(localSelection.value);
    if (checked) next.add(member.gallery_id);
    else next.delete(member.gallery_id);
    localSelection.value = next;
    return;
  }
  if (!member.gid) return;
  const next = new Map(cloudSelection.value);
  if (checked) next.set(member.gid, member.favcat ?? null);
  else next.delete(member.gid);
  cloudSelection.value = next;
}

function clearSelection(): void {
  localSelection.value = new Set();
  cloudSelection.value = new Map();
}

function goBack(): void {
  const previous = router.options.history.state.back;
  if (previous) router.back();
  else void router.push({ name: "series" });
}

function backToList(): void {
  void router.push({ name: "series" });
}

async function load(): Promise<void> {
  controller?.abort();
  controller = new AbortController();
  loading.value = true;
  error.value = "";
  notFound.value = false;

  const id = seriesId.value;
  if (id === null) {
    series.value = null;
    members.value = [];
    total.value = 0;
    notFound.value = true;
    loading.value = false;
    return;
  }

  page.value = clampPage(route.query.page ?? "");
  pageSize.value = settings.pageSize || 24;
  try {
    const data = await fetchSeriesDetail(
      id,
      { page: page.value, page_size: pageSize.value, tags_limit: 0 },
      controller.signal,
    );
    series.value = data;
    members.value = data.galleries ?? [];
    total.value = data.total ?? data.count ?? members.value.length;
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") return;
    if (cause instanceof ApiError && (cause.status === 404 || cause.status === 422)) {
      notFound.value = true;
      series.value = null;
      members.value = [];
      total.value = 0;
      return;
    }
    error.value = message(cause);
    series.value = null;
    members.value = [];
    total.value = 0;
  } finally {
    loading.value = false;
  }
}

function goPage(target: number): void {
  const id = seriesId.value;
  if (id === null) return;
  const next = Math.min(totalPages.value, Math.max(1, target));
  void router.push({
    name: "series-detail",
    params: { id },
    query: next > 1 ? { page: String(next) } : {},
  });
}

watch(
  () => route.params.id,
  () => {
    clearSelection();
    void load();
  },
  { immediate: true },
);

watch(
  () => route.query.page,
  () => {
    if (seriesId.value !== null) void load();
  },
);

onBeforeUnmount(() => {
  controller?.abort();
});

const renameOpen = ref(false);
const renameValue = ref("");
const renameError = ref("");

function openRename(): void {
  if (!series.value) return;
  renameValue.value = series.value.name;
  renameError.value = "";
  renameOpen.value = true;
}

async function submitRename(): Promise<void> {
  const id = seriesId.value;
  const name = renameValue.value.trim();
  if (id === null || !name || busy.value) return;
  busy.value = true;
  renameError.value = "";
  try {
    await renameSeries(id, name);
    ui.success(t("seriesPage.renamed"));
    renameOpen.value = false;
    await load();
  } catch (cause) {
    renameError.value = message(cause);
  } finally {
    busy.value = false;
  }
}

const deleteOpen = ref(false);

function openDelete(): void {
  if (!series.value) return;
  deleteOpen.value = true;
}

async function confirmDelete(): Promise<void> {
  const id = seriesId.value;
  if (id === null || busy.value) return;
  busy.value = true;
  try {
    const result = await deleteSeries(id);
    ui.success(
      result.tombstoned ? t("seriesPage.deletedTombstoned") : t("seriesPage.deleted"),
    );
    deleteOpen.value = false;
    await router.replace({ name: "series" });
  } catch (cause) {
    ui.error(message(cause));
  } finally {
    busy.value = false;
  }
}

const addOpen = ref(false);
const manualGids = ref("");
const candidateQuery = ref("");
const candidates = ref<SeriesCloudCandidate[]>([]);
const candidateSelection = ref<Set<number>>(new Set());
const candidatesLoading = ref(false);
const addError = ref("");

function parseGids(value: string): number[] {
  return [
    ...new Set(
      value
        .split(/[\s,，]+/)
        .map((part) => Number.parseInt(part, 10))
        .filter((num) => Number.isFinite(num) && num > 0),
    ),
  ];
}

async function loadCandidates(): Promise<void> {
  const id = seriesId.value;
  if (id === null) return;
  candidatesLoading.value = true;
  try {
    candidates.value = await fetchSeriesCloudCandidates(id, candidateQuery.value.trim());
  } catch {
    candidates.value = [];
  } finally {
    candidatesLoading.value = false;
  }
}

function openAdd(): void {
  manualGids.value = "";
  candidateQuery.value = "";
  candidates.value = [];
  candidateSelection.value = new Set();
  addError.value = "";
  addOpen.value = true;
  void loadCandidates();
}

function toggleCandidate(gid: number, checked: boolean): void {
  const next = new Set(candidateSelection.value);
  if (checked) next.add(gid);
  else next.delete(gid);
  candidateSelection.value = next;
}

async function submitAdd(): Promise<void> {
  const id = seriesId.value;
  if (id === null || busy.value) return;
  const gids = [...new Set([...parseGids(manualGids.value), ...candidateSelection.value])];
  if (!gids.length) {
    addError.value = t("seriesPage.atLeastOne");
    return;
  }
  busy.value = true;
  addError.value = "";
  try {
    const result = await addSeriesCloudItems(id, gids);
    const added = (result.added_local ?? 0) + (result.added_cloud ?? 0);
    ui.success(t("seriesPage.added", { count: added }));
    addOpen.value = false;
    await load();
  } catch (cause) {
    addError.value = message(cause);
  } finally {
    busy.value = false;
  }
}

const removeConfirmOpen = ref(false);
const removeManualOpen = ref(false);
const removeGids = ref("");
const removeError = ref("");

function openRemove(): void {
  removeGids.value = "";
  removeError.value = "";
  if (selectedCount.value > 0) {
    removeConfirmOpen.value = true;
  } else {
    removeManualOpen.value = true;
  }
}

async function confirmRemoveSelected(): Promise<void> {
  const id = seriesId.value;
  if (id === null || busy.value) return;
  const localIds = [...localSelection.value];
  const cloudGids = [...cloudSelection.value.keys()];
  if (!localIds.length && !cloudGids.length) return;
  busy.value = true;
  removeError.value = "";
  try {
    if (localIds.length) await removeSeriesItems(id, localIds);
    if (cloudGids.length) await removeSeriesCloudItems(id, cloudGids);
    ui.success(t("seriesPage.removed", { count: localIds.length + cloudGids.length }));
    clearSelection();
    removeConfirmOpen.value = false;
    await load();
  } catch (cause) {
    removeError.value = message(cause);
  } finally {
    busy.value = false;
  }
}

async function submitManualRemove(): Promise<void> {
  const id = seriesId.value;
  if (id === null || busy.value) return;
  const gids = parseGids(removeGids.value);
  if (!gids.length) {
    removeError.value = t("seriesPage.removeEmpty");
    return;
  }
  busy.value = true;
  removeError.value = "";
  try {
    const localResult = await removeSeriesItems(id, [], gids);
    const cloudResult = await removeSeriesCloudItems(id, gids);
    const removed = (localResult.removed ?? 0) + (cloudResult.removed ?? 0);
    ui.success(t("seriesPage.removed", { count: removed || gids.length }));
    removeManualOpen.value = false;
    await load();
  } catch (cause) {
    removeError.value = message(cause);
  } finally {
    busy.value = false;
  }
}

async function downloadSelection(original: boolean): Promise<void> {
  if (busy.value) return;
  if (!selectedCount.value) {
    ui.info(t("seriesPage.downloadEmpty"));
    return;
  }
  busy.value = true;
  let queued = 0;
  let skipped = 0;
  try {
    const cloudByFavcat = new Map<number, number[]>();
    for (const [gid, favcat] of cloudSelection.value.entries()) {
      const category = favcat ?? 0;
      const bucket = cloudByFavcat.get(category) ?? [];
      bucket.push(gid);
      cloudByFavcat.set(category, bucket);
    }
    for (const [favcat, gids] of cloudByFavcat.entries()) {
      const result = await downloadSelectedFavorites(
        favcat,
        gids,
        original ? { quality: "original" } : {},
      );
      queued += result.queued ?? 0;
      skipped += result.skipped ?? 0;
    }
    for (const id of localSelection.value) {
      try {
        if (original) await downloadGalleryOriginal(id, false);
        else await redownloadGallery(id);
        queued += 1;
      } catch {
        skipped += 1;
      }
    }
    ui.success(t("seriesPage.downloadQueued", { count: queued }));
    if (skipped) ui.info(t("seriesPage.downloadSkipped", { count: skipped }));
    clearSelection();
  } catch (cause) {
    ui.error(message(cause));
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="series-detail" data-testid="series-detail-view">
    <header class="series-detail__nav" data-testid="series-detail-nav">
      <Button
        variant="text"
        size="md"
        icon="back"
        data-testid="series-detail-back"
        @click="goBack"
      >
        {{ t("seriesPage.backToList") }}
      </Button>
      <nav
        v-if="series"
        class="series-detail__crumbs"
        :aria-label="t('seriesPage.title')"
      >
        <Icon name="chevron-right" size="sm" aria-hidden="true" />
        <RouterLink class="series-detail__crumb-link" :to="{ name: 'series' }">
          {{ t("seriesPage.title") }}
        </RouterLink>
        <Icon name="chevron-right" size="sm" aria-hidden="true" />
        <span class="series-detail__crumb-current">{{ series.name }}</span>
      </nav>
    </header>

    <div v-if="loading" class="series-detail__skeletons" aria-hidden="true">
      <Skeleton v-for="index in 6" :key="index" variant="card" />
    </div>

    <EmptyState
      v-else-if="notFound"
      icon="series"
      :title="t('seriesPage.notFoundTitle')"
      :body="t('seriesPage.notFoundBody')"
      :action-label="t('seriesPage.backToList')"
      testid="series-not-found"
      @action="backToList"
    />

    <ErrorState
      v-else-if="error"
      :title="t('seriesPage.loadFailed')"
      :body="error"
      :retry-label="t('seriesPage.retry')"
      @retry="load"
    />

    <template v-else-if="series">
      <PageHeader
        :title="series.name"
        :count="series.count"
        :subtitle="detailSubtitle"
        testid="series-detail-header"
      >
        <template #actions>
          <span class="series-detail__badge" data-testid="series-detail-badge">
            {{ series.match_key ? t("seriesPage.auto") : t("seriesPage.manual") }}
          </span>
        </template>
      </PageHeader>

      <Toolbar size="lg" testid="series-detail-toolbar">
        <ToolbarGroup class="series-detail__actions">
          <Button
            variant="tonal"
            icon="expand"
            data-testid="series-add-item"
            @click="openAdd"
          >
            {{ t("seriesPage.addItem") }}
          </Button>
          <Button
            variant="outlined"
            data-testid="series-rename"
            @click="openRename"
          >
            {{ t("seriesPage.rename") }}
          </Button>
          <Button
            variant="outlined"
            icon="clear"
            data-testid="series-remove-item"
            @click="openRemove"
          >
            {{ t("seriesPage.removeItem") }}
          </Button>
          <Button
            variant="text"
            danger
            icon="delete"
            data-testid="series-delete"
            @click="openDelete"
          >
            {{ t("seriesPage.delete") }}
          </Button>
        </ToolbarGroup>
        <ToolbarGroup class="series-detail__view-group" end>
          <ViewModeToggle
            :model-value="view.mode.value"
            :options="view.available.value"
            testid="series-view-toggle"
            @update:model-value="view.setMode"
          />
        </ToolbarGroup>
      </Toolbar>

      <SelectionBar
        :count="selectedCount"
        :label="t('seriesPage.selectedCount', { count: selectedCount })"
        testid="series-selection"
        @clear="clearSelection"
      >
        <Button
          variant="tonal"
          icon="downloads"
          :disabled="busy"
          data-testid="series-download"
          @click="downloadSelection(false)"
        >
          {{ t("seriesPage.download") }}
        </Button>
        <Button
          variant="outlined"
          icon="downloads"
          :disabled="busy"
          data-testid="series-download-original"
          @click="downloadSelection(true)"
        >
          {{ t("seriesPage.downloadOriginal") }}
        </Button>
        <Button
          variant="text"
          danger
          icon="clear"
          :disabled="busy"
          data-testid="series-remove-selected"
          @click="openRemove"
        >
          {{ t("seriesPage.removeItem") }}
        </Button>
      </SelectionBar>

      <EmptyState
        v-if="!members.length"
        icon="series"
        :title="t('seriesPage.detailEmpty')"
        :body="t('seriesPage.detailEmptyBody')"
        testid="series-detail-empty"
      />

      <div
        v-else
        class="series-detail__grid"
        :class="{ 'series-detail__grid--list': view.mode.value === 'list' }"
        data-testid="series-member-grid"
      >
        <SeriesMemberCard
          v-for="member in members"
          :key="member.gallery_id ?? member.gid ?? 0"
          :member="member"
          :selected="isSelected(member)"
          :mode="view.mode.value === 'list' ? 'list' : 'grid'"
          @toggle="toggleMember"
        />
      </div>

      <div v-if="totalPages > 1" class="series-detail__footer">
        <span class="sr-only" data-testid="series-detail-page-info">
          {{ t("seriesPage.page", { page, pages: totalPages }) }}
        </span>
        <Pager
          :page="page"
          :total-pages="totalPages"
          testid="series-detail-pager"
          @update:page="goPage"
        />
      </div>
    </template>

    <Dialog
      :open="renameOpen"
      :title="t('seriesPage.renameTitle')"
      testid="series-name-dialog"
      @close="renameOpen = false"
    >
      <div class="series-detail__form">
        <Input
          v-model="renameValue"
          :label="t('seriesPage.nameLabel')"
          :placeholder="t('seriesPage.namePlaceholder')"
          :error="renameError"
          data-testid="series-name-input"
          @enter="submitRename"
        />
      </div>
      <template #footer>
        <Button variant="text" @click="renameOpen = false">
          {{ t("seriesPage.cancel") }}
        </Button>
        <Button
          :disabled="!renameValue.trim() || busy"
          :loading="busy"
          data-testid="series-name-submit"
          @click="submitRename"
        >
          {{ t("seriesPage.save") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="deleteOpen"
      :title="t('seriesPage.delete')"
      testid="series-delete-dialog"
      @close="deleteOpen = false"
    >
      <div v-if="isAutoSeries" class="series-detail__warn" data-testid="series-delete-auto-notice">
        <Icon name="status-warning" size="dense" aria-hidden="true" />
        <p class="series-detail__warn-text">{{ t("seriesPage.confirmDeleteAuto") }}</p>
      </div>
      <p v-else class="series-detail__hint">{{ t("seriesPage.confirmDelete") }}</p>
      <template #footer>
        <Button variant="text" @click="deleteOpen = false">
          {{ t("seriesPage.cancel") }}
        </Button>
        <Button
          variant="filled"
          danger
          :loading="busy"
          data-testid="series-delete-confirm"
          @click="confirmDelete"
        >
          {{ t("seriesPage.confirm") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="addOpen"
      :title="t('seriesPage.addTitle')"
      testid="series-add-dialog"
      @close="addOpen = false"
    >
      <div class="series-detail__form">
        <Input
          v-model="manualGids"
          :label="t('seriesPage.manualGids')"
          :placeholder="t('seriesPage.manualGidsHint')"
          data-testid="series-add-gids"
          @enter="submitAdd"
        />
        <div class="candidates">
          <div class="candidates__head">
            <h3 class="candidates__title">{{ t("seriesPage.candidates") }}</h3>
            <form class="candidates__search" @submit.prevent="loadCandidates">
              <Input
                v-model="candidateQuery"
                icon="search"
                :aria-label="t('seriesPage.candidatesSearch')"
                :placeholder="t('seriesPage.candidatesSearch')"
                data-testid="series-candidate-query"
                @enter="loadCandidates"
              />
              <Button type="submit" variant="outlined" size="sm">
                {{ t("seriesPage.search") }}
              </Button>
            </form>
          </div>
          <p v-if="candidatesLoading" class="series-detail__hint">{{ t("legacy.loading") }}</p>
          <p v-else-if="!candidates.length" class="series-detail__hint">
            {{ candidateQuery.trim() ? t("seriesPage.candidatesEmpty") : t("seriesPage.noCandidates") }}
          </p>
          <ul v-else class="candidates__list" data-testid="series-candidates-list">
            <li v-for="cand in candidates" :key="cand.gid" class="candidates__item">
              <Checkbox
                :model-value="candidateSelection.has(cand.gid)"
                :aria-label="cand.title || `gid ${cand.gid}`"
                @update:model-value="toggleCandidate(cand.gid, $event)"
              />
              <img
                v-if="cand.gid && cand.token"
                class="candidates__thumb"
                :src="coverSrc(`/api/favorites/cover?gid=${cand.gid}&token=${cand.token}`)"
                alt=""
                loading="lazy"
              />
              <div class="candidates__meta">
                <span class="candidates__name">{{ cand.title || `gid ${cand.gid}` }}</span>
                <span class="candidates__gid">gid {{ cand.gid }}</span>
              </div>
            </li>
          </ul>
        </div>
        <p v-if="addError" class="series-detail__error">{{ addError }}</p>
      </div>
      <template #footer>
        <Button variant="text" @click="addOpen = false">
          {{ t("seriesPage.cancel") }}
        </Button>
        <Button
          variant="filled"
          :loading="busy"
          data-testid="series-add-submit"
          @click="submitAdd"
        >
          {{ t("seriesPage.confirm") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="removeConfirmOpen"
      :title="t('seriesPage.removeTitle')"
      testid="series-remove-confirm-dialog"
      @close="removeConfirmOpen = false"
    >
      <div class="series-detail__form">
        <p class="series-detail__hint">{{ t("seriesPage.removeConfirm") }}</p>
        <p class="series-detail__hint">
          {{ t("seriesPage.selectedCount", { count: selectedCount }) }}
        </p>
        <p v-if="removeError" class="series-detail__error">{{ removeError }}</p>
      </div>
      <template #footer>
        <Button variant="text" @click="removeConfirmOpen = false">
          {{ t("seriesPage.cancel") }}
        </Button>
        <Button
          variant="filled"
          danger
          :loading="busy"
          data-testid="series-remove-confirm"
          @click="confirmRemoveSelected"
        >
          {{ t("seriesPage.confirm") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="removeManualOpen"
      :title="t('seriesPage.removeTitle')"
      testid="series-remove-manual-dialog"
      @close="removeManualOpen = false"
    >
      <div class="series-detail__form">
        <p class="series-detail__hint">{{ t("seriesPage.removeHint") }}</p>
        <Input
          v-model="removeGids"
          :label="t('seriesPage.removeGids')"
          :placeholder="t('seriesPage.manualGidsHint')"
          :error="removeError"
          data-testid="series-remove-gids"
          @enter="submitManualRemove"
        />
      </div>
      <template #footer>
        <Button variant="text" @click="removeManualOpen = false">
          {{ t("seriesPage.cancel") }}
        </Button>
        <Button
          variant="filled"
          danger
          :loading="busy"
          data-testid="series-remove-submit"
          @click="submitManualRemove"
        >
          {{ t("seriesPage.confirm") }}
        </Button>
      </template>
    </Dialog>
  </section>
</template>

<style scoped>
.series-detail {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
  min-width: 0;
}

.series-detail__nav {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-1);
}

.series-detail__crumbs {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  min-width: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.series-detail__crumb-link {
  color: var(--gv-color-on-surface-variant);
  text-decoration: none;
  white-space: nowrap;
}

.series-detail__crumb-link:hover {
  color: var(--gv-color-primary-text);
  text-decoration: underline;
}

.series-detail__crumb-current {
  color: var(--gv-color-on-surface);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.series-detail__badge {
  display: inline-flex;
  align-items: center;
  height: var(--gv-size-tag);
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-secondary-container);
  color: var(--gv-color-on-secondary-container);
  font: var(--gv-type-label-small);
  white-space: nowrap;
}

.series-detail__skeletons,
.series-detail__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(168px, 1fr));
  gap: var(--gv-space-3);
}

.series-detail__grid--list {
  grid-template-columns: minmax(0, 1fr);
}

.series-detail__footer {
  display: flex;
  justify-content: center;
  padding: var(--gv-space-2) 0;
}

.series-detail__form {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.series-detail__hint {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-medium);
}

.series-detail__error {
  margin: 0;
  color: var(--gv-color-error);
  font: var(--gv-type-body-small);
}

.series-detail__warn {
  display: flex;
  align-items: flex-start;
  gap: var(--gv-space-2);
  padding: var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
}

.series-detail__warn-text {
  margin: 0;
  font: var(--gv-type-body-medium);
}

.candidates {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
}

.candidates__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.candidates__title {
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-label-large);
}

.candidates__search {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
}

.candidates__list {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  max-height: 280px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.candidates__item {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
  padding: var(--gv-space-2);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container);
}

.candidates__thumb {
  width: 36px;
  height: 48px;
  flex: none;
  border-radius: var(--gv-radius-xs);
  object-fit: cover;
  background: var(--gv-color-surface-container-highest);
}

.candidates__meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.candidates__name {
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-small);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.candidates__gid {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

@media (max-width: 599.98px) {
  .series-detail__actions {
    flex-wrap: wrap;
    width: 100%;
  }

  .series-detail__view-group {
    margin-inline-start: 0;
  }

  .series-detail__grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--gv-space-2);
  }

  .series-detail__grid--list {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
