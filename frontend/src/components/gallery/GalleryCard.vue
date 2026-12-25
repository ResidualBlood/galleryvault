<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { RouterLink, type RouteLocationRaw } from "vue-router";
import { useI18n } from "vue-i18n";
import BadgeStrip, { type GalleryBadge } from "./BadgeStrip.vue";
import GalleryListRow from "./GalleryListRow.vue";
import { ensureCollectionMessages } from "./collection-messages";
import { useTagNavigation, type TagSource } from "@/components/tags/useTagNavigation";
import TagList from "@/components/tags/TagList.vue";
import TagMenu from "@/components/tags/TagMenu.vue";
import { type TagLike, type TagMenuEvent } from "@/components/tags/tag-utils";
import Checkbox from "@/components/ui/Checkbox.vue";
import Icon from "@/components/icons/Icon.vue";
import IconButton from "@/components/ui/IconButton.vue";
import Sheet from "@/components/ui/Sheet.vue";
import { displayPageNumber, formatBytes, formatDate, progressPercent } from "@/stores/library";
import { coverSrc as sanitizeCoverSrc, safeHref } from "@/views/updates/url";
import type { GalleryItem } from "@/api/library";

ensureCollectionMessages();

const props = withDefaults(
  defineProps<{
    item: GalleryItem;
    variant?: "grid" | "list";
    source?: "local" | "online";
    badges?: GalleryBadge[];
    showMeta?: boolean;
    favorited?: boolean;
    selectable?: boolean;
    selected?: boolean;
    tagSource?: TagSource;
    detailTo?: RouteLocationRaw | null;
    externalHref?: string | null;
    readerTo?: RouteLocationRaw | null;
  }>(),
  {
    variant: "grid",
    source: "local",
    badges: undefined,
    showMeta: true,
    favorited: undefined,
    selectable: false,
    selected: false,
    tagSource: undefined,
    detailTo: undefined,
    externalHref: null,
    readerTo: undefined,
  },
);

const emit = defineEmits<{
  open: [item: GalleryItem];
  select: [id: number, selected: boolean];
}>();

const { t } = useI18n();

const CATEGORY_KEYS: Record<string, string> = {
  doujinshi: "catDoujinshi",
  manga: "catManga",
  artistcg: "catArtistcg",
  gamecg: "catGamecg",
  western: "catWestern",
  "non-h": "catNonH",
  nonh: "catNonH",
  image_set: "catImageSet",
  imageset: "catImageSet",
  cosplay: "catCosplay",
  asianporn: "catAsianporn",
  misc: "catMisc",
  other: "catMisc",
  private: "catMisc",
  deleted: "catDeleted",
};

const CATEGORY_TOKENS: Record<string, string> = {
  doujinshi: "--gv-cat-doujinshi",
  manga: "--gv-cat-manga",
  artistcg: "--gv-cat-artistcg",
  gamecg: "--gv-cat-gamecg",
  western: "--gv-cat-western",
  "non-h": "--gv-cat-nonh",
  nonh: "--gv-cat-nonh",
  image_set: "--gv-cat-imageset",
  imageset: "--gv-cat-imageset",
  cosplay: "--gv-cat-cosplay",
  asianporn: "--gv-cat-asianporn",
  misc: "--gv-cat-misc",
  other: "--gv-cat-other",
  private: "--gv-cat-private",
  deleted: "--gv-cat-other",
};

function categoryKey(category: string): string {
  return CATEGORY_KEYS[category] ?? "catMisc";
}

function categoryToken(category: string): string {
  return CATEGORY_TOKENS[category] ?? "--gv-cat-misc";
}

const categoryLabel = computed(() => t(`legacy.${categoryKey(props.item.category)}`));
const categoryBadge = computed<GalleryBadge>(() => ({
  label: categoryLabel.value,
  tone: "category",
  colorToken: categoryToken(props.item.category),
  title: categoryLabel.value,
}));

const topBadges = computed<GalleryBadge[]>(() =>
  props.badges && props.badges.length ? props.badges : [categoryBadge.value],
);

const isHotTier = computed(
  () =>
    !props.badges?.length &&
    props.source === "local" &&
    props.item.storage_tier === "hot",
);

const coverSrc = computed(() => sanitizeCoverSrc(props.item.cover_url));
const coverFailed = ref(false);

watch(coverSrc, () => {
  coverFailed.value = false;
});

const uploader = computed(() => props.item.uploader?.trim() ?? "");
const sizeText = computed(() => formatBytes(props.item.file_size));
const dateText = computed(() => formatDate(props.item.posted_at));

