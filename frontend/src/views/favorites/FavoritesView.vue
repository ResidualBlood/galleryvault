<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { RouterLink } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Icon from "@/components/icons/Icon.vue";
import Input from "@/components/ui/Input.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Select from "@/components/ui/Select.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import Switch from "@/components/ui/Switch.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import ToolbarGroup from "@/components/ui/ToolbarGroup.vue";
import { useUiStore } from "@/stores/ui";
import { formatBytes } from "@/stores/library";
import {
  checkAllFavorites,
  checkFavoriteCategory,
  downloadMissingFavorites,
  fetchFavoriteCategories,
  fetchFavoriteCheckStatus,
  saveFavoriteMonitorSettings,
  syncFavoriteCategoryNames,
  type FavoriteCategory,
  type FavoriteCheckStatus,
} from "@/api/favorites";
import {
  canRepresentInUnit,
  convertMinutesToUnit,
  intervalToMinutes,
  MIN_POLL_INTERVAL_MINUTES,
  splitIntervalMinutes,
  type IntervalUnit,
} from "./interval";
import { favoriteFolderTitle } from "./items";
import { ensureFavoritesMessages } from "./messages";

ensureFavoritesMessages();

interface EditableFolder {
  favcat: number;
  name: string;
  cloud_count: number;
  local_count: number;
  cloud_size: number;
  local_size: number;
  enabled: boolean;
  mode: string;
  poll_interval_minutes: number;
  interval_value: number;
  interval_unit: IntervalUnit;
  interval_input: string;
}

interface BaselineEntry {
  enabled: boolean;
  mode: string;
  poll_interval_minutes: number;
}

const { t, locale } = useI18n();
const ui = useUiStore();

const FAVORITE_MODES = ["incremental", "monitor_only", "force"] as const;

function normalizeFavoriteMode(value: unknown): string {
  return FAVORITE_MODES.includes(value as (typeof FAVORITE_MODES)[number])
    ? String(value)
    : "incremental";
}

const folders = ref<EditableFolder[]>([]);
const baseline = ref<Map<number, BaselineEntry>>(new Map());
const loading = ref(true);
const loadError = ref("");
const saving = ref(false);
const checkStatus = ref<FavoriteCheckStatus | null>(null);
const statusError = ref("");
let pollTimer: ReturnType<typeof setInterval> | null = null;

const modeOptions = computed(() => [
  { value: "incremental", label: t("legacy.favModeIncremental") },
  { value: "monitor_only", label: t("legacy.favModeMonitorOnly") },
  { value: "force", label: t("legacy.favModeForce") },
]);

function unitOptionsFor(folder: EditableFolder) {
  return [
    { value: "minutes", label: t("favorites.page.minutesUnit"), disabled: false },
    {
      value: "hours",
      label: t("favorites.page.hoursUnit"),
      disabled: !canRepresentInUnit(folder.poll_interval_minutes, "hours"),
    },
    {
      value: "days",
      label: t("favorites.page.daysUnit"),
      disabled: !canRepresentInUnit(folder.poll_interval_minutes, "days"),
    },
  ];
}

function formatNumber(n: number): string {
  return new Intl.NumberFormat(locale.value === "zh" ? "zh-CN" : "en-US").format(n);
}

function toEditable(item: FavoriteCategory): EditableFolder {
  const minutes = Math.max(MIN_POLL_INTERVAL_MINUTES, item.poll_interval_minutes ?? 720);
  const parts = splitIntervalMinutes(minutes);
  return {
    favcat: item.favcat,
    name: item.name,
    cloud_count: item.cloud_count ?? 0,
    local_count: item.local_count ?? 0,
    cloud_size: item.cloud_size ?? 0,
    local_size: item.local_size ?? 0,
    enabled: Boolean(item.enabled),
    mode: normalizeFavoriteMode(item.mode),
    poll_interval_minutes: minutes,
    interval_value: parts.value,
    interval_unit: parts.unit,
    interval_input: String(parts.value),
  };
}

function captureBaseline(rows: EditableFolder[]): void {
  const map = new Map<number, BaselineEntry>();
  for (const row of rows) {
    map.set(row.favcat, {
      enabled: row.enabled,
      mode: row.mode,
      poll_interval_minutes: row.poll_interval_minutes,
    });
  }
  baseline.value = map;
}

