<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Checkbox from "@/components/ui/Checkbox.vue";
import Dialog from "@/components/ui/Dialog.vue";
import EmptyState from "@/components/ui/EmptyState.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Icon from "@/components/icons/Icon.vue";
import IconButton from "@/components/ui/IconButton.vue";
import Input from "@/components/ui/Input.vue";
import Menu from "@/components/ui/Menu.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import Pager from "@/components/ui/Pager.vue";
import SegmentedControl, { type SegmentedOption } from "@/components/ui/SegmentedControl.vue";
import SelectionBar from "@/components/ui/SelectionBar.vue";
import Select from "@/components/ui/Select.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import TextArea from "@/components/ui/TextArea.vue";
import Toolbar from "@/components/ui/Toolbar.vue";
import GalleryThumb from "@/views/updates/components/GalleryThumb.vue";
import { ensureAppSettings } from "@/composables/useAppSettings";
import { PAGE_SIZES, clampPageSize, formatBytes } from "@/stores/library";
import { useDownloadsStore } from "@/stores/downloads";
import { useSettingsStore } from "@/stores/settings";
import { useUiStore } from "@/stores/ui";
import {
  cancelDownload,
  clearSuccessfulDownloads,
  createDownloadsBatch,
  deleteDownloadTask,
  fetchDownloads,
  fetchQuota,
  retryAllDownloads,
  retryDownload,
  type DownloadQuality,
  type DownloadStatus,
  type DownloadStatusCounts,
  type DownloadTask,
  type QuotaInfo,
} from "@/api/downloads";
import { ensureMaintenanceMessages } from "@/views/updates/i18n";
import { ensureDownloadsMessages } from "./messages";
import { startVisiblePolling, type VisiblePoller } from "./poll";
import {
  canOpenGallery,
  errorSummary,
  ARCHIVE_PACK_DIFFERS,
  formatDuration,
  formatSpeed,
  ingestPhase,
  isIngestRetry,
  parseDownloadLinks,
  taskPercent,
} from "./format";

ensureDownloadsMessages();
// The reused GalleryThumb names the empty state from the maintenance namespace.
ensureMaintenanceMessages();

const { t, locale } = useI18n();
const route = useRoute();
const router = useRouter();
const downloads = useDownloadsStore();
const settings = useSettingsStore();
const ui = useUiStore();

const FILTERS: Array<DownloadStatus | "all"> = [
  "all",
  "downloading",
  "pending",
  "success",
  "failed",
  "cancelled",
];

const STATUSES: DownloadStatus[] = [
  "pending",
  "downloading",
  "success",
  "failed",
  "cancelled",
];

/** Status icon per task state (C13): a coloured glyph, never a bare word. */
const STATUS_ICONS: Record<
  string,
  "history" | "downloads" | "status-success" | "status-error" | "status-blocked"
> = {
  pending: "history",
  downloading: "downloads",
  success: "status-success",
  failed: "status-error",
  cancelled: "status-blocked",
};

const items = ref<DownloadTask[]>([]);
const total = ref(0);
const page = ref(1);
const loading = ref(true);
const error = ref("");
const filter = ref<DownloadStatus | "all">("all");
const selected = ref<number[]>([]);
const paused = computed(() => downloads.paused);
const pauseBusy = computed(() => downloads.pauseBusy);
const concurrencyLimit = ref(2);
const quota = ref<QuotaInfo | null>(null);
const quotaError = ref("");
const urls = ref("");
const quality = ref<"" | DownloadQuality>("");
const adding = ref(false);
const batchOpen = ref(false);
const counts = ref<DownloadStatusCounts>({
  all: 0,
  pending: 0,
  downloading: 0,
  completed: 0,
  success: 0,
  failed: 0,
  cancelled: 0,
  ingesting: 0,
  ingest_failed: 0,
});
const countsLoaded = ref(false);
const dialog = ref<
  "" | "delete" | "delete-selected" | "clear-success" | "retry-failed" | "retry-all" | "archive"
>("");
const pendingDelete = ref<number[]>([]);
const archiveQuality = ref<DownloadQuality>("resample");
let requestSeq = 0;
let poller: VisiblePoller | null = null;

const pageSize = computed(() => clampPageSize(settings.pageSize, 24));
const pageCount = computed(() =>
  Math.max(1, Math.ceil(total.value / Math.max(1, pageSize.value))),
);
const pageSizeChoices = computed(() => [...PAGE_SIZES]);
const hasSelection = computed(() => selected.value.length > 0);
const allCurrentSelected = computed(
  () => items.value.length > 0 && items.value.every((item) => selected.value.includes(item.id)),
);

const failedCount = computed(() => counts.value.failed);
const activeDownloadingCount = computed(() => counts.value.downloading);
const pendingCount = computed(() => counts.value.pending);
const completedCount = computed(() => counts.value.completed || counts.value.success);
const cancelledCount = computed(() => counts.value.cancelled);

const statusOptions = computed<SegmentedOption[]>(() =>
  FILTERS.map((value) => {
    const label = value === "all" ? t("legacy.filterAll") : statusLabel(value);
    const count =
      value === "all"
        ? counts.value.all
        : value === "success"
          ? completedCount.value
          : counts.value[value];
    return {
      value,
      label: countsLoaded.value ? `${label} ${count}` : label,
    };
  }),
);

const gpFormatted = computed(() => {
  if (!quota.value || quota.value.gp === null) return "—";
  return `${new Intl.NumberFormat(locale.value === "zh" ? "zh-CN" : "en-US").format(quota.value.gp)} GP`;
});

const quotaLimit = computed(() => quota.value?.image_limit ?? null);
const quotaPercent = computed(() => {
  if (!quotaLimit.value || quotaLimit.value.limit <= 0) return 0;
  return Math.min(100, Math.round((quotaLimit.value.current / quotaLimit.value.limit) * 100));
});
const quotaNearLimit = computed(
  () =>
    Boolean(quotaLimit.value && quotaLimit.value.limit > 0) &&
    (quotaLimit.value?.current ?? 0) / (quotaLimit.value?.limit ?? 1) > 0.8,
);