const progress = computed(() => {
  const raw = props.item.reading_progress;
  const started = props.item.has_reading_progress
    ? typeof raw === "number" && raw >= 0
    : (raw ?? 0) > 0;
  if (!started || props.item.page_count <= 0) return null;
  const current = raw ?? 0;
  return {
    current: displayPageNumber(current, props.item.page_count),
    total: props.item.page_count,
    percent: progressPercent(current, props.item.page_count),
  };
});

const readerPageIndex = computed(() => {
  const raw = props.item.reading_progress ?? 0;
  if (raw <= 0 || props.item.page_count <= 0) return 0;
  return Math.min(raw, Math.max(0, props.item.page_count - 1));
});

const pagesBadge = computed(() => {
  if (progress.value) {
    return t("collection.grid.progress", {
      current: progress.value.current,
      total: progress.value.total,
    });
  }
  if (props.item.page_count > 0) {
    return t("collection.grid.pages", { count: props.item.page_count });
  }
  return "";
});

const tags = computed<TagLike[]>(() => props.item.tags ?? []);
const tagCount = computed(() => props.item.tag_count ?? tags.value.length);
const hasTags = computed(() => tagCount.value > 0);

const resolvedExternalHref = computed(() => {
  if (!props.externalHref) return "";
  const safe = safeHref(props.externalHref);
  return safe === "#" ? "" : safe;
});

const detailTo = computed<RouteLocationRaw>(() => {
  if (props.detailTo) return props.detailTo;
  if (props.source === "online" && props.item.gid && props.item.token) {
    return {
      name: "online-detail",
      params: { gid: props.item.gid, token: props.item.token },
    };
  }
  return { name: "gallery", params: { id: props.item.id } };
});

const resolvedReaderTo = computed<RouteLocationRaw | null>(() => {
  if (props.readerTo !== undefined) return props.readerTo;
  if (props.source === "local" && props.item.id > 0) {
    return `/reader/${props.item.id}/${readerPageIndex.value}`;
  }
  return null;
});

const canQuickRead = computed(() => resolvedReaderTo.value !== null);

const ariaLabel = computed(
  () => `${props.item.title} (${categoryLabel.value}, ${props.item.page_count}P)`,
);

const tagSource = computed<TagSource>(
  () => props.tagSource ?? (props.source === "online" ? "online" : "local"),
);
const tagNavigation = useTagNavigation(tagSource.value);

const sheetOpen = ref(false);
const menu = ref<TagMenuEvent | null>(null);
const suppressClick = ref(false);

function onSelect(next: boolean): void {
  emit("select", props.item.id, next);
}

function openTagSheet(): void {
  sheetOpen.value = true;
}

function onTagSelect(tag: TagLike): void {
  sheetOpen.value = false;
  void tagNavigation.navigate(tag);
}

function onTagExclude(tag: TagLike): void {
  sheetOpen.value = false;
  void tagNavigation.navigate(tag, { exclude: true });
}

function onTagMenu(event: TagMenuEvent): void {
  menu.value = event;
}

function onCardClick(event: MouseEvent): void {
  if (!suppressClick.value) {
    emit("open", props.item);
    return;
  }
  suppressClick.value = false;
  event.preventDefault();
}

const LONG_PRESS_MS = 500;
let pressTimer: ReturnType<typeof setTimeout> | null = null;
let pressX = 0;
let pressY = 0;

function clearPress(): void {
  if (pressTimer !== null) {
    clearTimeout(pressTimer);
    pressTimer = null;
  }
}

function onPointerDown(event: PointerEvent): void {
  if (props.variant !== "grid" || event.pointerType !== "touch" || !hasTags.value) return;
  clearPress();
  pressX = event.clientX;
  pressY = event.clientY;
  pressTimer = setTimeout(() => {
    pressTimer = null;
    suppressClick.value = true;
    sheetOpen.value = true;
  }, LONG_PRESS_MS);
}

function onPointerMove(event: PointerEvent): void {
  if (pressTimer === null) return;
  if (Math.abs(event.clientX - pressX) > 10 || Math.abs(event.clientY - pressY) > 10) {
    clearPress();
  }
}

onBeforeUnmount(clearPress);
</script>

