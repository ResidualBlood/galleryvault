<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Icon from "@/components/icons/Icon.vue";
import {
  fetchDedupEngine,
  startDedupVerify,
  type DedupEngineStatus,
} from "@/api/duplicates";
import { apiErrorCode } from "@/api/errors";
import { useUiStore } from "@/stores/ui";

const { t, te, locale } = useI18n();
const ui = useUiStore();

const status = ref<DedupEngineStatus | null>(null);
const loading = ref(true);
const unavailable = ref(false);
const error = ref("");
const verifying = ref(false);

const progressPercent = computed(() => {
  const total = status.value?.progress.galleries ?? 0;
  const done = status.value?.progress.fingerprints ?? 0;
  if (total <= 0) return 0;
  return Math.min(100, Math.round((done / total) * 100));
});

const canSwitch = computed(
  () => Boolean(status.value) && (status.value?.blockers.length ?? 0) === 0,
);

const engineFallenBack = computed(
  () =>
    Boolean(status.value) &&
    status.value?.saved_engine === "content" &&
    status.value?.engine !== "content",
);

const fallbackMessage = computed(() => {
  if (!engineFallenBack.value || !status.value) return "";
  const rawReasons = Array.isArray(status.value.fallback_reasons)
    ? status.value.fallback_reasons
    : [];
  const reasons = rawReasons
    .map((code) => {
      const key = `settings.dedup.fallbackReason.${code}`;
      return te(key) ? t(key) : code;
    })
    .filter(Boolean);
  if (!reasons.length) return t("settings.dedup.fallbackNoticeGeneric");
  return t("settings.dedup.fallbackNotice", {
    reasons: reasons.join(t("settings.dedup.fallbackReasonSeparator")),
  });
});

const workerCrashed = computed(() => {
  const current = status.value;
  if (!current?.worker_enabled || !current.worker) return false;
  return (
    current.worker.failures > 0 || (!current.worker.alive && Boolean(current.worker.retry_at))
  );
});

const workerText = computed(() => {
  if (!status.value) return "";
  if (!status.value.worker_enabled) return t("settings.dedup.workerOff");
  const worker = status.value.worker;
  if (worker && !worker.alive && worker.failures > 0) return t("settings.dedup.workerCrashed");
  if (worker && !worker.alive) return t("settings.dedup.workerStarting");
  return status.value.progress.running
    ? t("settings.dedup.workerRunning")
    : t("settings.dedup.workerIdle");
});

function formatStamp(raw: string | null | undefined, withSeconds = false): string {
  if (!raw) return "";
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(locale.value, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    ...(withSeconds ? { second: "2-digit" } : {}),
    hour12: false,
  }).format(date);
}

const workerCrashMessage = computed(() => {
  const worker = status.value?.worker;
  if (!workerCrashed.value || !worker) return "";
  const failures = Math.max(1, worker.failures);
  const lastError = (worker.last_error ?? "").trim();
  const retryAt = formatStamp(worker.retry_at, true);
  if (retryAt) {
    return lastError
      ? t("settings.dedup.workerCrashRetryWithError", { failures, error: lastError, retryAt })
      : t("settings.dedup.workerCrashRetry", { failures, retryAt });
  }
  return lastError
    ? t("settings.dedup.workerCrashRestartedWithError", { failures, error: lastError })
    : t("settings.dedup.workerCrashRestarted", { failures });
});

const verifyStatusText = computed(() => {
  const state = status.value?.verify.status ?? "none";
  const key = `settings.dedup.verifyStatus.${state}`;
  return te(key) ? t(key) : state;
});

const verifyCompletedText = computed(() => {
  const formatted = formatStamp(status.value?.verify.completed_at);
  return formatted ? t("settings.dedup.verifyCompletedAt", { time: formatted }) : "";
});

function blockerMessage(code: string): string {
  const key = `settings.dedup.blocker.${code}`;
  return te(key) ? t(key) : code;
}

const canVerify = computed(
  () =>
    Boolean(status.value?.worker_enabled) &&
    status.value?.verify.status !== "running" &&
    !verifying.value,
);