function isRowModified(row: EditableFolder): boolean {
  const base = baseline.value.get(row.favcat);
  if (!base) return false;
  return (
    row.enabled !== base.enabled ||
    row.mode !== base.mode ||
    row.poll_interval_minutes !== base.poll_interval_minutes
  );
}

const modifiedCount = computed(
  () => folders.value.filter((row) => isRowModified(row)).length,
);
const dirty = computed(() => modifiedCount.value > 0);

/* --------------------------------------------------------------- real KPIs */

const enabledCount = computed(() => folders.value.filter((f) => f.enabled).length);
const anyChecking = computed(() =>
  Boolean(
    checkStatus.value?.running ||
      Object.values(checkStatus.value?.categories ?? {}).some((c) => c?.running),
  ),
);
const totalLocal = computed(() => folders.value.reduce((sum, f) => sum + f.local_count, 0));
const totalCloud = computed(() => folders.value.reduce((sum, f) => sum + f.cloud_count, 0));
const syncPercent = computed(() => {
  if (totalCloud.value <= 0) return 100;
  return Math.min(100, Math.round((totalLocal.value / totalCloud.value) * 1000) / 10);
});
const totalMissing = computed(() =>
  folders.value.reduce((sum, f) => sum + Math.max(0, f.cloud_count - f.local_count), 0),
);
const missingFolderCount = computed(
  () => folders.value.filter((f) => f.cloud_count > f.local_count).length,
);
const totalLocalSize = computed(() => folders.value.reduce((sum, f) => sum + f.local_size, 0));
const totalCloudSize = computed(() => folders.value.reduce((sum, f) => sum + f.cloud_size, 0));

function missingFor(folder: EditableFolder): number {
  return Math.max(0, folder.cloud_count - folder.local_count);
}

function folderSyncPercent(folder: EditableFolder): number {
  if (folder.cloud_count <= 0) return 100;
  return Math.min(100, Math.round((folder.local_count / folder.cloud_count) * 100));
}

function folderTitle(folder: EditableFolder): string {
  return favoriteFolderTitle(folder.name, folder.favcat, t);
}

function dotStyle(favcat: number): Record<string, string> {
  return { background: `var(--gv-favcat-${favcat})` };
}

function onIntervalValue(folder: EditableFolder, raw: string): void {
  folder.interval_input = raw;
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed <= 0) return;
  const minutes = intervalToMinutes(parsed, folder.interval_unit);
  folder.poll_interval_minutes = minutes;
  folder.interval_value =
    folder.interval_unit === "minutes"
      ? minutes
      : Math.max(1, Math.trunc(parsed));
}

function onIntervalBlur(folder: EditableFolder): void {
  const parsed = Number.parseInt(folder.interval_input, 10);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    // Empty or invalid input snaps cleanly back to the active effective value.
    folder.interval_input = String(folder.interval_value);
    return;
  }
  const minutes = intervalToMinutes(parsed, folder.interval_unit);
  folder.poll_interval_minutes = minutes;
  const normalizedValue =
    folder.interval_unit === "days"
      ? minutes / 1440
      : folder.interval_unit === "hours"
        ? minutes / 60
        : minutes;
  folder.interval_value = normalizedValue;
  folder.interval_input = String(normalizedValue);
}

function onIntervalUnit(folder: EditableFolder, nextUnit: string): void {
  const unit = (
    nextUnit === "days" || nextUnit === "hours" || nextUnit === "minutes" ? nextUnit : "minutes"
  ) as IntervalUnit;
  const converted = convertMinutesToUnit(folder.poll_interval_minutes, unit);
  if (converted === null) return;
  folder.interval_unit = unit;
  folder.interval_value = converted;
  folder.interval_input = String(converted);
}

function undoChanges(): void {
  for (const row of folders.value) {
    const base = baseline.value.get(row.favcat);
    if (!base) continue;
    row.enabled = base.enabled;
    row.mode = base.mode;
    row.poll_interval_minutes = base.poll_interval_minutes;
    const parts = splitIntervalMinutes(base.poll_interval_minutes);
    row.interval_value = parts.value;
    row.interval_unit = parts.unit;
    row.interval_input = String(parts.value);
  }
}

