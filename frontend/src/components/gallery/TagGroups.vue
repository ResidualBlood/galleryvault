<script setup lang="ts">
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { GalleryTag } from "@/api/gallery";
import TagChip from "@/components/tags/TagChip.vue";
import TagMenu from "@/components/tags/TagMenu.vue";
import {
  namespaceLabel,
  tagKey,
  tagLabel,
  tagNamespace,
  type TagMenuEvent,
} from "@/components/tags/tag-utils";
import type { TagSource } from "@/components/tags/useTagNavigation";
import "@/components/tags/i18n";

/**
 * Real EH primary namespaces placed in the left column on desktop; secondary
 * namespaces sit in the right column. Preserves canonical DOM order.
 */
const PRIMARY_NAMESPACES = new Set(["parody", "character", "group", "artist"]);

/** Canonical detail-page namespace order (legacy gallery view, then extras). */
const NAMESPACE_ORDER = [
  "parody",
  "character",
  "group",
  "artist",
  "language",
  "location",
  "category",
  "female",
  "male",
  "mixed",
  "misc",
  "other",
  "cosplayer",
  "reclass",
  "temp",
  "local",
] as const;

const UPLOADER_RANK = 10_000;
const UNKNOWN_RANK = 1_000;

function namespaceRank(namespace: string): number {
  if (namespace === "uploader") return UPLOADER_RANK;
  const index = (NAMESPACE_ORDER as readonly string[]).indexOf(namespace);
  return index === -1 ? UNKNOWN_RANK : index;
}

interface TagGroupItem {
  namespace: string;
  tags: GalleryTag[];
}

const props = withDefaults(
  defineProps<{
    tags?: GalleryTag[];
    source?: TagSource;
  }>(),
  { tags: () => [], source: "local" },
);

const emit = defineEmits<{ select: [tag: GalleryTag] }>();
const { t, te, locale } = useI18n();

const menu = ref<TagMenuEvent | null>(null);

function namespaceTitle(namespace: string): string {
  return namespaceLabel(namespace, t);
}

const groups = computed<TagGroupItem[]>(() => {
  const byNamespace = new Map<string, Map<string, GalleryTag>>();
  for (const tag of props.tags ?? []) {
    const namespace = tagNamespace(tag);
    // DESIGN C07: a namespace without an i18n title is not rendered at all
    // (no raw key fallback in group headings).
    if (!te(`gallery.namespaces.${namespace}`)) continue;
    let bucket = byNamespace.get(namespace);
    if (!bucket) {
      bucket = new Map<string, GalleryTag>();
      byNamespace.set(namespace, bucket);
    }
    const key = tagKey(tag);
    if (!bucket.has(key)) bucket.set(key, tag);
  }

  return [...byNamespace.entries()]
    .map(([namespace, bucket]) => ({
      namespace,
      tags: [...bucket.values()].sort((a, b) =>
        tagLabel(a, locale.value).localeCompare(tagLabel(b, locale.value), locale.value, {
          sensitivity: "base",
        }),
      ),
    }))
    .sort(
      (a, b) =>
        namespaceRank(a.namespace) - namespaceRank(b.namespace) ||
        a.namespace.localeCompare(b.namespace),
    );
});

const primaryGroups = computed(() =>
  groups.value.filter((group) => PRIMARY_NAMESPACES.has(group.namespace)),
);

const secondaryGroups = computed(() =>
  groups.value.filter((group) => !PRIMARY_NAMESPACES.has(group.namespace)),
);

const twoColumns = computed(
  () => primaryGroups.value.length > 0 && secondaryGroups.value.length > 0,
);

function onMenu(event: TagMenuEvent): void {
  menu.value = event;
}
</script>

<template>
  <div
    class="tag-groups"
    :class="{ 'tag-groups--two-col': twoColumns }"
    data-testid="tag-groups"
  >
    <div
      v-if="primaryGroups.length"
      class="tag-groups__col tag-groups__col--primary"
      data-testid="tag-col-primary"
    >
      <div
        v-for="group in primaryGroups"
        :key="group.namespace"
        class="tag-group"
        data-testid="tag-group"
        :data-ns="group.namespace"
      >
        <h3 class="tag-group__heading">
          <span class="tag-group__title">{{ namespaceTitle(group.namespace) }}</span>
          <span class="tag-group__count">{{ group.tags.length }}</span>
        </h3>
        <ul class="tag-group__list">
          <li v-for="tag in group.tags" :key="tagKey(tag)">
            <TagChip
              :tag="tag"
              :size="28"
              data-testid="tag-chip"
              @select="emit('select', tag)"
              @menu="onMenu"
            />
          </li>
        </ul>
      </div>
    </div>

    <div
      v-if="secondaryGroups.length"
      class="tag-groups__col tag-groups__col--secondary"
      data-testid="tag-col-secondary"
    >
      <div
        v-for="group in secondaryGroups"
        :key="group.namespace"
        class="tag-group"
        data-testid="tag-group"
        :data-ns="group.namespace"
      >
        <h3 class="tag-group__heading">
          <span class="tag-group__title">{{ namespaceTitle(group.namespace) }}</span>
          <span class="tag-group__count">{{ group.tags.length }}</span>
        </h3>
        <ul class="tag-group__list">
          <li v-for="tag in group.tags" :key="tagKey(tag)">
            <TagChip
              :tag="tag"
              :size="28"
              data-testid="tag-chip"
              @select="emit('select', tag)"
              @menu="onMenu"
            />
          </li>
        </ul>
      </div>
    </div>

    <p v-if="groups.length === 0" class="tag-groups__empty" data-testid="tag-empty">
      {{ t("gallery.noTags") }}
    </p>

    <TagMenu
      v-if="menu"
      :tag="menu.tag"
      :x="menu.x"
      :y="menu.y"
      :source="source"
      @close="menu = null"
    />
  </div>
</template>

<style scoped>
.tag-groups {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
}

.tag-groups__col {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
  min-width: 0;
}

.tag-group {
  display: grid;
  grid-template-columns: 76px minmax(0, 1fr);
  gap: var(--gv-space-2);
  align-items: start;
}

.tag-group__heading {
  display: flex;
  align-items: baseline;
  gap: var(--gv-space-1);
  margin: 0;
  padding-top: var(--gv-space-1);
}

.tag-group__title {
  font: var(--gv-type-label-medium);
  color: var(--gv-color-primary-text);
}

.tag-group__count {
  font: var(--gv-type-label-small);
  color: var(--gv-color-on-surface-variant);
  font-variant-numeric: tabular-nums;
}

.tag-group__list {
  display: flex;
  flex-wrap: wrap;
  gap: var(--gv-space-1);
  margin: 0;
  padding: 0;
  list-style: none;
}

.tag-groups__empty {
  margin: 0;
  font: var(--gv-type-body-small);
  color: var(--gv-color-on-surface-variant);
}

/* --gv-bp-medium = 840px: compact 2-column EH namespace layout (left primary, right secondary). */
@media (min-width: 840px) {
  .tag-groups--two-col {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr);
    gap: var(--gv-space-5);
    align-items: start;
  }

  .tag-groups--two-col .tag-groups__col--secondary {
    padding-inline-start: var(--gv-space-5);
    border-inline-start: 1px solid var(--gv-color-outline-variant);
  }
}

@media (max-width: 599.98px) {
  .tag-group {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--gv-space-1);
  }

  .tag-group__heading {
    padding-top: 0;
  }
}
</style>
