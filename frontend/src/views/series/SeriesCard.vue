<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { RouterLink } from "vue-router";
import { useI18n } from "vue-i18n";
import Icon from "@/components/icons/Icon.vue";
import { coverSrc as sanitizeCoverSrc } from "@/views/updates/url";
import { seriesLabel, type SeriesSummary } from "@/api/series";

const props = defineProps<{
  series: SeriesSummary;
}>();

const emit = defineEmits<{
  open: [series: SeriesSummary];
}>();

const { t } = useI18n();

const broken = ref(false);

const coverUrl = computed(() => sanitizeCoverSrc(props.series.cover_url));

watch(coverUrl, () => {
  broken.value = false;
});

const countLabel = computed(() =>
  t("seriesPage.itemCount", { count: props.series.count }),
);

const isManual = computed(() => !props.series.match_key);

const ariaLabel = computed(() =>
  t("seriesPage.cardAria", { name: seriesLabel(props.series), count: props.series.count }),
);
</script>

<template>
  <article
    class="series-card"
    data-testid="series-card"
    :data-series-id="series.id"
  >
    <RouterLink
      class="series-card__link"
      :to="{ name: 'series-detail', params: { id: series.id } }"
      :aria-label="ariaLabel"
      data-testid="series-card-link"
      @click="emit('open', series)"
    />

    <div class="series-card__cover">
      <img
        v-if="coverUrl && !broken"
        class="series-card__image"
        :src="coverUrl"
        :alt="series.name"
        loading="lazy"
        decoding="async"
        @error="broken = true"
      />
      <div v-else class="series-card__placeholder" aria-hidden="true">
        <Icon name="series" size="lg" aria-hidden="true" />
        <span>{{ t("seriesPage.noCover") }}</span>
      </div>

      <span class="series-card__count-pill" data-testid="series-card-count">
        {{ countLabel }}
      </span>
    </div>

    <div class="series-card__body">
      <h2 class="series-card__title" :title="series.name">
        {{ series.name }}
      </h2>
      <p
        v-if="series.author"
        class="series-card__author"
        :title="series.author"
        data-testid="series-card-author"
      >
        {{ series.author }}
      </p>
      <p v-if="isManual" class="series-card__meta">
        <span class="series-card__badge" data-testid="series-card-badge">
          {{ t("seriesPage.manual") }}
        </span>
      </p>
    </div>
  </article>
</template>

<style scoped>
.series-card {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container);
  box-shadow: var(--gv-elev-1);
  transition:
    box-shadow var(--gv-motion-duration-short) var(--gv-motion-ease-standard),
    background-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard),
    border-color var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.series-card:hover {
  border-color: var(--gv-color-outline);
  background: var(--gv-color-surface-container-high);
  box-shadow: var(--gv-elev-2);
}

.series-card__link {
  position: absolute;
  inset: 0;
  z-index: 1;
  border-radius: var(--gv-radius-md);
}

.series-card__link:focus-visible {
  outline: var(--gv-state-focus-ring-width) solid var(--gv-color-focus-ring);
  outline-offset: calc(var(--gv-state-focus-ring-offset) * -1);
}

.series-card__cover {
  position: relative;
  overflow: hidden;
  aspect-ratio: var(--gv-size-card-cover-aspect);
  background: var(--gv-color-surface-container-highest);
  pointer-events: none;
}

.series-card__image {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  transition: transform var(--gv-motion-duration-medium) var(--gv-motion-ease-standard);
}

.series-card:hover .series-card__image {
  transform: scale(1.02);
}

.series-card__placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--gv-space-2);
  width: 100%;
  height: 100%;
  min-height: 96px;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.series-card__count-pill {
  position: absolute;
  top: var(--gv-space-2);
  right: var(--gv-space-2);
  z-index: 2;
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-xs);
  background: color-mix(in srgb, var(--gv-color-scrim) 76%, transparent);
  color: var(--gv-color-reader-on-surface);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.series-card__body {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-2) var(--gv-space-3) var(--gv-space-3);
  overflow: hidden;
  pointer-events: none;
}

.series-card__title {
  display: -webkit-box;
  margin: 0;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
  overflow-wrap: anywhere;
}

.series-card__author {
  margin: 0;
  overflow: hidden;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.series-card__meta {
  display: flex;
  align-items: center;
  margin: 0;
}

.series-card__badge {
  display: inline-flex;
  align-items: center;
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-variant);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
  white-space: nowrap;
}
</style>