async function loadFolders(): Promise<void> {
  loading.value = true;
  loadError.value = "";
  try {
    const categories = await fetchFavoriteCategories();
    const rows = categories.map(toEditable);
    folders.value = rows;
    captureBaseline(rows);
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  } finally {
    loading.value = false;
  }
}

async function refreshNamesPreservingEdits(): Promise<void> {
  const categories = await fetchFavoriteCategories();
  if (!folders.value.length) {
    const rows = categories.map(toEditable);
    folders.value = rows;
    captureBaseline(rows);
    return;
  }
  const incomingByCat = new Map(categories.map((item) => [item.favcat, item]));
  const seen = new Set<number>();
  folders.value = folders.value.map((existing) => {
    const incoming = incomingByCat.get(existing.favcat);
    seen.add(existing.favcat);
    if (!incoming) return existing;
    return {
      ...existing,
      name: incoming.name,
      cloud_count: incoming.cloud_count ?? existing.cloud_count,
      local_count: incoming.local_count ?? existing.local_count,
      cloud_size: incoming.cloud_size ?? existing.cloud_size,
      local_size: incoming.local_size ?? existing.local_size,
    };
  });
  for (const item of categories) {
    if (!seen.has(item.favcat)) {
      const added = toEditable(item);
      folders.value.push(added);
      baseline.value.set(added.favcat, {
        enabled: added.enabled,
        mode: added.mode,
        poll_interval_minutes: added.poll_interval_minutes,
      });
    }
  }
}

async function refreshCheckStatus(): Promise<void> {
  if (document.visibilityState === "hidden") return;
  try {
    checkStatus.value = await fetchFavoriteCheckStatus();
    statusError.value = "";
  } catch (error) {
    statusError.value = error instanceof Error ? error.message : String(error);
  }
}

function startPolling(): void {
  if (pollTimer !== null) clearInterval(pollTimer);
  void refreshCheckStatus();
  pollTimer = setInterval(() => {
    if (document.visibilityState === "hidden") return;
    void refreshCheckStatus();
  }, 3000);
}

function stopPolling(): void {
  if (pollTimer !== null) clearInterval(pollTimer);
  pollTimer = null;
}

function folderStatus(favcat: number) {
  return checkStatus.value?.categories[String(favcat)] ?? null;
}

function ringOffset(done: number, total: number): string {
  const circumference = 2 * Math.PI * 15.9;
  const ratio = total > 0 ? Math.min(1, Math.max(0, done / total)) : 0;
  return String(circumference * (1 - ratio));
}

async function save(): Promise<void> {
  if (saving.value || !dirty.value) return;
  saving.value = true;
  try {
    const payload = folders.value.map((folder) => {
      onIntervalBlur(folder);
      const minutes = Math.max(
        MIN_POLL_INTERVAL_MINUTES,
        Math.trunc(folder.poll_interval_minutes) || 720,
      );
      folder.poll_interval_minutes = minutes;
      return {
        favcat: folder.favcat,
        enabled: folder.enabled,
        mode: folder.mode,
        poll_interval_minutes: minutes,
      };
    });
    await saveFavoriteMonitorSettings(payload);
    // Snapshot the exact saved payload (not post-await mutable state) to avoid races.
    const nextBaseline = new Map<number, BaselineEntry>();
    for (const entry of payload) {
      nextBaseline.set(entry.favcat, {
        enabled: entry.enabled,
        mode: entry.mode,
        poll_interval_minutes: entry.poll_interval_minutes,
      });
    }
    baseline.value = nextBaseline;
    ui.success(t("legacy.saveOk"));
  } catch (error) {
    ui.error(
      error instanceof Error && error.message
        ? error.message
        : t("favorites.page.saveFailed"),
    );
  } finally {
    saving.value = false;
  }
}

async function syncNames(): Promise<void> {
  try {
    await syncFavoriteCategoryNames();
    ui.success(t("favorites.page.syncStarted"));
    await refreshNamesPreservingEdits();
  } catch (error) {
    ui.error(error instanceof Error ? error.message : t("legacy.error"));
  }
}

async function checkAll(): Promise<void> {
  try {
    await checkAllFavorites();
    ui.success(t("favorites.page.checkStarted"));
    await refreshCheckStatus();
  } catch (error) {
    ui.error(error instanceof Error ? error.message : t("legacy.error"));
  }
}