<template>
  <div
    v-if="variant === 'list'"
    class="gallery-card-list"
    data-testid="gallery-card"
    :data-id="item.id"
  >
    <GalleryListRow
      :item="item"
      :source="source"
      :badges="badges"
      :show-meta="showMeta"
      :favorited="favorited"
      :selectable="selectable"
      :selected="selected"
      :tag-source="tagSource"
      :detail-to="props.detailTo"
      :external-href="props.externalHref"
      @open="$emit('open', item)"
      @select="(id, next) => emit('select', id, next)"
    >
      <template v-if="$slots.actions" #actions>
        <slot name="actions" :item="item" />
      </template>
    </GalleryListRow>
  </div>

  <article
    v-else
    class="gallery-card"
    :class="[
      `gallery-card--${source}`,
      { 'gallery-card--selected': selected, 'gallery-card--selectable': selectable },
    ]"
    data-testid="gallery-card"
    :data-id="item.id"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="clearPress"
    @pointercancel="clearPress"
    @pointerleave="clearPress"
  >
    <a
      v-if="resolvedExternalHref"
      class="gallery-card__link"
      :href="resolvedExternalHref"
      target="_blank"
      rel="noopener noreferrer"
      :aria-label="ariaLabel"
      @click="onCardClick"
    />
    <RouterLink
      v-else
      class="gallery-card__link"
      :to="detailTo"
      :aria-label="ariaLabel"
      @click="onCardClick"
    />

    <div class="gallery-card__cover">
      <img
        v-if="coverSrc && !coverFailed"
        class="gallery-card__image"
        :src="coverSrc"
        :alt="item.title"
        loading="lazy"
        decoding="async"
        @error="coverFailed = true"
      />
      <div v-else class="gallery-card__placeholder" aria-hidden="true">
        <span>{{ t("legacy.noCover") }}</span>
      </div>

      <div
        class="gallery-card__corner gallery-card__corner--start"
        :data-corner="selectable || $slots.selection ? 'select' : 'status'"
      >
        <div
          v-if="selectable || $slots.selection"
          class="gallery-card__select-wrap"
        >
          <slot name="selection" :item="item">
            <Checkbox
              :model-value="selected"
              :aria-label="`${t('collection.table.select')} ${item.title}`"
              @update:model-value="onSelect"
            />
          </slot>
        </div>
        <span
          class="gallery-card__status"
          :class="{ 'gallery-card__status--rest': selectable || Boolean($slots.selection) }"
          :title="progress ? t('collection.status.read') : t('collection.status.unread')"
          :aria-label="progress ? t('collection.status.read') : t('collection.status.unread')"
          data-testid="card-read-state"
          role="img"
        >
          <Icon
            v-if="progress"
            name="visibility"
            size="sm"
            aria-hidden="true"
          />
          <span v-else class="gallery-card__status-dot" aria-hidden="true" />
        </span>
      </div>

      <div class="gallery-card__corner gallery-card__corner--end" data-corner="category">
        <span
          v-if="isHotTier"
          class="gallery-card__hot"
          data-testid="card-hot-badge"
        >
          {{ t("collection.grid.hotBadge") }}
        </span>
        <BadgeStrip
          :badges="topBadges"
          align="end"
          :wrap="topBadges.length > 1"
        />
      </div>

      <div class="gallery-card__cover-foot">
        <span v-if="pagesBadge" class="gallery-card__pages" data-corner="pages">
          {{ pagesBadge }}
        </span>

        <div
          v-if="canQuickRead || hasTags || $slots.actions"
          class="gallery-card__quickbar"
          data-testid="card-quickbar"
        >
          <RouterLink
            v-if="canQuickRead && resolvedReaderTo"
            class="gallery-card__quick-read"
            :to="resolvedReaderTo"
            :title="t('collection.grid.readNow')"
            :aria-label="`${t('collection.grid.readNow')} ${item.title}`"
            data-testid="card-quick-read"
            @click.stop
          >
            <Icon name="play" size="sm" aria-hidden="true" />
          </RouterLink>
          <IconButton
            v-if="hasTags"
            class="gallery-card__quick-tags"
            name="tags"
            size="sm"
            :label="t('collection.grid.openTags')"
            data-testid="card-tags-trigger"
            @click.stop="openTagSheet"
          />
          <div v-if="$slots.actions" class="gallery-card__actions" data-corner="actions">
            <slot name="actions" :item="item" />
          </div>
        </div>
      </div>

      <div v-if="progress" class="gallery-card__progress" aria-hidden="true">
        <span class="gallery-card__progress-fill" :style="{ width: `${progress.percent}%` }" />
      </div>
    </div>

    <div class="gallery-card__body">
      <h3 class="gallery-card__title">{{ item.title }}</h3>
      <p
        v-if="showMeta"
        class="gallery-card__meta"
        :class="{ 'gallery-card__meta--has-facts': Boolean(sizeText || dateText) }"
      >
        <span class="gallery-card__meta-name">
          {{ uploader || t("collection.list.empty") }}
        </span>
        <span class="gallery-card__meta-facts">
          <span v-if="sizeText" class="gallery-card__meta-size">{{ sizeText }}</span>
          <span v-if="dateText" class="gallery-card__meta-date">{{ dateText }}</span>
          <span v-if="!sizeText && !dateText" class="gallery-card__meta-date">
            {{ t("collection.list.empty") }}
          </span>
        </span>
      </p>
    </div>

    <Sheet
      :open="sheetOpen"
      :title="t('collection.tags.sheetTitle')"
      testid="card-tag-sheet"
      @close="sheetOpen = false"
    >
      <TagList
        :tags="tags"
        :tag-count="tagCount"
        :max="Math.max(tagCount, tags.length)"
        :size="28"
        :source="source"
        layout="wrap"
        @select="onTagSelect"
        @exclude="onTagExclude"
        @menu="onTagMenu"
      />
    </Sheet>

    <TagMenu
      v-if="menu"
      :tag="menu.tag"
      :x="menu.x"
      :y="menu.y"
      :source="tagSource"
      @close="menu = null"
      @copied="menu = null"
    />
  </article>