const qualityOptions = computed(() => [
  { value: "", label: t("legacy.dlDefaultQuality") },
  { value: "resample", label: t("legacy.qualityResample") },
  { value: "original", label: t("legacy.qualityOriginal") },
]);
const archiveQualityOptions = computed(() => [
  { value: "resample", label: t("legacy.archiveTierResample") },
  { value: "original", label: t("legacy.archiveTierOriginal") },
]);

function first(value: unknown): string {
  if (Array.isArray(value)) return first(value[0]);
  return value === null || value === undefined ? "" : String(value);
}

function statusLabel(status: string): string {
  const key: Record<string, string> = {
    pending: "dlStatusPending",
    downloading: "dlStatusDownloading",
    success: "dlStatusSuccess",
    failed: "dlStatusFailed",
    cancelled: "dlStatusCancelled",
  };
  return t(`legacy.${key[status] ?? "dlStatusPending"}`);
}

function statusIcon(task: DownloadTask) {
  const phase = ingestPhase(task);
  if (phase === "ingesting") return "downloads";
  if (phase === "ingest-failed") return "status-error";
  if (task.status === "success" && task.archive_status === "fail") return "status-warning";
  return STATUS_ICONS[task.status] ?? "status-info";
}

function isArchiveTask(task: DownloadTask): boolean {
  return Boolean(task.mode && task.mode.includes("archive"));
}

function isLive(task: DownloadTask): boolean {
  return task.status === "pending" || task.status === "downloading";
}

function isFailureRow(task: DownloadTask): boolean {
  return (
    task.status === "failed" ||
    (task.status === "success" && task.archive_status === "fail")
  );
}

function badgeText(task: DownloadTask): string {
  if (isArchiveTask(task) && task.archive_fallback) return t("legacy.dlBadgeArchiveFallback");
  const tier =
    task.quality === "original" ? t("legacy.archiveTierOriginal") : t("legacy.archiveTierResample");
  return `${isArchiveTask(task) ? t("legacy.dlBadgeArchive") : t("legacy.dlBadgePages")} · ${tier}`;
}

function statusText(task: DownloadTask): string {
  const phase = ingestPhase(task);
  if (phase === "ingesting") return t("downloads.ingest.pending");
  if (phase === "ingest-failed") return t("downloads.ingest.failed");
  if (task.status === "success" && task.archive_status) {
    if (task.archive_status === "ok") return t("legacy.dlArchivedCold");
    if (task.archive_status === "pending") return t("legacy.dlArchivePending");
    if (task.archive_status === "fail") {
      return t("legacy.dlArchiveFail");
    }
  }
  return statusLabel(task.status);
}

function retryLabel(task: DownloadTask): string {
  return isIngestRetry(task) ? t("downloads.ingest.retry") : t("legacy.retry");
}

function formatTimeShort(iso: string | null | undefined): string {
  if (!iso) return "";
  const time = new Date(iso).getTime();
  if (Number.isNaN(time)) return "";
  const diffMin = Math.floor((Date.now() - time) / 60000);
  if (diffMin >= 0 && diffMin < 2) return locale.value === "zh" ? "刚刚" : "Just now";
  if (diffMin >= 2 && diffMin < 60) {
    return locale.value === "zh" ? `${diffMin} 分钟前` : `${diffMin}m ago`;
  }
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours >= 1 && diffHours < 24) {
    return locale.value === "zh" ? `${diffHours} 小时前` : `${diffHours}h ago`;
  }
  const d = new Date(time);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatBackoff(task: DownloadTask): string {
  if (task.status !== "pending") return "";
  const parts: string[] = [];
  if (task.retry_count) {
    parts.push(
      task.max_retries
        ? `${t("downloads.progress.retryCount", { n: task.retry_count })} / ${task.max_retries}`
        : t("downloads.progress.retryCount", { n: task.retry_count }),
    );
  }
  if (task.retry_at) {
    const dt = new Date(task.retry_at);
    if (!Number.isNaN(dt.getTime())) {
      const pad = (n: number) => String(n).padStart(2, "0");
      parts.push(
        t("downloads.progress.backoffUntil", {
          time: `${pad(dt.getHours())}:${pad(dt.getMinutes())}`,
        }),
      );
    }
  }
  return parts.join(" · ");
}

function rowErrorText(task: DownloadTask): string {
  if (task.status === "success" && task.archive_status === "fail" && task.archive_error) {
    return task.archive_error === ARCHIVE_PACK_DIFFERS
      ? t("downloads.archivePackDiffers")
      : task.archive_error;
  }
  const summary = errorSummary(task.error_message);
  if (!summary) return "";
  return summary === "gone" ? t("legacy.dlGone") : summary;
}

function completedFacts(task: DownloadTask): string {
  const parts: string[] = [];
  if (task.total_pages) parts.push(`${task.total_pages}P`);
  if (task.size_bytes) parts.push(formatBytes(task.size_bytes));
  parts.push(badgeText(task));
  const finished = formatTimeShort(task.finished_at);
  if (finished) parts.push(finished);
  return parts.filter(Boolean).join(" · ");
}

function taskMeta(task: DownloadTask): string {
  const parts: string[] = [];
  if (task.total_pages) parts.push(`${task.current_page ?? 0}/${task.total_pages}`);
  const backoff = formatBackoff(task);
  if (backoff) parts.push(backoff);
  const err = rowErrorText(task);
  if (err && !isFailureRow(task)) parts.push(`${t("legacy.error")}: ${err}`);
  return parts.join(" · ");
}

function speedText(task: DownloadTask): string {
  if (task.status !== "downloading") return "";
  const parts: string[] = [];
  const speed = formatSpeed(task.speed);
  if (speed) parts.push(`${t("downloads.progress.speed")} ${speed}`);
  const eta = formatDuration(task.eta_seconds);
  if (eta) parts.push(`${t("downloads.progress.eta")} ${eta}`);
  if (progressOf(task) === null) parts.push(t("downloads.progress.enumerating"));
  return parts.join(" · ");
}

/** One-line meta as the list renders it; also the tooltip for clipped text. */
function metaText(task: DownloadTask): string {
  if (task.status === "success" && task.archive_status !== "fail") {
    return [statusText(task), completedFacts(task)].filter(Boolean).join(" · ");
  }
  const percent = task.status === "downloading" ? progressOf(task) : null;
  return [statusText(task), taskMeta(task), percent !== null ? `${percent}%` : "", speedText(task)]
    .filter(Boolean)
    .join(" · ");
}