async function checkOne(favcat: number): Promise<void> {
  try {
    await checkFavoriteCategory(favcat);
    ui.success(`${t("legacy.checkNow")} #${favcat}`);
    await refreshCheckStatus();
  } catch (error) {
    ui.error(error instanceof Error ? error.message : t("legacy.error"));
  }
}

async function downloadMissing(): Promise<void> {
  try {
    await downloadMissingFavorites();
    ui.success(t("legacy.downloadMissingStarted"));
  } catch (error) {
    ui.error(error instanceof Error ? error.message : t("legacy.error"));
  }
}

onMounted(() => {
  void loadFolders();
  startPolling();
});

onBeforeUnmount(stopPolling);
</script>

<template>
  <section
    class="favcats"
    :class="{ 'favcats--dirty': dirty }"
    data-testid="favorites-view"
  >
    <PageHeader
      :title="t('legacy.favcatTitle')"
      :subtitle="t('legacy.favcatSub')"
      testid="favorites-header"
    >
      <template #actions>
        <RouterLink class="favcats__link" to="/updates">
          <span>{{ t("legacy.galleryUpdates") }}</span>
          <Icon name="forward" size="sm" aria-hidden="true" />
        </RouterLink>
      </template>
    </PageHeader>

    <Toolbar testid="favorites-toolbar">
      <ToolbarGroup collapsible :label="t('legacy.syncFavcats')">
        <Button
          data-testid="favorites-sync"
          variant="outlined"
          icon="retry"
          @click="syncNames"
        >
          {{ t("legacy.syncFavcats") }}
        </Button>
      </ToolbarGroup>
      <ToolbarGroup collapsible :label="t('legacy.downloadMissing')">
        <Button
          data-testid="favorites-download-missing"
          variant="outlined"
          icon="downloads"
          @click="downloadMissing"
        >
          {{ t("legacy.downloadMissing") }}
        </Button>
      </ToolbarGroup>
      <ToolbarGroup end>
        <Button
          data-testid="favorites-check-all"
          variant="filled"
          icon="integrity"
          @click="checkAll"
        >
          {{ t("legacy.checkAll") }}
        </Button>
      </ToolbarGroup>
    </Toolbar>

    <!-- 4 real KPI summary cards derived strictly from /api/favorites/categories -->
    <div v-if="!loading && folders.length" class="favcats__kpis" data-testid="favorites-kpis">
      <article class="fav-kpi" data-testid="fav-kpi-enabled">
        <div class="fav-kpi__head">
          <span class="fav-kpi__label">{{ t("favorites.page.kpiEnabled") }}</span>
          <span
            class="fav-kpi__pill"
            :class="{
              'fav-kpi__pill--active': anyChecking,
              'fav-kpi__pill--off': !anyChecking && enabledCount === 0,
            }"
            data-testid="fav-kpi-status"
          >
            {{
              anyChecking
                ? t("favorites.page.kpiRunning")
                : enabledCount > 0
                  ? t("favorites.page.kpiIdle")
                  : t("favorites.page.kpiDisabled")
            }}
          </span>
        </div>
        <div class="fav-kpi__value">
          <span>{{ enabledCount }}</span>
          <span class="fav-kpi__muted">/ {{ folders.length }}</span>
          <span class="fav-kpi__unit">{{ t("favorites.page.kpiFoldersUnit") }}</span>
        </div>
      </article>

      <article class="fav-kpi" data-testid="fav-kpi-sync">
        <div class="fav-kpi__head">
          <span class="fav-kpi__label">{{ t("favorites.page.kpiSync") }}</span>
          <span class="fav-kpi__pct">{{ syncPercent }}%</span>
        </div>
        <div class="fav-kpi__value">
          <span>{{ formatNumber(totalLocal) }}</span>
          <span class="fav-kpi__muted">/ {{ formatNumber(totalCloud) }}</span>
          <span class="fav-kpi__unit">{{ t("favorites.page.kpiBooksUnit") }}</span>
        </div>
        <div class="fav-kpi__bar" aria-hidden="true">
          <span class="fav-kpi__bar-fill" :style="{ width: `${syncPercent}%` }" />
        </div>
      </article>

      <article class="fav-kpi" data-testid="fav-kpi-missing">
        <div class="fav-kpi__head">
          <span class="fav-kpi__label">{{ t("favorites.page.kpiMissing") }}</span>
        </div>
        <div class="fav-kpi__value" :class="{ 'fav-kpi__value--warn': totalMissing > 0 }">
          <span>{{ formatNumber(totalMissing) }}</span>
          <span class="fav-kpi__unit">{{ t("favorites.page.kpiBooksUnit") }}</span>
        </div>
        <p class="fav-kpi__sub">
          {{
            missingFolderCount > 0
              ? t("favorites.page.kpiMissingFolders", { n: missingFolderCount })
              : t("favorites.page.kpiAllSynced")
          }}
        </p>
      </article>

      <article class="fav-kpi" data-testid="fav-kpi-usage">
        <div class="fav-kpi__head">
          <span class="fav-kpi__label">{{ t("favorites.page.kpiLocalUsage") }}</span>
        </div>
        <div class="fav-kpi__value">{{ formatBytes(totalLocalSize) || "0 B" }}</div>
        <p class="fav-kpi__sub">
          {{
            t("favorites.page.kpiCloudEstimate", {
              size: formatBytes(totalCloudSize) || "0 B",
            })
          }}
        </p>
      </article>
    </div>

    <p class="favcats__hint" data-testid="favorites-interval-hint">
      {{ t("favorites.page.intervalHint") }}
    </p>

    <ErrorState
      v-if="loadError && !folders.length"
      :title="t('common.errorTitle')"
      :body="loadError"
      :retry-label="t('common.retry')"
      @retry="loadFolders"
    />

    <div v-else-if="loading" class="favcats__skeletons" data-testid="favorites-loading">
      <Skeleton v-for="index in 4" :key="index" variant="list" />
    </div>

    <EmptyState
      v-else-if="!folders.length"
      :title="t('legacy.noGalleries')"
      :body="t('legacy.favHint')"
      testid="favorites-empty"
    />

    <div v-else class="favcats__table" data-testid="favorites-table" role="table">
      <div class="favcats__row favcats__row--head" role="row">
        <span role="columnheader">{{ t("legacy.favorites") }}</span>
        <span role="columnheader" :title="t('favorites.page.cloudLocalHint')">
          {{ t("favorites.page.countColumn") }}
        </span>
        <span role="columnheader" :title="t('favorites.page.cloudLocalHint')">
          {{ t("favorites.page.sizeColumn") }}
        </span>
        <span role="columnheader">{{ t("legacy.enabled") }}</span>
        <span role="columnheader">{{ t("legacy.mode") }}</span>
        <span role="columnheader">{{ t("favorites.page.interval") }}</span>
        <span role="columnheader" class="favcats__head-action">
          {{ t("favorites.page.actionColumn") }}
        </span>
      </div>

      <div
        v-for="folder in folders"
        :key="folder.favcat"
        class="favcats__row"
        :class="{ 'favcats__row--modified': isRowModified(folder) }"
        role="row"
        data-testid="favcat-row"
        :data-favcat="folder.favcat"
      >
        <div class="favcats__name favcats__cell--name" role="cell">
          <span class="favcats__dot" :style="dotStyle(folder.favcat)" aria-hidden="true" />
          <RouterLink class="favcats__name-link" :to="`/favorites/${folder.favcat}`">
            <span class="favcats__name-text">{{ folderTitle(folder) }}</span>
            <Icon name="chevron-right" size="sm" class="favcats__name-arrow" aria-hidden="true" />
          </RouterLink>
          <span
            v-if="folderStatus(folder.favcat)?.running"
            class="favcats__ring"
            :title="`${folderStatus(folder.favcat)?.done ?? 0} / ${folderStatus(folder.favcat)?.total ?? 0}`"
            data-testid="favcat-ring"
          >
            <svg viewBox="0 0 36 36" aria-hidden="true">
              <circle class="favcats__ring-bg" cx="18" cy="18" r="15.9" />
              <circle
                class="favcats__ring-fg"
                cx="18"
                cy="18"
                r="15.9"
                :stroke-dasharray="String(2 * Math.PI * 15.9)"
                :stroke-dashoffset="ringOffset(folderStatus(folder.favcat)?.done ?? 0, folderStatus(folder.favcat)?.total ?? 0)"
              />
            </svg>
          </span>
        </div>

        <div
          class="favcats__sync favcats__cell--count"
          role="cell"
          :title="t('favorites.page.cloudLocalHint')"
        >
          <div class="favcats__sync-top">
            <span class="favcats__sync-nums">
              {{ formatNumber(folder.local_count) }} / {{ formatNumber(folder.cloud_count) }}
            </span>
            <span
              v-if="missingFor(folder) > 0"
              class="favcats__badge favcats__badge--missing"
              data-testid="favcat-missing"
            >
              {{ t("favorites.page.missingBadge", { n: missingFor(folder) }) }}
            </span>
            <span v-else class="favcats__badge favcats__badge--synced">
              {{ t("favorites.page.synced") }}
            </span>
          </div>
          <div class="favcats__mini-bar" aria-hidden="true">
            <span
              class="favcats__mini-bar-fill"
              :class="{ 'favcats__mini-bar-fill--ok': missingFor(folder) === 0 }"
              :style="{ width: `${folderSyncPercent(folder)}%` }"
            />
          </div>
        </div>

        <div
          class="favcats__size favcats__cell--size"
          role="cell"
          :title="t('favorites.page.cloudLocalHint')"
        >
          <span class="favcats__size-local">{{ formatBytes(folder.local_size) || "0 B" }}</span>
          <span class="favcats__size-cloud">
            ~{{ formatBytes(folder.cloud_size) || "0 B" }}
          </span>
        </div>

        <div class="favcats__cell favcats__cell--switch" role="cell">
          <Switch
            :model-value="folder.enabled"
            :disabled="saving"
            :label="`${folderTitle(folder)} ${t('legacy.enabled')}`"
            data-testid="favcat-enabled"
            @update:model-value="folder.enabled = $event"
          />
        </div>

        <div class="favcats__cell favcats__cell--mode" role="cell">
          <Select
            :model-value="folder.mode"
            size="sm"
            :disabled="saving"
            :options="modeOptions"
            :aria-label="`${folderTitle(folder)} ${t('legacy.mode')}`"
            data-testid="favcat-mode"
            @update:model-value="folder.mode = $event"
          />
        </div>

        <div
          class="favcats__cell favcats__cell--interval"
          role="cell"
          data-testid="favcat-interval"
          :title="t('favorites.page.minIntervalBadge')"
          @focusout="onIntervalBlur(folder)"
        >
          <Input
            class="favcats__interval-val"
            :model-value="folder.interval_input"
            size="sm"
            type="number"
            :disabled="saving"
            :aria-label="`${folderTitle(folder)} ${t('favorites.page.interval')}`"
            :min="folder.interval_unit === 'minutes' ? MIN_POLL_INTERVAL_MINUTES : 1"
            :step="1"
            data-testid="favcat-interval-value"
            @update:model-value="onIntervalValue(folder, $event)"
            @change="onIntervalBlur(folder)"
          />
          <Select
            class="favcats__interval-unit"
            :model-value="folder.interval_unit"
            size="sm"
            :disabled="saving"
            :options="unitOptionsFor(folder)"
            :aria-label="`${folderTitle(folder)} ${t('favorites.page.intervalUnitLabel')}`"
            data-testid="favcat-interval-unit"
            @update:model-value="onIntervalUnit(folder, $event)"
          />
        </div>

        <div class="favcats__cell favcats__cell--action" role="cell">
          <Button
            variant="outlined"
            size="sm"
            icon="retry"
            data-testid="favcat-check"
            @click="checkOne(folder.favcat)"
          >
            {{ t("favorites.page.checkShort") }}
          </Button>
          <RouterLink
            v-if="missingFor(folder) > 0"
            class="favcats__backfill"
            :to="{ path: `/favorites/${folder.favcat}`, query: { state: 'cloud' } }"
            data-testid="favcat-backfill"
          >
            <span>{{ t("favorites.page.backfillAction") }}</span>
            <Icon name="external-link" size="sm" aria-hidden="true" />
          </RouterLink>
        </div>
      </div>
    </div>

    <!-- Floating unsaved changes bar -->
    <div v-if="dirty" class="favcats__savebar" data-testid="favorites-save-bar" role="status">
      <div class="favcats__savebar-msg">
        <span class="favcats__savebar-dot" aria-hidden="true" />
        <span>{{ t("favorites.page.modifiedSummary", { n: modifiedCount }) }}</span>
      </div>
      <div class="favcats__savebar-actions">
        <Button
          variant="outlined"
          size="md"
          :disabled="saving"
          data-testid="favorites-undo"
          @click="undoChanges"
        >
          {{ t("favorites.page.undoChanges") }}
        </Button>
        <Button
          variant="filled"
          size="md"
          icon="check"
          :loading="saving"
          data-testid="favorites-save"
          @click="save"
        >
          {{ t("favorites.page.saveChanges") }}
        </Button>
      </div>
    </div>

    <p v-if="statusError" class="favcats__error" role="alert">
      {{ t("favorites.page.checkStatusError") }}: {{ statusError }}
    </p>
  </section>
