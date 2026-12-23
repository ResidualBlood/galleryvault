<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Dialog from "@/components/ui/Dialog.vue";
import DuplicateBadge from "./DuplicateBadge.vue";
import { formatDeleteResultReason } from "./dedupContentHelpers";
import type { DedupDeleteRunSummary } from "@/api/duplicates";

const props = withDefaults(
  defineProps<{
    open: boolean;
    summary: DedupDeleteRunSummary | null;
    titles?: Record<number, string>;
    testid?: string;
  }>(),
  {
    titles: () => ({}),
    testid: "dedup-delete-result",
  },
);

const emit = defineEmits<{
  close: [];
  openDuplicates: [];
}>();

const { t } = useI18n();

const hasCopiesRejected = computed(() =>
  Boolean(props.summary?.results.some((item) => item.reason === "has_copies")),
);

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
            {{ formatDeleteResultReason(item, t, { removeFavorite: summary.removeFavorite }) }}
          </p>
        </li>
      </ul>
    </div>

    <template #footer>
      <Button
        v-if="hasCopiesRejected"
        variant="tonal"
        icon="duplicates"
        data-testid="dedup-result-go-duplicates"
        @click="emit('openDuplicates')"
      >
        {{ t("maintenance.duplicates.content.action.goDuplicates") }}
      </Button>
      <Button variant="filled" data-testid="dedup-result-close" @click="emit('close')">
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
  gap: var(--gv-space-1);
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
</style>
