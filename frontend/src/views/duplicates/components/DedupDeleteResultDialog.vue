<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Dialog from "@/components/ui/Dialog.vue";
import DuplicateBadge from "./DuplicateBadge.vue";
import {
  canRetryDeleteResult,
  deleteResultRemainingFiles,
  formatDeleteResultReason,
} from "./dedupContentHelpers";
import type {
  DedupDeleteItemResult,
  DedupDeleteRunSummary,
  DedupDeleteTarget,
} from "@/api/duplicates";

const props = withDefaults(
  defineProps<{
    open: boolean;
    summary: DedupDeleteRunSummary | null;
    titles?: Record<number, string>;
    busy?: boolean;
    testid?: string;
  }>(),
  {
    titles: () => ({}),
    busy: false,
    testid: "dedup-delete-result",
  },
);

const emit = defineEmits<{
  close: [];
  openDuplicates: [];
  retry: [payload: { targets: DedupDeleteTarget[]; removeFavorite: boolean }];
}>();

const { t } = useI18n();

const hasCopiesRejected = computed(() =>
  Boolean(props.summary?.results.some((item) => item.reason === "has_copies")),
);

const retryableItems = computed<DedupDeleteItemResult[]>(() =>
  (props.summary?.results ?? []).filter((item) => canRetryDeleteResult(item)),
);

const stoppedNotice = computed(() => {
  const summary = props.summary;
  if (!summary) return "";
  const remaining = Math.max(
    0,
    summary.skippedCount ?? Math.max(0, summary.targets.length - summary.results.length),
  );
  if (summary.timedOut) {
    return t("maintenance.duplicates.content.deleteDialog.stoppedTimeout", { n: remaining });
  }
  if (summary.deleteBusy) {
    return t("maintenance.duplicates.content.deleteDialog.stoppedBusy", { n: remaining });
  }
  if (summary.errorMessage) {
    return t("maintenance.duplicates.content.deleteDialog.stoppedError", {
      error: summary.errorMessage,
      n: remaining,
    });
  }
  return "";
});

function targetFor(item: DedupDeleteItemResult): DedupDeleteTarget {
  const existing = props.summary?.targets.find(
    (target) => target.gid === item.gid && target.keeper_gid === item.keeper_gid,
  );
  if (existing) return existing;
  return {
    gid: item.gid,
    keeper_gid: item.keeper_gid,
    title: props.titles[item.gid] ?? `gid ${item.gid}`,
    keeper_title: `gid ${item.keeper_gid}`,
  };
}

function retryOne(item: DedupDeleteItemResult): void {
  if (props.busy || !props.summary) return;
  const removeFavorite = item.detail?.cloud_removed ? false : props.summary.removeFavorite;
  emit("retry", { targets: [targetFor(item)], removeFavorite });
}

function retryAll(): void {
  if (props.busy || !props.summary || !retryableItems.value.length) return;
  const allCloudDone = retryableItems.value.every((item) => Boolean(item.detail?.cloud_removed));
  const removeFavorite = allCloudDone ? false : props.summary.removeFavorite;
  emit("retry", {
    targets: retryableItems.value.map((item) => targetFor(item)),
    removeFavorite,
  });
}

function statusTone(status: string): "success" | "warning" | "error" {
  if (status === "deleted") return "success";
  if (status === "rejected") return "warning";
  return "error";
}

function statusLabel(status: string): string {
  if (status === "deleted") return t("maintenance.duplicates.content.deleteDialog.statusDeleted");
  if (status === "rejected") return t("maintenance.duplicates.content.deleteDialog.statusRejected");
  return t("maintenance.duplicates.content.deleteDialog.statusFailed");
}
</script>