</template>

<style scoped>
.favcats {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.favcats--dirty {
  padding-bottom: var(--gv-space-7);
}

.favcats__link {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-1);
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-large);
  text-decoration: none;
  white-space: nowrap;
}

.favcats__link:hover {
  text-decoration: underline;
}

/* --------------------------------------------------------------- KPI grid */

.favcats__kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--gv-space-3);
}

.fav-kpi {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-3) var(--gv-space-4);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
  min-width: 0;
}

.fav-kpi__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.fav-kpi__label {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-medium);
  white-space: nowrap;
}

.fav-kpi__pill {
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-success-container);
  color: var(--gv-color-on-success-container);
  font: var(--gv-type-label-small);
  white-space: nowrap;
}

.fav-kpi__pill--active {
  background: var(--gv-color-primary-container);
  color: var(--gv-color-on-primary-container);
}

.fav-kpi__pill--off {
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
}

.fav-kpi__pct {
  color: var(--gv-color-success);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.fav-kpi__value {
  display: flex;
  align-items: baseline;
  gap: var(--gv-space-1);
  color: var(--gv-color-on-surface);
  font: var(--gv-type-headline-small);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.fav-kpi__value--warn {
  color: var(--gv-color-primary-text);
}

.fav-kpi__muted {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-title-medium);
}

.fav-kpi__unit {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.fav-kpi__bar {
  height: 3px;
  margin-top: var(--gv-space-1);
  overflow: hidden;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
}

.fav-kpi__bar-fill {
  display: block;
  height: 100%;
  background: var(--gv-color-success);
}

.fav-kpi__sub {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.favcats__skeletons {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
}

/* ----------------------------------------------------------- 7-col table */

.favcats__table {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
}

/* Sized for 1280px viewport with 220px sidebar (1012px content width):
   fixed columns = 720px + 72px gaps/pad = 792px -> >=220px left for name. */
.favcats__row {
  display: grid;
  grid-template-columns: minmax(160px, 1.5fr) 136px 100px 56px 132px 168px 128px;
  align-items: center;
  gap: var(--gv-space-2);
  padding: var(--gv-space-2) var(--gv-space-3);
  border-bottom: 1px solid var(--gv-color-outline-variant);
}

.favcats__row:last-child {
  border-bottom: 0;
}

.favcats__row--head {
  padding-block: var(--gv-space-2);
  background: var(--gv-color-surface-container-low);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-medium);
}

.favcats__row--head span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.favcats__head-action {
  text-align: end;
}

.favcats__row:not(.favcats__row--head):hover {
  background: color-mix(in srgb, var(--gv-color-on-surface) 4%, transparent);
}

.favcats__row--modified {
  background: color-mix(in srgb, var(--gv-color-primary) 6%, transparent);
}

.favcats__name {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.favcats__dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: var(--gv-radius-full);
}

.favcats__name-link {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  min-width: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
  text-decoration: none;
}

.favcats__name-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.favcats__name-arrow {
  flex: none;
  color: var(--gv-color-on-surface-variant);
}

.favcats__name-link:hover {
  color: var(--gv-color-primary-text);
}

.favcats__name-link:hover .favcats__name-arrow {
  color: var(--gv-color-primary-text);
}

.favcats__ring {
  display: inline-flex;
  flex: none;
  width: var(--gv-space-5);
  height: var(--gv-space-5);
}

.favcats__ring-bg,
.favcats__ring-fg {
  fill: none;
  stroke-width: 3;
}

.favcats__ring-bg {
  stroke: var(--gv-color-surface-variant);
}

.favcats__ring-fg {
  stroke: var(--gv-color-primary);
  transform: rotate(-90deg);
  transform-origin: center;
}

.favcats__sync {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  min-width: 0;
}

.favcats__sync-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-1);
  white-space: nowrap;
}