function progressOf(task: DownloadTask): number | null {
  return taskPercent(task.current_page, task.total_pages);
}

function openGallery(task: DownloadTask): void {
  if (!canOpenGallery(task) || task.gallery_id == null) return;
  void router.push({ name: "gallery", params: { id: task.gallery_id } });
}

function isSelected(id: number): boolean {
  return selected.value.includes(id);
}

function toggleSelected(id: number, checked: boolean): void {
  if (checked && !isSelected(id)) selected.value = [...selected.value, id];
  if (!checked) selected.value = selected.value.filter((value) => value !== id);
}

function selectAll(): void {
  if (allCurrentSelected.value) {
    const current = new Set(items.value.map((item) => item.id));
    selected.value = selected.value.filter((id) => !current.has(id));
    return;
  }
  const merged = new Set([...selected.value, ...items.value.map((item) => item.id)]);
  selected.value = [...merged];
}

function clearSelection(): void {
  selected.value = [];
}

function setFilter(value: DownloadStatus | "all"): void {
  if (filter.value === value) return;
  filter.value = value;
  selected.value = [];
  void router.push({
    name: "downloads",
    query: value === "all" ? {} : { filter: value },
  });
}

function onFilterChange(value: string): void {
  setFilter(value as DownloadStatus | "all");
}

function goPage(target: number): void {
  if (target === page.value) return;
  void router.push({ name: "downloads", query: { ...route.query, page: String(target) } });
}

function onPageSize(value: number): void {
  const next = clampPageSize(value, settings.pageSize);
  settings.setPageSize(next);
  void router.push({ name: "downloads", query: { ...route.query, page: "1" } });
}

function onSinglePaste(event: ClipboardEvent): void {
  const pasted = event.clipboardData?.getData("text") ?? "";
  if (pasted.includes("\n")) {
    batchOpen.value = true;
  }
}

function onUrlsUpdate(value: string): void {
  urls.value = value;
  if (!batchOpen.value && value.includes("\n")) {
    batchOpen.value = true;
  }
}

function applyCounts(incoming?: DownloadStatusCounts): boolean {
  if (!incoming) return false;
  counts.value = {
    all: Number(incoming.all) || 0,
    pending: Number(incoming.pending) || 0,
    downloading: Number(incoming.downloading) || 0,
    completed: Number(incoming.completed ?? incoming.success) || 0,
    success: Number(incoming.success ?? incoming.completed) || 0,
    failed: Number(incoming.failed) || 0,
    cancelled: Number(incoming.cancelled) || 0,
    ingesting: Number(incoming.ingesting) || 0,
    ingest_failed: Number(incoming.ingest_failed) || 0,
  };
  countsLoaded.value = true;
  return true;
}

function syncFromRoute(): void {
  const raw = first(route.query.filter) as DownloadStatus | "";
  filter.value = FILTERS.includes(raw as DownloadStatus) ? (raw as DownloadStatus) : "all";
  const parsedPage = Number.parseInt(first(route.query.page), 10);
  page.value = Number.isFinite(parsedPage) && parsedPage > 0 ? parsedPage : 1;
  void load();
}

async function load(): Promise<void> {
  const seq = ++requestSeq;
  loading.value = true;
  error.value = "";
  try {
    const data = await fetchDownloads({
      page: page.value,
      page_size: pageSize.value,
      status: filter.value === "all" ? undefined : filter.value,
    });
    if (seq !== requestSeq) return;
    items.value = data.items;
    total.value = data.total;
    const alive = new Set(data.items.map((item) => item.id));
    selected.value = selected.value.filter((id) => alive.has(id));
    if (!applyCounts(data.counts)) {
      void loadCountsFallback(seq);
    }
  } catch (cause) {
    if (seq !== requestSeq) return;
    error.value = cause instanceof Error ? cause.message : String(cause);
    items.value = [];
    total.value = 0;
  } finally {
    if (seq === requestSeq) {
      loading.value = false;
      ensurePoller();
    }
  }
}

/** Legacy fallback when a mock/older server omits `counts` from GET /api/downloads. */
async function loadCountsFallback(seq = requestSeq): Promise<void> {
  try {
    const entries = await Promise.all(
      STATUSES.map(async (status) => {
        const data = await fetchDownloads({ page: 1, page_size: 1, status });
        return [status, data.total] as const;
      }),
    );
    if (seq !== requestSeq) return;
    const next: DownloadStatusCounts = {
      all: 0,
      pending: 0,
      downloading: 0,
      completed: 0,
      success: 0,
      failed: 0,
      cancelled: 0,
      ingesting: 0,
      ingest_failed: 0,
    };
    for (const [status, count] of entries) {
      next.all += count;
      if (status === "success") {
        next.success = count;
        next.completed = count;
      } else {
        next[status] = count;
      }
    }
    applyCounts(next);
  } catch {
    /* keep previous counts */
  }
}

function ensurePoller(): void {
  if (poller) return;
  poller = startVisiblePolling(() => {
    void refreshSilently();
  }, 2000);
}

async function refreshSilently(): Promise<void> {
  const seq = requestSeq;
  try {
    const data = await fetchDownloads({
      page: page.value,
      page_size: pageSize.value,
      status: filter.value === "all" ? undefined : filter.value,
    });
    if (seq !== requestSeq) return;
    items.value = data.items;
    total.value = data.total;
    const alive = new Set(data.items.map((item) => item.id));
    selected.value = selected.value.filter((id) => alive.has(id));
    applyCounts(data.counts);
  } catch {
    /* polling failures never stop the scheduler */
  }
}

async function loadQuota(): Promise<void> {
  try {
    quota.value = await fetchQuota();
    quotaError.value = "";
  } catch (cause) {
    quotaError.value = cause instanceof Error ? cause.message : t("downloads.quota.error");
  }
}

async function loadConcurrency(): Promise<void> {
  const appSettings = await ensureAppSettings();
  const raw = Number(appSettings?.download_concurrency);
  if (Number.isFinite(raw) && raw > 0) {
    concurrencyLimit.value = Math.trunc(raw);
  }
}

async function loadPause(): Promise<void> {
  try {
    await downloads.loadPause();
  } catch {
    /* keep the previous state */
  }
}

