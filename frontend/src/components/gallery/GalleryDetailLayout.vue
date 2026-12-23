<script lang="ts">
import type { IconName } from "@/components/icons/registry";

/** One key/value pair of the detail meta grid. */
export interface DetailMetaItem {
  label: string;
  value: string;
  /** Leading icon for the value (ratings use the star glyph). */
  icon?: IconName;
}

/** Breadcrumb leaf pointing back at where the reader came from. */
export interface DetailCrumb {
  label: string;
  to?: string;
}
</script>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Button from "@/components/ui/Button.vue";
import Icon from "@/components/icons/Icon.vue";
import ErrorState from "@/components/ui/ErrorState.vue";
import Skeleton from "@/components/ui/Skeleton.vue";
import "@/views/gallery/i18n";

/**
 * Shared skeleton for the local and online gallery detail pages:
 *
 *   nav bar (back + breadcrumb + optional head-actions)
 *   integrated hero card (cover with ambient aura + cover overlay | badges, title/subtitle, actions, 2x4 meta grid)
 *   tag panel (2-column EH namespaces)
 *   thumbnails panel (virtual-scrolled ThumbGrid)
 *   extra (page-specific management section)
 */
const props = withDefaults(
  defineProps<{
    status?: "loading" | "ready" | "error";
    errorTitle?: string;
    errorBody?: string;
    title: string;
    subtitle?: string;
    titleTestid?: string;
    subtitleTestid?: string;
    crumbs?: DetailCrumb[];
    /** Used when the in-app history has no previous entry. */
    backFallback?: string;
    coverUrl?: string;
    coverAlt?: string;
    coverTestid?: string;
    coverFallbackTestid?: string;
    coverFallbackLabel?: string;
    /** Online covers come from a CDN that must not receive the referrer. */
    coverNoReferrer?: boolean;
    meta?: DetailMetaItem[];
  }>(),
  {
    status: "ready",
    errorTitle: "",
    errorBody: "",
    subtitle: "",
    titleTestid: "detail-title",
    subtitleTestid: "detail-subtitle",
    crumbs: () => [],
    backFallback: "/",
    coverUrl: "",
    coverAlt: "",
    coverTestid: "detail-cover",
    coverFallbackTestid: "detail-cover-fallback",
    coverFallbackLabel: "",
    coverNoReferrer: false,
    meta: () => [],
  },
);

const emit = defineEmits<{ retry: []; back: [] }>();

const { t } = useI18n();
const router = useRouter();

const coverBroken = ref(false);

watch(
  () => props.coverUrl,
  () => {
    coverBroken.value = false;
  },
);

/**
 * Desktop column count: up to 4 (2x4 structured grid), stepping down when a
 * count would leave a lone orphan cell on the final row.
 */
const columns = computed(() => {
  const total = props.meta.length;
  if (total <= 1) return 1;
  let value = Math.min(4, total);
  while (value > 2 && total % value === 1) value -= 1;
  return value;
});

const metaWide = computed(() => props.meta.length % 2 === 1);

const metaStyle = computed<Record<string, string>>(() => ({
  "--detail-meta-cols": String(columns.value),
}));

function goBack(): void {
  emit("back");
  const previous = router.options.history.state.back;
  if (previous) router.back();
  else void router.push(props.backFallback);
}
</script>

