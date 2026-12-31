<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Input from "@/components/ui/Input.vue";
import type { OnlineFilters } from "@/stores/online";
import { normalizePageBound, pageRangeProblem } from "@/stores/online-range";
import { readUploader, withUploader } from "./helpers";

const props = defineProps<{ filters: OnlineFilters; disabled: boolean }>();
const emit = defineEmits<{ apply: [value: Partial<OnlineFilters>] }>();
const { t } = useI18n();

const minPages = ref("");
const maxPages = ref("");
const uploader = ref("");
const from = ref("");
const to = ref("");

watch(
  () => [
    props.filters.min_pages,
    props.filters.max_pages,
    props.filters.q,
    props.filters.from,
    props.filters.to,
  ],
  () => {
    minPages.value = props.filters.min_pages === null ? "" : String(props.filters.min_pages);
    maxPages.value = props.filters.max_pages === null ? "" : String(props.filters.max_pages);
    uploader.value = readUploader(props.filters.q);
    from.value = props.filters.from;
    to.value = props.filters.to;
  },
  { immediate: true },
);

const problem = computed(() => {
  if (props.disabled) return null;
  if (from.value && to.value && from.value > to.value) return "dateOrder";
  return pageRangeProblem(
    normalizePageBound(minPages.value),
    normalizePageBound(maxPages.value),
  );
});

function submit(): void {
  if (props.disabled || problem.value) return;
  const next: Partial<OnlineFilters> = {
    min_pages: normalizePageBound(minPages.value),
    max_pages: normalizePageBound(maxPages.value),
    from: from.value,
    to: to.value,
  };
  if (uploader.value.trim() !== readUploader(props.filters.q)) {
    next.q = withUploader(props.filters.q, uploader.value);
  }
  emit("apply", next);
}

function clear(): void {
  emit("apply", {
    min_pages: null,
    max_pages: null,
    from: "",
    to: "",
    q: withUploader(props.filters.q, ""),
  });
}
</script>

<template>
  <form
    class="extra"
    :aria-label="t('online.extra.label')"
    data-testid="online-extra-filters"
    novalidate
    @submit.prevent="submit"
  >
    <fieldset class="extra__fields" :disabled="disabled">
      <Input
        v-model="minPages"
        class="extra__number"
        type="number"
        size="sm"
        :min="1"
        :max="1000"
        :label="t('online.extra.minPages')"
        :disabled="disabled"
        data-testid="online-min-pages"
      />
      <Input
        v-model="maxPages"
        class="extra__number"
        type="number"
        size="sm"
        :min="10"
        :label="t('online.extra.maxPages')"
        :disabled="disabled"
        data-testid="online-max-pages"
      />
      <Input
        v-model="uploader"
        class="extra__uploader"
        size="sm"
        :label="t('online.extra.uploader')"
        :disabled="disabled"
        data-testid="online-uploader"
      />
      <Input
        v-model="from"
        class="extra__date"
        type="date"
        size="sm"
        :label="t('online.extra.from')"
        :disabled="disabled"
        data-testid="online-from"
      />
      <Input
        v-model="to"
        class="extra__date"
        type="date"
        size="sm"
        :label="t('online.extra.to')"
        :disabled="disabled"
        data-testid="online-to"
      />
      <Button
        type="submit"
        variant="outlined"
        :disabled="disabled || Boolean(problem)"
        data-testid="online-extra-apply"
      >
        {{ t("online.extra.apply") }}
      </Button>
      <Button
        type="button"
        variant="text"
        :disabled="disabled"
        data-testid="online-extra-clear"
        @click="clear"
      >
        {{ t("online.extra.clear") }}
      </Button>
    </fieldset>
    <p v-if="disabled" class="extra__hint" data-testid="online-extra-unsupported">
      {{ t("online.extra.unsupported") }}
    </p>
    <p v-else-if="problem" class="extra__error" role="alert" data-testid="online-extra-error">
      {{ t(`online.extra.invalid.${problem}`) }}
    </p>
    <p v-else class="extra__hint">{{ t("online.extra.utc") }}</p>
  </form>
</template>

<style scoped>
.extra {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
}

.extra__fields {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--gv-space-2);
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}

.extra__number {
  width: 110px;
}

.extra__uploader {
  width: 180px;
}

.extra__date {
  width: 160px;
}

.extra__hint,
.extra__error {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.extra__error {
  color: var(--gv-color-error);
}

@media (max-width: 599.98px) {
  .extra__number,
  .extra__date {
    width: calc(50% - var(--gv-space-1));
  }

  .extra__uploader {
    width: 100%;
  }
}
</style>