.favcats__sync-nums {
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-small);
  font-variant-numeric: tabular-nums;
}

.favcats__badge {
  padding: 0 var(--gv-space-1);
  border-radius: var(--gv-radius-xs);
  font: var(--gv-type-label-small);
  white-space: nowrap;
}

.favcats__badge--missing {
  background: var(--gv-color-primary-container);
  color: var(--gv-color-on-primary-container);
}

.favcats__badge--synced {
  background: var(--gv-color-success-container);
  color: var(--gv-color-on-success-container);
}

.favcats__mini-bar {
  height: 3px;
  overflow: hidden;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
}

.favcats__mini-bar-fill {
  display: block;
  height: 100%;
  background: var(--gv-color-primary);
}

.favcats__mini-bar-fill--ok {
  background: var(--gv-color-success);
}

.favcats__size {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.favcats__size-local {
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-small);
}

.favcats__size-cloud {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
}

.favcats__cell {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  min-width: 0;
}

.favcats__cell--interval {
  gap: var(--gv-space-1);
}

.favcats__interval-val {
  width: 68px;
  flex: none;
}

.favcats__interval-unit {
  width: 92px;
  flex: none;
}

.favcats__cell--action {
  justify-content: flex-end;
  gap: var(--gv-space-1);
}

.favcats__backfill {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: var(--gv-size-control-sm);
  padding: 0 var(--gv-space-2);
  border: 1px solid var(--gv-color-primary);
  border-radius: var(--gv-radius-full);
  background: color-mix(in srgb, var(--gv-color-primary) 12%, transparent);
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-medium);
  text-decoration: none;
  white-space: nowrap;
}