</template>

<style scoped>
.gallery-card-list {
  display: block;
  min-width: 0;
}

.gallery-card {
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

.gallery-card:hover {
  border-color: var(--gv-color-outline);
  background: var(--gv-color-surface-container-high);
  box-shadow: var(--gv-elev-2);
}

.gallery-card--selected {
  border-color: var(--gv-color-primary);
  box-shadow: 0 0 0 2px var(--gv-color-primary);
}

.gallery-card__link {
  position: absolute;
  inset: 0;
  z-index: 1;
  border-radius: var(--gv-radius-md);
}

.gallery-card__link:focus-visible {
  outline: var(--gv-state-focus-ring-width) solid var(--gv-color-focus-ring);
  outline-offset: calc(var(--gv-state-focus-ring-offset) * -1);
}

.gallery-card__cover {
  position: relative;
  overflow: hidden;
  aspect-ratio: var(--gv-size-card-cover-aspect);
  background: var(--gv-color-surface-container-highest);
  pointer-events: none;
}

.gallery-card__image {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  transition: transform var(--gv-motion-duration-medium) var(--gv-motion-ease-standard);
}

.gallery-card:hover .gallery-card__image {
  transform: scale(1.02);
}

.gallery-card__placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  min-height: 96px;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
}

.gallery-card__corner {
  position: absolute;
  top: var(--gv-space-2);
  z-index: 3;
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  max-width: calc(100% - var(--gv-space-4));
  pointer-events: auto;
}

.gallery-card__corner--start {
  left: var(--gv-space-2);
}

.gallery-card__corner--end {
  right: var(--gv-space-2);
  left: calc(var(--gv-space-2) + 28px);
  flex-wrap: wrap;
  justify-content: flex-end;
  pointer-events: none;
}

.gallery-card--selectable .gallery-card__corner--end {
  left: var(--gv-size-touch);
}

.gallery-card__select-wrap {
  opacity: 0;
  transition: opacity var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.gallery-card:hover .gallery-card__select-wrap,
.gallery-card:focus-within .gallery-card__select-wrap,
.gallery-card--selected .gallery-card__select-wrap {
  opacity: 1;
}

.gallery-card__status {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--gv-radius-full);
  background: color-mix(in srgb, var(--gv-color-scrim) 72%, transparent);
  color: var(--gv-color-reader-on-surface);
  pointer-events: none;
}

.gallery-card__status--rest {
  position: absolute;
  top: 0;
  left: 0;
  transition: opacity var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.gallery-card:hover .gallery-card__status--rest,
.gallery-card:focus-within .gallery-card__status--rest,
.gallery-card--selected .gallery-card__status--rest {
  opacity: 0;
}

.gallery-card__status-dot {
  display: block;
  width: 7px;
  height: 7px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-primary);
}

.gallery-card__hot {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 var(--gv-space-2);
  border: 1px solid color-mix(in srgb, var(--gv-color-primary) 55%, transparent);
  border-radius: var(--gv-radius-xs);
  background: color-mix(in srgb, var(--gv-color-scrim) 76%, transparent);
  color: var(--gv-color-reader-on-surface);
  font: var(--gv-type-label-small);
  backdrop-filter: blur(6px);
  white-space: nowrap;
}

.gallery-card__cover-foot {
  position: absolute;
  right: var(--gv-space-2);
  bottom: var(--gv-space-2);
  left: var(--gv-space-2);
  z-index: 3;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--gv-space-1);
  max-width: calc(100% - var(--gv-space-4));
  pointer-events: none;
}