async function togglePause(): Promise<void> {
  if (pauseBusy.value) return;
  try {
    await downloads.togglePause();
  } catch (cause) {
    ui.error(
      cause instanceof Error && cause.message
        ? cause.message
        : t("downloads.page.pauseFailed"),
    );
  }
}

function actionError(cause: unknown): void {
  const status =
    cause && typeof cause === "object" && "status" in cause
      ? (cause as { status?: number }).status
      : undefined;
  if (status === 409) {
    ui.error(t("legacy.dlAlreadyActive"));
    return;
  }
  ui.error(cause instanceof Error ? cause.message : t("legacy.error"));
}

function cancelError(cause: unknown): void {
  const status =
    cause && typeof cause === "object" && "status" in cause
      ? (cause as { status?: number }).status
      : undefined;
  if (status === 409) {
    const detail =
      cause && typeof cause === "object" && "detail" in cause
        ? (cause as { detail?: unknown }).detail
        : null;
    const finished =
      detail && typeof detail === "object" && "status" in detail
        ? String((detail as { status?: unknown }).status ?? "")
        : "";
    ui.info(
      finished
        ? t("downloads.cancel.finishedStatus", { status: statusLabel(finished) })
        : t("downloads.cancel.finished"),
    );
    void refreshSilently();
    return;
  }
  actionError(cause);
}

async function cancel(id: number): Promise<void> {
  try {
    await cancelDownload(id);
    ui.success(`#${id} ${t("legacy.dlStatusCancelled")}`);
    await refreshSilently();
  } catch (cause) {
    cancelError(cause);
  }
}

function applyRetryResult(id: number, status: string): void {
  const task = items.value.find((item) => item.id === id);
  if (!task) return;
  task.status = status;
  if (status === "downloading") task.ingest_status = "pending";
  else task.ingest_status = null;
  task.error_message = null;
}

function retryToast(status: string): string {
  return status === "downloading"
    ? t("downloads.ingest.retrying")
    : t("legacy.dlQueued");
}

async function retry(id: number): Promise<void> {
  try {
    const result = await retryDownload(id);
    applyRetryResult(id, result.status);
    ui.success(`#${id} ${retryToast(result.status)}`);
    await refreshSilently();
  } catch (cause) {
    actionError(cause);
  }
}

function openDelete(id: number): void {
  pendingDelete.value = [id];
  dialog.value = "delete";
}

function openDeleteSelected(): void {
  if (!hasSelection.value) {
    ui.info(t("legacy.deleteSel"));
    return;
  }
  pendingDelete.value = [...selected.value];
  dialog.value = "delete-selected";
}

async function confirmDelete(): Promise<void> {
  const ids = [...pendingDelete.value];
  let ok = 0;
  let fail = 0;
  for (const id of ids) {
    try {
      await deleteDownloadTask(id);
      ok += 1;
    } catch {
      fail += 1;
    }
  }
  dialog.value = "";
  pendingDelete.value = [];
  selected.value = selected.value.filter((id) => !ids.includes(id));
  const summary = `${ok} ${t("legacy.deleted")}${fail ? `, ${fail} ${t("legacy.dlStatusFailed")}` : ""}`;
  if (ok) ui.success(summary);
  else ui.error(summary);
  await load();
}

async function clearSuccess(): Promise<void> {
  if (dialog.value !== "clear-success") return;
  dialog.value = "";
  try {
    const deleted = await clearSuccessfulDownloads();
    ui.success(t("legacy.clearedSuccessDl", { count: deleted }));
    await load();
  } catch (cause) {
    actionError(cause);
  }
}

async function retryFailedOnly(): Promise<void> {
  if (dialog.value !== "retry-failed") return;
  dialog.value = "";
  try {
    const count = await retryAllDownloads({ statuses: ["failed"] });
    ui.success(t("legacy.retryAllSuccess", { count }));
    await load();
  } catch (cause) {
    actionError(cause);
  }
}

async function retryAll(): Promise<void> {
  if (dialog.value !== "retry-all") return;
  dialog.value = "";
  try {
    const count = await retryAllDownloads();
    ui.success(t("legacy.retryAllSuccess", { count }));
    await load();
  } catch (cause) {
    actionError(cause);
  }
}

async function retrySelected(): Promise<void> {
  if (!hasSelection.value) {
    ui.info(t("legacy.retrySelected"));
    return;
  }
  let queued = 0;
  let ingest = 0;
  let fail = 0;
  for (const id of [...selected.value]) {
    try {
      const result = await retryDownload(id);
      applyRetryResult(id, result.status);
      if (result.status === "downloading") ingest += 1;
      else queued += 1;
    } catch {
      fail += 1;
    }
  }
  const parts: string[] = [];
  if (queued) parts.push(`${queued} ${t("legacy.dlQueued")}`);
  if (ingest) parts.push(`${ingest} ${t("downloads.ingest.retryQueued")}`);
  if (fail) parts.push(`${fail} ${t("legacy.dlStatusFailed")}`);
  const summary = parts.join(", ");
  if (queued || ingest) ui.success(summary);
  else ui.error(summary || t("legacy.error"));
  await refreshSilently();
}

async function addDownloads(archive = false): Promise<void> {
  if (adding.value) return;
  const parsed = parseDownloadLinks(urls.value);
  if (!parsed.length) {
    ui.error(t("downloads.batch.empty"));
    return;
  }
  if (archive && dialog.value === "archive") {
    dialog.value = "";
  }
  adding.value = true;
  try {
    const result = await createDownloadsBatch({
      items: parsed,
      quality: archive ? archiveQuality.value : quality.value || undefined,
      mode: archive ? "archive" : undefined,
    });
    ui.success(
      t("downloads.batch.summary", {
        queued: result.queued,
        skipped: result.skipped,
        gone: result.gone,
        failed: result.failed,
      }),
    );
    urls.value = "";
    batchOpen.value = false;
    await load();
    await loadQuota();
  } catch (cause) {
    actionError(cause);
  } finally {
    adding.value = false;
  }
}

function openArchive(): void {
  if (!parseDownloadLinks(urls.value).length) {
    ui.error(t("downloads.batch.empty"));
    return;
  }
  archiveQuality.value = "resample";
  dialog.value = "archive";
}

watch(
  () => route.query,
  () => syncFromRoute(),
  { immediate: true, deep: true },
);

