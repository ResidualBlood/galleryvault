<script setup lang="ts">
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import Button from "@/components/ui/Button.vue";
import Checkbox from "@/components/ui/Checkbox.vue";
import Icon from "@/components/icons/Icon.vue";
import DuplicateBadge from "./DuplicateBadge.vue";
import DuplicateCopyRow from "./DuplicateCopyRow.vue";
import DuplicateGroupCard from "./DuplicateGroupCard.vue";
import {
  STORAGE_KEYS,
  buildDeleteTarget,
  deletableReasonLabel,
  findLinkBetween,
  isKeeperItem,
  isLocalItem,
  isPartsGroup,
  isRedundantItem,
  itemPages,
  itemTitle,
  keeperItemOf,
  kindLabels,
  linkEvidenceLabel,
  partItemsOf,
  wholeItemOf,
  type ContentDupGroup,
  type ContentDupItem,
} from "./dedupContentHelpers";
import type { DedupDeleteTarget, DedupTier } from "@/api/duplicates";
import { formatBytes } from "@/stores/library";
import { galleryThumbUrl, safeHref } from "@/views/updates/url";

const props = withDefaults(
  defineProps<{
    groups: ContentDupGroup[];
    tier: DedupTier;
    status: "open" | "dismissed";
    selectedGids: number[];
    busy?: boolean;
    testidPrefix?: string;
  }>(),
  {
    busy: false,
    testidPrefix: "dedup",
  },
);

const emit = defineEmits<{
  toggleSelect: [gid: number];
  selectGroupRedundant: [group: ContentDupGroup];
  requestDelete: [targets: DedupDeleteTarget[]];
  requestUnfav: [item: ContentDupItem];
  dismissGroup: [group: ContentDupGroup];
  restoreGroup: [group: ContentDupGroup];
  decidePair: [payload: { group: ContentDupGroup; verdict: "distinct" | "same"; gids: number[] }];
  restorePair: [payload: { group: ContentDupGroup; gids: number[] }];
}>();

const { t, te } = useI18n();
const router = useRouter();

function groupTitle(group: ContentDupGroup): string {
  const lead =
    props.tier === "deletable"
      ? keeperItemOf(group)
      : isPartsGroup(group)
        ? wholeItemOf(group)
        : group.items[0];
  return lead ? itemTitle(lead) : group.key;
}

function itemThumb(item: ContentDupItem): string {
  if (isLocalItem(item) && item.gallery_id != null) return galleryThumbUrl(item.gallery_id);
  return item.cover_url || item.cover_data || "";
}

function itemTo(item: ContentDupItem) {
  if (isLocalItem(item) && item.gallery_id != null) {
    return { name: "gallery", params: { id: item.gallery_id } };
  }
  if (item.token) {
    return { name: "online-detail", params: { gid: item.gid, token: item.token } };
  }
  return null;
}

function detailHref(item: ContentDupItem): string {
  const to = itemTo(item);
  if (to) return router.resolve(to).href;
  return item.url ? safeHref(item.url) : "";
}

function readerHref(item: ContentDupItem): string {
  if (!isLocalItem(item) || item.gallery_id == null) return "";
  return router.resolve({
    name: "reader",
    params: { id: item.gallery_id, page: 0 },
  }).href;
}

function storageLabel(storage: string | null | undefined): string {
  if (!storage || !STORAGE_KEYS.includes(storage as (typeof STORAGE_KEYS)[number])) return "";
  return t(`maintenance.duplicates.storage.${storage}`);
}

function categoryLabel(category: string | null | undefined): string {
  const value = (category ?? "").trim();
  if (!value) return "";
  const key = `gallery.categories.${value}`;
  return te(key) ? t(key) : "";
}

function canDeleteItem(group: ContentDupGroup, item: ContentDupItem): boolean {
  return (
    props.tier === "deletable" &&
    props.status === "open" &&
    isRedundantItem(group, item) &&
    isLocalItem(item) &&
    Boolean(buildDeleteTarget(group, item))
  );
}

function canUnfavItem(item: ContentDupItem): boolean {
  return props.status === "open" && Boolean(item.favorited);
}

function groupHasDeletable(group: ContentDupGroup): boolean {
  return group.items.some((item) => canDeleteItem(group, item));
}

function requestDeleteOne(group: ContentDupGroup, item: ContentDupItem): void {
  const target = buildDeleteTarget(group, item);
  if (target) emit("requestDelete", [target]);
}

function pairGids(group: ContentDupGroup): number[] {
  const gids = group.items.map((item) => item.gid);
  return [...new Set(gids)];
}

