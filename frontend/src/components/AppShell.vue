<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { RouterLink, RouterView, useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import Icon from "@/components/icons/Icon.vue";
import Button from "@/components/ui/Button.vue";
import IconButton from "@/components/ui/IconButton.vue";
import Popover from "@/components/ui/Popover.vue";
import LangToggle from "@/components/LangToggle.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";
import CookieHealthBanner from "@/components/system/CookieHealthBanner.vue";
import GlobalControls from "@/components/system/GlobalControls.vue";
import NotificationPanel from "@/components/system/NotificationPanel.vue";
import { ensureSystemMessages } from "@/components/system/messages";
import NavLink from "@/components/shell/NavLink.vue";
import NavSheet from "@/components/shell/NavSheet.vue";
import {
  bottomDestinations,
  navFixed,
  navGroups,
  navScrollable,
  rememberMaintenancePath,
} from "@/components/shell/navigation";
import TagSuggest from "@/views/library/TagSuggest.vue";
import { appendTagCondition, firstQuery } from "@/views/library/filters";
import { fetchRandomGallery, type TagSuggestion } from "@/api/library";
import { fetchScanStatus, type ScanState } from "@/api/system";
import { useAuthStore } from "@/stores/auth";
import { useDownloadsStore } from "@/stores/downloads";
import { useUiStore } from "@/stores/ui";

// The shell owns the notification / cookie / global widgets, so it registers
// their `system` namespace on first mount (views do the same for standalone use).
ensureSystemMessages();

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const downloads = useDownloadsStore();
const ui = useUiStore();
const { t } = useI18n();

/** >= 840px keeps the persistent 220px drawer and full desktop topbar. */
const wide = ref(
  typeof window === "undefined" ? true : window.matchMedia("(min-width: 840px)").matches,
);
let media: MediaQueryList | null = null;

function onMediaChange(event: MediaQueryListEvent): void {
  wide.value = event.matches;
}

/**
 * Below 600px (compact / 390px): 52px single-search topbar (menu + search +
 * notifications) and 5-slot bottom bar; GlobalControls + theme/language/logout
 * live in the navigation sheet.
 */
const compact = ref(
  typeof window === "undefined" ? false : window.matchMedia("(max-width: 599px)").matches,
);
let compactMedia: MediaQueryList | null = null;

function onCompactChange(event: MediaQueryListEvent): void {
  compact.value = event.matches;
}

const drawerOpen = ref(true);
const sheetOpen = ref(false);
const searchTerm = ref("");
const searchRef = ref<InstanceType<typeof TagSuggest> | null>(null);
const randomBusy = ref(false);
const scan = ref<ScanState>({});
let scanTimer: number | null = null;

const isLibraryRoute = computed(() => route.name === "library");

/** Reader routes render their own chrome: no shell bars, no shell padding. */
const immersive = computed(() => Boolean(route.meta.immersive));

/**
 * G-07: the session probe already reports the cookie state (same source as the
 * legacy shell), so only ask for the detailed health when it is not `ok`.
 */
const showCookieBanner = computed(() => {
  const state = auth.session?.cookie_health?.state;
  return Boolean(state) && state !== "ok";
});

const globalControlsLabel = computed(
  () =>
    `${t("system.global.controls")}: ${t("system.global.pause")} / ${t("system.global.scan")}`,
);

const scanStatusLabel = computed(() => {
  if (!scan.value.running) return "";
  const count = typeof scan.value.scanned === "number" ? scan.value.scanned : 0;
  return count > 0
    ? t("system.global.scanningCount", { n: count })
    : t("system.global.scanning");
});

const searchShortcut = computed(() => {
  if (compact.value) return "";
  if (typeof navigator !== "undefined" && /mac/i.test(navigator.platform)) return "Cmd+K";
  return "Ctrl+K";
});

function toggleNav(): void {
  if (wide.value) drawerOpen.value = !drawerOpen.value;
  else sheetOpen.value = true;
}

function openSheet(): void {
  sheetOpen.value = true;
}

async function signOut(): Promise<void> {
  sheetOpen.value = false;
  await auth.logout();
  await router.replace({ name: "login" });
}

function submitSearch(): void {
  const trimmed = searchTerm.value.trim();
  if (isLibraryRoute.value) {
    const nextQuery: Record<string, string> = {};
    for (const [key, value] of Object.entries(route.query)) {
      if (key === "q") continue;
      const val = firstQuery(value);
      if (val) nextQuery[key] = val;
    }
    if (trimmed) nextQuery.q = trimmed;
    void router.push({ name: "library", query: nextQuery });
    return;
  }
  void router.push({ name: "library", query: trimmed ? { q: trimmed } : {} });
}

function clearSearch(): void {
  searchTerm.value = "";
  if (isLibraryRoute.value && firstQuery(route.query.q)) {
    submitSearch();
  }
}

function onSelectTag(tag: TagSuggestion): void {
  if (isLibraryRoute.value) {
    const existingTags = firstQuery(route.query.tags);
    const merged = appendTagCondition(existingTags, tag);
    const nextQuery: Record<string, string> = {};
    for (const [key, value] of Object.entries(route.query)) {
      if (key === "q" || key === "tags" || key === "tag_mode") continue;
      const val = firstQuery(value);
      if (val) nextQuery[key] = val;
    }
    nextQuery.tags = merged.tags;
    nextQuery.tag_mode = merged.tag_mode;
    searchTerm.value = "";
    void router.push({ name: "library", query: nextQuery });
    return;
  }
  const key = tag.namespace ? `${tag.namespace}:${tag.name}` : tag.name;
  searchTerm.value = "";
  void router.push({ name: "library", query: { tags: key, tag_mode: "and" } });
}

async function openRandom(): Promise<void> {
  if (randomBusy.value) return;
  randomBusy.value = true;
  try {
    const data = await fetchRandomGallery();
    await router.push({ name: "gallery", params: { id: data.id } });
  } catch {
    ui.error(t("app.actions.randomFailed"));
  } finally {
    randomBusy.value = false;
  }
}

async function pollScanStatus(): Promise<void> {
  if (immersive.value || document.visibilityState === "hidden") return;
  try {
    scan.value = await fetchScanStatus();
  } catch {
    /* non-blocking background status */
  }
  if (scanTimer !== null) {
    window.clearTimeout(scanTimer);
    scanTimer = null;
  }
  if (scan.value.running) {
    scanTimer = window.setTimeout(() => void pollScanStatus(), 3000);
  }
}

function onGlobalKeydown(event: KeyboardEvent): void {
  if (immersive.value) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    searchRef.value?.focus();
  }
}