onMounted(() => {
  void loadPause();
  void loadQuota();
  void loadConcurrency();
});

onBeforeUnmount(() => {
  requestSeq += 1;
  poller?.stop();
  poller = null;
});
</script>

<template>
  <section class="downloads" data-testid="downloads-view">
    <PageHeader
      :title="t('legacy.downloads')"
      :count="countsLoaded ? counts.all : total"
      testid="downloads-header"
    >
      <template #actions>
        <div class="downloads__status" data-testid="downloads-status">
          <span
            class="downloads__scheduler"
            :class="{ 'downloads__scheduler--paused': paused }"
            data-testid="downloads-scheduler"
          >
            <span class="downloads__scheduler-dot" aria-hidden="true" />
            <span>
              {{
                paused
                  ? t("downloads.kpi.schedulerPaused")
                  : t("downloads.kpi.schedulerRunning")
              }}
            </span>
            <span aria-hidden="true">·</span>
            <span>
              {{
                t("downloads.kpi.concurrency", {
                  active: activeDownloadingCount,
                  limit: concurrencyLimit,
                })
              }}
            </span>
          </span>

          <span class="downloads__pill" data-testid="downloads-gp">
            {{ t("legacy.gpTitle") }} {{ gpFormatted }}
            <template v-if="quota?.cached"> · {{ t("downloads.quota.cached") }}</template>
          </span>

          <span
            class="downloads__pill"
            :class="{ 'downloads__pill--warn': quotaNearLimit }"
            data-testid="downloads-quota"
          >
            <template v-if="quotaLimit">
              {{ t("legacy.imageLimitTitle") }} {{ quotaLimit.current }} / {{ quotaLimit.limit }}
            </template>
            <template v-else-if="quotaError">{{ quotaError }}</template>
            <template v-else>{{ t("legacy.imageLimitTitle") }} —</template>
          </span>

          <Button
            :variant="paused ? 'filled' : 'outlined'"
            size="md"
            :icon="paused ? 'play' : 'pause'"
            :loading="pauseBusy"
            :title="t('legacy.pauseHint')"
            data-testid="downloads-pause"
            @click="togglePause"
          >
            {{ paused ? t("legacy.resume") : t("legacy.pause") }}
          </Button>

          <Button
            v-if="failedCount > 0"
            variant="outlined"
            size="md"
            danger
            icon="retry"
            data-testid="downloads-retry-failed"
            @click="dialog = 'retry-failed'"
          >
            {{ t("downloads.page.retryFailed", { n: failedCount }) }}
          </Button>
        </div>
      </template>
    </PageHeader>

    <!-- 52px single-line quick add bar; expands to multi-line TextArea on demand or multi-line paste -->
    <section class="downloads__add" :aria-label="t('legacy.dlAddTitle')" data-testid="downloads-add-bar">
      <form class="downloads__add-form" @submit.prevent="addDownloads(false)">
        <div
          class="downloads__add-row"
          data-testid="downloads-add-actions"
          data-gv-toolbar="downloads-add-actions"
        >
          <div v-if="!batchOpen" class="downloads__single-input" @paste="onSinglePaste">
            <Input
              :model-value="urls"
              size="md"
              icon="downloads"
              clearable
              :placeholder="t('downloads.batch.singlePlaceholder')"
              :aria-label="t('legacy.dlAddPlaceholder')"
              data-testid="downloads-urls"
              @update:model-value="onUrlsUpdate"
              @enter="addDownloads(false)"
            />
          </div>
          <span v-else class="downloads__add-batch-label">{{ t("legacy.dlAddTitle") }}</span>

          <Select
            v-model="quality"
            size="md"
            class="downloads__quality"
            :options="qualityOptions"
            :aria-label="t('legacy.dlDefaultQuality')"
            data-testid="downloads-quality"
          />
          <Button type="submit" size="md" :loading="adding" data-testid="downloads-add">
            {{ t("legacy.dlAddSubmit") }}
          </Button>
          <Button
            type="button"
            variant="outlined"
            size="md"
            data-testid="downloads-add-archive"
            @click="openArchive"
          >
            {{ t("legacy.dlAddArchive") }}
          </Button>
          <Button
            type="button"
            variant="text"
            size="md"
            :icon-end="batchOpen ? 'chevron-up' : 'chevron-down'"
            :aria-expanded="batchOpen"
            data-testid="downloads-add-toggle"
            @click="batchOpen = !batchOpen"
          >
            {{
              batchOpen
                ? t("downloads.batch.collapseBatch")
                : t("downloads.batch.toggleBatch")
            }}
          </Button>
        </div>

        <div v-if="batchOpen" class="downloads__batch-area">
          <TextArea
            :model-value="urls"
            :rows="3"
            :aria-label="t('legacy.dlAddPlaceholder')"
            :placeholder="t('legacy.dlAddPlaceholder')"
            data-testid="downloads-urls"
            @update:model-value="urls = $event"
          />
          <p class="downloads__add-hint">{{ t("legacy.dlAddHint") }}</p>
        </div>
      </form>
    </section>

    <!-- 4 real KPI summary cards (strictly backend counts & quota; zero fabricated metrics) -->
    <div class="downloads__kpis" data-testid="downloads-kpis">
      <article class="kpi-card" data-testid="kpi-active">
        <div class="kpi-card__head">
          <span class="kpi-card__label">{{ t("downloads.kpi.active") }}</span>
          <span
            class="kpi-card__dot"
            :class="{ 'kpi-card__dot--active': activeDownloadingCount > 0 && !paused }"
            aria-hidden="true"
          />
        </div>
        <div class="kpi-card__value">
          <span>{{ activeDownloadingCount }}</span>
          <span class="kpi-card__slash">/</span>
          <span class="kpi-card__muted">{{ pendingCount }}</span>
        </div>
        <p class="kpi-card__sub">
          {{
            t("downloads.kpi.concurrency", {
              active: activeDownloadingCount,
              limit: concurrencyLimit,
            })
          }}
        </p>
      </article>

      <article class="kpi-card" data-testid="kpi-completed">
        <div class="kpi-card__head">
          <span class="kpi-card__label">{{ t("downloads.kpi.completed") }}</span>
        </div>
        <div class="kpi-card__value">{{ completedCount }}</div>
        <p class="kpi-card__sub">
          {{
            counts.ingesting > 0
              ? t("downloads.kpi.ingestingHint", { n: counts.ingesting })
              : t("downloads.kpi.completedSub")
          }}
        </p>
      </article>

      <article
        class="kpi-card"
        :class="{ 'kpi-card--error': failedCount > 0 }"
        data-testid="kpi-failed"
      >
        <div class="kpi-card__head">
          <span class="kpi-card__label">{{ t("downloads.kpi.failed") }}</span>
        </div>
        <div class="kpi-card__value" :class="{ 'kpi-card__value--error': failedCount > 0 }">
          {{ failedCount }}
        </div>
        <div v-if="failedCount > 0" class="kpi-card__foot">
          <Button
            variant="text"
            size="sm"
            class="kpi-card__action"
            data-testid="kpi-failed-filter"
            @click="setFilter('failed')"
          >
            {{
              counts.ingest_failed > 0
                ? t("downloads.kpi.ingestFailedHint", { n: counts.ingest_failed })
                : t("downloads.kpi.failedFilterHint")
            }}
          </Button>
        </div>
        <p v-else class="kpi-card__sub">
          {{ t("downloads.kpi.noneFailed") }}
        </p>
      </article>

      <article
        class="kpi-card"
        :class="{ 'kpi-card--warn': quotaNearLimit }"
        data-testid="kpi-limit"
      >
        <div class="kpi-card__head">
          <span class="kpi-card__label">{{ t("downloads.kpi.imageLimit") }}</span>
          <span v-if="quotaLimit" class="kpi-card__badge">{{ quotaPercent }}%</span>
        </div>
        <div class="kpi-card__value">
          <template v-if="quotaLimit">
            <span>{{ quotaLimit.current }}</span>
            <span class="kpi-card__slash">/</span>
            <span class="kpi-card__muted">{{ quotaLimit.limit }}</span>
          </template>
          <template v-else>—</template>
        </div>
        <p class="kpi-card__sub">
          {{ t("downloads.kpi.cancelledSub", { n: cancelledCount }) }}
        </p>
      </article>
    </div>

    <Toolbar class="downloads__filters" size="lg" testid="downloads-filters">
      <div class="downloads__filter-scroll">
        <SegmentedControl
          :model-value="filter"
          :options="statusOptions"
          :label="t('downloads.page.statusLabel')"
          testid="downloads-status-segmented"
          @update:model-value="onFilterChange"
        />
      </div>
      <div class="downloads__filter-actions">
        <Button
          variant="outlined"
          size="md"
          icon="clear"
          data-testid="downloads-clear-success-btn"
          @click="dialog = 'clear-success'"
        >
          {{ t("legacy.clearSuccessDl") }}
        </Button>
        <Menu
          class="downloads__more"
          :label="t('downloads.page.more')"
          align="end"
          testid="downloads-more"
        >
          <template #default="{ close }">
            <div class="downloads__menu">
              <Button
                variant="text"
                icon="retry"
                data-testid="downloads-retry-all"
                @click="close(); dialog = 'retry-all'"
              >
                {{ t("legacy.retryAll") }}
              </Button>
              <Button
                variant="text"
                icon="clear"
                data-testid="downloads-clear-success"
                @click="close(); dialog = 'clear-success'"
              >
                {{ t("legacy.clearSuccessDl") }}
              </Button>
            </div>
          </template>
        </Menu>
      </div>
    </Toolbar>

    <SelectionBar
      :count="selected.length"
      :label="t('downloads.page.selected', { n: selected.length })"
      testid="downloads-selection"
      @clear="clearSelection"
    >
      <Button
        variant="tonal"
        icon="retry"
        data-testid="downloads-retry-selected"
        @click="retrySelected"
      >
        {{ t("legacy.retrySelected") }}
      </Button>
      <template #danger>
        <Button
          variant="outlined"
          danger
          icon="delete"
          data-testid="downloads-delete-selected"
          @click="openDeleteSelected"
        >
          {{ t("legacy.deleteSel") }}
        </Button>
      </template>
    </SelectionBar>

    <ErrorState
      v-if="error && !items.length"
      :title="t('common.errorTitle')"
      :body="error"
      :retry-label="t('common.retry')"
      @retry="load"
    />

    <div v-else-if="loading" class="downloads__list" aria-hidden="true">
      <Skeleton v-for="index in 4" :key="index" variant="list" />
    </div>

    <EmptyState
      v-else-if="!items.length"
      :title="t('legacy.noTasks')"
      :body="t('legacy.dlAddHint')"
      testid="downloads-empty"
    />

    <template v-else>
      <div class="downloads__listbar" data-testid="downloads-listbar">
        <Checkbox
          :model-value="allCurrentSelected"
          :indeterminate="hasSelection && !allCurrentSelected"
          :label="t('legacy.selectAll')"
          data-testid="downloads-select-all"
          @change="selectAll"
        />
        <span class="downloads__listbar-count">
          {{ t("downloads.page.shown", { shown: items.length, total }) }}
        </span>
      </div>

      <ul class="downloads__list" data-testid="downloads-list">
        <li
          v-for="task in items"
          :key="task.id"
          class="download-item"
          :class="{
            'download-item--selected': isSelected(task.id),
            'download-item--paused': paused && isLive(task),
            'download-item--failed': isFailureRow(task),
            'download-item--done': task.status === 'success' && task.archive_status !== 'fail',
          }"
          :data-task-id="task.id"
          :data-status="task.status"
        >
          <Checkbox
            class="download-item__check"
            :model-value="isSelected(task.id)"
            :aria-label="t('downloads.page.selectTask', { title: task.title || task.gid })"
            @change="(checked: boolean) => toggleSelected(task.id, checked)"
          />

          <GalleryThumb
            class="download-item__thumb"
            data-testid="downloads-thumb"
            :src="task.cover_url"
            :alt="task.title || `gid ${task.gid}`"
          />

          <div class="download-item__main">
            <div class="download-item__head">
              <h3 class="download-item__title" :title="task.title">
                {{ task.title || `gid ${task.gid}` }}
              </h3>
              <span
                class="download-item__status-pill"
                :data-status="isFailureRow(task) ? 'failed' : task.status"
                :data-ingest="ingestPhase(task) ?? ''"
              >
                <Icon :name="statusIcon(task)" size="sm" aria-hidden="true" />
                <span>{{ statusText(task) }}</span>
              </span>
            </div>

            <!-- Completed / cold-archived compact fact row (no pointless green progress bar) -->
            <p
              v-if="task.status === 'success' && task.archive_status !== 'fail'"
              class="download-item__meta"
              data-testid="downloads-task-meta"
              :title="metaText(task)"
            >
              <span>{{ completedFacts(task) }}</span>
            </p>

            <!-- Active / pending / failed / cancelled detail row -->
            <template v-else>
              <p
                class="download-item__meta"
                data-testid="downloads-task-meta"
                :title="metaText(task)"
              >
                <span class="download-item__badge">{{ badgeText(task) }}</span>
                <template v-if="taskMeta(task)">
                  <span class="download-item__sep" aria-hidden="true">·</span>
                  <span>{{ taskMeta(task) }}</span>
                </template>
                <template v-if="task.status === 'downloading' && progressOf(task) !== null">
                  <span class="download-item__sep" aria-hidden="true">·</span>
                  <span>{{ progressOf(task) }}%</span>
                </template>
                <template v-if="speedText(task)">
                  <span class="download-item__sep" aria-hidden="true">·</span>
                  <span>{{ speedText(task) }}</span>
                </template>
              </p>

              <p
                v-if="isFailureRow(task) && rowErrorText(task)"
                class="download-item__error"
                data-testid="downloads-task-error"
              >
                <Icon name="status-error" size="sm" aria-hidden="true" />
                <span>{{ rowErrorText(task) }}</span>
              </p>

              <div
                v-if="task.status === 'downloading'"
                class="download-item__track"
                :class="{
                  'download-item__track--active': progressOf(task) !== null,
                  'download-item__track--indeterminate': progressOf(task) === null,
                }"
                role="progressbar"
                :aria-valuenow="progressOf(task) ?? undefined"
                :aria-valuemin="0"
                :aria-valuemax="100"
              >
                <span
                  v-if="progressOf(task) !== null"
                  class="download-item__fill"
                  :style="{ width: `${progressOf(task)}%` }"
                />
              </div>
            </template>
          </div>

          <div class="download-item__actions">
            <Button
              v-if="canOpenGallery(task)"
              variant="outlined"
              size="sm"
              icon="external-link"
              data-testid="downloads-open"
              @click="openGallery(task)"
            >
              {{ t("downloads.page.open") }}
            </Button>
            <Button
              v-if="task.status === 'failed' || task.status === 'cancelled'"
              variant="outlined"
              size="sm"
              icon="retry"
              data-testid="downloads-retry"
              @click="retry(task.id)"
            >
              {{ retryLabel(task) }}
            </Button>
            <IconButton
              v-if="isLive(task)"
              :label="t('legacy.cancelDl')"
              name="close"
              size="sm"
              data-testid="downloads-cancel"
              @click="cancel(task.id)"
            />
            <IconButton
              :label="t('legacy.deleteDl')"
              name="delete"
              size="sm"
              data-testid="downloads-delete"
              @click="openDelete(task.id)"
            />
          </div>
        </li>
      </ul>

      <div class="downloads__footer">
        <Pager
          :page="page"
          :total-pages="pageCount"
          :page-size="pageSize"
          :page-size-options="pageSizeChoices"
          testid="downloads-pager"
          @update:page="goPage"
          @update:page-size="onPageSize"
        />
      </div>
    </template>

    <Dialog
      :open="dialog === 'delete' || dialog === 'delete-selected'"
      :title="t('legacy.deleteDl')"
      testid="downloads-delete-dialog"
      @close="dialog = ''"
    >
      <p v-if="dialog === 'delete-selected'">
        {{ t("downloads.page.confirmDeleteSelected", { n: pendingDelete.length }) }}
      </p>
      <p v-else>{{ t("downloads.page.confirmDelete", { id: pendingDelete[0] ?? "" }) }}</p>
      <template #footer>
        <Button variant="text" @click="dialog = ''">{{ t("common.cancel") }}</Button>
        <Button data-testid="downloads-delete-confirm" @click="confirmDelete">
          {{ t("legacy.deleteDl") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="dialog === 'clear-success'"
      :title="t('legacy.clearSuccessDl')"
      testid="downloads-clear-dialog"
      @close="dialog = ''"
    >
      <p>{{ t("legacy.confirmClearSuccessDl") }}</p>
      <template #footer>
        <Button variant="text" @click="dialog = ''">{{ t("common.cancel") }}</Button>
        <Button data-testid="downloads-clear-confirm" @click="clearSuccess">
          {{ t("legacy.clearSuccessDl") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="dialog === 'retry-failed'"
      :title="t('downloads.page.retryFailedTitle')"
      testid="downloads-retry-failed-dialog"
      @close="dialog = ''"
    >
      <p>{{ t("downloads.page.retryFailedConfirm", { n: failedCount }) }}</p>
      <template #footer>
        <Button variant="text" @click="dialog = ''">{{ t("common.cancel") }}</Button>
        <Button data-testid="downloads-retry-failed-confirm" @click="retryFailedOnly">
          {{ t("downloads.page.retryFailed", { n: failedCount }) }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="dialog === 'retry-all'"
      :title="t('legacy.retryAll')"
      testid="downloads-retry-all-dialog"
      @close="dialog = ''"
    >
      <p>{{ t("legacy.retryAllConfirm") }}</p>
      <template #footer>
        <Button variant="text" @click="dialog = ''">{{ t("common.cancel") }}</Button>
        <Button data-testid="downloads-retry-all-confirm" @click="retryAll">
          {{ t("legacy.retryAll") }}
        </Button>
      </template>
    </Dialog>

    <Dialog
      :open="dialog === 'archive'"
      :title="t('legacy.dlAddArchive')"
      testid="downloads-archive-dialog"
      @close="dialog = ''"
    >
      <Select
        v-model="archiveQuality"
        :options="archiveQualityOptions"
        :label="t('downloads.batch.archiveTier')"
      />
      <template #footer>
        <Button variant="text" @click="dialog = ''">{{ t("common.cancel") }}</Button>
        <Button :loading="adding" data-testid="downloads-archive-confirm" @click="addDownloads(true)">
          {{ t("legacy.dlAddArchive") }}
        </Button>
      </template>
    </Dialog>
  </section>
</template>

<style scoped>
.downloads {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
}

.downloads__status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: var(--gv-space-2);
}

.downloads__scheduler {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-2);
  height: var(--gv-size-control-sm);
  padding: 0 var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-container);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-medium);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.downloads__scheduler-dot {
  width: 8px;
  height: 8px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-success);
}

.downloads__scheduler--paused {
  border-color: var(--gv-color-warning);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
}

.downloads__scheduler--paused .downloads__scheduler-dot {
  background: var(--gv-color-warning);
}

.downloads__pill {
  display: inline-flex;
  align-items: center;
  height: var(--gv-size-control-sm);
  padding: 0 var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-container);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-medium);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.downloads__pill--warn {
  border-color: var(--gv-color-warning);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
}