async function refresh(): Promise<void> {
  loading.value = true;
  error.value = "";
  unavailable.value = false;
  try {
    const data = await fetchDedupEngine();
    if (!data || typeof data !== "object" || !("progress" in data)) {
      unavailable.value = true;
      status.value = null;
      return;
    }
    status.value = data;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
    status.value = null;
  } finally {
    loading.value = false;
  }
}

async function runVerify(): Promise<void> {
  if (!canVerify.value) return;
  verifying.value = true;
  try {
    await startDedupVerify();
    ui.success(t("settings.dedup.verifyStarted"));
    await refresh();
  } catch (cause) {
    const code = apiErrorCode(cause);
    if (code === "task_running") {
      ui.info(t("settings.dedup.verifyRunning"));
    } else if (code === "links_stale") {
      ui.error(t("settings.dedup.verifyLinksStale"));
    } else if (code === "worker_disabled") {
      ui.error(t("settings.dedup.verifyWorkerDisabled"));
    } else {
      ui.error(cause instanceof Error ? cause.message : String(cause));
    }
  } finally {
    verifying.value = false;
  }
}

onMounted(refresh);

defineExpose({ refresh });
</script>

<template>
  <section class="dedup-panel" data-testid="dedup-engine-panel">
    <header class="dedup-panel__head">
      <div class="dedup-panel__titles">
        <h3 class="dedup-panel__title">{{ t("settings.dedup.title") }}</h3>
        <p class="dedup-panel__subtitle">{{ t("settings.dedup.subtitle") }}</p>
      </div>
      <div class="dedup-panel__actions">
        <Button
          variant="outlined"
          size="md"
          icon="retry"
          :loading="loading"
          data-testid="dedup-engine-refresh"
          @click="refresh"
        >
          {{ t("settings.dedup.refresh") }}
        </Button>
        <Button
          v-if="status"
          variant="tonal"
          size="md"
          icon="integrity"
          :disabled="!canVerify"
          :loading="verifying"
          data-testid="dedup-engine-verify"
          @click="runVerify"
        >
          {{ t("settings.dedup.verify") }}
        </Button>
      </div>
    </header>

    <p v-if="loading && !status" class="dedup-panel__note">{{ t("common.loading") }}</p>
    <p v-else-if="unavailable" class="dedup-panel__note">{{ t("settings.dedup.unavailable") }}</p>
    <p v-else-if="error" class="dedup-panel__error" role="alert">{{ error }}</p>

    <template v-else-if="status">
      <dl class="dedup-panel__grid" data-testid="dedup-engine-summary">
        <div class="dedup-panel__kv">
          <dt>{{ t("settings.dedup.engineLabel") }}</dt>
          <dd data-testid="dedup-engine-active">
            {{
              status.engine === "content"
                ? t("settings.dedup.engineContent")
                : t("settings.dedup.engineTitle")
            }}
          </dd>
        </div>
        <div class="dedup-panel__kv">
          <dt>{{ t("settings.dedup.workerLabel") }}</dt>
          <dd
            :class="{
              'dedup-panel__err': Boolean(
                status.worker_enabled && status.worker && !status.worker.alive && status.worker.failures > 0,
              ),
            }"
            data-testid="dedup-engine-worker"
          >
            {{ workerText }}
          </dd>
        </div>
        <div class="dedup-panel__kv">
          <dt>{{ t("settings.dedup.readyLabel") }}</dt>
          <dd
            :class="canSwitch ? 'dedup-panel__ok' : 'dedup-panel__warn'"
            data-testid="dedup-engine-ready"
          >
            <Icon
              :name="canSwitch ? 'status-success' : 'status-warning'"
              size="sm"
              aria-hidden="true"
            />
            <span>
              {{ canSwitch ? t("settings.dedup.readyYes") : t("settings.dedup.readyNo") }}
            </span>
          </dd>
        </div>
        <div class="dedup-panel__kv">
          <dt>{{ t("settings.dedup.importedLabel") }}</dt>
          <dd>
            {{ status.imported ? t("settings.dedup.importedYes") : t("settings.dedup.importedNo") }}
          </dd>
        </div>
      </dl>

      <p
        v-if="fallbackMessage"
        class="dedup-panel__fallback"
        role="status"
        data-testid="dedup-engine-fallback"
      >
        <Icon name="status-warning" size="sm" aria-hidden="true" />
        <span>{{ fallbackMessage }}</span>
      </p>

      <!-- Worker subprocess crash summary -->
      <p
        v-if="workerCrashMessage"
        class="dedup-panel__crash"
        role="alert"
        data-testid="dedup-worker-crash"
      >
        <Icon name="status-error" size="sm" aria-hidden="true" />
        <span>{{ workerCrashMessage }}</span>
      </p>

      <!-- Backfill progress -->
      <div class="dedup-panel__block" data-testid="dedup-engine-progress">
        <div class="dedup-panel__block-head">
          <span class="dedup-panel__block-title">{{ t("settings.dedup.progressTitle") }}</span>
          <span class="dedup-panel__block-meta">
            {{
              t("settings.dedup.progressCount", {
                done: status.progress.fingerprints,
                total: status.progress.galleries,
                pct: progressPercent,
              })
            }}
          </span>
        </div>
        <div class="dedup-panel__bar" aria-hidden="true">
          <span class="dedup-panel__bar-fill" :style="{ width: `${progressPercent}%` }" />
        </div>
        <ul class="dedup-panel__stats">
          <li>{{ t("settings.dedup.statFingerprintsStale", { n: status.progress.fingerprints_stale }) }}</li>
          <li>{{ t("settings.dedup.statLinksStale", { n: status.progress.links_stale }) }}</li>
          <li>{{ t("settings.dedup.statLookComplete", { n: status.progress.look_complete }) }}</li>
          <li>
            {{
              t("settings.dedup.statErrors", {
                n: status.progress.errors,
                retrying: status.progress.errors_retrying,
              })
            }}
          </li>
        </ul>
      </div>

      <!-- Plain-language switch blockers -->
      <div
        v-if="status.blockers.length"
        class="dedup-panel__blockers"
        data-testid="dedup-engine-blockers"
      >
        <p class="dedup-panel__blockers-title">
          <Icon name="status-warning" size="sm" aria-hidden="true" />
          <span>{{ t("settings.dedup.blockersTitle") }}</span>
        </p>
        <ul class="dedup-panel__blocker-list">
          <li
            v-for="blocker in status.blockers"
            :key="blocker"
            :data-testid="`dedup-blocker-${blocker}`"
          >
            {{ blockerMessage(blocker) }}
          </li>
        </ul>
      </div>

      <!-- Verification result -->
      <div class="dedup-panel__block" data-testid="dedup-engine-verify-box">
        <div class="dedup-panel__block-head">
          <span class="dedup-panel__block-title">{{ t("settings.dedup.verifyTitle") }}</span>
          <span
            class="dedup-panel__verify-badge"
            :class="`dedup-panel__verify-badge--${status.verify.status}`"
            data-testid="dedup-verify-status"
          >
            {{ verifyStatusText }}
            <template v-if="verifyCompletedText"> · {{ verifyCompletedText }}</template>
          </span>
        </div>
        <p v-if="status.verify.status !== 'none'" class="dedup-panel__note">
          {{
            t("settings.dedup.verifyStats", {
              checked: status.verify.deletable_checked,
              failed: status.verify.deletable_failed,
              dismissed: status.verify.dismissed_groups,
              missing: status.verify.dismissed_pairs_missing,
            })
          }}
        </p>
        <p v-if="status.verify.status !== 'none'" class="dedup-panel__note">
          {{
            t("settings.dedup.verifyTiers", {
              deletable: status.verify.links.deletable,
              version: status.verify.links.version,
              review: status.verify.links.review,
            })
          }}
        </p>
      </div>

      <!-- Skipped authors -->
      <div
        v-if="status.nomination.skipped_authors.length"
        class="dedup-panel__block"
        data-testid="dedup-engine-skipped-authors"
      >
        <span class="dedup-panel__block-title">{{ t("settings.dedup.skippedAuthorsTitle") }}</span>
        <p class="dedup-panel__note">
          {{
            t("settings.dedup.skippedAuthorsDesc", {
              galleries: status.nomination.skipped_galleries,
              limit: status.nomination.author_block_limit,
            })
          }}
        </p>
        <ul class="dedup-panel__authors">
          <li
            v-for="entry in status.nomination.skipped_authors"
            :key="entry.author"
            class="dedup-panel__author-chip"
          >
            {{ t("settings.dedup.skippedAuthorItem", { author: entry.author, n: entry.galleries }) }}
          </li>
        </ul>
      </div>
    </template>
  </section>