watch(wide, (value) => {
  if (value) sheetOpen.value = false;
  else drawerOpen.value = true;
});

// Navigating always closes the mobile sheet and records maintenance sub-pages.
watch(
  () => route.fullPath,
  () => {
    sheetOpen.value = false;
    rememberMaintenancePath(route.path);
  },
  { immediate: true },
);

// Single-search-bar principle: on /library keep the topbar search bound to route.query.q.
watch(
  [() => route.name, () => route.query.q],
  ([name, q]) => {
    if (name === "library") {
      searchTerm.value = firstQuery(q);
    } else if (searchTerm.value) {
      searchTerm.value = "";
    }
  },
  { immediate: true },
);

// RD-08: the reader is a fixed overlay; the document behind it must not scroll.
watch(
  immersive,
  (value) => document.documentElement.classList.toggle("gv-shell-immersive", value),
  { immediate: true },
);

onMounted(() => {
  media = window.matchMedia("(min-width: 840px)");
  wide.value = media.matches;
  media.addEventListener("change", onMediaChange);
  compactMedia = window.matchMedia("(max-width: 599px)");
  compact.value = compactMedia.matches;
  compactMedia.addEventListener("change", onCompactChange);
  window.addEventListener("keydown", onGlobalKeydown);
  if (!immersive.value) void pollScanStatus();
});

onBeforeUnmount(() => {
  media?.removeEventListener("change", onMediaChange);
  compactMedia?.removeEventListener("change", onCompactChange);
  window.removeEventListener("keydown", onGlobalKeydown);
  if (scanTimer !== null) window.clearTimeout(scanTimer);
  document.documentElement.classList.remove("gv-shell-immersive");
});
</script>