/* ----------------------------------------------------------- quick add bar */

.downloads__add {
  padding: var(--gv-space-2) var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
}

.downloads__add-form {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
}

.downloads__add-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  min-height: 36px;
}

.downloads__single-input {
  flex: 1 1 260px;
  min-width: 0;
}

.downloads__add-batch-label {
  flex: 1 1 auto;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
}

.downloads__quality {
  flex: none;
  width: 148px;
}

.downloads__batch-area {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
}

.downloads__add-hint {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

/* --------------------------------------------------------------- KPI grid */

.downloads__kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--gv-space-3);
}

.kpi-card {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-3) var(--gv-space-4);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
  min-width: 0;
}

.kpi-card--error {
  border-color: color-mix(in srgb, var(--gv-color-error) 55%, var(--gv-color-outline-variant));
}

.kpi-card--warn {
  border-color: var(--gv-color-warning);
}

.kpi-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
  min-height: 24px;
}

.kpi-card__label {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-medium);
  white-space: nowrap;
}

.kpi-card__dot {
  width: 8px;
  height: 8px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-outline);
}

.kpi-card__dot--active {
  background: var(--gv-color-success);
}

.kpi-card__badge {
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.kpi-card__value {
  display: flex;
  align-items: baseline;
  gap: var(--gv-space-1);
  color: var(--gv-color-on-surface);
  font: var(--gv-type-headline-small);
  font-variant-numeric: tabular-nums;
}

.kpi-card__value--error {
  color: var(--gv-color-error);
}

.kpi-card__slash,
.kpi-card__muted {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-title-medium);
}