.gallery-card__pages {
  display: inline-flex;
  flex: none;
  align-items: center;
  max-width: 100%;
  height: 22px;
  padding: 0 var(--gv-space-2);
  border-radius: var(--gv-radius-xs);
  background: color-mix(in srgb, var(--gv-color-scrim) 74%, transparent);
  color: var(--gv-color-reader-on-surface);
  font: var(--gv-type-label-small);
  font-variant-numeric: tabular-nums;
  backdrop-filter: blur(6px);
  white-space: nowrap;
}

.gallery-card__quickbar {
  display: inline-flex;
  align-self: flex-end;
  align-items: center;
  gap: 2px;
  min-width: 0;
  max-width: 100%;
  padding: 2px;
  border: 1px solid color-mix(in srgb, var(--gv-color-reader-on-surface) 16%, transparent);
  border-radius: var(--gv-radius-sm);
  background: color-mix(in srgb, var(--gv-color-scrim) 78%, transparent);
  color: var(--gv-color-reader-on-surface);
  backdrop-filter: blur(8px);
  opacity: 0;
  pointer-events: auto;
  transition: opacity var(--gv-motion-duration-short) var(--gv-motion-ease-standard);
}

.gallery-card__quickbar :deep(.icon-btn) {
  --gv-icon-btn-size: 28px;
  --gv-icon-btn-icon: 16px;
  color: var(--gv-color-reader-on-surface);
}

.gallery-card__quickbar :deep(.fav__heart:not(.fav__heart--active)),
.gallery-card__quickbar :deep(.dl__main:not(.dl__main--busy) .dl__icon),
.gallery-card__quickbar :deep(.dl--card .dl__main:not(.dl__main--busy)),
.gallery-card__quickbar :deep(.fav--card .fav__main),
.gallery-card__actions
  :deep(.btn--text:not(.fav__menu-item):not(.dl__menu-item):not(.btn--danger):not(.dl__main--busy)) {
  color: var(--gv-color-reader-on-surface);
}

.gallery-card__quickbar :deep(.fav--card .fav__main),
.gallery-card__quickbar :deep(.dl--card .dl__main),
.gallery-card__actions :deep(.history-actions--icon-only .btn) {
  width: 28px;
  min-width: 28px;
  height: 28px;
  padding: 0;
}

.gallery-card__quickbar :deep(.gallery-actions--card) {
  gap: 2px;
  padding: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  opacity: 1;
}

.gallery-card:hover .gallery-card__quickbar,
.gallery-card:focus-within .gallery-card__quickbar {
  opacity: 1;
}

@media (hover: none) {
  .gallery-card__quickbar {
    opacity: 1;
  }
}

.gallery-card__quick-read {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border-radius: var(--gv-radius-xs);
  background: var(--gv-color-primary);
  color: var(--gv-color-on-primary);
  text-decoration: none;
}

.gallery-card__quick-tags {
  color: var(--gv-color-reader-on-surface);
}

.gallery-card__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.gallery-card__actions:empty {
  display: none;
}

.gallery-card__progress {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  z-index: 2;
  height: 3px;
  background: color-mix(in srgb, var(--gv-color-scrim) 55%, transparent);
}

.gallery-card__progress-fill {
  display: block;
  height: 100%;
  background: var(--gv-color-primary);
}

.gallery-card__body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--gv-space-1);
  padding: var(--gv-space-2) var(--gv-space-3) var(--gv-space-3);
  overflow: hidden;
  pointer-events: none;
  container-type: inline-size;
}

.gallery-card__title {
  display: -webkit-box;
  min-height: calc(var(--gv-type-title-small-line) * 2);
  margin: 0;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-small);
  overflow-wrap: anywhere;
}

.gallery-card__meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--gv-space-2);
  min-width: 0;
  margin: 0;
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-body-small);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.gallery-card__meta-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.gallery-card__meta-facts {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--gv-space-1);
  color: var(--gv-color-on-surface-variant);
}

.gallery-card__meta-size + .gallery-card__meta-date::before {
  content: "·";
  margin-inline-end: var(--gv-space-1);
}

@container (max-width: 196px) {
  .gallery-card__meta--has-facts {
    justify-content: flex-start;
  }

  .gallery-card__meta--has-facts .gallery-card__meta-name {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .gallery-card,
  .gallery-card__image,
  .gallery-card__select-wrap,
  .gallery-card__status--rest,
  .gallery-card__quickbar {
    transition-duration: 1ms;
  }

  .gallery-card:hover .gallery-card__image {
    transform: none;
  }
}
</style>