<template>
  <div class="shell" :class="{ 'shell--immersive': immersive }">
    <CookieHealthBanner v-if="showCookieBanner && !immersive" />

    <div v-if="!immersive" class="shell__layout">
      <aside class="shell__rail" data-testid="nav-rail" :aria-label="t('app.nav.aria')">
        <div class="rail__scroll">
          <nav class="rail__group" :aria-label="t('app.nav.aria')">
            <NavLink
              v-for="item in navScrollable"
              :key="item.labelKey"
              :item="item"
              variant="rail"
            />
          </nav>
        </div>
        <nav class="rail__group rail__group--fixed" :aria-label="t('app.nav.aria')">
          <NavLink v-for="item in navFixed" :key="item.labelKey" :item="item" variant="rail" />
        </nav>
      </aside>

      <aside
        class="shell__drawer"
        :class="{ 'shell__drawer--closed': !drawerOpen }"
        data-testid="nav-drawer"
      >
        <div class="drawer__head">
          <RouterLink to="/browse" class="drawer__brand" data-testid="drawer-brand">
            <span class="drawer__logo" aria-hidden="true">
              <Icon name="library" size="md" />
            </span>
            <span class="drawer__brand-name">{{ t("app.title") }}</span>
          </RouterLink>
        </div>

        <div class="drawer__scroll">
          <nav
            v-for="group in navGroups"
            :key="group.id"
            class="drawer__group"
            :aria-label="group.headingKey ? t(group.headingKey) : t('app.nav.aria')"
          >
            <p v-if="group.headingKey" class="drawer__heading">{{ t(group.headingKey) }}</p>
            <NavLink v-for="item in group.items" :key="item.labelKey" :item="item" />
          </nav>
        </div>

        <footer class="drawer__footer">
          <nav class="drawer__group drawer__group--fixed" :aria-label="t('app.nav.aria')">
            <NavLink v-for="item in navFixed" :key="item.labelKey" :item="item" />
          </nav>
          <div class="drawer__utils">
            <ThemeToggle />
            <LangToggle />
            <IconButton
              name="logout"
              :label="t('app.actions.logout')"
              data-testid="logout"
              @click="signOut"
            />
          </div>
        </footer>
      </aside>

      <div class="shell__main">
        <header class="shell__topbar" data-testid="topbar">
          <IconButton
            class="shell__menu"
            name="menu"
            :label="t('app.actions.menu')"
            data-testid="drawer-toggle"
            @click="toggleNav"
          />

          <form
            class="shell__search-form"
            role="search"
            data-testid="shell-search-form"
            @submit.prevent="submitSearch"
          >
            <TagSuggest
              ref="searchRef"
              v-model="searchTerm"
              class="shell__search"
              size="md"
              :shortcut="searchShortcut"
              :label="t('app.actions.search')"
              :placeholder="t('app.actions.searchPlaceholder')"
              @select="onSelectTag"
              @clear="clearSearch"
            />
          </form>

          <span class="shell__spacer" />

          <div class="shell__actions">
            <RouterLink
              v-if="scanStatusLabel && !compact"
              to="/logs"
              class="shell__scan-pill"
              data-testid="shell-scan-status"
            >
              <span class="shell__scan-dot" aria-hidden="true" />
              <span>{{ scanStatusLabel }}</span>
            </RouterLink>

            <Button
              v-if="wide"
              variant="tonal"
              size="md"
              icon="random"
              :loading="randomBusy"
              data-testid="random-button"
              @click="openRandom"
            >
              {{ t("app.actions.random") }}
            </Button>

            <Popover v-if="!compact" align="end">
              <template #trigger>
                <span class="shell__control-wrap">
                  <IconButton
                    name="global-controls"
                    :label="globalControlsLabel"
                    data-testid="global-controls-toggle"
                  />
                  <span
                    v-if="downloads.paused"
                    class="shell__paused-dot"
                    aria-hidden="true"
                  />
                </span>
              </template>
              <GlobalControls class="shell__controls-popover" />
            </Popover>

            <Popover align="end">
              <template #trigger>
                <IconButton
                  name="notifications"
                  :label="t('app.actions.notifications')"
                  data-testid="notifications"
                />
              </template>
              <NotificationPanel :poll-ms="0" />
            </Popover>
          </div>
        </header>

        <main class="shell__content" data-testid="content">
          <RouterView />
        </main>
      </div>
    </div>

    <main v-else class="shell__content shell__content--immersive" data-testid="content">
      <RouterView />
    </main>

    <nav
      v-if="!immersive"
      class="shell__bottom"
      data-testid="nav-bottom"
      :aria-label="t('app.nav.aria')"
    >
      <NavLink
        v-for="item in bottomDestinations"
        :key="item.labelKey"
        :item="item"
        variant="bottom"
      />
      <Button
        class="bottom-item"
        variant="text"
        :aria-label="t('app.nav.more')"
        data-testid="bottom-more"
        @click="openSheet"
      >
        <span class="bottom-item__icon">
          <Icon name="more" size="lg" />
        </span>
        <span class="bottom-item__label">{{ t("app.nav.more") }}</span>
      </Button>
    </nav>

    <NavSheet v-if="!wide && !immersive" :open="sheetOpen" @close="sheetOpen = false">
      <template #account>
        <div class="shell__account-group">
          <Button
            variant="tonal"
            size="md"
            icon="random"
            :loading="randomBusy"
            data-testid="sheet-random"
            @click="sheetOpen = false; openRandom()"
          >
            {{ t("app.actions.random") }}
          </Button>
          <div v-if="compact" class="shell__sheet-controls">
            <p class="shell__sheet-heading">{{ t("system.global.controls") }}</p>
            <GlobalControls />
          </div>
          <div class="shell__account-row">
            <ThemeToggle />
            <LangToggle />
            <IconButton
              name="logout"
              :label="t('app.actions.logout')"
              data-testid="logout"
              @click="signOut"
            />
          </div>
        </div>
      </template>
    </NavSheet>
  </div>