<template>
  <Dialog
    :open="open && Boolean(summary)"
    :title="t('maintenance.duplicates.content.deleteDialog.resultTitle')"
    :dismissible="!busy"
    :testid="testid"
    @close="emit('close')"
  >
    <div v-if="summary" class="del-result">
      <p class="del-result__summary">
        {{
          t("maintenance.duplicates.content.deleteDialog.resultSummary", {
            deleted: summary.deleted,
            rejected: summary.rejected,
            failed: summary.failed,
          })
        }}
      </p>

      <p
        v-if="stoppedNotice"
        class="del-result__stopped"
        role="alert"
        data-testid="dedup-result-stopped"
      >
        {{ stoppedNotice }}
      </p>

      <ul class="del-result__list">
        <li
          v-for="item in summary.results"
          :key="`${item.gid}:${item.keeper_gid}`"
          class="del-result__item"
          :data-testid="`dedup-result-item-${item.gid}`"
        >
          <div class="del-result__head">
            <DuplicateBadge :tone="statusTone(item.status)">
              {{ statusLabel(item.status) }}
            </DuplicateBadge>
            <span class="del-result__gid">#{{ item.gid }}</span>
            <span v-if="titles[item.gid]" class="del-result__title">
              {{ titles[item.gid] }}
            </span>
          </div>

          <p v-if="item.reason" class="del-result__reason">
            {{ formatDeleteResultReason(item, t) }}
          </p>

          <div
            v-if="deleteResultRemainingFiles(item)"
            class="del-result__remaining"
            :data-testid="`dedup-result-remaining-${item.gid}`"
          >
            <p class="del-result__remaining-title">
              {{
                t("maintenance.duplicates.content.deleteDialog.partialRemainingTitle", {
                  count: deleteResultRemainingFiles(item)!.total,
                })
              }}
            </p>
            <ul v-if="deleteResultRemainingFiles(item)!.files.length" class="del-result__files">
              <li v-for="file in deleteResultRemainingFiles(item)!.files" :key="file">
                <code>{{ file }}</code>
              </li>
            </ul>
            <p
              v-if="deleteResultRemainingFiles(item)!.total > deleteResultRemainingFiles(item)!.files.length"
              class="del-result__remaining-more"
            >
              {{
                t("maintenance.duplicates.content.deleteDialog.partialRemainingMore", {
                  more:
                    deleteResultRemainingFiles(item)!.total -
                    deleteResultRemainingFiles(item)!.files.length,
                })
              }}
            </p>
          </div>

          <div v-if="canRetryDeleteResult(item)" class="del-result__actions">
            <Button
              variant="outlined"
              size="sm"
              icon="retry"
              :loading="busy"
              :data-testid="`dedup-result-retry-${item.gid}`"
              @click="retryOne(item)"
            >
              {{ t("maintenance.duplicates.content.deleteDialog.retryOne") }}
            </Button>
          </div>
        </li>
      </ul>
    </div>

    <template #footer>
      <Button
        v-if="retryableItems.length > 1"
        variant="tonal"
        icon="retry"
        :loading="busy"
        data-testid="dedup-result-retry-all"
        @click="retryAll"
      >
        {{
          t("maintenance.duplicates.content.deleteDialog.retryAll", {
            n: retryableItems.length,
          })
        }}
      </Button>
      <Button
        v-if="hasCopiesRejected"
        variant="tonal"
        icon="duplicates"
        :disabled="busy"
        data-testid="dedup-result-go-duplicates"
        @click="emit('openDuplicates')"
      >
        {{ t("maintenance.duplicates.content.action.goDuplicates") }}
      </Button>
      <Button
        variant="filled"
        :disabled="busy"
        data-testid="dedup-result-close"
        @click="emit('close')"
      >
        {{ t("common.close") }}
      </Button>
    </template>
  </Dialog>
</template>

<style scoped>
.del-result {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.del-result__summary {
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-medium);
}

.del-result__stopped {
  margin: 0;
  padding: var(--gv-space-2) var(--gv-space-3);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
  font: var(--gv-type-body-small);
}

.del-result__list {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.del-result__item {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  padding: var(--gv-space-2) var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container);
}

.del-result__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
}

.del-result__gid {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.del-result__title {
  min-width: 0;
  flex: 1 1 160px;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-small);
  word-break: break-word;
}

.del-result__reason {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.del-result__remaining {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-2);
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-warning-container);
  color: var(--gv-color-on-warning-container);
  font: var(--gv-type-body-small);
}

.del-result__remaining-title,
.del-result__remaining-more {
  margin: 0;
}

.del-result__files {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  margin: 0;
  padding-inline-start: var(--gv-space-4);
  word-break: break-all;
}

.del-result__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--gv-space-2);
}
</style>