</template>

<style scoped>
.dedup-panel {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
  padding: var(--gv-space-4);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
}

.dedup-panel__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.dedup-panel__titles {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  min-width: 0;
}

.dedup-panel__title {
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
}

.dedup-panel__subtitle,
.dedup-panel__note {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.dedup-panel__error {
  margin: 0;
  color: var(--gv-color-error);
  font: var(--gv-type-body-small);
}

.dedup-panel__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
}

.dedup-panel__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--gv-space-2);
  margin: 0;
}

.dedup-panel__kv {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-2) var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container-low);
}

.dedup-panel__kv dt {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
}

.dedup-panel__kv dd {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-medium);
}

.dedup-panel__kv .dedup-panel__ok {
  color: var(--gv-color-success);
}

.dedup-panel__kv .dedup-panel__warn {
  color: var(--gv-color-warning);
}

.dedup-panel__kv .dedup-panel__err {
  color: var(--gv-color-error);
}

.dedup-panel__fallback {
  display: flex;
  align-items: flex-start;
  gap: var(--gv-space-2);
  margin: 0;
  padding: var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
  font: var(--gv-type-body-small);
}

.dedup-panel__crash {
  display: flex;
  align-items: flex-start;
  gap: var(--gv-space-2);
  margin: 0;
  padding: var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-error-container);
  color: var(--gv-color-on-error-container);
  font: var(--gv-type-body-small);
}