</template>

<style scoped>
.shell {
  min-height: 100vh;
  background: var(--gv-color-background);
  color: var(--gv-color-on-background);
}

/* RD-08: immersive routes (readers) own the viewport; nothing behind scrolls. */
.shell--immersive {
  height: 100vh;
  overflow: hidden;
}

:global(html.gv-shell-immersive),
:global(html.gv-shell-immersive body) {
  overflow: hidden;
}

.shell__layout {
  display: flex;
  min-height: 100vh;
}

.shell__main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
}

.shell__topbar {
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  gap: var(--gv-space-2);
  height: 52px;
  padding: 0 var(--gv-space-3);
  border-bottom: 1px solid var(--gv-color-outline-variant);
  background: color-mix(in srgb, var(--gv-color-surface) 92%, transparent);
  backdrop-filter: blur(10px);
}

.shell__menu {
  flex: none;
}

.shell__search-form {
  display: flex;
  flex: 1;
  min-width: 0;
  max-width: 520px;
}

.shell__search {
  width: 100%;
  min-width: 0;
}

.shell__spacer {
  display: none;
  flex: 1;
}

.shell__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--gv-space-2);
}

.shell__scan-pill {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-2);
  height: var(--gv-size-control-sm);
  padding: 0 var(--gv-space-3);
  border: 1px solid var(--gv-color-outline-variant);
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-surface-container);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-medium);
  text-decoration: none;
  white-space: nowrap;
}

.shell__scan-pill:hover {
  border-color: var(--gv-color-outline);
  color: var(--gv-color-on-surface);
}

.shell__scan-dot {
  width: 8px;
  height: 8px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-success);
}

.shell__control-wrap {
  position: relative;
  display: inline-flex;
}

.shell__paused-dot {
  position: absolute;
  top: 6px;
  right: 6px;
  width: 8px;
  height: 8px;
  border-radius: var(--gv-radius-full);
  background: var(--gv-color-warning);
  pointer-events: none;
}

.shell__controls-popover {
  width: min(480px, calc(100vw - var(--gv-space-6)));
}

.shell__account-group {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-3);
  width: 100%;
}

.shell__account-row {
  display: flex;
  align-items: center;
  gap: var(--gv-space-1);
}

.shell__sheet-controls {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
}

.shell__sheet-heading {
  margin: 0;
  padding: 0 var(--gv-space-1);
  font: var(--gv-type-label-large);
  color: var(--gv-color-primary-text);
}

/* ----------------------------------------------------------- tablet rail */

.shell__rail {
  position: sticky;
  top: 0;
  display: none;
  flex: 0 0 var(--gv-size-rail-width);
  flex-direction: column;
  align-self: flex-start;
  width: var(--gv-size-rail-width);
  height: 100vh;
  overflow: hidden;
  border-inline-end: 1px solid var(--gv-color-outline-variant);
  background: var(--gv-color-surface-container-low);
}

.rail__scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--gv-space-2) 0;
}

.rail__group {
  display: flex;
  flex-direction: column;
  gap: var(--gv-space-1);
}

.rail__group--fixed {
  flex: none;
  padding: var(--gv-space-2) 0;
  border-top: 1px solid var(--gv-color-outline-variant);
}