.kpi-card__sub {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.kpi-card__foot {
  display: flex;
  align-items: center;
  min-width: 0;
}

.kpi-card__action {
  height: auto;
  min-height: 20px;
  padding: 0;
}

/* --------------------------------------------------------------- filters */

.downloads__filters {
  justify-content: space-between;
}

.downloads__filter-scroll {
  max-width: 100%;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}

.downloads__filter-scroll :deep(.segmented) {
  width: max-content;
  grid-auto-columns: max-content;
}

.downloads__filter-scroll::-webkit-scrollbar {
  display: none;
}

.downloads__filter-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--gv-space-2);
}

.downloads__menu {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  min-width: 168px;
}

.downloads__listbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.downloads__listbar-count {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  font-variant-numeric: tabular-nums;
}

/* --------------------------------------------------------------- task rows */

.downloads__list {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.download-item {
  display: grid;
  grid-template-columns: auto 48px minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--gv-space-3);
  padding: var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
  transition:
    border-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard),
    background-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.download-item--done {
  padding-block: var(--gv-space-2);
}

.download-item--selected {
  border-color: var(--gv-color-primary);
  box-shadow: 0 0 0 1px var(--gv-color-primary);
}

.download-item--paused {
  background: var(--gv-color-surface-container-highest);
}