<template>
  <section
    class="detail"
    data-testid="gallery-detail"
    :aria-busy="status === 'loading' || undefined"
  >
    <div v-if="status === 'loading'" class="detail__loading" data-testid="detail-loading">
      <div class="detail__loading-head">
        <Skeleton variant="line" :lines="1" />
      </div>
      <div class="detail__loading-hero">
        <Skeleton variant="card" class="detail__loading-cover" />
        <div class="detail__loading-info">
          <Skeleton variant="line" :lines="2" />
          <Skeleton variant="line" :lines="2" />
          <Skeleton variant="line" :lines="2" />
        </div>
      </div>
    </div>

    <ErrorState
      v-else-if="status === 'error'"
      :title="errorTitle || t('gallery.loadFailed')"
      :body="errorBody"
      :retry-label="t('gallery.retry')"
      testid="detail-error"
      @retry="$emit('retry')"
    />

    <template v-else>
      <header class="detail__nav" data-testid="detail-header">
        <div class="detail__nav-start">
          <Button
            variant="text"
            size="md"
            icon="back"
            data-testid="detail-back"
            @click="goBack"
          >
            {{ t("gallery.back") }}
          </Button>
          <nav
            v-if="crumbs.length"
            class="detail__crumbs"
            :aria-label="t('gallery.breadcrumb')"
            data-testid="detail-crumbs"
          >
            <template v-for="(crumb, index) in crumbs" :key="`${crumb.label}-${index}`">
              <Icon name="chevron-right" size="sm" class="detail__crumb-sep" aria-hidden="true" />
              <RouterLink v-if="crumb.to" class="detail__crumb-link" :to="crumb.to">
                {{ crumb.label }}
              </RouterLink>
              <span v-else class="detail__crumb-text">{{ crumb.label }}</span>
            </template>
          </nav>
        </div>
        <div v-if="$slots['head-actions']" class="detail__nav-actions">
          <slot name="head-actions" />
        </div>
      </header>

      <article class="detail__hero" data-testid="detail-hero">
        <div class="detail__cover-col">
          <div class="detail__cover-stage">
            <img
              v-if="coverUrl && !coverBroken"
              class="detail__cover-aura"
              :src="coverUrl"
              alt=""
              aria-hidden="true"
              :referrerpolicy="coverNoReferrer ? 'no-referrer' : undefined"
              decoding="async"
            />
            <div class="detail__cover">
              <img
                v-if="coverUrl && !coverBroken"
                class="detail__image"
                :data-testid="coverTestid"
                :src="coverUrl"
                :alt="coverAlt"
                :referrerpolicy="coverNoReferrer ? 'no-referrer' : undefined"
                fetchpriority="high"
                decoding="async"
                @error="coverBroken = true"
              />
              <div v-else class="detail__cover-fallback" :data-testid="coverFallbackTestid">
                <span>{{ coverFallbackLabel }}</span>
              </div>
              <div v-if="$slots['cover-overlay']" class="detail__cover-overlay">
                <slot name="cover-overlay" />
              </div>
            </div>
          </div>
        </div>

        <div class="detail__body">
          <div v-if="$slots.badges || $slots['info-extra']" class="detail__status-row">
            <div v-if="$slots.badges" class="detail__chips">
              <slot name="badges" />
            </div>
            <slot name="info-extra" />
          </div>

          <div class="detail__heading">
            <h1 class="detail__title" :data-testid="titleTestid">{{ title }}</h1>
            <p v-if="subtitle" class="detail__subtitle" :data-testid="subtitleTestid">
              {{ subtitle }}
            </p>
          </div>

          <div v-if="$slots.actions || $slots.secondary" class="detail__action-block">
            <div
              v-if="$slots.actions"
              class="detail__actions"
              data-gv-toolbar="detail-actions"
              data-testid="detail-actions"
            >
              <slot name="actions" />
            </div>

            <div v-if="$slots.secondary" class="detail__secondary" data-testid="detail-secondary">
              <slot name="secondary" />
            </div>
          </div>

          <dl
            v-if="meta.length > 1"
            class="detail__meta"
            :style="metaStyle"
            data-testid="detail-meta"
          >
            <div
              v-for="(item, index) in meta"
              :key="item.label"
              class="detail__meta-item"
              :class="{
                'detail__meta-item--wide': metaWide && index === meta.length - 1,
              }"
              data-testid="detail-meta-item"
            >
              <dt>{{ item.label }}</dt>
              <dd>
                <Icon v-if="item.icon" :name="item.icon" size="sm" class="detail__meta-icon" />
                <span>{{ item.value }}</span>
              </dd>
            </div>
          </dl>
          <p v-else-if="meta.length === 1" class="detail__meta-line" data-testid="detail-meta">
            <span class="detail__meta-line-label">{{ meta[0].label }}</span>
            <span>{{ meta[0].value }}</span>
          </p>
        </div>
      </article>

      <section v-if="$slots.tags" class="detail__panel detail__tags">
        <slot name="tags" />
      </section>

      <section v-if="$slots.thumbs" class="detail__panel detail__thumbs">
        <slot name="thumbs" />
      </section>

      <div v-if="$slots.extra" class="detail__extra">
        <slot name="extra" />
      </div>
    </template>
  </section>
</template>

<style scoped>
.detail {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-5);
  max-width: var(--gv-size-content-max);
  margin: 0 auto;
  min-width: 0;
}

.detail__loading {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
}

.detail__loading-hero {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  gap: var(--gv-space-5);
  padding: var(--gv-space-5);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-lg);
  background: var(--gv-color-surface-container);
}