/* -------------------------------------------------------- desktop drawer */

.shell__drawer {
  position: sticky;
  top: 0;
  display: none;
  flex: 0 0 var(--gv-size-drawer-width);
  flex-direction: column;
  align-self: flex-start;
  width: var(--gv-size-drawer-width);
  height: 100vh;
  overflow: hidden;
  border-inline-end: 1px solid var(--gv-color-outline-variant);
  background: var(--gv-color-surface-container-low);
  transition:
    width var(--gv-motion-duration-medium) var(--gv-motion-ease-standard),
    flex-basis var(--gv-motion-duration-medium) var(--gv-motion-ease-standard);
}

.shell__drawer--closed {
  flex-basis: 0;
  width: 0;
  border-inline-end: 0;
}

.drawer__head {
  display: flex;
  align-items: center;
  height: var(--gv-size-topbar);
  padding: 0 var(--gv-space-4);
  flex: none;
}

.drawer__brand {
  display: inline-flex;
  align-items: center;
  gap: var(--gv-space-2);
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-medium);
  text-decoration: none;
  white-space: nowrap;
}

.drawer__logo {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: var(--gv-radius-sm);
  background: var(--gv-color-primary);
  color: var(--gv-color-on-primary);
  flex: none;
}

.drawer__brand-name {
  color: var(--gv-color-on-surface);
  font: var(--gv-type-title-medium);
}

.drawer__scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-bottom: var(--gv-space-2);
}

.drawer__heading {
  margin: var(--gv-space-3) 0 var(--gv-space-1);
  padding: 0 var(--gv-space-4);
  font: var(--gv-type-label-small);
  color: var(--gv-color-on-surface-variant);
  text-transform: uppercase;
}

.drawer__group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.drawer__footer {
  flex: none;
  border-top: 1px solid var(--gv-color-outline-variant);
}

.drawer__group--fixed {
  padding: var(--gv-space-2) 0 var(--gv-space-1);
}

.drawer__utils {
  display: flex;
  align-items: center;
  justify-content: space-around;
  padding: var(--gv-space-1) var(--gv-space-2) var(--gv-space-2);
  border-top: 1px solid var(--gv-color-outline-variant);
}

/* --------------------------------------------------------------- content */

.shell__content {
  flex: 1;
  width: 100%;
  max-width: var(--gv-size-content-max);
  min-width: 0;
  margin: 0 auto;
  padding: var(--gv-space-4);
  padding-bottom: calc(var(--gv-size-navbar) + var(--gv-space-4));
}

.shell__content--immersive {
  max-width: none;
  height: 100vh;
  padding: 0;
}

/* ------------------------------------------------------------ bottom bar */

.shell__bottom {
  position: fixed;
  right: 0;
  bottom: 0;
  left: 0;
  z-index: 20;
  display: flex;
  align-items: stretch;
  justify-content: space-around;
  height: var(--gv-size-navbar);
  padding: var(--gv-space-1) 0;
  border-top: 1px solid var(--gv-color-outline-variant);
  background: var(--gv-color-surface-container);
}

.bottom-item {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 2px;
  height: 100%;
  min-height: var(--gv-size-touch);
  padding: var(--gv-space-1) 0;
  border-radius: var(--gv-radius-md);
  color: var(--gv-color-on-surface-variant);
  font: var(--gv-type-label-small);
}

.bottom-item__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 24px;
  border-radius: var(--gv-radius-full);
}

.bottom-item__label {
  font: var(--gv-type-label-small);
}

/* --gv-bp-compact = 600px */
@media (min-width: 600px) {
  .shell__topbar {
    height: var(--gv-size-topbar);
    gap: var(--gv-space-3);
    padding: 0 var(--gv-space-5);
  }

  .shell__spacer {
    display: block;
  }

  .shell__rail {
    display: flex;
  }

  .shell__bottom {
    display: none;
  }

  .shell__content {
    padding: var(--gv-space-5);
  }

  .shell__content--immersive {
    padding: 0;
  }
}

/* --gv-bp-medium = 840px */
@media (min-width: 840px) {
  .shell__rail {
    display: none;
  }

  .shell__drawer {
    display: flex;
  }
}

@media (prefers-reduced-motion: reduce) {
  .shell__drawer {
    transition-duration: 1ms;
  }
}
</style>