/* Restrained coral-red left accent bar for failed tasks (no full red wash). */
.download-item--failed {
  border-inline-start: 3px solid var(--gv-color-error);
}

.download-item__thumb {
  width: 48px;
  height: 64px;
  border-radius: var(--gv-radius-xs);
}

.download-item__main {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  min-width: 0;
}

.download-item__head {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.download-item__title {
  margin: 0;
  overflow: hidden;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.download-item__status-pill {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--gv-space-1);
  height: 22px;
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  white-space: nowrap;
}

.download-item__status-pill[data-status="downloading"] {
  background: var(--gv-color-primary-container);
  color: var(--gv-color-on-primary-container);
}

.download-item__status-pill[data-status="success"] {
  background: var(--gv-color-success-container);
  color: var(--gv-color-on-success-container);
}

.download-item__status-pill[data-status="failed"] {
  background: var(--gv-color-error-container);
  color: var(--gv-color-on-error-container);
}

.download-item__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  font-variant-numeric: tabular-nums;
}

.download-item__badge {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
}

.download-item__sep {
  color: var(--gv-color-outline);
}

.download-item__error {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  color: var(--gv-color-error);
  font: var(--gv-type-body-small);
  overflow-wrap: anywhere;
}

.download-item__track {
  position: relative;
  height: 4px;
  overflow: hidden;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
}

.download-item__fill {
  display: block;
  height: 100%;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-primary);
  transition: width var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.download-item__track--indeterminate::after {
  content: "";
  position: absolute;
  inset: 0;
  width: 35%;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-primary);
  animation: gv-dl-slide 1.2s var(--gv-motion-ease-standard) infinite;
}

@keyframes gv-dl-slide {
  0% {
    transform: translateX(-100%);
  }
  100% {
    transform: translateX(350%);
  }
}

.download-item__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--gv-space-1);
}

.downloads__footer {
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 959px) {
  .downloads__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 599.98px) {
  .downloads__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--gv-space-2);
  }

  .kpi-card {
    padding: var(--gv-space-2) var(--gv-space-3);
  }

  .downloads__quality {
    flex: 1 1 120px;
    width: auto;
  }

  .download-item {
    grid-template-columns: auto 44px minmax(0, 1fr);
    gap: var(--gv-space-2);
  }

  .download-item__title {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    white-space: normal;
  }

  .download-item__actions {
    grid-column: 1 / -1;
    justify-content: flex-end;
  }
}

@media (prefers-reduced-motion: reduce) {
  .download-item__track--indeterminate::after {
    animation: none;
  }
}
</style>