function pairKeySuffix(group: ContentDupGroup): string {
  const gids = pairGids(group).sort((a, b) => a - b);
  return gids.join("-");
}

function reviewEvidence(group: ContentDupGroup): string {
  const link = group.links?.[0];
  if (link) return linkEvidenceLabel(link, t);
  const labels = kindLabels(group.kind, t);
  return labels[0] ?? "";
}

function partEvidence(group: ContentDupGroup, part: ContentDupItem): string {
  const whole = wholeItemOf(group);
  const link = whole ? findLinkBetween(group, whole.gid, part.gid) : null;
  if (!link) return t("maintenance.duplicates.content.role.part");
  const kindText = kindLabels(link.kind, t)[0] ?? "";
  const extra = linkEvidenceLabel(link, t);
  if (extra && extra !== kindText) return `${kindText} · ${extra}`;
  return kindText || t("maintenance.duplicates.content.role.part");
}

function versionBadges(group: ContentDupGroup): string[] {
  const fromKind = kindLabels(group.kind, t);
  if (fromKind.length) return fromKind;
  const fromLinks = (group.links ?? []).flatMap((link) => kindLabels(link.kind, t));
  return [...new Set(fromLinks)];
}
</script>

<template>
  <div class="content-groups" :data-testid="`${testidPrefix}-content-list`" :data-tier="tier">
    <DuplicateGroupCard
      v-for="group in groups"
      :key="group.key"
      :title="groupTitle(group)"
      :muted="status === 'dismissed'"
      :testid="`${testidPrefix}-group-${group.key}`"
    >
      <template #badges>
        <template v-if="tier === 'deletable'">
          <DuplicateBadge size="sm" tone="warning">
            {{ t("maintenance.duplicates.content.tier.deletablePlain") }}
          </DuplicateBadge>
          <DuplicateBadge
            v-for="label in kindLabels(group.kind, t)"
            :key="label"
            size="sm"
          >
            {{ label }}
          </DuplicateBadge>
        </template>

        <template v-else-if="tier === 'version'">
          <DuplicateBadge size="sm" tone="primary">
            {{ t("maintenance.duplicates.content.tier.versionPlain") }}
          </DuplicateBadge>
          <DuplicateBadge
            v-for="label in versionBadges(group)"
            :key="label"
            size="sm"
          >
            {{ label }}
          </DuplicateBadge>
        </template>

        <template v-else>
          <DuplicateBadge size="sm" tone="primary">
            {{ t("maintenance.duplicates.content.tier.reviewPlain") }}
          </DuplicateBadge>
          <DuplicateBadge
            v-if="reviewEvidence(group)"
            size="sm"
            :data-testid="`dedup-review-evidence-${pairKeySuffix(group)}`"
          >
            {{ reviewEvidence(group) }}
          </DuplicateBadge>
        </template>

        <DuplicateBadge size="sm" :data-testid="`dedup-group-count-${group.key}`">
          {{ t("maintenance.duplicates.content.memberCount", { n: group.items.length }) }}
        </DuplicateBadge>
        <DuplicateBadge v-if="group.artist" size="sm">{{ group.artist }}</DuplicateBadge>
      </template>

      <template #actions>
        <template v-if="tier === 'review'">
          <template v-if="status === 'open'">
            <Button
              variant="outlined"
              size="sm"
              :disabled="busy"
              :data-testid="`dedup-review-distinct-${pairKeySuffix(group)}`"
              @click="emit('decidePair', { group, verdict: 'distinct', gids: pairGids(group) })"
            >
              {{ t("maintenance.duplicates.content.action.notDuplicate") }}
            </Button>
            <Button
              variant="tonal"
              size="sm"
              :disabled="busy"
              :data-testid="`dedup-review-same-${pairKeySuffix(group)}`"
              @click="emit('decidePair', { group, verdict: 'same', gids: pairGids(group) })"
            >
              {{ t("maintenance.duplicates.content.action.sameWork") }}
            </Button>
          </template>
          <Button
            v-else
            variant="outlined"
            size="sm"
            icon="retry"
            :disabled="busy"
            :data-testid="`dedup-review-restore-${pairKeySuffix(group)}`"
            @click="emit('restorePair', { group, gids: pairGids(group) })"
          >
            {{ t("maintenance.duplicates.content.action.restorePair") }}
          </Button>
        </template>

        <template v-else>
          <Button
            v-if="tier === 'deletable' && status === 'open' && groupHasDeletable(group)"
            variant="outlined"
            size="sm"
            :disabled="busy"
            :data-testid="`dedup-select-redundant-${group.key}`"
            @click="emit('selectGroupRedundant', group)"
          >
            {{ t("maintenance.duplicates.content.action.selectRedundant") }}
          </Button>
          <Button
            v-if="status === 'open'"
            variant="outlined"
            size="sm"
            :disabled="busy"
            :data-testid="`dedup-dismiss-${group.key}`"
            @click="emit('dismissGroup', group)"
          >
            {{ t("maintenance.duplicates.content.action.dismissGroup") }}
          </Button>
          <Button
            v-else
            variant="outlined"
            size="sm"
            icon="retry"
            :disabled="busy"
            :data-testid="`dedup-restore-${group.key}`"
            @click="emit('restoreGroup', group)"
          >
            {{ t("maintenance.duplicates.content.action.restoreGroup") }}
          </Button>
        </template>
      </template>

      <!-- Version one-way containment: show whole -> contains following parts -->
      <template v-if="tier === 'version' && isPartsGroup(group) && wholeItemOf(group)">
        <div class="content-groups__whole" data-testid="dedup-parts-whole">
          <DuplicateCopyRow
            :title="itemTitle(wholeItemOf(group)!)"
            :thumb="itemThumb(wholeItemOf(group)!)"
            :to="itemTo(wholeItemOf(group)!)"
            :href="itemTo(wholeItemOf(group)!) ? null : wholeItemOf(group)!.url"
            :tags="wholeItemOf(group)!.tags ?? []"
            :testid="`${testidPrefix}-item-${wholeItemOf(group)!.gid}`"
          >
            <template #meta>
              <DuplicateBadge tone="primary" icon="library">
                {{ t("maintenance.duplicates.content.role.whole") }}
              </DuplicateBadge>
              <DuplicateBadge v-if="!isLocalItem(wholeItemOf(group)!)">
                {{ t("maintenance.duplicates.content.cloudOnly") }}
              </DuplicateBadge>
              <DuplicateBadge>#{{ wholeItemOf(group)!.gid }}</DuplicateBadge>
              <DuplicateBadge v-if="categoryLabel(wholeItemOf(group)!.category)">
                {{ categoryLabel(wholeItemOf(group)!.category) }}
              </DuplicateBadge>
              <DuplicateBadge v-if="itemPages(wholeItemOf(group)!)">
                {{ t("maintenance.duplicates.library.pages", { n: itemPages(wholeItemOf(group)!) }) }}
              </DuplicateBadge>
              <DuplicateBadge v-if="wholeItemOf(group)!.file_size">
                {{ formatBytes(wholeItemOf(group)!.file_size) }}
              </DuplicateBadge>
              <DuplicateBadge v-if="storageLabel(wholeItemOf(group)!.storage_type)">
                {{ storageLabel(wholeItemOf(group)!.storage_type) }}
              </DuplicateBadge>
            </template>
            <template #actions>
              <Button
                v-if="canUnfavItem(wholeItemOf(group)!)"
                variant="outlined"
                size="sm"
                icon="favorite-outline"
                :disabled="busy"
                :data-testid="`dedup-unfav-${wholeItemOf(group)!.gid}`"
                @click="emit('requestUnfav', wholeItemOf(group)!)"
              >
                {{ t("maintenance.duplicates.content.action.unfavOnly") }}
              </Button>
              <a
                v-if="detailHref(wholeItemOf(group)!)"
                class="content-groups__action-link"
                :href="detailHref(wholeItemOf(group)!)"
                target="_blank"
                rel="noopener"
                :data-testid="`dedup-inspect-${wholeItemOf(group)!.gid}`"
              >
                <Icon name="visibility" size="dense" aria-hidden="true" />
                <span>
                  {{
                    isLocalItem(wholeItemOf(group)!)
                      ? t("maintenance.duplicates.content.action.viewDetail")
                      : wholeItemOf(group)!.token
                        ? t("maintenance.duplicates.content.action.openOnline")
                        : t("maintenance.duplicates.content.action.openExternal")
                  }}
                </span>
              </a>
              <a
                v-if="readerHref(wholeItemOf(group)!)"
                class="content-groups__action-link"
                :href="readerHref(wholeItemOf(group)!)"
                target="_blank"
                rel="noopener"
                :data-testid="`dedup-preview-${wholeItemOf(group)!.gid}`"
              >
                <Icon name="play" size="dense" aria-hidden="true" />
                <span>{{ t("maintenance.duplicates.content.action.openReader") }}</span>
              </a>
            </template>
          </DuplicateCopyRow>
        </div>

        <div class="content-groups__contains" data-testid="dedup-parts-contained">
          <p class="content-groups__contains-heading" data-testid="dedup-contains-heading">
            <Icon name="chevron-right" size="sm" aria-hidden="true" />
            <span>
              {{
                t("maintenance.duplicates.content.containsHeading", {
                  title: itemTitle(wholeItemOf(group)!),
                  n: partItemsOf(group).length,
                })
              }}
            </span>
          </p>
          <div class="content-groups__parts">
            <DuplicateCopyRow
              v-for="part in partItemsOf(group)"
              :key="part.gid"
              :title="itemTitle(part)"
              :thumb="itemThumb(part)"
              :to="itemTo(part)"
              :href="itemTo(part) ? null : part.url"
              :tags="part.tags ?? []"
              :testid="`${testidPrefix}-item-${part.gid}`"
            >
              <template #meta>
                <DuplicateBadge tone="neutral">
                  {{ partEvidence(group, part) }}
                </DuplicateBadge>
                <DuplicateBadge v-if="!isLocalItem(part)">
                  {{ t("maintenance.duplicates.content.cloudOnly") }}
                </DuplicateBadge>
                <DuplicateBadge>#{{ part.gid }}</DuplicateBadge>
                <DuplicateBadge v-if="categoryLabel(part.category)">
                  {{ categoryLabel(part.category) }}
                </DuplicateBadge>
                <DuplicateBadge v-if="itemPages(part)">
                  {{ t("maintenance.duplicates.library.pages", { n: itemPages(part) }) }}
                </DuplicateBadge>
                <DuplicateBadge v-if="part.file_size">
                  {{ formatBytes(part.file_size) }}
                </DuplicateBadge>
                <DuplicateBadge v-if="storageLabel(part.storage_type)">
                  {{ storageLabel(part.storage_type) }}
                </DuplicateBadge>
              </template>
              <template #actions>
                <Button
                  v-if="canUnfavItem(part)"
                  variant="outlined"
                  size="sm"
                  icon="favorite-outline"
                  :disabled="busy"
                  :data-testid="`dedup-unfav-${part.gid}`"
                  @click="emit('requestUnfav', part)"
                >
                  {{ t("maintenance.duplicates.content.action.unfavOnly") }}
                </Button>
                <a
                  v-if="detailHref(part)"
                  class="content-groups__action-link"
                  :href="detailHref(part)"
                  target="_blank"
                  rel="noopener"
                  :data-testid="`dedup-inspect-${part.gid}`"
                >
                  <Icon name="visibility" size="dense" aria-hidden="true" />
                  <span>
                    {{
                      isLocalItem(part)
                        ? t("maintenance.duplicates.content.action.viewDetail")
                        : part.token
                          ? t("maintenance.duplicates.content.action.openOnline")
                          : t("maintenance.duplicates.content.action.openExternal")
                    }}
                  </span>
                </a>
                <a
                  v-if="readerHref(part)"
                  class="content-groups__action-link"
                  :href="readerHref(part)"
                  target="_blank"
                  rel="noopener"
                  :data-testid="`dedup-preview-${part.gid}`"
                >
                  <Icon name="play" size="dense" aria-hidden="true" />
                  <span>{{ t("maintenance.duplicates.content.action.openReader") }}</span>
                </a>
              </template>
            </DuplicateCopyRow>
          </div>
        </div>
      </template>

      <!-- Deletable / Bidirectional Version / Review items -->
      <template v-else>
        <div
          v-for="item in group.items"
          :key="item.gid"
          class="content-groups__item"
          :class="{
            'content-groups__item--keeper': tier === 'deletable' && isKeeperItem(group, item),
            'content-groups__item--redundant': tier === 'deletable' && isRedundantItem(group, item),
          }"
        >
          <DuplicateCopyRow
            :title="itemTitle(item)"
            :thumb="itemThumb(item)"
            :to="itemTo(item)"
            :href="itemTo(item) ? null : item.url"
            :link-testid="itemTo(item) ? undefined : `${testidPrefix}-link-${item.gid}`"
            :tags="item.tags ?? []"
            :testid="`${testidPrefix}-item-${item.gid}`"
          >
            <template v-if="canDeleteItem(group, item)" #leading>
              <Checkbox
                :model-value="selectedGids.includes(item.gid)"
                :aria-label="t('maintenance.shared.select')"
                :data-testid="`dedup-select-${item.gid}`"
                @change="emit('toggleSelect', item.gid)"
              />
            </template>

            <template #meta>
              <DuplicateBadge
                v-if="tier === 'deletable' && isKeeperItem(group, item)"
                tone="success"
                icon="check"
                :data-testid="`dedup-role-keeper-${item.gid}`"
              >
                {{ t("maintenance.duplicates.content.role.keeper") }}
              </DuplicateBadge>
              <template v-else-if="tier === 'deletable' && isRedundantItem(group, item)">
                <DuplicateBadge
                  tone="warning"
                  :data-testid="`dedup-role-redundant-${item.gid}`"
                >
                  {{ t("maintenance.duplicates.content.role.redundant") }}
                </DuplicateBadge>
                <DuplicateBadge :data-testid="`dedup-reason-${item.gid}`">
                  {{ deletableReasonLabel(group, item, t) }}
                </DuplicateBadge>
              </template>

              <DuplicateBadge v-if="!isLocalItem(item)">
                {{ t("maintenance.duplicates.content.cloudOnly") }}
              </DuplicateBadge>
              <DuplicateBadge>#{{ item.gid }}</DuplicateBadge>
              <DuplicateBadge v-if="categoryLabel(item.category)">
                {{ categoryLabel(item.category) }}
              </DuplicateBadge>
              <DuplicateBadge v-if="itemPages(item)">
                {{ t("maintenance.duplicates.library.pages", { n: itemPages(item) }) }}
              </DuplicateBadge>
              <DuplicateBadge v-if="item.file_size">{{ formatBytes(item.file_size) }}</DuplicateBadge>
              <DuplicateBadge v-if="storageLabel(item.storage_type)">
                {{ storageLabel(item.storage_type) }}
              </DuplicateBadge>
            </template>

            <template #actions>
              <Button
                v-if="canDeleteItem(group, item)"
                variant="outlined"
                size="sm"
                danger
                icon="delete"
                :disabled="busy"
                :data-testid="`dedup-delete-${item.gid}`"
                @click="requestDeleteOne(group, item)"
              >
                {{ t("maintenance.duplicates.content.action.deleteOne") }}
              </Button>
              <Button
                v-if="canUnfavItem(item)"
                variant="outlined"
                size="sm"
                icon="favorite-outline"
                :disabled="busy"
                :data-testid="`dedup-unfav-${item.gid}`"
                @click="emit('requestUnfav', item)"
              >
                {{ t("maintenance.duplicates.content.action.unfavOnly") }}
              </Button>
              <a
                v-if="detailHref(item)"
                class="content-groups__action-link"
                :href="detailHref(item)"
                target="_blank"
                rel="noopener"
                :data-testid="`dedup-inspect-${item.gid}`"
              >
                <Icon name="visibility" size="dense" aria-hidden="true" />
                <span>
                  {{
                    isLocalItem(item)
                      ? t("maintenance.duplicates.content.action.viewDetail")
                      : item.token
                        ? t("maintenance.duplicates.content.action.openOnline")
                        : t("maintenance.duplicates.content.action.openExternal")
                  }}
                </span>
              </a>
              <a
                v-if="readerHref(item)"
                class="content-groups__action-link"
                :href="readerHref(item)"
                target="_blank"
                rel="noopener"
                :data-testid="`dedup-preview-${item.gid}`"
              >
                <Icon name="play" size="dense" aria-hidden="true" />
                <span>{{ t("maintenance.duplicates.content.action.openReader") }}</span>
              </a>
            </template>
          </DuplicateCopyRow>
        </div>
      </template>
    </DuplicateGroupCard>
  </div>
</template>

<style scoped>
.content-groups {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-4);
}

.content-groups__item--keeper {
  padding-inline-start: var(--gv-space-2);
  border-inline-start: 3px solid var(--gv-color-success);
}

.content-groups__whole {
  padding-bottom: var(--gv-space-2);
}

.content-groups__contains {
  margin-top: var(--gv-space-2);
  padding-inline-start: var(--gv-space-3);
  border-inline-start: 2px solid var(--gv-color-outline-variant);
}

.content-groups__contains-heading {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
  margin: 0;
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-medium);
}

.content-groups__parts {
  display: flex;
  flex-direction: column;
}

.content-groups__action-link {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-1);
  height: var(--gv-size-control-sm);
  padding: 0 var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-full);
  color: var(--gv-color-primary-text);
  font: var(--gv-type-label-large);
  text-decoration: none;
  white-space: nowrap;
}

.content-groups__action-link:hover {
  background: var(--gv-color-surface-container-high);
}

.content-groups__action-link:focus-visible {
  outline: var(--gv-state-focus-ring-width) solid var(--gv-color-focus-ring);
  outline-offset: var(--gv-state-focus-ring-offset);
}
</style>
