<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Checkbox from "@/components/ui/Checkbox.vue";
import Dialog from "@/components/ui/Dialog.vue";
import DuplicateBadge from "./DuplicateBadge.vue";
import type { DedupDeleteTarget } from "@/api/duplicates";
import { formatBytes } from "@/stores/library";

const props = withDefaults(
  defineProps<{
    open: boolean;
    targets: DedupDeleteTarget[];
    defaultRemoveFavorite?: boolean;
    showRemoveFavorite?: boolean;
    busy?: boolean;
    testid?: string;
  }>(),
  {
    defaultRemoveFavorite: false,
    showRemoveFavorite: false,
    busy: false,
    testid: "dedup-delete-confirm",
  },
);

const emit = defineEmits<{
  confirm: [payload: { removeFavorite: boolean }];
  cancel: [];
}>();

const { t } = useI18n();
const removeFavorite = ref(props.defaultRemoveFavorite);

watch(
  () => [props.open, props.defaultRemoveFavorite] as const,
  ([open, def]) => {
    if (open) removeFavorite.value = def;
  },
);

const canRemoveFavorite = computed(
  () => props.showRemoveFavorite || props.targets.some((target) => target.favorited),
);

function basisText(target: DedupDeleteTarget): string {
  return target.reason_kind === "identical"
    ? t("maintenance.duplicates.content.deleteDialog.basisIdentical")
    : t("maintenance.duplicates.content.deleteDialog.basisContained");
}

function submit(): void {
  if (props.busy || !props.targets.length) return;
  emit("confirm", { removeFavorite: canRemoveFavorite.value ? removeFavorite.value : false });
}
</script>

<template>
  <Dialog
    :open="open"
    :title="t('maintenance.duplicates.content.deleteDialog.title')"
    :dismissible="!busy"
    :testid="testid"
    @close="emit('cancel')"
  >
    <div class="del-confirm">
      <p class="del-confirm__intro">
        {{ t("maintenance.duplicates.content.deleteDialog.intro") }}
      </p>

      <ul class="del-confirm__list" data-testid="dedup-delete-pairs">
        <li
          v-for="target in targets"
          :key="`${target.gid}:${target.keeper_gid}`"
          class="del-confirm__pair"
          :data-testid="`dedup-delete-pair-${target.gid}`"
        >
          <div class="del-confirm__row">
            <DuplicateBadge tone="error" icon="delete">
              {{ t("maintenance.duplicates.content.deleteDialog.willDelete") }}
            </DuplicateBadge>
            <span class="del-confirm__gid">#{{ target.gid }}</span>
            <span class="del-confirm__title">{{ target.title }}</span>
            <span v-if="target.page_count" class="del-confirm__meta">
              {{ t("maintenance.duplicates.library.pages", { n: target.page_count }) }}
            </span>
            <span v-if="target.file_size" class="del-confirm__meta">
              {{ formatBytes(target.file_size) }}
            </span>
          </div>
          <div class="del-confirm__row">
            <DuplicateBadge tone="success" icon="check">
              {{ t("maintenance.duplicates.content.deleteDialog.willKeep") }}
            </DuplicateBadge>
            <span class="del-confirm__gid">#{{ target.keeper_gid }}</span>
            <span class="del-confirm__title">{{ target.keeper_title }}</span>
            <span v-if="target.keeper_page_count" class="del-confirm__meta">
              {{ t("maintenance.duplicates.library.pages", { n: target.keeper_page_count }) }}
            </span>
            <span v-if="target.keeper_file_size" class="del-confirm__meta">
              {{ formatBytes(target.keeper_file_size) }}
            </span>
          </div>
          <p class="del-confirm__basis" :data-testid="`dedup-delete-basis-${target.gid}`">
            {{ t("maintenance.duplicates.content.deleteDialog.basisLabel") }}{{ basisText(target) }}
          </p>
        </li>
      </ul>

      <div v-if="canRemoveFavorite" class="del-confirm__opt">
        <Checkbox
          v-model="removeFavorite"
          :disabled="busy"
          :label="t('maintenance.duplicates.content.deleteDialog.removeFavorite')"
          data-testid="dedup-delete-remove-fav"
        />
      </div>
    </div>

    <template #footer>
      <Button
        variant="outlined"
        icon="close"
        :disabled="busy"
        data-testid="confirm-cancel"
        @click="emit('cancel')"
      >
        {{ t("maintenance.shared.cancel") }}
      </Button>
      <Button
        variant="filled"
        danger
        icon="delete"
        :loading="busy"
        :disabled="!targets.length"
        data-testid="confirm-accept"
        @click="submit"
      >
        {{
          busy
            ? t("maintenance.duplicates.content.deleteDialog.deleting")
            : t("maintenance.duplicates.content.deleteDialog.confirm", { n: targets.length })
        }}
      </Button>
    </template>
  </Dialog>
</template>

<style scoped>
.del-confirm {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.del-confirm__intro {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-medium);
}

.del-confirm__list {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.del-confirm__pair {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-2) var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-surface-container);
}

.del-confirm__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.del-confirm__gid {
  flex: none;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.del-confirm__title {
  min-width: 0;
  flex: 1 1 160px;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-small);
  word-break: break-word;
}

.del-confirm__meta {
  flex: none;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
}

.del-confirm__basis {
  margin: 0;
  padding-top: var(--gv-space-1);
  border-top: 1px solid var(--gv-color-outline-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.del-confirm__opt {
  padding-top: var(--gv-space-1);
}
</style>