.dedup-panel__block {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  padding: var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container-low);
}

.dedup-panel__block-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.dedup-panel__block-title {
  color: var(--gv-color-on-surface);
  font: var(--gv-type-label-large);
}

.dedup-panel__block-meta {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  font-variant-numeric: tabular-nums;
}

.dedup-panel__bar {
  height: var(--gv-space-1);
  overflow: hidden;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
}

.dedup-panel__bar-fill {
  display: block;
  height: 100%;
  background: var(--gv-color-primary);
  transition: width var(--gv-motion-duration-medium) var(--gv-motion-ease-standard);
}

.dedup-panel__stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--gv-space-1) var(--gv-space-4);
  margin: 0;
  padding: 0;
  list-style: none;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.dedup-panel__blockers {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  padding: var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
}

.dedup-panel__blockers-title {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  font: var(--gv-type-label-large);
}

.dedup-panel__blocker-list {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  margin: 0;
  padding-inline-start: var(--gv-space-4);
  font: var(--gv-type-body-small);
}

.dedup-panel__verify-badge {
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  line-height: var(--gv-size-tag);
}

.dedup-panel__verify-badge--passed {
  background: var(--gv-color-success-container);
  color: var(--gv-color-on-success-container);
}

.dedup-panel__verify-badge--failed {
  background: var(--gv-color-error-container);
  color: var(--gv-color-on-error-container);
}

.dedup-panel__verify-badge--running {
  background: var(--gv-color-secondary-container);
  color: var(--gv-color-on-secondary-container);
}

.dedup-panel__authors {
  display: flex;
  flex-wrap: wrap;
  gap: var(--gv-space-1);
  margin: 0;
  padding: 0;
  list-style: none;
}

.dedup-panel__author-chip {
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  line-height: var(--gv-size-tag);
}
</style>