.favcats__backfill:hover {
  background: color-mix(in srgb, var(--gv-color-primary) 20%, transparent);
}

.favcats__hint {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

/* ----------------------------------------------------- floating save bar */

.favcats__savebar {
  position: sticky;
  bottom: var(--gv-space-4);
  z-index: 15;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-3);
  padding: var(--gv-space-3) var(--gv-space-4);
  border: 1px solid var(--gv-color-primary);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container-highest);
  box-shadow: var(--gv-elev-3);
}

.favcats__savebar-msg {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-2);
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-medium);
}

.favcats__savebar-dot {
  width: 8px;
  height: 8px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-primary);
  flex: none;
}

.favcats__savebar-actions {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
}

.favcats__error {
  margin: 0;
  padding: var(--gv-space-2) var(--gv-space-3);
  color: var(--gv-color-error);
  font: var(--gv-type-body-small);
}

@media (max-width: 1240px) {
  .favcats__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .favcats__table {
    border: 0;
    background: transparent;
  }

  .favcats__row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas:
      "name switch"
      "count size"
      "mode interval"
      "action action";
    align-items: center;
    gap: var(--gv-space-2) var(--gv-space-3);
    margin-bottom: var(--gv-space-2);
    padding: var(--gv-space-3);
    border: 1px solid var(--gv-color-outline-variant);
    border-radius: var(--gv-radius-md);
    background: var(--gv-color-surface-container);
  }

  .favcats__row--head {
    display: none;
  }

  .favcats__cell--name {
    grid-area: name;
  }

  .favcats__cell--switch {
    grid-area: switch;
    justify-content: flex-end;
  }

  .favcats__cell--count {
    grid-area: count;
  }

  .favcats__cell--size {
    grid-area: size;
    align-items: flex-end;
  }

  .favcats__cell--mode {
    grid-area: mode;
  }

  .favcats__cell--interval {
    grid-area: interval;
    justify-content: flex-end;
  }

  .favcats__cell--action {
    grid-area: action;
    justify-content: flex-end;
  }
}

@media (max-width: 599.98px) {
  .favcats__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--gv-space-2);
  }

  .fav-kpi {
    padding: var(--gv-space-2) var(--gv-space-3);
  }

  .favcats__row {
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas:
      "name switch"
      "count size"
      "mode mode"
      "interval interval"
      "action action";
  }

  .favcats__cell--interval {
    justify-content: flex-start;
  }

  .favcats__savebar {
    bottom: calc(var(--gv-size-navbar) + var(--gv-space-2));
  }
}
</style>