.detail__loading-info {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
}

/* --------------------------------------------------------------- nav bar */

.detail__nav {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
}

.detail__nav-start {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  min-width: 0;
}

.detail__crumbs {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  min-width: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.detail__crumb-sep {
  color: var(--gv-color-outline);
  flex: none;
}

.detail__crumb-link {
  color: var(--gv-color-on-surface-variant);
  text-decoration: none;
  white-space: nowrap;
}

.detail__crumb-link:hover {
  color: var(--gv-color-primary-text);
  text-decoration: underline;
}

.detail__crumb-text {
  color: var(--gv-color-on-surface);
  white-space: nowrap;
}

.detail__nav-actions {
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
}

/* ------------------------------------------------------------- hero card */

.detail__hero {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  gap: var(--gv-space-5);
  align-items: start;
  padding: var(--gv-space-5);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-lg);
  background: var(--gv-color-surface-container);
  box-shadow: var(--gv-elev-1);
}

.detail__cover-col {
  width: 220px;
}

.detail__cover-stage {
  position: relative;
}

/* DESIGN.md §1: subtle ambient glow behind detail cover only. */
.detail__cover-aura {
  position: absolute;
  inset: var(--gv-space-2);
  z-index: 0;
  width: calc(100% - var(--gv-space-4));
  height: calc(100% - var(--gv-space-4));
  object-fit: cover;
  border-radius: var(--gv-radius-lg);
  filter: blur(26px) saturate(1.25);
  opacity: 0.32;
  pointer-events: none;
}

.detail__cover {
  position: relative;
  z-index: 1;
  overflow: hidden;
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-md);
  background: var(--gv-color-surface-container-highest);
  box-shadow: var(--gv-elev-2);
}

.detail__image,
.detail__cover-fallback {
  display: block;
  width: 100%;
  aspect-ratio: var(--gv-size-card-cover-aspect);
}

.detail__image {
  object-fit: cover;
}

.detail__cover-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--gv-space-2);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  text-align: center;
}

.detail__cover-overlay {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  z-index: 2;
}

.detail__body {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
  min-width: 0;
}

.detail__status-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.detail__chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
}

.detail__heading {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
  min-width: 0;
}

.detail__title {
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-headline-small);
  overflow-wrap: anywhere;
}

.detail__subtitle {
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-medium);
  overflow-wrap: anywhere;
}

.detail__action-block {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-2);
  min-width: 0;
}

.detail__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

.detail__secondary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--gv-space-2);
  min-width: 0;
}

/* Structured 2x4 metadata grid inside the hero card. */
.detail__meta {
  display: grid;
  grid-template-columns: repeat(var(--detail-meta-cols, 4), minmax(0, 1fr));
  gap: var(--gv-space-3) var(--gv-space-4);
  margin: 0;
  padding-top: var(--gv-space-4);
  border-top: 1px solid var(--gv-color-outline-variant);
  min-width: 0;
}

.detail__meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.detail__meta-item dt {
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
}

.detail__meta-item dd {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-medium);
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.detail__meta-icon {
  color: var(--gv-color-warning);
  flex: none;
}

.detail__meta-line {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--gv-space-2);
  margin: 0;
  padding-top: var(--gv-space-3);
  border-top: 1px solid var(--gv-color-outline-variant);
  color: var(--gv-color-on-surface);
  font: var(--gv-type-body-small);
}

.detail__meta-line-label {
  color: var(--gv-color-on-surface-variant);
}

/* ----------------------------------------------------------- sub-panels */

.detail__panel {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
  padding: var(--gv-space-4);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-lg);
  background: var(--gv-color-surface-container);
  min-width: 0;
}

.detail__extra {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
  min-width: 0;
}

/* --gv-bp-compact = 600px */
@media (max-width: 599.98px) {
  .detail {
    gap: var(--gv-space-4);
  }

  .detail__loading-hero,
  .detail__hero {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--gv-space-4);
    padding: var(--gv-space-3);
  }

  .detail__cover-col {
    width: 148px;
    margin: 0 auto;
  }

  .detail__meta {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .detail__meta-item--wide {
    grid-column: 1 / -1;
  }

  .detail__panel {
    padding: var(--gv-space-3);
  }
}

@media (prefers-reduced-motion: reduce) {
  .detail__cover-aura {
    display: none;
  }
}
</style>
